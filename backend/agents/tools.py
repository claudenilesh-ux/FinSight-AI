# The agent's tools (spec 07, R7 and R9).
#
# The model answers one action per step: {"tool": ..., "arguments": {...}}.
# check_action() checks the arguments with the tool's own Pydantic model, and the
# gateway retries the model when they are wrong. Then the loop runs the tool here.
#
# Every tool:
#   - gets the case from the run (RunContext), never from the model: there is no
#     case_id argument, so the model cannot even name another case (hard rule 5);
#   - is read-only, except draft_memo_section, which keeps the run's own accepted
#     sections in the RunContext until the memo is created;
#   - returns a ToolOutcome: the full result for the model, a short summary for the
#     trace (never page or chunk text), an outcome and its progress keys.
#
# Document text reaches the model only in fields named "untrusted_text" and
# "untrusted_section", cut to a fixed size as it appears in the prompt (R8).

from dataclasses import dataclass, field
from typing import ClassVar, Literal, Union
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    create_model,
    field_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.claims import (
    FIGURE_PLACEHOLDERS,
    MOST_TEMPLATE_CHARACTERS,
    RATIO_KINDS,
    RATIO_NAMES,
    SECTION_TITLES,
    SECTIONS,
    Facts,
    check_section,
    citation_count_problems,
    cited_pages,
    cited_ratios,
    found_figure,
    cites_case,
    guard_problems,
    is_known_placeholder,
    label_words,
    support_hints,
    placeholders_in,
    unknown_placeholder_problem,
)
from agents.prompt_data import MOST_SECTION_CHARACTERS, cut_for_prompt, escaped_length
from agents.ready_claims import loan_claim
from agents.review_agents import (
    AGENT_TOOLS,
    MOST_FINDINGS,
    MOST_RISKS,
    MOST_TOOL_NAME_CHARACTERS,
    STATEMENT_LABELS,
)
from agents.risk_lines import MOST_LINES, is_about_late_payments, places_to_keep, risk_lines_of
from ai.explanations import describe_limit, figures_used, format_amount, with_unit
from ai.gateway import ModelOutputError, ModelUnavailableError
from ai.providers import Embedder
from ai.ratio_sentences import limit_claim
from calculations.ratio_rules import RATIOS
from database.tables import CaseRow, DocumentRow, PageRow
from rag.search import search_case, searchable_documents
from routes.cases import analyse_case
from validations.memos import ClaimIn, DocumentCitationIn, SectionName, refuse_unstorable_text
from validations.results import Analysis, Figure, Ratio

# How many chunks one search gives the agent.
AGENT_SEARCH_RESULTS = 4
# The most characters of document text in one result, counted as in the prompt (R8).
MOST_CHUNK_CHARACTERS = 600
MOST_PAGE_CHARACTERS = 2000
# A line shown by submit_risks: a claim holds at most 300 characters.
MOST_RISK_LINE_CHARACTERS = 300
# The most characters of a search query.
MOST_QUERY_CHARACTERS = 200
# A refused draft names at most this many problems.
MOST_PROBLEMS_RETURNED = 10

TOOL_NAMES = [
    "get_figures",
    "get_ratios",
    "search_documents",
    "get_page",
    "draft_memo_section",
    "finish",
]

PAGE_NOT_FOUND = {"error": "page_not_found"}


# ---------- The action and its arguments (R7) ----------


# The JSON schema the model is asked to follow for one action: one choice per tool, each
# with that tool's own argument fields. With only "arguments: object", a real model
# (Gemini) did not know the shape of a citation and wrote it as plain text, so no memo
# was ever finished (Gemini run on the Mac, 2026-12-23). The answer is still checked
# with the strict argument models below: the schema only shows the model the shape.
def tool_action_schema(tool_models: dict) -> dict:
    choices = []
    for tool, arguments_model in tool_models.items():
        choice = create_model(
            "Action_" + tool,
            __config__=ConfigDict(extra="forbid"),
            tool=(Literal[tool], ...),
            arguments=(arguments_model, ...),
        )
        choices.append(choice)
    return TypeAdapter(Union[tuple(choices)]).json_schema()


class AgentAction(BaseModel):
    """One step of the agent: the tool to call and its arguments."""

    model_config = ConfigDict(extra="forbid")

    tool: Literal[
        "get_figures", "get_ratios", "search_documents", "get_page", "draft_memo_section", "finish"
    ]
    arguments: dict

    # The schema sent to the model names each tool's arguments (see tool_action_schema).
    @classmethod
    def model_json_schema(cls, *args, **kwargs) -> dict:
        return tool_action_schema(ARGUMENT_MODELS)


# get_figures, get_ratios and finish take no arguments: only {}.
class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=MOST_QUERY_CHARACTERS)

    # At least one letter or digit, and no NUL or lone surrogate (PostgreSQL cannot
    # store them; the shared check of validations/memos.py).
    @field_validator("query")
    @classmethod
    def check_query(cls, query: str) -> str:
        refuse_unstorable_text(query)
        for character in query:
            if character.isalnum():
                return query
        raise ValueError("The query must contain a letter or a digit.")


class PageArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    page: int = Field(ge=1)


# Only the shape: counts and every other rule are checked by the tool (R10).
class DraftArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: SectionName
    claims: list[ClaimIn]


ARGUMENT_MODELS = {
    "get_figures": NoArguments,
    "get_ratios": NoArguments,
    "search_documents": SearchArguments,
    "get_page": PageArguments,
    "draft_memo_section": DraftArguments,
    "finish": NoArguments,
}

# What the model is told about each tool (R8). The argument names are the fields of
# the tool's argument model.
TOOL_CATALOGUE = [
    {
        "name": "get_ratios",
        "purpose": "The engine's ratios with values, sample limits, results and figure pages.",
        "arguments": {},
    },
    {
        "name": "get_figures",
        "purpose": "The figures found in the documents, with file and page.",
        "arguments": {},
    },
    {
        "name": "search_documents",
        "purpose": "Search this case's documents; gives up to 4 passages with file and page.",
        "arguments": {"query": "the words to search for (1 to 200 characters)"},
    },
    {
        "name": "get_page",
        "purpose": "Read one page of a document of this case.",
        "arguments": {"document_id": "a document_id from a result", "page": "page number"},
    },
    {
        "name": "draft_memo_section",
        "purpose": "Submit one memo section; Python checks it and fills in the numbers.",
        "arguments": {
            "section": "overview, ratios or document_findings",
            "claims": "1 to 4 claims: {template, citations}",
        },
    },
    {
        "name": "finish",
        "purpose": "End the run once all three sections are accepted.",
        "arguments": {},
    },
]


# One problem of the arguments, such as "arguments for get_page: case_id extra_forbidden".
# Only the field and the kind of error: never the value, which is the model's text.
def describe_argument_error(tool: str, error: dict) -> str:
    location = list(error["loc"])
    if is_citation_error(location):
        return describe_citation_error(tool, location, error["type"])
    places = []
    for part in location:
        places.append(str(part))
    place = ".".join(places)
    if place == "":
        place = "arguments"
    return f"arguments for {tool}: {place} {error['type']}"


# The three citation shapes, said the same way in every repair note (fixed text, never
# the model's own words). A real model wrote citations as plain text (Gemini, 2026-12-23).
CITATION_SHAPES = (
    'must be an object: {"document_id": "<id of a page you read>", "page": <page number>}, '
    '{"ratio": "<ratio name>"} or {"case": "loan_request"}'
)
CITATION_MEMBERS = {
    "DocumentCitationIn": ["document_id", "page"],
    "RatioCitationIn": ["ratio"],
    "CaseCitationIn": ["case"],
}


# An error inside one citation: (..., "citations", <number>, <shape name>, ...).
def is_citation_error(location: list) -> bool:
    for index in range(len(location) - 1):
        if location[index] == "citations" and isinstance(location[index + 1], int):
            return True
    return False


# Pydantic gives one error per shape the citation did not match, so a note listed three
# errors that each named a class. The note now says once which shapes are allowed; only
# an error in a field of the shape the model chose (a bad document_id) keeps its detail.
def describe_citation_error(tool: str, location: list, error_type: str) -> str:
    index = location.index("citations")
    place_parts = []
    for part in location[: index + 2]:
        place_parts.append(str(part))
    place = ".".join(place_parts)
    rest = location[index + 2 :]
    if len(rest) == 2 and rest[0] in CITATION_MEMBERS:
        if rest[1] in CITATION_MEMBERS[rest[0]] and error_type != "missing":
            return f"arguments for {tool}: {place}.{rest[1]} {error_type}"
    return f"arguments for {tool}: {place} {CITATION_SHAPES}"


# The gateway's check of an action (R7): the problems of its arguments, or [].
def check_action(action: AgentAction) -> list[str]:
    model = ARGUMENT_MODELS[action.tool]
    try:
        model.model_validate(action.arguments)
    except ValidationError as error:
        problems = []
        for problem in error.errors():
            text = describe_argument_error(action.tool, problem)
            if text not in problems:
                problems.append(text)
        return problems
    return []


# The checked arguments of an action that passed check_action, as plain JSON values
# (the query stripped, the document id as text).
def validated_arguments(action: AgentAction) -> dict:
    model = ARGUMENT_MODELS[action.tool]
    return model.model_validate(action.arguments).model_dump(mode="json")


# ---------- What a run has seen ----------


@dataclass
class RunContext:
    """The run's case and everything the run has seen so far."""

    case_id: UUID
    trace_id: str
    embedder: Embedder
    company_name: str = ""
    currency: str = ""
    # False for a case made before the loan term existed (loan_months NULL): the model
    # is told, so it leaves {case:loan_months} out (changed after the PR 9 review).
    has_loan_months: bool = True
    # The pages the run has "read" (R9), each with its text: the only pages a draft of
    # the agent may cite (R10).
    read_pages: dict = field(default_factory=dict)
    # Only the pages opened with get_page that have text, as (document_id, page), in
    # order. read_pages also holds pages of which the agent saw only a search result.
    opened_pages: list = field(default_factory=list)
    # The chunks the run's searches have returned, for "new_chunks" in the summary.
    seen_chunks: set = field(default_factory=set)
    # What the prompt shows (R8). Empty until the matching tool ran.
    known_ratios: list = field(default_factory=list)
    known_figures: list = field(default_factory=list)
    # Pages seen, oldest first: {"document_id", "filename", "page", "untrusted_section"}.
    known_pages: list = field(default_factory=list)
    # The accepted sections: name -> list of claims (as JSON).
    accepted_sections: dict = field(default_factory=dict)
    # The review's least privilege (spec 08a, R8). None means "all" (spec 07's agent).
    ratio_names: list[str] | None = None
    figure_names: list[str] | None = None
    # The tools this agent may run (run_review_tool). None: no review tool at all.
    allowed_tools: list[str] | None = None
    agent: str = "memo_agent"
    # The risk analyst only: the lines of risk_lines_of_case, shown in its prompt.
    risk_lines: list = field(default_factory=list)
    # The risk analyst only: its correct list (as JSON) that was sent back because it left
    # the late payments out. It counts when the agent stops without another list.
    kept_risks: list = field(default_factory=list)


@dataclass
class ToolOutcome:
    result: dict  # what the model gets back (last_result)
    summary: dict  # what the trace keeps: counts, files, pages, problems; never page text
    outcome: str  # "ok", "tool_error" or "refused"
    progress_keys: list[str]  # what the step learnt (see safeguards.RunLimits.is_progress)


# A heading of a page, cut for the prompt, or None.
def cut_section(section: str | None) -> str | None:
    if section is None:
        return None
    return cut_for_prompt(section, MOST_SECTION_CHARACTERS)


# Adds a page to the pages the run has read (with its text from the database) and to
# the known pages of the prompt (the newest last).
def remember_page(
    session: Session,
    context: RunContext,
    document_id: UUID,
    filename: str,
    page: int,
    section: str | None = None,
) -> None:
    key = (document_id, page)
    if key not in context.read_pages:
        page_row = session.get(PageRow, (document_id, page))
        if page_row is None:
            return
        context.read_pages[key] = page_row.text

    entry = {
        "document_id": str(document_id),
        "filename": filename,
        "page": page,
        "untrusted_section": cut_section(section),
    }
    # The same page seen again moves to the end, and keeps a heading it had before.
    for old in context.known_pages:
        if old["document_id"] == entry["document_id"] and old["page"] == page:
            if entry["untrusted_section"] is None:
                entry["untrusted_section"] = old["untrusted_section"]
            context.known_pages.remove(old)
            break
    context.known_pages.append(entry)


def page_key(document_id, page: int) -> str:
    return f"page:{document_id}:{page}"


# ---------- get_ratios (R9 a) ----------


def result_words(ratio: Ratio) -> str | None:
    if ratio.needs_review is None:
        return None
    if ratio.needs_review:
        return "needs review"
    return "within the limit"


def limit_words(ratio: Ratio) -> str | None:
    limit = describe_limit(ratio)
    if limit is None:
        return None
    return limit[0].lower() + limit[1:]


# The pages of the found figures a ratio uses, each once.
def figure_pages_of(analysis: Analysis, ratio_name: str) -> list[dict]:
    pages = []
    for figure in figures_used(analysis, ratio_name):
        if figure.status != "found" or figure.document_id is None:
            continue
        if figure.page_number is None:
            continue
        page = {
            "document_id": str(figure.document_id),
            "filename": figure.filename,
            "page": figure.page_number,
        }
        if page not in pages:
            pages.append(page)
    return pages


def find_ratio(analysis: Analysis, name: str) -> Ratio | None:
    for ratio in analysis.ratios:
        if ratio.name == name:
            return ratio
    return None


# A review analyst sees only its own statement's ratios and figures (spec 08a, R8).
# None (spec 07's agent) means every ratio and every figure.
def is_ratio_in_scope(context: RunContext, name: str) -> bool:
    if context.ratio_names is None:
        return True
    return name in context.ratio_names


def is_figure_in_scope(context: RunContext, name: str) -> bool:
    if context.figure_names is None:
        return True
    return name in context.figure_names


def get_ratios(session: Session, context: RunContext, arguments: NoArguments) -> ToolOutcome:
    analysis = analyse_case(context.case_id, session)
    ratios = []
    known = []
    with_value = 0
    for rule in RATIOS:
        if not is_ratio_in_scope(context, rule.name):
            continue
        ratio = find_ratio(analysis, rule.name)
        if ratio is None:
            continue
        value = None
        if ratio.value is not None:
            value = with_unit(ratio.value, ratio.unit)
            with_value = with_value + 1
        pages = figure_pages_of(analysis, rule.name)
        shown = {
            "name": rule.name,
            "value": value,
            "limit": limit_words(ratio),
            "result": result_words(ratio),
            "figure_pages": pages,
        }
        # These have no page, so say that the list of pages is not everything (spec 17).
        if len(ratio.entered_figures) > 0:
            shown["entered_by_analyst"] = ratio.entered_figures
        ratios.append(shown)
        known.append(
            {
                "name": rule.name,
                "has_value": ratio.value is not None,
                "has_limit": describe_limit(ratio) is not None,
            }
        )
        for page in pages:
            document_id = UUID(page["document_id"])
            remember_page(session, context, document_id, page["filename"], page["page"])

    context.known_ratios = known
    return ToolOutcome(
        result={"ratios": ratios},
        summary={"ratios_with_value": with_value},
        outcome="ok",
        progress_keys=["get_ratios"],
    )


# ---------- get_figures (R9 b) ----------


# A found figure with a page (the requested loan's payments have none).
def has_page(figure: Figure) -> bool:
    if figure.status != "found" or figure.amount is None:
        return False
    return figure.document_id is not None and figure.page_number is not None


def get_figures(session: Session, context: RunContext, arguments: NoArguments) -> ToolOutcome:
    analysis = analyse_case(context.case_id, session)
    figures = []
    names = []
    for figure in analysis.figures:
        if not has_page(figure):
            continue
        if not is_figure_in_scope(context, figure.name):
            continue
        currency = figure.currency
        if currency is None:
            currency = context.currency
        figures.append(
            {
                "name": figure.name,
                "amount": f"{currency} {format_amount(figure.amount)}",
                "year": figure.year,
                "document_id": str(figure.document_id),
                "filename": figure.filename,
                "page": figure.page_number,
            }
        )
        # known_figures lists only names a placeholder can use (no digit, claims.py).
        if figure.name in FIGURE_PLACEHOLDERS:
            names.append(figure.name)
        remember_page(session, context, figure.document_id, figure.filename, figure.page_number)

    context.known_figures = names
    return ToolOutcome(
        result={"figures": figures},
        summary={"figures_found": len(figures)},
        outcome="ok",
        progress_keys=["get_figures"],
    )


# ---------- search_documents (R9 c) ----------


def search(session: Session, context: RunContext, query: str, mode: str):
    return search_case(
        session,
        context.case_id,
        query,
        k=AGENT_SEARCH_RESULTS,
        mode=mode,
        trace_id=context.trace_id,
        provider=context.embedder,
    )


def search_documents(
    session: Session, context: RunContext, arguments: SearchArguments
) -> ToolOutcome:
    try:
        answer = search(session, context, arguments.query, "hybrid")
    except (ModelUnavailableError, ModelOutputError):
        # The query could not be embedded: search by keywords only.
        answer = search(session, context, arguments.query, "keyword")

    results = []
    places = []
    progress_keys = []
    new_chunks = 0
    for found in answer.results:
        results.append(
            {
                "document_id": str(found.document_id),
                "filename": found.filename,
                "page": found.page_number,
                "untrusted_section": cut_section(found.section),
                "untrusted_text": cut_for_prompt(found.text, MOST_CHUNK_CHARACTERS),
            }
        )
        places.append({"filename": found.filename, "page": found.page_number})
        chunk_key = f"chunk:{found.chunk_id}"
        progress_keys.append(chunk_key)
        if chunk_key not in context.seen_chunks:
            context.seen_chunks.add(chunk_key)
            new_chunks = new_chunks + 1
        remember_page(
            session, context, found.document_id, found.filename, found.page_number, found.section
        )

    return ToolOutcome(
        result={
            "retrieval_mode": answer.mode,
            "documents_searched": answer.documents_searched,
            "results": results,
        },
        summary={"retrieval_mode": answer.mode, "results": places, "new_chunks": new_chunks},
        outcome="ok",
        progress_keys=progress_keys,
    )


# ---------- get_page (R9 d) ----------


def page_not_found() -> ToolOutcome:
    return ToolOutcome(
        result=dict(PAGE_NOT_FOUND),
        summary=dict(PAGE_NOT_FOUND),
        outcome="tool_error",
        progress_keys=[],
    )


# Only a page of a document that this case's search may read. Any other document or
# page gives the same answer, so a tool never tells whether another case's file exists.
def get_page(session: Session, context: RunContext, arguments: PageArguments) -> ToolOutcome:
    case = session.get(CaseRow, context.case_id)
    if case is None:
        return page_not_found()
    allowed, not_searchable = searchable_documents(session, case, context.embedder.model)
    if arguments.document_id not in allowed:
        return page_not_found()
    page_row = session.get(PageRow, (arguments.document_id, arguments.page))
    if page_row is None:
        return page_not_found()
    filename = session.scalar(
        select(DocumentRow.filename).where(DocumentRow.id == arguments.document_id)
    )

    remember_page(session, context, arguments.document_id, filename, arguments.page)
    opened = (arguments.document_id, arguments.page)
    if opened not in context.opened_pages and page_row.text.strip() != "":
        context.opened_pages.append(opened)
    return ToolOutcome(
        result={
            "document_id": str(arguments.document_id),
            "filename": filename,
            "page": arguments.page,
            "untrusted_text": cut_for_prompt(page_row.text, MOST_PAGE_CHARACTERS),
        },
        summary={"filename": filename, "page": arguments.page, "characters": len(page_row.text)},
        outcome="ok",
        progress_keys=[page_key(arguments.document_id, arguments.page)],
    )


# ---------- draft_memo_section (R10) ----------


# What the claim check knows: the current analysis and the pages read in this run.
def facts_for_run(session: Session, context: RunContext) -> Facts:
    case = session.get(CaseRow, context.case_id)
    analysis = analyse_case(context.case_id, session)
    # loan_months stays None for a case without a term: {case:loan_months} then has no
    # value and is refused, never rendered as "0 months" (hard rule 2).
    return Facts(
        analysis=analysis,
        company_name=case.company_name,
        currency=case.currency,
        requested_amount=case.requested_amount,
        loan_months=case.loan_months,
        allowed_pages=context.read_pages,
    )


# A claim that passes the checks, for the model to copy the shape of after a refused
# draft (Gemini retest, 2026-12-24). Built only from Python's own names, never from the
# model's text. None for document_findings: its words must come from a page.
def worked_example(section: str, context: RunContext) -> dict | None:
    if section == "overview":
        return loan_claim(context.has_loan_months)
    if section == "ratios":
        name = first_ratio_with_value_and_limit(context.known_ratios)
        if name is None:
            return None
        return limit_claim(name)
    return None


# The first ratio of get_ratios' list that has both a value and a limit, or None.
def first_ratio_with_value_and_limit(known_ratios: list) -> str | None:
    for entry in known_ratios:
        if entry["has_value"] and entry["has_limit"]:
            return entry["name"]
    return None


# What the model should do next, in fixed words: draft the first section that is not
# accepted yet, or finish (Gemini retest, 2026-12-24: runs re-read data they already
# had instead of drafting the next section).
def next_step(context: RunContext) -> str:
    for section in SECTIONS:
        if section not in context.accepted_sections:
            return f"draft_memo_section {section}"
    return "finish"


# The page each figure named in a "does not cite its page" problem must cite, built
# from the engine's figures, never from the model's text (Gemini retest, 2026-12-24).
# It is the same figure the check uses (found_figure), and the page is marked as read,
# as get_figures does, so citing it is accepted (PR 42 review).
def figure_pages_to_cite(
    session: Session, context: RunContext, problems: list[str], analysis: Analysis
) -> list[dict]:
    pages = []
    for name in FIGURE_PLACEHOLDERS:
        problem_words = f"uses figure {name} but does not cite its page"
        if not any_problem_has(problems, problem_words):
            continue
        figure = found_figure(analysis, name)
        if figure is None:
            continue
        remember_page(session, context, figure.document_id, figure.filename, figure.page_number)
        citation = {"document_id": str(figure.document_id), "page": figure.page_number}
        pages.append({"figure": name, "citation": citation})
    return pages


# True when one of the problems holds the words.
def any_problem_has(problems: list[str], words: str) -> bool:
    for problem in problems:
        if words in problem:
            return True
    return False


def refused_draft(
    section: str,
    problems: list[str],
    example: dict | None = None,
    figure_pages: list[dict] | None = None,
) -> ToolOutcome:
    shown = problems[:MOST_PROBLEMS_RETURNED]
    result = {"accepted": False, "section": section, "problems": shown}
    # Once per result, not per problem, and only in the next prompt, never in the
    # history's summary (PR 40 review).
    hints = support_hints(problems)
    if len(hints) > 0:
        result["how_to_fix"] = hints
    if example is not None:
        result["example_that_passes"] = example
    if figure_pages:
        result["cite_these_figure_pages"] = figure_pages
    return ToolOutcome(
        result=result,
        summary={"section": section, "accepted": False, "problems": shown},
        outcome="refused",
        progress_keys=[],
    )


def draft_memo_section(
    session: Session, context: RunContext, arguments: DraftArguments
) -> ToolOutcome:
    section = arguments.section
    if section in context.accepted_sections:
        return refused_draft(section, [f"{SECTION_TITLES[section]} is already accepted"])

    facts = facts_for_run(session, context)
    problems = check_section(section, arguments.claims, facts, "agent")
    if len(problems) > 0:
        example = worked_example(section, context)
        figure_pages = figure_pages_to_cite(session, context, problems, facts.analysis)
        return refused_draft(section, problems, example, figure_pages)

    claims = []
    for claim in arguments.claims:
        claims.append(claim.model_dump(mode="json"))
    context.accepted_sections[section] = claims
    return ToolOutcome(
        result={"accepted": True, "section": section, "next_step": next_step(context)},
        summary={"section": section, "accepted": True, "problems": []},
        outcome="ok",
        progress_keys=[f"section:{section}"],
    )


# ---------- Running a tool ----------

TOOLS = {
    "get_ratios": get_ratios,
    "get_figures": get_figures,
    "search_documents": search_documents,
    "get_page": get_page,
    "draft_memo_section": draft_memo_section,
}


# Runs one tool (not "finish", which the loop handles) with its checked arguments.
def run_tool(session: Session, context: RunContext, action: AgentAction) -> ToolOutcome:
    model = ARGUMENT_MODELS[action.tool]
    arguments = model.model_validate(action.arguments)
    tool = TOOLS[action.tool]
    return tool(session, context, arguments)


# ===========================================================================
# The multi-agent review's tools (spec 08a, R8, R9 and R28).
#
# The review's agents answer their own action model, ReviewAction. Spec 07's
# AgentAction, ARGUMENT_MODELS, TOOL_CATALOGUE, TOOLS, check_action and run_tool above
# are not changed.
#
# Least privilege, checked twice:
#   1. check_action_for(agent) is the gateway's check: a tool that is not on the agent's
#      list (AGENT_TOOLS) is an argument problem, so the model is asked again;
#   2. run_review_tool() refuses it again with ToolNotAllowed, before any tool is found.
#
# The two submit tools check only the scope and the shape of the claims. All content
# rules (digits, labels, support, decision words, instructions) run in the critic.
# ===========================================================================


class ToolNotAllowed(Exception):
    """A review agent asked for a tool that is not on its list."""


class ReviewAction(BaseModel):
    """One step of a review agent: the tool to call and its arguments."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    arguments: dict

    # The tools whose arguments the schema shows; each review agent has its own subclass
    # (review_action_model). The plain class shows every review tool.
    schema_tools: ClassVar[list[str] | None] = None

    @classmethod
    def model_json_schema(cls, *args, **kwargs) -> dict:
        tool_models = {}
        for tool, arguments_model in REVIEW_ARGUMENT_MODELS.items():
            if cls.schema_tools is None or tool in cls.schema_tools:
                tool_models[tool] = arguments_model
        return tool_action_schema(tool_models)


# One ReviewAction class per agent, made once: the same checks, but the schema sent to
# the model shows only that agent's tools, in the agent's order.
REVIEW_ACTION_MODELS = {}


def review_action_model(agent_tools: list[str]) -> type[ReviewAction]:
    key = ",".join(agent_tools)
    if key not in REVIEW_ACTION_MODELS:
        made = type("ReviewAction_" + key.replace(",", "_"), (ReviewAction,), {})
        made.schema_tools = list(agent_tools)
        REVIEW_ACTION_MODELS[key] = made
    return REVIEW_ACTION_MODELS[key]


# The claims an analyst (submit_findings) or the risk analyst (submit_risks) hands in.
# ClaimIn refuses NUL and lone surrogates (R28).
class FindingsArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ClaimIn]


REVIEW_ARGUMENT_MODELS = dict(ARGUMENT_MODELS)
REVIEW_ARGUMENT_MODELS["submit_findings"] = FindingsArguments
REVIEW_ARGUMENT_MODELS["submit_risks"] = FindingsArguments

# Spec 07's catalogue entries of the four reading tools, plus the two submit tools.
REVIEW_READING_TOOLS = ["get_ratios", "get_figures", "search_documents", "get_page"]
REVIEW_TOOL_CATALOGUE = []
for entry in TOOL_CATALOGUE:
    if entry["name"] in REVIEW_READING_TOOLS:
        REVIEW_TOOL_CATALOGUE.append(entry)
REVIEW_TOOL_CATALOGUE.append(
    {
        "name": "submit_findings",
        "purpose": "Hand in your findings; Python checks their scope and shape.",
        "arguments": {"claims": "1 to 3 claims: {template, citations}"},
    }
)
REVIEW_TOOL_CATALOGUE.append(
    {
        "name": "submit_risks",
        "purpose": "Hand in the document lines that show a credit risk; an empty list when none does.",
        "arguments": {"claims": "0 to 3 claims: {template, citations}"},
    }
)


# ---------- The allow-list check (R8) ----------


# A tool name as a problem may show it: only ASCII letters, digits and "_", at most
# MOST_TOOL_NAME_CHARACTERS. So a problem never repeats more than a short name.
def clean_tool_name(tool: str) -> str:
    kept = ""
    for character in tool:
        if len(kept) >= MOST_TOOL_NAME_CHARACTERS:
            break
        if character.isascii() and (character.isalnum() or character == "_"):
            kept = kept + character
    return kept


# The problems of an action's arguments (spec 07's messages), or [].
def review_argument_problems(action: ReviewAction) -> list[str]:
    model = REVIEW_ARGUMENT_MODELS[action.tool]
    try:
        model.model_validate(action.arguments)
    except ValidationError as error:
        problems = []
        for problem in error.errors():
            text = describe_argument_error(action.tool, problem)
            if text not in problems:
                problems.append(text)
        return problems
    return []


# The gateway's check for one review agent: first the allow-list, then the arguments.
def check_action_for(agent: str):
    allowed = AGENT_TOOLS[agent]

    def check(action: ReviewAction) -> list[str]:
        if action.tool not in allowed:
            return [f"tool {clean_tool_name(action.tool)} is not allowed for {agent}"]
        return review_argument_problems(action)

    return check


# The checked arguments of an action that passed its check, as plain JSON values.
def validated_review_arguments(action: ReviewAction) -> dict:
    model = REVIEW_ARGUMENT_MODELS[action.tool]
    return model.model_validate(action.arguments).model_dump(mode="json")


# ---------- submit_findings and submit_risks (R9) ----------


def not_in_statement(i: int, kind: str, name: str, context: RunContext) -> str:
    statement = STATEMENT_LABELS[context.agent]
    return f"claim {i} uses {kind} {name}, which is not part of the {statement}"


# Empty, too long (counted as in the prompt) and the number of distinct citations.
def claim_shape_problems(i: int, claim: ClaimIn) -> list[str]:
    problems = []
    if claim.template.strip() == "":
        problems.append(f"claim {i} is empty")
    elif escaped_length(claim.template) > MOST_TEMPLATE_CHARACTERS:
        problems.append(f"claim {i} is longer than {MOST_TEMPLATE_CHARACTERS} characters")
    problems = problems + citation_count_problems(i, claim)
    return problems


# The problem of one placeholder of a finding, or None when it is fine here. An unknown
# kind or name is never repeated: it may be copied from a planted document line (changed
# after the PR 10 review, 2026-12-22). A {case:...} placeholder is loan_request_problems'.
def finding_placeholder_problem(i: int, kind: str, name: str, context: RunContext) -> str | None:
    if kind == "case":
        return None
    if not is_known_placeholder(kind, name):
        return unknown_placeholder_problem(i, kind)
    if kind in RATIO_KINDS and not is_ratio_in_scope(context, name):
        return not_in_statement(i, kind, name, context)
    if kind == "figure" and not is_figure_in_scope(context, name):
        return not_in_statement(i, kind, name, context)
    return None


# Each placeholder of a finding is known and names the analyst's own ratios and figures.
def finding_placeholder_problems(i: int, claim: ClaimIn, context: RunContext) -> list[str]:
    problems = []
    for kind, name in placeholders_in(claim.template):
        problem = finding_placeholder_problem(i, kind, name, context)
        if problem is not None and problem not in problems:
            problems.append(problem)
    return problems


# Only the writer may use the loan request, as a placeholder or as a citation.
def loan_request_problems(i: int, claim: ClaimIn) -> list[str]:
    if uses_case_placeholder(claim.template) or cites_case(claim):
        return [f"claim {i} uses the loan request; only the writer may"]
    return []


def uses_case_placeholder(template: str) -> bool:
    for kind, name in placeholders_in(template):
        if kind == "case":
            return True
    return False


# A ratio citation names one of the analyst's own ratios. A name that is no ratio at
# all is not repeated: it is the model's text.
def finding_ratio_citation_problems(i: int, claim: ClaimIn, context: RunContext) -> list[str]:
    problems = []
    for name in cited_ratios(claim):
        if name not in RATIO_NAMES:
            problem = f"claim {i} cites an unknown ratio"
        elif not is_ratio_in_scope(context, name):
            problem = not_in_statement(i, "ratio", name, context)
        else:
            continue
        if problem not in problems:
            problems.append(problem)
    return problems


# A document citation names a page this agent read in this execution.
def unread_page_problems(i: int, claim: ClaimIn, context: RunContext) -> list[str]:
    for page in cited_pages(claim):
        if page not in context.read_pages:
            return [f"claim {i} cites a page that this agent did not read"]
    return []


def finding_problems(i: int, claim: ClaimIn, context: RunContext) -> list[str]:
    problems = claim_shape_problems(i, claim)
    problems = problems + finding_placeholder_problems(i, claim, context)
    problems = problems + loan_request_problems(i, claim)
    problems = problems + finding_ratio_citation_problems(i, claim, context)
    problems = problems + unread_page_problems(i, claim, context)
    # Spec 10b, R9: no credit decision, repeated instruction or personal identifier.
    # The template is checked as written: its placeholders carry ratio and figure names.
    problems = problems + guard_problems(i, claim.template)
    return problems


# A risk is a quoted document line: no placeholder, and only pages it read.
def risk_problems(i: int, claim: ClaimIn, context: RunContext) -> list[str]:
    problems = claim_shape_problems(i, claim)
    if len(placeholders_in(claim.template)) > 0:
        problems.append(f"claim {i} has a placeholder; risks quote the documents")
    for citation in claim.citations:
        if not isinstance(citation, DocumentCitationIn):
            problems.append(f"claim {i} may cite only pages of the documents")
            break
    problems = problems + unread_page_problems(i, claim, context)
    # Spec 10b, R9: no credit decision, repeated instruction or personal identifier.
    problems = problems + guard_problems(i, claim.template)
    return problems


def submitted(claims: list[ClaimIn]) -> ToolOutcome:
    return ToolOutcome(
        result={"accepted": True, "claims": len(claims)},
        summary={"accepted": True, "claims": len(claims)},
        outcome="ok",
        progress_keys=["submitted"],
    )


def refused_submit(problems: list[str]) -> ToolOutcome:
    shown = problems[:MOST_PROBLEMS_RETURNED]
    return ToolOutcome(
        result={"accepted": False, "problems": shown},
        summary={"accepted": False, "problems": shown},
        outcome="refused",
        progress_keys=[],
    )


def submit_findings(
    session: Session, context: RunContext, arguments: FindingsArguments
) -> ToolOutcome:
    claims = arguments.claims
    problems = []
    if len(claims) < 1 or len(claims) > MOST_FINDINGS:
        problems.append(f"findings need 1 to {MOST_FINDINGS} claims")
    for i, claim in enumerate(claims, start=1):
        problems = problems + finding_problems(i, claim, context)
    if len(problems) > 0:
        return refused_submit(problems)
    return submitted(claims)


# The pages a search showed that have text, newest last, when the agent opened none yet.
def pages_still_to_open(context: RunContext) -> list[dict]:
    if len(context.opened_pages) > 0:
        return []
    pages = []
    for entry in context.known_pages:
        key = (UUID(entry["document_id"]), entry["page"])
        if context.read_pages.get(key, "").strip() != "":
            pages.append({"document_id": entry["document_id"], "page": entry["page"]})
    return pages


OPEN_A_PAGE_FIRST = (
    "open a page with get_page before you submit an empty list; a search result shows "
    "only a part of a page"
)


# An empty list from an agent that only searched (Gemini retest, 2026-12-25): it proves
# nothing yet, so the agent is asked to open the pages. The outcome is "tool_error", not
# "refused": no risk was refused, so "no risks found" stays possible afterwards.
def open_a_page_first(pages: list[dict]) -> ToolOutcome:
    problems = [OPEN_A_PAGE_FIRST]
    return ToolOutcome(
        result={
            "accepted": False,
            "problems": problems,
            "open_these_pages": pages[-AGENT_SEARCH_RESULTS:],
        },
        summary={"accepted": False, "problems": problems},
        outcome="tool_error",
        progress_keys=[],
    )


RISK_LINES_LEFT = (
    "the documents have the lines in results, which name a security, a guarantee, a late "
    "payment or something similar: submit the ones that are a risk, each citing its page"
)


# The lines of the case's own documents that hold a risk word, at most MOST_LINES. Only
# documents that this case's search may read (case isolation, as get_page).
# When there are more, the lines about late payments stay and the last others go.
def risk_lines_of_case(session: Session, context: RunContext) -> list[dict]:
    case = session.get(CaseRow, context.case_id)
    if case is None:
        return []
    allowed, not_searchable = searchable_documents(session, case, context.embedder.model)
    lines = []
    for document_id in allowed:
        query = (
            select(PageRow)
            .where(PageRow.document_id == document_id)
            .order_by(PageRow.page_number)
        )
        for page in session.scalars(query):
            for line in risk_lines_of(page.text):
                lines.append(
                    {
                        "document_id": str(document_id),
                        "page": page.page_number,
                        "untrusted_text": cut_for_prompt(line, MOST_RISK_LINE_CHARACTERS),
                    }
                )
    texts = []
    for line in lines:
        texts.append(line["untrusted_text"])
    kept = []
    for place in places_to_keep(texts, MOST_LINES):
        kept.append(lines[place])
    return kept


# An empty list while the documents name a guarantee, a late payment or the like (Gemini
# rerun, 2026-12-25). The lines are shown, so the agent has read them and may cite their
# pages. If it still submits nothing, it stops with "no_progress": the review then has
# no memo, which is better than a memo that wrongly says "no credit risks".
def show_risk_lines(session: Session, context: RunContext, lines: list[dict]) -> ToolOutcome:
    for line in lines:
        document_id = UUID(line["document_id"])
        filename = session.scalar(
            select(DocumentRow.filename).where(DocumentRow.id == document_id)
        )
        remember_page(session, context, document_id, filename, line["page"])
    problems = [RISK_LINES_LEFT]
    return ToolOutcome(
        result={"accepted": False, "problems": problems, "results": lines},
        summary={"accepted": False, "problems": problems, "lines": len(lines)},
        outcome="tool_error",
        progress_keys=["risk_lines"],
    )


DOCUMENTS_UNREAD = (
    "a document of this case could not be searched yet, so an empty list proves nothing: "
    "submit a risk line of a page you did read"
)


# True when a document of the case could not be checked for risk lines: not read, not
# indexed, or not known to be this company's. Another company's document does not count.
def has_unchecked_document(session: Session, context: RunContext) -> bool:
    case = session.get(CaseRow, context.case_id)
    if case is None:
        return False
    allowed, not_searchable = searchable_documents(session, case, context.embedder.model)
    for document in not_searchable:
        if document.reason != "other_company":
            return True
    return False


# Only says that a document is missing, never which one or what it holds.
def documents_unread() -> ToolOutcome:
    problems = [DOCUMENTS_UNREAD]
    return ToolOutcome(
        result={"accepted": False, "problems": problems},
        summary={"accepted": False, "problems": problems},
        outcome="tool_error",
        progress_keys=[],
    )


# What is still missing before an empty list may mean "no risks"; None when nothing is.
def too_early_for_no_risks(session: Session, context: RunContext) -> ToolOutcome | None:
    pages = pages_still_to_open(context)
    if len(pages) > 0:
        return open_a_page_first(pages)
    lines = risk_lines_of_case(session, context)
    if len(lines) > 0:
        return show_risk_lines(session, context, lines)
    if has_unchecked_document(session, context):
        return documents_unread()
    return None


# A risk line in the prompt was shown to the agent, so a claim may cite its page without
# opening it. Only a cited page is added, so "pages read" holds no page nobody used.
def remember_cited_risk_pages(
    session: Session, context: RunContext, claims: list[ClaimIn]
) -> None:
    shown = []
    for line in context.risk_lines:
        shown.append((line["document_id"], line["page"]))
    for claim in claims:
        for citation in claim.citations:
            if not isinstance(citation, DocumentCitationIn):
                continue
            if (str(citation.document_id), citation.page) not in shown:
                continue
            filename = session.scalar(
                select(DocumentRow.filename).where(DocumentRow.id == citation.document_id)
            )
            remember_page(session, context, citation.document_id, filename, citation.page)


LATE_PAYMENTS_LEFT_OUT = (
    "the documents have a line about late payments, in results, and no claim names it: "
    "submit the claims of your_claims again with that line, at most 3 claims, or the same "
    "claims when the line is no risk"
)
# The late payment lines shown with it: enough for one claim, and small in the prompt.
MOST_LATE_LINES = 2


# The late payment lines of the prompt when no claim is about late payments, else [].
def late_lines_left_out(context: RunContext, claims: list[ClaimIn]) -> list[dict]:
    for claim in claims:
        if is_about_late_payments(claim.template):
            return []
    late_lines = []
    for line in context.risk_lines:
        if is_about_late_payments(line["untrusted_text"]):
            late_lines.append(line)
    return late_lines[:MOST_LATE_LINES]


# A correct list that leaves the late payments out is sent back once (Gemini rerun,
# 2026-12-26: one of five memos of case A missed them). The second list is accepted
# whatever it holds: the analyst decides. The claims were not refused: "tool_error". They
# are in the result, because the history may be dropped from a long prompt.
def ask_for_late_payments(
    context: RunContext, claims: list[ClaimIn], lines: list[dict]
) -> ToolOutcome:
    your_claims = []
    for claim in claims:
        as_json = claim.model_dump(mode="json")
        context.kept_risks.append(as_json)
        your_claims.append(
            {"untrusted_text": as_json["template"], "citations": as_json["citations"]}
        )
    problems = [LATE_PAYMENTS_LEFT_OUT]
    return ToolOutcome(
        result={
            "accepted": False,
            "problems": problems,
            "results": lines,
            "your_claims": your_claims,
        },
        summary={"accepted": False, "problems": problems, "lines": len(lines)},
        outcome="tool_error",
        progress_keys=["late_payments"],
    )


def submit_risks(session: Session, context: RunContext, arguments: FindingsArguments) -> ToolOutcome:
    claims = arguments.claims
    remember_cited_risk_pages(session, context, claims)
    if len(claims) == 0:
        too_early = too_early_for_no_risks(session, context)
        if too_early is not None:
            return too_early
    problems = []
    if len(claims) > MOST_RISKS:
        problems.append(f"risks need 0 to {MOST_RISKS} claims")
    for i, claim in enumerate(claims, start=1):
        problems = problems + risk_problems(i, claim, context)
    if len(problems) > 0:
        return refused_submit(problems)
    late_lines = late_lines_left_out(context, claims)
    asked_before = len(context.kept_risks) > 0
    if len(claims) > 0 and len(late_lines) > 0 and not asked_before:
        return ask_for_late_payments(context, claims, late_lines)
    return submitted(claims)


# ---------- Running a review tool ----------

REVIEW_TOOLS = {
    "get_ratios": get_ratios,
    "get_figures": get_figures,
    "search_documents": search_documents,
    "get_page": get_page,
    "submit_findings": submit_findings,
    "submit_risks": submit_risks,
}


# Runs one tool of a review agent. A tool that is not on the agent's list is refused
# before any tool function is even looked up (the agent then ends "error").
def run_review_tool(session: Session, context: RunContext, action: ReviewAction) -> ToolOutcome:
    allowed = context.allowed_tools
    if allowed is None or action.tool not in allowed:
        raise ToolNotAllowed(f"tool {clean_tool_name(action.tool)} is not allowed")
    model = REVIEW_ARGUMENT_MODELS[action.tool]
    arguments = model.model_validate(action.arguments)
    tool = REVIEW_TOOLS[action.tool]
    return tool(session, context, arguments)
