# Builds the knowledge graph of one case from the engine's analysis (spec 13b, R1 to R4).
#
# The graph only follows links the analysis already made:
#   case     -> document  "has_document"       every checked document of the case
#   document -> page      "has_page"           pages that a found figure was read from
#   figure   -> page      "found_on"           only for a figure with status "found"
#   ratio    -> figure    "uses"               one per name in the ratio rule's "needs"
#   figure:new_loan_payments -> case  "from_loan_request"
#
# No model, no database and no document text: every amount comes from the analysis,
# so it is the engine's own (hard rule 2), and only this case's documents are in it.

from uuid import UUID

from calculations.ratio_rules import RATIOS
from rag.ratio_answers import figures_of
from validations.graph import (
    CaseGraph,
    CaseNode,
    DocumentNode,
    FigureNode,
    GraphEdge,
    PageNode,
    RatioNode,
)
from validations.results import Analysis, Figure

# The order of the node kinds and edge kinds in the graph (R4).
KIND_ORDER = ["case", "document", "page", "figure", "ratio"]
EDGE_ORDER = ["has_document", "has_page", "found_on", "uses", "from_loan_request"]

# The figure the loan request gives, not a document.
LOAN_FIGURE = "new_loan_payments"


def case_node_id(case_id: UUID) -> str:
    return f"case:{case_id}"


def document_node_id(document_id: UUID) -> str:
    return f"document:{document_id}"


def page_node_id(document_id: UUID, page_number: int) -> str:
    return f"page:{document_id}:{page_number}"


def figure_node_id(name: str) -> str:
    return f"figure:{name}"


def ratio_node_id(name: str) -> str:
    return f"ratio:{name}"


# True when the figure was found on a page of a document: only then is it on the graph's
# page. An unclear figure gets no page; its problem says why.
def is_found_on_a_page(figure: Figure) -> bool:
    if figure.status != "found":
        return False
    if figure.document_id is None or figure.page_number is None:
        return False
    return True


def make_document_nodes(analysis: Analysis) -> list[DocumentNode]:
    nodes = []
    for document in analysis.documents:
        node = DocumentNode(
            id=document_node_id(document.document_id),
            kind="document",
            document_id=document.document_id,
            filename=document.filename,
            document_type=document.document_type,
            use_for_calculations=document.use_for_calculations,
        )
        nodes.append(node)
    return nodes


# The pages that found figures point to, one node per page even when many figures share it.
# A page whose document is not in the analysis is left out, so no edge can dangle.
def make_page_nodes(analysis: Analysis, documents: list[DocumentNode]) -> list[PageNode]:
    filenames = {}
    for document in documents:
        filenames[document.document_id] = document.filename

    pages_by_id = {}
    for figure in analysis.figures:
        if not is_found_on_a_page(figure):
            continue
        if figure.document_id not in filenames:
            continue
        node_id = page_node_id(figure.document_id, figure.page_number)
        if node_id in pages_by_id:
            continue
        pages_by_id[node_id] = PageNode(
            id=node_id,
            kind="page",
            document_id=figure.document_id,
            filename=filenames[figure.document_id],
            page_number=figure.page_number,
        )
    return sort_pages(list(pages_by_id.values()), documents)


# Pages in the order of their document (upload order), then by page number as a number,
# so page 10 comes after page 2.
def sort_pages(pages: list[PageNode], documents: list[DocumentNode]) -> list[PageNode]:
    document_positions = {}
    for position, document in enumerate(documents):
        document_positions[document.document_id] = position

    def page_sort_key(page: PageNode) -> tuple[int, int]:
        return (document_positions[page.document_id], page.page_number)

    return sorted(pages, key=page_sort_key)


def make_figure_nodes(analysis: Analysis) -> list[FigureNode]:
    nodes = []
    for figure in analysis.figures:
        node = FigureNode(
            id=figure_node_id(figure.name),
            kind="figure",
            name=figure.name,
            status=figure.status,
            amount=figure.amount,
            currency=figure.currency,
            year=figure.year,
            problem=figure.problem,
            entered_by_analyst=figure.correction is not None,
        )
        nodes.append(node)
    return nodes


# The ratios in RATIOS order. Each ratio of the analysis has a rule in RATIOS.
def make_ratio_nodes(analysis: Analysis) -> list[RatioNode]:
    ratios_by_name = {}
    for ratio in analysis.ratios:
        ratios_by_name[ratio.name] = ratio

    nodes = []
    for rule in RATIOS:
        if rule.name not in ratios_by_name:
            continue
        ratio = ratios_by_name[rule.name]
        node = RatioNode(
            id=ratio_node_id(ratio.name),
            kind="ratio",
            name=ratio.name,
            value=ratio.value,
            unit=ratio.unit,
            minimum=ratio.minimum,
            maximum=ratio.maximum,
            needs_review=ratio.needs_review,
            problem=ratio.problem,
        )
        nodes.append(node)
    return nodes


def has_document_edges(case_id: UUID, documents: list[DocumentNode]) -> list[GraphEdge]:
    edges = []
    source = case_node_id(case_id)
    for document in documents:
        edges.append(GraphEdge(source=source, target=document.id, kind="has_document"))
    return edges


# The pages are already in document order, so the edges are too.
def has_page_edges(pages: list[PageNode]) -> list[GraphEdge]:
    edges = []
    for page in pages:
        source = document_node_id(page.document_id)
        edges.append(GraphEdge(source=source, target=page.id, kind="has_page"))
    return edges


def found_on_edges(analysis: Analysis, pages: list[PageNode]) -> list[GraphEdge]:
    page_ids = set()
    for page in pages:
        page_ids.add(page.id)

    edges = []
    for figure in analysis.figures:
        if not is_found_on_a_page(figure):
            continue
        target = page_node_id(figure.document_id, figure.page_number)
        if target not in page_ids:
            continue
        edges.append(GraphEdge(source=figure_node_id(figure.name), target=target, kind="found_on"))
    return edges


# One edge per figure of the rule's "needs", in that order (not in figure order).
# figures_of only returns figures that are in the analysis, so no edge dangles.
def uses_edges(analysis: Analysis, ratios: list[RatioNode]) -> list[GraphEdge]:
    edges = []
    for ratio in ratios:
        for figure in figures_of(analysis, ratio.name):
            target = figure_node_id(figure.name)
            edges.append(GraphEdge(source=ratio.id, target=target, kind="uses"))
    return edges


def from_loan_request_edges(case_id: UUID, figures: list[FigureNode]) -> list[GraphEdge]:
    edges = []
    for figure in figures:
        if figure.name == LOAN_FIGURE:
            source = figure.id
            edges.append(
                GraphEdge(source=source, target=case_node_id(case_id), kind="from_loan_request")
            )
    return edges


# The graph of one case, from the Analysis that analyse_case returns.
def build_case_graph(case_id: UUID, analysis: Analysis) -> CaseGraph:
    case = CaseNode(id=case_node_id(case_id), kind="case", case_id=case_id)
    documents = make_document_nodes(analysis)
    pages = make_page_nodes(analysis, documents)
    figures = make_figure_nodes(analysis)
    ratios = make_ratio_nodes(analysis)

    # The nodes, kind by kind, in KIND_ORDER.
    nodes_by_kind = {
        "case": [case],
        "document": documents,
        "page": pages,
        "figure": figures,
        "ratio": ratios,
    }
    nodes = []
    for kind in KIND_ORDER:
        nodes.extend(nodes_by_kind[kind])

    # The edges, kind by kind, in EDGE_ORDER.
    edges_by_kind = {
        "has_document": has_document_edges(case_id, documents),
        "has_page": has_page_edges(pages),
        "found_on": found_on_edges(analysis, pages),
        "uses": uses_edges(analysis, ratios),
        "from_loan_request": from_loan_request_edges(case_id, figures),
    }
    edges = []
    for kind in EDGE_ORDER:
        edges.extend(edges_by_kind[kind])

    return CaseGraph(
        case_id=case_id,
        nodes=nodes,
        edges=edges,
        documents_processing=analysis.documents_processing,
        documents_failed=analysis.documents_failed,
    )
