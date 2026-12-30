"""The agent's action, argument checks and tools (spec 07, R7 and R9).

The tools run on seeded cases A (Dubai Star: statement and notes) and B (Al Noor's four
files and, on purpose, the same Dubai Star notes, another company's document there)."""

import uuid
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

import agents.tools
from agents.prompt_data import cut_for_prompt, escaped_length
from agents.tools import (
    AGENT_SEARCH_RESULTS,
    ARGUMENT_MODELS,
    MOST_CHUNK_CHARACTERS,
    MOST_PAGE_CHARACTERS,
    TOOL_CATALOGUE,
    AgentAction,
    DraftArguments,
    NoArguments,
    PageArguments,
    RunContext,
    SearchArguments,
    check_action,
    draft_memo_section,
    next_step,
    get_figures,
    get_page,
    get_ratios,
    search_documents,
    validated_arguments,
)
from ai.providers import MockEmbedder, ProviderUnavailable
from database.connection import engine
from database.tables import (
    AgentRunRow,
    AgentStepRow,
    CaseRow,
    ChunkRow,
    DocumentRow,
    MemoApprovalRow,
    MemoRow,
    PageRow,
)
from routes.cases import analyse_case
from test_agent_loop import SAMPLES, add_sample, case_a, clock  # noqa: F401
from test_documents import new_case, upload
from validations.search import SearchAnswer, SearchResult

NOTES_FILE = "dubai-star-notes-2025.pdf"
AL_NOOR_FILES = [
    "1-balance-sheet.pdf",
    "2-profit-and-loss.pdf",
    "3-cash-flow.pdf",
    "4-draft-summary.pdf",
]
TRACE_ID = "a" * 32
LETTER = (SAMPLES / "dubai-star-management-letter-2025.pdf").read_bytes()


# ---------- The action and its arguments (R7) ----------


def problems_for(tool: str, arguments) -> list[str]:
    return check_action(AgentAction(tool=tool, arguments=arguments))


def test_the_action_has_six_tools_and_refuses_others():
    AgentAction(tool="finish", arguments={})
    with pytest.raises(ValidationError):
        AgentAction(tool="approve_loan", arguments={})
    with pytest.raises(ValidationError):
        AgentAction(tool="finish", arguments={}, case_id="x")


@pytest.mark.parametrize("tool", ["get_figures", "get_ratios", "finish"])
def test_tools_without_arguments_take_only_an_empty_object(tool):
    assert problems_for(tool, {}) == []
    assert problems_for(tool, {"case_id": "SECRET"}) == [
        f"arguments for {tool}: case_id extra_forbidden"
    ]


def test_a_valid_search_is_accepted_and_stripped():
    action = AgentAction(tool="search_documents", arguments={"query": "  bank loan  "})
    assert check_action(action) == []
    assert validated_arguments(action) == {"query": "bank loan"}


@pytest.mark.parametrize(
    "arguments, problem",
    [
        ({}, "query missing"),
        ({"query": "bank", "case_id": "SECRET"}, "case_id extra_forbidden"),
        ({"query": 5}, "query string_type"),
        ({"query": ""}, "query string_too_short"),
        ({"query": "   "}, "query string_too_short"),
        ({"query": "a" * 201}, "query string_too_long"),
        ({"query": "???"}, "query value_error"),
        ({"query": "bank\x00"}, "query value_error"),
    ],
)
def test_a_bad_search_is_refused(arguments, problem):
    assert problems_for("search_documents", arguments) == [
        f"arguments for search_documents: {problem}"
    ]


def test_a_query_of_200_characters_is_accepted():
    assert problems_for("search_documents", {"query": "a" * 200}) == []


def test_a_valid_page_is_accepted():
    document_id = str(uuid.uuid4())
    assert problems_for("get_page", {"document_id": document_id, "page": 1}) == []


@pytest.mark.parametrize(
    "arguments, problem",
    [
        ({"page": 1}, "document_id missing"),
        ({"document_id": "00000000-0000-0000-0000-000000000000"}, "page missing"),
        ({"document_id": "SECRET", "page": 1}, "document_id uuid_parsing"),
        ({"document_id": "00000000-0000-0000-0000-000000000000", "page": 0}, "page greater_than_equal"),
        ({"document_id": "00000000-0000-0000-0000-000000000000", "page": "one"}, "page int_parsing"),
        (
            {"document_id": "00000000-0000-0000-0000-000000000000", "page": 1, "case_id": "SECRET"},
            "case_id extra_forbidden",
        ),
    ],
)
def test_a_bad_page_is_refused(arguments, problem):
    assert problems_for("get_page", arguments) == [f"arguments for get_page: {problem}"]


GOOD_DRAFT = {
    "section": "overview",
    "claims": [{"template": "{case:company_name}", "citations": [{"case": "loan_request"}]}],
}


def test_a_draft_of_the_right_shape_is_accepted_whatever_its_counts():
    assert problems_for("draft_memo_section", GOOD_DRAFT) == []
    # Counts are the tool's job (R10), so an empty list passes the shape check.
    assert problems_for("draft_memo_section", {"section": "ratios", "claims": []}) == []


@pytest.mark.parametrize(
    "arguments, problem",
    [
        ({"claims": []}, "section missing"),
        ({"section": "overview"}, "claims missing"),
        ({"section": "SECRET", "claims": []}, "section literal_error"),
        ({"section": "overview", "claims": "SECRET"}, "claims list_type"),
        ({"section": "overview", "claims": [], "case_id": "SECRET"}, "case_id extra_forbidden"),
    ],
)
def test_a_bad_draft_is_refused(arguments, problem):
    assert problems_for("draft_memo_section", arguments) == [
        f"arguments for draft_memo_section: {problem}"
    ]


def test_a_problem_never_holds_the_value():
    planted = [
        ("search_documents", {"query": "SECRET" * 50}),
        ("get_page", {"document_id": "SECRET", "page": "SECRET"}),
        ("get_page", {"document_id": "SECRET", "page": 1, "SECRET": "SECRET"}),
        ("draft_memo_section", {"section": "SECRET", "claims": [{"template": "SECRET"}]}),
        ("finish", {"SECRET": "SECRET"}),
    ]
    for tool, arguments in planted:
        problems = problems_for(tool, arguments)
        assert len(problems) > 0
        for problem in problems:
            # A field name may be the planted key; the value never appears more than that.
            assert "SECRETSECRET" not in problem
            if "SECRET" in problem:
                assert problem.endswith("SECRET extra_forbidden")


def test_the_catalogue_names_each_tool_once_with_the_models_fields():
    names = []
    for entry in TOOL_CATALOGUE:
        names.append(entry["name"])
        assert set(entry) == {"name", "purpose", "arguments"}
        assert entry["purpose"].endswith(".")
        model = ARGUMENT_MODELS[entry["name"]]
        assert set(entry["arguments"]) == set(model.model_fields)
    assert sorted(names) == sorted(ARGUMENT_MODELS)
    assert len(names) == 6


def test_the_argument_models_refuse_extra_fields():
    for model in [NoArguments, SearchArguments, PageArguments, DraftArguments]:
        assert model.model_config["extra"] == "forbid"


# ---------- The tools on seeded cases (R9) ----------


@pytest.fixture
def case_b(process_now, index_now):
    case_id = new_case("Al Noor Foods LLC")
    documents = {}
    for filename in AL_NOOR_FILES:
        documents[filename] = UUID(add_sample(process_now, index_now, case_id, filename))
    documents[NOTES_FILE] = UUID(add_sample(process_now, index_now, case_id, NOTES_FILE))
    return {"case_id": UUID(case_id), "documents": documents}


def context_for(case_id, embedder=None) -> RunContext:
    if embedder is None:
        embedder = MockEmbedder()
    with Session(engine) as session:
        case = session.get(CaseRow, case_id)
        return RunContext(
            case_id=case_id,
            trace_id=TRACE_ID,
            embedder=embedder,
            company_name=case.company_name,
            currency=case.currency,
            has_loan_months=case.loan_months is not None,
        )


def run(tool, context, arguments):
    with Session(engine) as session:
        return tool(session, context, arguments)


def analysis_of(case_id):
    with Session(engine) as session:
        return analyse_case(case_id, session)


def test_get_ratios_gives_the_engines_values(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    outcome = run(get_ratios, context, NoArguments())
    assert outcome.outcome == "ok"
    assert outcome.progress_keys == ["get_ratios"]
    assert outcome.summary == {"ratios_with_value": 6}
    ratios = outcome.result["ratios"]
    names = []
    by_name = {}
    for ratio in ratios:
        names.append(ratio["name"])
        by_name[ratio["name"]] = ratio
        assert set(ratio) == {"name", "value", "limit", "result", "figure_pages"}
    assert names == [
        "debt_service_coverage",
        "debt_service_coverage_with_new_loan",
        "current_ratio",
        "overdue_share",
        "debt_to_equity",
        "net_profit_margin",
    ]
    assert by_name["debt_service_coverage"]["value"] == "1.89 times"
    assert by_name["debt_service_coverage"]["limit"] == "at least 1.25 times"
    assert by_name["debt_service_coverage"]["result"] == "within the limit"
    assert by_name["overdue_share"]["value"] == "7.50%"
    assert by_name["overdue_share"]["limit"] == "at most 10%"
    assert by_name["debt_to_equity"]["limit"] == "at most 2.00 times"
    assert by_name["debt_to_equity"]["result"] == "within the limit"
    assert by_name["net_profit_margin"]["limit"] == "at least 5%"
    page = by_name["current_ratio"]["figure_pages"][0]
    assert set(page) == {"document_id", "filename", "page"}
    assert page["document_id"] == str(case_a["trading"])
    # The figure pages are read pages (for citations) and known pages (for the prompt).
    assert (case_a["trading"], page["page"]) in context.read_pages
    assert len(context.known_ratios) == 6
    assert context.known_ratios[4] == {
        "name": "debt_to_equity",
        "has_value": True,
        "has_limit": True,
    }


def test_get_ratios_equals_the_analysis(clock, case_a):  # noqa: F811
    outcome = run(get_ratios, context_for(case_a["case_id"]), NoArguments())
    analysis = analysis_of(case_a["case_id"])
    for ratio, engine_ratio in zip(outcome.result["ratios"], analysis.ratios):
        assert ratio["name"] == engine_ratio.name
        assert ratio["value"].split(" ")[0].rstrip("%") == str(engine_ratio.value)


def test_get_figures_lists_found_figures_with_pages(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    outcome = run(get_figures, context, NoArguments())
    figures = outcome.result["figures"]
    assert outcome.summary == {"figures_found": len(figures)}
    assert outcome.progress_keys == ["get_figures"]
    names = []
    for figure in figures:
        names.append(figure["name"])
        assert set(figure) == {"name", "amount", "year", "document_id", "filename", "page"}
        assert figure["amount"].startswith("AED ")
    # The requested loan's payments have no page.
    assert "new_loan_payments" not in names
    analysis = analysis_of(case_a["case_id"])
    for figure in analysis.figures:
        if figure.name == "revenue":
            revenue = figure
    for figure in figures:
        if figure["name"] == "revenue":
            assert figure["amount"] == f"AED {revenue.amount:,.2f}"
            assert figure["page"] == revenue.page_number
    # A figure without a placeholder (it would need a digit) is not a known figure.
    assert "receivables_over_60_days_late" in names
    assert "receivables_over_60_days_late" not in context.known_figures
    assert "revenue" in context.known_figures


class RecordingEmbedder(MockEmbedder):
    def __init__(self):
        self.calls = []

    def embed(self, texts, purpose, timeout):
        self.calls.append((list(texts), purpose))
        return super().embed(texts, purpose, timeout)


class DownEmbedder(MockEmbedder):
    def embed(self, texts, purpose, timeout):
        raise ProviderUnavailable("down")


def test_search_uses_k_4_the_trace_id_and_the_contexts_embedder(clock, case_a, monkeypatch):  # noqa: F811
    seen = []
    real_search_case = agents.tools.search_case

    def recording_search_case(session, case_id, question, k, mode, *, trace_id, provider):
        seen.append({"case_id": case_id, "k": k, "mode": mode, "trace_id": trace_id})
        return real_search_case(
            session, case_id, question, k, mode, trace_id=trace_id, provider=provider
        )

    monkeypatch.setattr(agents.tools, "search_case", recording_search_case)
    embedder = RecordingEmbedder()
    context = context_for(case_a["case_id"], embedder)
    arguments = SearchArguments(query="bank facilities covenants security")
    outcome = run(search_documents, context, arguments)
    assert seen == [
        {"case_id": case_a["case_id"], "k": AGENT_SEARCH_RESULTS, "mode": "hybrid", "trace_id": TRACE_ID}
    ]
    assert embedder.calls == [(["bank facilities covenants security"], "query")]
    result = outcome.result
    assert result["retrieval_mode"] == "hybrid"
    assert result["documents_searched"] == 2
    assert len(result["results"]) == 4
    for found in result["results"]:
        assert set(found) == {"document_id", "filename", "page", "untrusted_section", "untrusted_text"}
    assert outcome.summary["new_chunks"] == 4
    assert len(outcome.progress_keys) == 4
    # The same search again finds no new chunk.
    again = run(search_documents, context, arguments)
    assert again.summary["new_chunks"] == 0


def test_search_falls_back_to_keywords_when_the_query_cannot_be_embedded(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"], DownEmbedder())
    outcome = run(search_documents, context, SearchArguments(query="bank covenant"))
    assert outcome.result["retrieval_mode"] == "keyword"
    assert outcome.summary["retrieval_mode"] == "keyword"
    assert len(outcome.result["results"]) > 0


def fake_answer(text: str, section: str | None) -> SearchAnswer:
    result = SearchResult(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        filename="x.pdf",
        page_number=1,
        section=section,
        chunk_index=0,
        text=text,
        rrf_score=0.1,
        keyword_rank=1,
        keyword_score=0.1,
        vector_rank=None,
        vector_score=None,
    )
    return SearchAnswer(
        question="q",
        mode="hybrid",
        k=4,
        embedding_model="mock",
        documents_searched=1,
        documents_not_searchable=0,
        not_searchable=[],
        results=[result],
    )


def test_search_text_is_cut_as_it_appears_in_the_prompt(clock, case_a, monkeypatch):  # noqa: F811
    def fake_search_case(session, case_id, question, k, mode, *, trace_id, provider):
        return fake_answer("<" * 1000, "<" * 200)

    monkeypatch.setattr(agents.tools, "search_case", fake_search_case)
    outcome = run(search_documents, context_for(case_a["case_id"]), SearchArguments(query="x"))
    found = outcome.result["results"][0]
    # Each "<" takes 6 characters in the prompt: 600 / 6 = 100, 80 / 6 = 13.
    assert found["untrusted_text"] == "<" * 100
    assert escaped_length(found["untrusted_text"]) <= MOST_CHUNK_CHARACTERS
    assert found["untrusted_section"] == "<" * 13
    # The summary names files and pages only.
    assert outcome.summary["results"] == [{"filename": "x.pdf", "page": 1}]


def test_get_page_reads_a_page_of_this_case(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    outcome = run(get_page, context, PageArguments(document_id=case_a["notes"], page=3))
    assert outcome.outcome == "ok"
    result = outcome.result
    assert set(result) == {"document_id", "filename", "page", "untrusted_text"}
    assert result["filename"] == NOTES_FILE
    assert "personal guarantee of the owner" in result["untrusted_text"]
    assert outcome.summary["filename"] == NOTES_FILE
    assert outcome.summary["page"] == 3
    assert outcome.summary["characters"] > 0
    assert outcome.progress_keys == [f"page:{case_a['notes']}:3"]
    assert (case_a["notes"], 3) in context.read_pages


def test_page_text_is_cut_as_it_appears_in_the_prompt(clock, case_a):  # noqa: F811
    with Session(engine) as session:
        session.execute(
            update(PageRow)
            .where(PageRow.document_id == case_a["notes"], PageRow.page_number == 4)
            .values(text="<" * 3000)
        )
        session.commit()
    outcome = run(get_page, context_for(case_a["case_id"]), PageArguments(document_id=case_a["notes"], page=4))
    assert outcome.result["untrusted_text"] == "<" * 333
    assert escaped_length(outcome.result["untrusted_text"]) <= MOST_PAGE_CHARACTERS


def test_get_page_answers_the_same_for_every_page_it_may_not_read(
    clock, case_a, case_b, process_now  # noqa: F811
):
    # A document of A that was read but not indexed: not searchable.
    response = upload(str(case_a["case_id"]), LETTER, "letter.pdf")
    assert response.status_code == 202, response.text
    not_indexed = UUID(response.json()["id"])
    assert process_now(str(not_indexed)) == "ready"

    context = context_for(case_a["case_id"])
    attempts = [
        PageArguments(document_id=case_b["documents"]["1-balance-sheet.pdf"], page=1),
        PageArguments(document_id=uuid.uuid4(), page=1),
        PageArguments(document_id=not_indexed, page=1),
        PageArguments(document_id=case_a["notes"], page=99),
    ]
    for arguments in attempts:
        outcome = run(get_page, context, arguments)
        assert outcome.result == {"error": "page_not_found"}
        assert outcome.summary == {"error": "page_not_found"}
        assert outcome.outcome == "tool_error"
        assert outcome.progress_keys == []
    assert context.read_pages == {}


def test_b_cannot_read_its_copy_of_the_other_companys_notes(clock, case_b):
    context = context_for(case_b["case_id"])
    notes = case_b["documents"][NOTES_FILE]
    outcome = run(get_page, context, PageArguments(document_id=notes, page=3))
    assert outcome.result == {"error": "page_not_found"}
    search = run(search_documents, context, SearchArguments(query="Gulf Crescent Bank guarantee"))
    # Setup check: B searched its four own documents.
    assert search.result["documents_searched"] == 4
    for found in search.result["results"]:
        assert found["document_id"] != str(notes)


# ---------- draft_memo_section (R10, through the tool) ----------


OVERVIEW = [
    {
        "template": "{case:company_name} asks for a loan of {case:requested_amount}.",
        "citations": [{"case": "loan_request"}],
    }
]


def test_an_accepted_draft_is_kept_in_the_runs_state(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    arguments = DraftArguments(section="overview", claims=OVERVIEW)
    outcome = run(draft_memo_section, context, arguments)
    assert outcome.outcome == "ok"
    assert outcome.result == {
        "accepted": True,
        "section": "overview",
        "next_step": "draft_memo_section ratios",
    }
    assert outcome.summary == {"section": "overview", "accepted": True, "problems": []}
    assert outcome.progress_keys == ["section:overview"]
    assert context.accepted_sections["overview"] == OVERVIEW


def test_an_accepted_section_cannot_be_drafted_again(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    arguments = DraftArguments(section="overview", claims=OVERVIEW)
    run(draft_memo_section, context, arguments)
    again = run(draft_memo_section, context, arguments)
    assert again.outcome == "refused"
    assert again.result == {
        "accepted": False,
        "section": "overview",
        "problems": ["Overview is already accepted"],
    }
    assert again.progress_keys == []


def test_a_refused_draft_names_its_problems_and_keeps_nothing(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    claims = [{"template": "Debt service coverage is 1.95 times.", "citations": []}]
    outcome = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    assert outcome.outcome == "refused"
    assert "claim 1 has a digit" in outcome.result["problems"][0]
    assert "claim 1 has no citation" in outcome.result["problems"]
    assert outcome.summary["accepted"] is False
    assert context.accepted_sections == {}


def test_at_most_ten_problems_are_returned(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    claims = []
    for number in range(5):
        claims.append({"template": "1 {x:y} } approved", "citations": []})
    outcome = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    assert len(outcome.result["problems"]) == 10


def test_a_page_not_read_in_the_run_cannot_be_cited(clock, case_a, case_b):  # noqa: F811
    context = context_for(case_a["case_id"])
    line = "The line is secured by an assignment of receivables and a personal guarantee of the owner."
    own_page = {"document_id": str(case_a["notes"]), "page": 3}
    claims = [{"template": line, "citations": [own_page]}]
    refused = run(draft_memo_section, context, DraftArguments(section="document_findings", claims=claims))
    assert "claim 1 cites a page that was not read in this run" in refused.result["problems"]

    # B's page, even with the same text, is never a page of A's run.
    b_page = {"document_id": str(case_b["documents"]["1-balance-sheet.pdf"]), "page": 1}
    claims = [{"template": line, "citations": [b_page]}]
    refused = run(draft_memo_section, context, DraftArguments(section="document_findings", claims=claims))
    assert "claim 1 cites a page that was not read in this run" in refused.result["problems"]

    # After get_page, A's page may be cited.
    run(get_page, context, PageArguments(document_id=case_a["notes"], page=3))
    claims = [{"template": line, "citations": [own_page]}]
    accepted = run(draft_memo_section, context, DraftArguments(section="document_findings", claims=claims))
    assert accepted.result == {
        "accepted": True,
        "section": "document_findings",
        "next_step": "draft_memo_section overview",
    }


# ---------- Read-only (R9, R22 b) ----------


TABLES = [CaseRow, DocumentRow, PageRow, ChunkRow, AgentRunRow, AgentStepRow, MemoRow, MemoApprovalRow]


def row_counts() -> list[int]:
    counts = []
    with Session(engine) as session:
        for table in TABLES:
            counts.append(session.scalar(select(func.count()).select_from(table)))
    return counts


def test_no_tool_writes_to_any_table(clock, case_a):  # noqa: F811
    before = row_counts()
    context = context_for(case_a["case_id"])
    run(get_ratios, context, NoArguments())
    run(get_figures, context, NoArguments())
    run(search_documents, context, SearchArguments(query="bank"))
    run(get_page, context, PageArguments(document_id=case_a["notes"], page=3))
    run(draft_memo_section, context, DraftArguments(section="overview", claims=OVERVIEW))
    assert row_counts() == before
    # Only the run's own state changed.
    assert list(context.accepted_sections) == ["overview"]


def test_amounts_are_text_with_two_decimals(clock, case_a):  # noqa: F811
    outcome = run(get_figures, context_for(case_a["case_id"]), NoArguments())
    for figure in outcome.result["figures"]:
        number = figure["amount"].split(" ")[1].replace(",", "")
        assert Decimal(number).as_tuple().exponent == -2


# ---------- Text PostgreSQL cannot store (changed after the PR 9 review, 2026-12-22, R3) ----------
#
# A NUL or a lone surrogate in a draft's template used to pass the argument check and
# then fail when the step was saved (JSONB), so the run ended "error". Now the argument
# check refuses it, and the gateway asks the model again.


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b", "a\udfffb"])
def test_a_draft_template_with_unstorable_text_is_an_argument_problem(bad):
    arguments = {"section": "overview", "claims": [{"template": bad, "citations": []}]}
    assert problems_for("draft_memo_section", arguments) == [
        "arguments for draft_memo_section: claims.0.template value_error"
    ]


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_a_ratio_citation_with_unstorable_text_is_an_argument_problem(bad):
    arguments = {
        "section": "overview",
        "claims": [{"template": "x", "citations": [{"ratio": bad}]}],
    }
    problems = problems_for("draft_memo_section", arguments)
    assert len(problems) > 0
    for problem in problems:
        assert "\x00" not in problem and "\ud800" not in problem


# Pydantic's own whitespace strip refuses it first (string_unicode); either way it is an
# argument problem, never a failed save.
def test_a_query_with_a_lone_surrogate_is_refused():
    assert problems_for("search_documents", {"query": "bank \ud800"}) == [
        "arguments for search_documents: query string_unicode"
    ]


def test_a_real_emoji_is_still_accepted():
    arguments = {"section": "overview", "claims": [{"template": "ok \U0001f600", "citations": []}]}
    assert problems_for("draft_memo_section", arguments) == []


# ---------- A case without a loan term (changed after the PR 9 review, 2026-12-22, R1) ----------


def remove_loan_months(case_id) -> None:
    with Session(engine) as session:
        session.execute(update(CaseRow).where(CaseRow.id == case_id).values(loan_months=None))
        session.commit()


def test_a_draft_with_the_term_of_a_case_without_one_is_refused(clock, case_a):  # noqa: F811
    remove_loan_months(case_a["case_id"])
    context = context_for(case_a["case_id"])
    claims = [
        {
            "template": "{case:company_name} asks for a loan of {case:requested_amount} "
            "over {case:loan_months}.",
            "citations": [{"case": "loan_request"}],
        }
    ]
    outcome = run(draft_memo_section, context, DraftArguments(section="overview", claims=claims))
    assert outcome.outcome == "refused"
    assert outcome.result["problems"] == ["claim 1 uses case loan_months, which has no value"]



# ---------- A worked claim after a refused draft (Gemini retest, 2026-12-24) ----------

WORDY_OVERVIEW = [
    {
        "template": "{case:company_name} requests {case:requested_amount} for the company.",
        "citations": [{"case": "loan_request"}],
    }
]


def resend(context, section: str, example: dict):
    arguments = DraftArguments(section=section, claims=[example])
    return run(draft_memo_section, context, arguments)


def test_a_refused_overview_carries_a_worked_claim_that_passes(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    refused = run(draft_memo_section, context, DraftArguments(section="overview", claims=WORDY_OVERVIEW))
    assert refused.outcome == "refused"
    example = refused.result["example_that_passes"]
    assert example["template"] == (
        "{case:company_name} asks for a loan of {case:requested_amount} over {case:loan_months}."
    )
    # One hint for the whole result (PR 40 review); the problems stay short.
    assert len(refused.result["how_to_fix"]) == 1
    assert '"asks"' in refused.result["how_to_fix"][0]
    assert refused.result["problems"] == ["claim 1 says something its sources do not support"]
    # The stored summary stays as it was: the example and the hint are only in the
    # model's next prompt, so the history does not grow.
    assert "example_that_passes" not in refused.summary
    assert "how_to_fix" not in refused.summary
    assert resend(context, "overview", example).outcome == "ok"


def test_the_worked_overview_leaves_out_a_missing_term(clock, case_a):  # noqa: F811
    remove_loan_months(case_a["case_id"])
    context = context_for(case_a["case_id"])
    refused = run(draft_memo_section, context, DraftArguments(section="overview", claims=WORDY_OVERVIEW))
    example = refused.result["example_that_passes"]
    assert "loan_months" not in example["template"]
    assert resend(context, "overview", example).outcome == "ok"


def test_a_refused_ratios_section_carries_a_worked_claim_after_get_ratios(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    claims = [{"template": "Debt service coverage is {ratio:debt_service_coverage} against the limit.", "citations": [{"ratio": "debt_service_coverage"}]}]
    before = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    # Before get_ratios, Python does not know which ratio has a value and a limit.
    assert "example_that_passes" not in before.result

    run(get_ratios, context, NoArguments())
    refused = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    assert refused.outcome == "refused"
    example = refused.result["example_that_passes"]
    assert "{limit:" in example["template"]
    assert resend(context, "ratios", example).outcome == "ok"


def test_a_refused_document_section_carries_no_worked_claim(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    run(get_page, context, PageArguments(document_id=case_a["notes"], page=3))
    own_page = {"document_id": str(case_a["notes"]), "page": 3}
    claims = [{"template": "Gulf Crescent ships frozen fish to every port.", "citations": [own_page]}]
    refused = run(draft_memo_section, context, DraftArguments(section="document_findings", claims=claims))
    assert refused.outcome == "refused"
    assert "example_that_passes" not in refused.result


# ---------- The next step and the figure pages (Gemini retest, 2026-12-24) ----------


def test_next_step_names_the_first_section_not_accepted_then_finish():
    context = RunContext(case_id=uuid.uuid4(), trace_id="t", embedder=MockEmbedder())
    assert next_step(context) == "draft_memo_section overview"
    context.accepted_sections["overview"] = []
    context.accepted_sections["document_findings"] = []
    assert next_step(context) == "draft_memo_section ratios"
    context.accepted_sections["ratios"] = []
    assert next_step(context) == "finish"


def test_a_figure_claim_without_its_page_gets_the_page_to_cite(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    run(get_figures, context, NoArguments())
    claims = [{"template": "Revenue was {figure:revenue}.", "citations": [{"ratio": "net_profit_margin"}]}]
    refused = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    assert refused.outcome == "refused"
    assert "claim 1 uses figure revenue but does not cite its page" in refused.result["problems"]
    pages = refused.result["cite_these_figure_pages"]
    assert len(pages) == 1
    assert pages[0]["figure"] == "revenue"
    assert "cite_these_figure_pages" not in refused.summary

    # Citing that page fixes the problem.
    fixed = [{"template": "Revenue was {figure:revenue}.", "citations": [pages[0]["citation"]]}]
    again = run(draft_memo_section, context, DraftArguments(section="ratios", claims=fixed))
    assert "claim 1 uses figure revenue but does not cite its page" not in again.result.get("problems", [])


def test_a_refusal_without_figure_problems_has_no_figure_pages(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    claims = [{"template": "Debt service coverage is 1.95 times.", "citations": []}]
    refused = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    assert "cite_these_figure_pages" not in refused.result


# Before get_figures, the page given is marked as read, so citing it is accepted
# (PR 42 review).
def test_the_figure_page_given_before_get_figures_can_be_cited(clock, case_a):  # noqa: F811
    context = context_for(case_a["case_id"])
    claims = [{"template": "Revenue was {figure:revenue}.", "citations": [{"ratio": "net_profit_margin"}]}]
    refused = run(draft_memo_section, context, DraftArguments(section="ratios", claims=claims))
    pages = refused.result["cite_these_figure_pages"]
    assert len(pages) == 1
    fixed = [{"template": "Revenue was {figure:revenue}.", "citations": [pages[0]["citation"]]}]
    again = run(draft_memo_section, context, DraftArguments(section="ratios", claims=fixed))
    problems = again.result.get("problems", [])
    assert "claim 1 uses figure revenue but does not cite its page" not in problems
    assert "claim 1 cites a page that was not read in this run" not in problems


# ---------- Spec 06b, R6: the agents' search uses the reranked order ----------


# The search answers the tool got, while the real search still runs.
def record_search_answers(monkeypatch) -> list:
    answers = []
    real_search_case = agents.tools.search_case

    def recording_search_case(session, case_id, question, k, mode, *, trace_id, provider):
        answer = real_search_case(
            session, case_id, question, k, mode, trace_id=trace_id, provider=provider
        )
        answers.append(answer)
        return answer

    monkeypatch.setattr(agents.tools, "search_case", recording_search_case)
    return answers


def places_of(outcome) -> list[tuple]:
    places = []
    for found in outcome.result["results"]:
        places.append((found["filename"], found["page"], found["untrusted_text"]))
    return places


def test_search_documents_keeps_the_reranked_order(clock, case_a, monkeypatch):  # noqa: F811
    query = "What is the lease liability?"
    hybrid = run(search_documents, context_for(case_a["case_id"]), SearchArguments(query=query))
    monkeypatch.setenv("RERANKER", "lexical")
    answers = record_search_answers(monkeypatch)
    outcome = run(search_documents, context_for(case_a["case_id"]), SearchArguments(query=query))
    # Setup check: the lexical reranker really changes the order of this query.
    assert places_of(outcome) != places_of(hybrid)

    answer = answers[0]
    assert answer.reranker == "lexical"
    assert answer.reranker_failed is False
    expected = []
    for found in answer.results:
        assert found.rerank_score is not None
        # The text is cut as before; no score or other words are added to it.
        text = cut_for_prompt(found.text, MOST_CHUNK_CHARACTERS)
        expected.append((found.filename, found.page_number, text))
    assert places_of(outcome) == expected
    for found in outcome.result["results"]:
        assert set(found) == {"document_id", "filename", "page", "untrusted_section", "untrusted_text"}

