# Tests for the knowledge graph of a case (spec 13b, R1 to R6).
# The Analysis values are built by hand, so each rule is checked on its own.

from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from calculations.ratio_rules import RATIOS
from graph.build import EDGE_ORDER, KIND_ORDER, build_case_graph
from graph.queries import UnknownDocument, UnknownRatio, document_ratios, ratio_sources
from validations.graph import CaseGraph, FigureNode, GraphEdge
from validations.results import Analysis, DocumentCheck, Figure, Ratio

CASE_ID = UUID("11111111-1111-1111-1111-111111111111")
STATEMENT_ID = UUID("22222222-2222-2222-2222-222222222222")
NOTES_ID = UUID("33333333-3333-3333-3333-333333333333")


# ---------- helpers that build an Analysis by hand ----------


def document(document_id: UUID, filename: str, used: bool = True) -> DocumentCheck:
    problem = None
    ownership = "verified"
    if not used:
        problem = "It names another company."
        ownership = "mismatch"
    return DocumentCheck(
        document_id=document_id,
        filename=filename,
        document_type="financial_statement",
        company_found="Planted Company Name",
        ownership=ownership,
        use_for_calculations=used,
        use_for_questions="yes",
        problem=problem,
    )


def found(name: str, amount: str, document_id: UUID, filename: str, page: int) -> Figure:
    return Figure(
        name=name,
        status="found",
        amount=Decimal(amount),
        currency="AED",
        year=2025,
        document_id=document_id,
        filename=filename,
        page_number=page,
    )


def missing(name: str) -> Figure:
    return Figure(name=name, status="missing", problem=f"{name} was not found.")


def loan_figure() -> Figure:
    return Figure(
        name="new_loan_payments", status="found", amount=Decimal("94012.44"), currency="AED"
    )


# One Ratio for every rule in RATIOS; values for the names given.
def all_ratios(values: dict) -> list[Ratio]:
    ratios = []
    for rule in RATIOS:
        value = None
        problem = "A figure is missing."
        if rule.name in values:
            value = Decimal(values[rule.name])
            problem = None
        ratios.append(
            Ratio(
                name=rule.name,
                question=rule.question,
                formula=rule.formula,
                unit=rule.unit,
                value=value,
                problem=problem,
                minimum=rule.minimum,
                maximum=rule.maximum,
            )
        )
    return ratios


# Every figure the ratios need, each once in "needs" order: the given figure, or a missing
# one. The new loan's payments come last.
def all_figures(found_figures: list[Figure]) -> list[Figure]:
    by_name = {}
    for figure in found_figures:
        by_name[figure.name] = figure
    figures = []
    names_added = []
    for rule in RATIOS:
        for name in rule.needs:
            if name in names_added or name == "new_loan_payments":
                continue
            names_added.append(name)
            if name in by_name:
                figures.append(by_name[name])
            else:
                figures.append(missing(name))
    figures.append(loan_figure())
    return figures


# A statement with a balance sheet on page 1 (receivables too), and nothing else found.
def balance_sheet_analysis() -> Analysis:
    statement = "statement.pdf"
    figures = all_figures(
        [
            found("total_current_assets", "3500000", STATEMENT_ID, statement, 1),
            found("total_current_liabilities", "1500000", STATEMENT_ID, statement, 1),
            found("trade_receivables", "1200000", STATEMENT_ID, statement, 1),
            found("short_term_debt", "400000", STATEMENT_ID, statement, 1),
            found("long_term_debt", "800000", STATEMENT_ID, statement, 1),
            found("total_equity", "2400000", STATEMENT_ID, statement, 1),
            found("receivables_over_60_days_late", "90000", STATEMENT_ID, statement, 3),
            found("net_profit", "560000", STATEMENT_ID, statement, 10),
            found("revenue", "4200000", STATEMENT_ID, statement, 2),
        ]
    )
    return Analysis(
        documents=[document(STATEMENT_ID, statement), document(NOTES_ID, "notes.pdf")],
        figures=figures,
        ratios=all_ratios(
            {
                "current_ratio": "2.33",
                "overdue_share": "7.5",
                "debt_to_equity": "0.50",
                "net_profit_margin": "13.3",
            }
        ),
        warnings=[],
    )


def graph_of(analysis: Analysis) -> CaseGraph:
    return build_case_graph(CASE_ID, analysis)


def node_ids(graph: CaseGraph, kind: str) -> list[str]:
    ids = []
    for node in graph.nodes:
        if node.kind == kind:
            ids.append(node.id)
    return ids


def edges_of(graph: CaseGraph, kind: str) -> list[tuple[str, str]]:
    pairs = []
    for edge in graph.edges:
        if edge.kind == kind:
            pairs.append((edge.source, edge.target))
    return pairs


def find_node(graph: CaseGraph, node_id: str):
    for node in graph.nodes:
        if node.id == node_id:
            return node
    raise AssertionError(f"no node {node_id}")


def names_of(items) -> list[str]:
    names = []
    for item in items:
        names.append(item.name)
    return names


# ---------- R2: nodes ----------


def test_each_node_kind_has_exactly_its_fields():
    graph_json = graph_of(balance_sheet_analysis()).model_dump(mode="json")
    expected = {
        "case": {"id", "kind", "case_id"},
        "document": {
            "id", "kind", "document_id", "filename", "document_type", "use_for_calculations",
        },
        "page": {"id", "kind", "document_id", "filename", "page_number"},
        "figure": {"id", "kind", "name", "status", "amount", "currency", "year", "problem", "entered_by_analyst"},
        "ratio": {
            "id", "kind", "name", "value", "unit", "minimum", "maximum", "needs_review", "problem",
        },
    }
    seen_kinds = set()
    for node in graph_json["nodes"]:
        assert set(node) == expected[node["kind"]], node
        seen_kinds.add(node["kind"])
    assert seen_kinds == set(KIND_ORDER)

    statement = find_node(graph_of(balance_sheet_analysis()), f"document:{STATEMENT_ID}")
    assert statement.model_dump(mode="json") == {
        "id": f"document:{STATEMENT_ID}",
        "kind": "document",
        "document_id": str(STATEMENT_ID),
        "filename": "statement.pdf",
        "document_type": "financial_statement",
        "use_for_calculations": True,
    }
    page = find_node(graph_of(balance_sheet_analysis()), f"page:{STATEMENT_ID}:1")
    assert page.model_dump(mode="json") == {
        "id": f"page:{STATEMENT_ID}:1",
        "kind": "page",
        "document_id": str(STATEMENT_ID),
        "filename": "statement.pdf",
        "page_number": 1,
    }
    case_node = {"id": f"case:{CASE_ID}", "kind": "case", "case_id": str(CASE_ID)}
    assert graph_json["nodes"][0] == case_node


def test_every_amount_and_value_equals_the_analysis_as_a_string():
    analysis = balance_sheet_analysis()
    graph_json = graph_of(analysis).model_dump(mode="json")
    analysis_json = analysis.model_dump(mode="json")

    figures = {}
    ratios = {}
    for node in graph_json["nodes"]:
        if node["kind"] == "figure":
            figures[node["name"]] = node
        if node["kind"] == "ratio":
            ratios[node["name"]] = node

    assert len(figures) == len(analysis.figures)
    for figure in analysis_json["figures"]:
        node = figures[figure["name"]]
        for field in ("status", "amount", "currency", "year", "problem"):
            assert node[field] == figure[field], (figure["name"], field)
    assert figures["total_current_assets"]["amount"] == "3500000"

    assert len(ratios) == len(analysis.ratios)
    for ratio in analysis_json["ratios"]:
        node = ratios[ratio["name"]]
        for field in ("value", "unit", "minimum", "maximum", "needs_review", "problem"):
            assert node[field] == ratio[field], (ratio["name"], field)
    assert ratios["current_ratio"]["value"] == "2.33"
    assert ratios["current_ratio"]["minimum"] == "1.20"


def test_no_document_text_reaches_a_node():
    # company_found and a check's problem come from document text: never in the graph.
    analysis = balance_sheet_analysis()
    analysis.documents.append(document(uuid4(), "other.pdf", used=False))
    text = graph_of(analysis).model_dump_json()
    assert "Planted Company Name" not in text
    assert "It names another company." not in text


def test_a_node_refuses_unknown_fields():
    with pytest.raises(ValidationError):
        FigureNode(
            id="figure:revenue",
            kind="figure",
            name="revenue",
            status="found",
            amount=None,
            currency=None,
            year=None,
            problem=None,
            page_text="hidden",
        )
    with pytest.raises(ValidationError):
        GraphEdge(source="a", target="b", kind="uses", note="x")
    # Every field is required: a node is never sent with a field left out.
    with pytest.raises(ValidationError):
        FigureNode(id="figure:revenue", kind="figure", name="revenue", status="found")


def test_a_case_with_no_documents():
    analysis = Analysis(documents=[], figures=all_figures([]), ratios=all_ratios({}), warnings=[])
    graph = graph_of(analysis)
    assert node_ids(graph, "case") == [f"case:{CASE_ID}"]
    assert node_ids(graph, "document") == []
    assert node_ids(graph, "page") == []
    assert len(node_ids(graph, "figure")) == len(analysis.figures)
    assert "figure:new_loan_payments" in node_ids(graph, "figure")
    for node in graph.nodes:
        if node.kind == "ratio":
            assert node.value is None
    assert edges_of(graph, "found_on") == []
    loan_edge = ("figure:new_loan_payments", f"case:{CASE_ID}")
    assert edges_of(graph, "from_loan_request") == [loan_edge]


def test_an_excluded_document_has_a_node_and_no_pages():
    other_id = uuid4()
    analysis = balance_sheet_analysis()
    analysis.documents.append(document(other_id, "other.pdf", used=False))
    graph = graph_of(analysis)
    other = find_node(graph, f"document:{other_id}")
    assert other.use_for_calculations is False
    for source, _target in edges_of(graph, "has_page"):
        assert source != other.id


def test_many_figures_on_one_page_share_one_page_node():
    graph = graph_of(balance_sheet_analysis())
    assert node_ids(graph, "page") == [
        f"page:{STATEMENT_ID}:1",
        f"page:{STATEMENT_ID}:2",
        f"page:{STATEMENT_ID}:3",
        f"page:{STATEMENT_ID}:10",
    ]
    on_page_1 = []
    for source, target in edges_of(graph, "found_on"):
        if target == f"page:{STATEMENT_ID}:1":
            on_page_1.append(source)
    assert len(on_page_1) == 6


# ---------- R3: edges ----------


def test_each_edge_kind():
    graph = graph_of(balance_sheet_analysis())
    case_id = f"case:{CASE_ID}"
    assert edges_of(graph, "has_document") == [
        (case_id, f"document:{STATEMENT_ID}"),
        (case_id, f"document:{NOTES_ID}"),
    ]
    assert edges_of(graph, "has_page") == [
        (f"document:{STATEMENT_ID}", f"page:{STATEMENT_ID}:1"),
        (f"document:{STATEMENT_ID}", f"page:{STATEMENT_ID}:2"),
        (f"document:{STATEMENT_ID}", f"page:{STATEMENT_ID}:3"),
        (f"document:{STATEMENT_ID}", f"page:{STATEMENT_ID}:10"),
    ]
    assert ("figure:revenue", f"page:{STATEMENT_ID}:2") in edges_of(graph, "found_on")
    assert ("ratio:current_ratio", "figure:total_current_assets") in edges_of(graph, "uses")
    assert edges_of(graph, "from_loan_request") == [("figure:new_loan_payments", case_id)]
    # The loan figure is "found" but has no page: no found_on edge.
    for source, _target in edges_of(graph, "found_on"):
        assert source != "figure:new_loan_payments"
    # One "uses" edge per name in each rule's needs.
    needs_count = 0
    for rule in RATIOS:
        needs_count += len(rule.needs)
    assert len(edges_of(graph, "uses")) == needs_count


def test_no_edge_points_to_a_missing_node():
    analysis = balance_sheet_analysis()
    # A figure that points to a document the analysis does not list gets no page.
    analysis.figures.append(found("total_assets", "1", uuid4(), "ghost.pdf", 4))
    graph = graph_of(analysis)
    ids = set()
    for node in graph.nodes:
        ids.add(node.id)
    for edge in graph.edges:
        assert edge.source in ids, edge
        assert edge.target in ids, edge


def test_an_unclear_figure_has_no_found_on_edge():
    analysis = balance_sheet_analysis()
    for index, figure in enumerate(analysis.figures):
        if figure.name == "revenue":
            analysis.figures[index] = Figure(
                name="revenue",
                status="unclear",
                document_id=STATEMENT_ID,
                filename="statement.pdf",
                page_number=2,
                problem="Two different amounts: statement.pdf page 2, notes.pdf page 1.",
            )
    graph = graph_of(analysis)
    for source, _target in edges_of(graph, "found_on"):
        assert source != "figure:revenue"
    # No other figure is on page 2, so the page is not in the graph either.
    assert f"page:{STATEMENT_ID}:2" not in node_ids(graph, "page")
    assert find_node(graph, "figure:revenue").problem.startswith("Two different amounts")


# ---------- R4: order ----------


def test_kinds_and_edges_come_in_their_fixed_order():
    graph = graph_of(balance_sheet_analysis())
    kinds = []
    for node in graph.nodes:
        if node.kind not in kinds:
            kinds.append(node.kind)
    assert kinds == KIND_ORDER
    edge_kinds = []
    for edge in graph.edges:
        if edge.kind not in edge_kinds:
            edge_kinds.append(edge.kind)
    assert edge_kinds == EDGE_ORDER
    # The same answer every time.
    assert graph_of(balance_sheet_analysis()) == graph


def test_page_10_comes_after_page_2():
    pages = node_ids(graph_of(balance_sheet_analysis()), "page")
    assert pages.index(f"page:{STATEMENT_ID}:2") < pages.index(f"page:{STATEMENT_ID}:10")


def test_two_documents_keep_upload_order():
    # The second document's id sorts first; upload order still wins.
    first = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
    second = UUID("00000000-0000-0000-0000-000000000001")
    figures = all_figures(
        [
            found("revenue", "100", second, "b.pdf", 1),
            found("net_profit", "10", first, "a.pdf", 5),
        ]
    )
    analysis = Analysis(
        documents=[document(first, "a.pdf"), document(second, "b.pdf")],
        figures=figures,
        ratios=all_ratios({}),
        warnings=[],
    )
    graph = graph_of(analysis)
    assert node_ids(graph, "document") == [f"document:{first}", f"document:{second}"]
    assert node_ids(graph, "page") == [f"page:{first}:5", f"page:{second}:1"]
    assert edges_of(graph, "has_page") == [
        (f"document:{first}", f"page:{first}:5"),
        (f"document:{second}", f"page:{second}:1"),
    ]


def test_uses_edges_follow_the_rules_needs_order():
    analysis = balance_sheet_analysis()
    # Put the figures in reverse order: the uses edges must still follow "needs".
    analysis.figures.reverse()
    graph = graph_of(analysis)
    used = []
    for source, target in edges_of(graph, "uses"):
        if source == "ratio:debt_to_equity":
            used.append(target)
    assert used == ["figure:short_term_debt", "figure:long_term_debt", "figure:total_equity"]
    # The figure nodes follow the analysis order.
    assert node_ids(graph, "figure")[0] == "figure:new_loan_payments"


def test_ratios_come_in_ratios_order():
    analysis = balance_sheet_analysis()
    analysis.ratios.reverse()
    expected = []
    for rule in RATIOS:
        expected.append(f"ratio:{rule.name}")
    assert node_ids(graph_of(analysis), "ratio") == expected


# ---------- R5: sources of a ratio ----------


def test_sources_of_the_current_ratio():
    sources = ratio_sources(graph_of(balance_sheet_analysis()), "current_ratio")
    assert sources.model_dump(mode="json") == {
        "ratio": {
            "id": "ratio:current_ratio",
            "kind": "ratio",
            "name": "current_ratio",
            "value": "2.33",
            "unit": "times",
            "minimum": "1.20",
            "maximum": None,
            "needs_review": None,
            "problem": None,
        },
        "figures": [
            {
                "name": "total_current_assets",
                "status": "found",
                "amount": "3500000",
                "currency": "AED",
                "filename": "statement.pdf",
                "page_number": 1,
                "entered_by_analyst": False,
            },
            {
                "name": "total_current_liabilities",
                "status": "found",
                "amount": "1500000",
                "currency": "AED",
                "filename": "statement.pdf",
                "page_number": 1,
                "entered_by_analyst": False,
            },
        ],
        "documents": [{"document_id": str(STATEMENT_ID), "filename": "statement.pdf"}],
        "missing": [],
        "documents_processing": 0,
        "documents_failed": 0,
    }


def test_sources_of_a_ratio_with_a_missing_figure():
    sources = ratio_sources(graph_of(balance_sheet_analysis()), "debt_service_coverage")
    assert sources.ratio.value is None
    assert sources.ratio.problem == "A figure is missing."
    assert names_of(sources.figures) == [
        "operating_cash_flow",
        "interest_paid",
        "maintenance_spending",
        "principal_due",
        "interest_due",
    ]
    assert sources.missing == names_of(sources.figures)
    assert sources.documents == []
    for figure in sources.figures:
        assert (figure.amount, figure.filename, figure.page_number) == (None, None, None)


def test_the_loan_ratio_lists_the_loan_figure_with_no_page():
    sources = ratio_sources(
        graph_of(balance_sheet_analysis()), "debt_service_coverage_with_new_loan"
    )
    loan = sources.figures[-1]
    assert loan.name == "new_loan_payments"
    assert (loan.status, str(loan.amount)) == ("found", "94012.44")
    assert (loan.filename, loan.page_number) == (None, None)
    assert "new_loan_payments" not in sources.missing


def test_sources_list_each_document_once_in_document_order():
    analysis = balance_sheet_analysis()
    for index, figure in enumerate(analysis.figures):
        if figure.name == "trade_receivables":
            analysis.figures[index] = found("trade_receivables", "1", NOTES_ID, "notes.pdf", 1)
    sources = ratio_sources(graph_of(analysis), "overdue_share")
    filenames = []
    for source_document in sources.documents:
        filenames.append(source_document.filename)
    assert filenames == ["statement.pdf", "notes.pdf"]


def test_an_unknown_ratio_raises():
    with pytest.raises(UnknownRatio):
        ratio_sources(graph_of(balance_sheet_analysis()), "quick_ratio")


# ---------- R6: ratios that use a document ----------


def test_a_balance_sheet_with_receivables_gives_three_ratios():
    statement = "1-balance-sheet.pdf"
    analysis = Analysis(
        documents=[document(STATEMENT_ID, statement)],
        figures=all_figures(
            [
                found("total_current_assets", "3500000", STATEMENT_ID, statement, 1),
                found("total_current_liabilities", "1500000", STATEMENT_ID, statement, 1),
                found("trade_receivables", "1200000", STATEMENT_ID, statement, 1),
                found("short_term_debt", "400000", STATEMENT_ID, statement, 1),
                found("long_term_debt", "800000", STATEMENT_ID, statement, 1),
                found("total_equity", "2400000", STATEMENT_ID, statement, 1),
            ]
        ),
        ratios=all_ratios({"current_ratio": "2.33", "debt_to_equity": "0.50"}),
        warnings=[],
    )
    answer = document_ratios(graph_of(analysis), STATEMENT_ID)
    assert answer.document.filename == statement
    assert names_of(answer.figures) == [
        "total_current_assets",
        "total_current_liabilities",
        "trade_receivables",
        "short_term_debt",
        "long_term_debt",
        "total_equity",
    ]
    assert names_of(answer.ratios) == ["current_ratio", "overdue_share", "debt_to_equity"]


def test_a_document_with_no_figures_gives_empty_lists():
    answer = document_ratios(graph_of(balance_sheet_analysis()), NOTES_ID)
    assert answer.document.filename == "notes.pdf"
    assert answer.figures == []
    assert answer.ratios == []


def test_the_statement_gives_every_ratio_that_uses_it_in_ratios_order():
    answer = document_ratios(graph_of(balance_sheet_analysis()), STATEMENT_ID)
    assert names_of(answer.ratios) == [
        "current_ratio",
        "overdue_share",
        "debt_to_equity",
        "net_profit_margin",
    ]


def test_an_unclear_figure_does_not_link_its_ratios_to_the_document():
    analysis = balance_sheet_analysis()
    for index, figure in enumerate(analysis.figures):
        if figure.name in ("revenue", "net_profit"):
            analysis.figures[index] = Figure(
                name=figure.name, status="unclear", problem="Two different amounts."
            )
    answer = document_ratios(graph_of(analysis), STATEMENT_ID)
    assert "net_profit_margin" not in names_of(answer.ratios)


def test_an_unknown_document_raises():
    with pytest.raises(UnknownDocument):
        document_ratios(graph_of(balance_sheet_analysis()), uuid4())


def test_counts_of_documents_not_read_are_kept():
    analysis = balance_sheet_analysis()
    analysis.documents_processing = 2
    analysis.documents_failed = 1
    graph = graph_of(analysis)
    assert (graph.documents_processing, graph.documents_failed) == (2, 1)
    sources = ratio_sources(graph, "current_ratio")
    assert (sources.documents_processing, sources.documents_failed) == (2, 1)
    answer = document_ratios(graph, STATEMENT_ID)
    assert (answer.documents_processing, answer.documents_failed) == (2, 1)


# A found figure with a page number but no document (as the loan figure could be) is not
# placed on any page: found_on needs both (spec 13b, R3).
def test_a_found_figure_without_a_document_gets_no_page():
    analysis = balance_sheet_analysis()
    for figure in analysis.figures:
        if figure.name == "revenue":
            figure.document_id = None
    graph = graph_of(analysis)
    found_on_sources = []
    for source, target in edges_of(graph, "found_on"):
        found_on_sources.append(source)
    assert "figure:revenue" not in found_on_sources
    assert "figure:total_current_assets" in found_on_sources


# A ratio with no value whose figures are all found: missing is empty and the ratio's own
# problem gives the reason (spec 13b, R5).
def test_a_ratio_with_all_figures_found_but_no_value_gives_its_problem():
    analysis = balance_sheet_analysis()
    reason = "The figures come from different periods."
    for ratio in analysis.ratios:
        if ratio.name == "current_ratio":
            ratio.value = None
            ratio.problem = reason
    sources = ratio_sources(graph_of(analysis), "current_ratio")
    assert sources.missing == []
    assert sources.ratio.value is None
    assert sources.ratio.problem == reason
