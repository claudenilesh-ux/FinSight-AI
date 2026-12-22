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
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from agents.claims import FIGURE_PLACEHOLDERS, SECTION_TITLES, Facts, check_section
from agents.prompt_data import MOST_SECTION_CHARACTERS, cut_for_prompt
from ai.explanations import describe_limit, figures_used, format_amount, with_unit
from ai.gateway import ModelOutputError, ModelUnavailableError
from ai.providers import Embedder
from calculations.ratio_rules import RATIOS
from database.tables import CaseRow, DocumentRow, PageRow
from rag.search import search_case, searchable_documents
from routes.cases import analyse_case
from validations.memos import ClaimIn, SectionName, refuse_unstorable_text
from validations.results import Analysis, Figure, Ratio

# How many chunks one search gives the agent.
AGENT_SEARCH_RESULTS = 4
# The most characters of document text in one result, counted as in the prompt (R8).
MOST_CHUNK_CHARACTERS = 600
MOST_PAGE_CHARACTERS = 2000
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


class AgentAction(BaseModel):
    """One step of the agent: the tool to call and its arguments."""

    model_config = ConfigDict(extra="forbid")

    tool: Literal[
        "get_figures", "get_ratios", "search_documents", "get_page", "draft_memo_section", "finish"
    ]
    arguments: dict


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
    places = []
    for part in error["loc"]:
        places.append(str(part))
    place = ".".join(places)
    if place == "":
        place = "arguments"
    return f"arguments for {tool}: {place} {error['type']}"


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
    # The chunks the run's searches have returned, for "new_chunks" in the summary.
    seen_chunks: set = field(default_factory=set)
    # What the prompt shows (R8). Empty until the matching tool ran.
    known_ratios: list = field(default_factory=list)
    known_figures: list = field(default_factory=list)
    # Pages seen, oldest first: {"document_id", "filename", "page", "untrusted_section"}.
    known_pages: list = field(default_factory=list)
    # The accepted sections: name -> list of claims (as JSON).
    accepted_sections: dict = field(default_factory=dict)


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


def get_ratios(session: Session, context: RunContext, arguments: NoArguments) -> ToolOutcome:
    analysis = analyse_case(context.case_id, session)
    ratios = []
    known = []
    with_value = 0
    for rule in RATIOS:
        ratio = find_ratio(analysis, rule.name)
        if ratio is None:
            continue
        value = None
        if ratio.value is not None:
            value = with_unit(ratio.value, ratio.unit)
            with_value = with_value + 1
        pages = figure_pages_of(analysis, rule.name)
        ratios.append(
            {
                "name": rule.name,
                "value": value,
                "limit": limit_words(ratio),
                "result": result_words(ratio),
                "figure_pages": pages,
            }
        )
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


def refused_draft(section: str, problems: list[str]) -> ToolOutcome:
    shown = problems[:MOST_PROBLEMS_RETURNED]
    return ToolOutcome(
        result={"accepted": False, "section": section, "problems": shown},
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
        return refused_draft(section, problems)

    claims = []
    for claim in arguments.claims:
        claims.append(claim.model_dump(mode="json"))
    context.accepted_sections[section] = claims
    return ToolOutcome(
        result={"accepted": True, "section": section},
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
