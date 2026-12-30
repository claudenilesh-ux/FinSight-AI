# The two questions the knowledge graph answers (spec 13b, R5 and R6).
# Both only follow the graph's edges; no model and no database is involved.
#
#   ratio_sources     ratio -> figures -> pages -> documents
#                     "Where does the current ratio come from?"
#   document_ratios   document -> pages -> figures -> ratios
#                     "Which ratios use a figure taken from this file?"

from uuid import UUID

from graph.build import document_node_id, ratio_node_id
from validations.graph import (
    CaseGraph,
    DocumentNode,
    DocumentRatios,
    FigureNode,
    PageNode,
    RatioNode,
    RatioSources,
    SourceDocument,
    SourceFigure,
)


# Raised when the graph has no ratio of this name.
class UnknownRatio(Exception):
    pass


# Raised when the graph has no node for this document.
class UnknownDocument(Exception):
    pass


# Every node of the graph by its id.
def nodes_by_id(graph: CaseGraph) -> dict:
    found = {}
    for node in graph.nodes:
        found[node.id] = node
    return found


# The nodes of one kind, in graph order.
def nodes_of_kind(graph: CaseGraph, kind: str) -> list:
    found = []
    for node in graph.nodes:
        if node.kind == kind:
            found.append(node)
    return found


# The targets of the edges of one kind that start at this node, in edge order.
def targets_of(graph: CaseGraph, source_id: str, edge_kind: str) -> list[str]:
    targets = []
    for edge in graph.edges:
        if edge.kind == edge_kind and edge.source == source_id:
            targets.append(edge.target)
    return targets


# The page a figure was taken from, or None (missing, unclear, entered by hand, or the new loan).
def page_of_figure(graph: CaseGraph, figure: FigureNode, nodes: dict) -> PageNode | None:
    page_ids = targets_of(graph, figure.id, "found_on")
    if len(page_ids) == 0:
        return None
    return nodes[page_ids[0]]


def source_figure(figure: FigureNode, page: PageNode | None) -> SourceFigure:
    filename = None
    page_number = None
    if page is not None:
        filename = page.filename
        page_number = page.page_number
    return SourceFigure(
        name=figure.name,
        status=figure.status,
        amount=figure.amount,
        currency=figure.currency,
        filename=filename,
        page_number=page_number,
        entered_by_analyst=figure.entered_by_analyst,
    )


# Where a ratio comes from: its figures in its rule's "needs" order, the documents behind
# them (in document order) and the names of the figures that were not found.
def ratio_sources(graph: CaseGraph, ratio_name: str) -> RatioSources:
    nodes = nodes_by_id(graph)
    ratio_id = ratio_node_id(ratio_name)
    if ratio_id not in nodes:
        raise UnknownRatio(ratio_name)
    ratio = nodes[ratio_id]

    figures = []
    missing = []
    used_document_ids = set()
    # The "uses" edges were built in the rule's "needs" order.
    for figure_id in targets_of(graph, ratio_id, "uses"):
        figure = nodes[figure_id]
        page = page_of_figure(graph, figure, nodes)
        figures.append(source_figure(figure, page))
        if figure.status != "found":
            missing.append(figure.name)
        if page is not None:
            used_document_ids.add(page.document_id)

    # Each document once, in the graph's document order (upload order).
    documents = []
    for document in nodes_of_kind(graph, "document"):
        if document.document_id in used_document_ids:
            documents.append(
                SourceDocument(document_id=document.document_id, filename=document.filename)
            )

    return RatioSources(
        ratio=ratio,
        figures=figures,
        documents=documents,
        missing=missing,
        documents_processing=graph.documents_processing,
        documents_failed=graph.documents_failed,
    )


# The ratios that use a figure taken from this document: its figures in figure order, and
# the ratios that use at least one of them in RATIOS order.
def document_ratios(graph: CaseGraph, document_id: UUID) -> DocumentRatios:
    nodes = nodes_by_id(graph)
    document_id_in_graph = document_node_id(document_id)
    if document_id_in_graph not in nodes:
        raise UnknownDocument(str(document_id))
    document: DocumentNode = nodes[document_id_in_graph]

    # Step 1: the document's pages.
    page_ids = set(targets_of(graph, document_id_in_graph, "has_page"))

    # Step 2: the figures found on those pages, in figure order.
    figures = []
    figure_ids = set()
    for figure in nodes_of_kind(graph, "figure"):
        for page_id in targets_of(graph, figure.id, "found_on"):
            if page_id in page_ids:
                figures.append(figure)
                figure_ids.add(figure.id)
                break

    # Step 3: the ratios that use one of these figures, in RATIOS order.
    ratios: list[RatioNode] = []
    for ratio in nodes_of_kind(graph, "ratio"):
        for figure_id in targets_of(graph, ratio.id, "uses"):
            if figure_id in figure_ids:
                ratios.append(ratio)
                break

    return DocumentRatios(
        document=document,
        figures=figures,
        ratios=ratios,
        documents_processing=graph.documents_processing,
        documents_failed=graph.documents_failed,
    )
