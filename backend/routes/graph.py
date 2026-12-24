# The endpoints for the knowledge graph of a case (spec 13b, R7).
# Each one runs the engine's analysis, builds the graph from it in Python and answers
# from the graph. No model is asked, so every amount is the engine's (hard rule 2).

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status

from calculations.ratio_rules import RATIOS
from database.connection import DbSession
from graph.build import build_case_graph
from graph.queries import UnknownDocument, document_ratios, ratio_sources
from routes.cases import analyse_case, list_case_documents
from routes.common import reject_body
from validations.graph import CaseGraph, DocumentRatios, RatioSources

# A router is a group of endpoints. main.py adds it to the app.
router = APIRouter()


# Build the graph of one case. analyse_case answers 404 "Case not found" for an unknown case.
def case_graph(case_id: UUID, session: DbSession) -> CaseGraph:
    analysis = analyse_case(case_id, session)
    return build_case_graph(case_id, analysis)


def is_known_ratio(ratio_name: str) -> bool:
    for rule in RATIOS:
        if rule.name == ratio_name:
            return True
    return False


# True when the document belongs to this case, whatever its status.
def is_document_of_case(session: DbSession, case_id: UUID, document_id: UUID) -> bool:
    for document in list_case_documents(session, case_id):
        if document.id == document_id:
            return True
    return False


# The whole graph of a case. It takes no body; query parameters are ignored.
@router.get(
    "/cases/{case_id}/graph",
    response_model=CaseGraph,
    dependencies=[Depends(reject_body)],
)
def get_case_graph(case_id: UUID, session: DbSession) -> CaseGraph:
    """The case's nodes (case, documents, pages, figures, ratios) and the edges between them."""
    return case_graph(case_id, session)


# "Where does this ratio come from?"
@router.get(
    "/cases/{case_id}/graph/ratios/{ratio_name}/sources",
    response_model=RatioSources,
    dependencies=[Depends(reject_body)],
)
def get_ratio_sources(case_id: UUID, ratio_name: str, session: DbSession) -> RatioSources:
    """The ratio's figures with amount, file and page, its documents, and what is missing."""
    # Step 1: the graph. This stops with a 404 error if the case does not exist.
    graph = case_graph(case_id, session)

    # Step 2: only the ratios the engine knows.
    if not is_known_ratio(ratio_name):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ratio not found")
    return ratio_sources(graph, ratio_name)


# "Which ratios use a figure taken from this file?"
@router.get(
    "/cases/{case_id}/graph/documents/{document_id}/ratios",
    response_model=DocumentRatios,
    dependencies=[Depends(reject_body)],
)
def get_document_ratios(case_id: UUID, document_id: UUID, session: DbSession) -> DocumentRatios:
    """The document's figures and the ratios that use at least one of them."""
    # Step 1: the graph. This stops with a 404 error if the case does not exist.
    graph = case_graph(case_id, session)

    # Step 2: answer from the graph when the document is in it.
    try:
        return document_ratios(graph, document_id)
    except UnknownDocument:
        pass

    # Step 3: a document of this case that is not read yet, failed, or has no saved pages
    # is 409. Any other id, also another case's document, is 404 (the same answer as one
    # that does not exist, so nothing about other cases leaks).
    if is_document_of_case(session, case_id, document_id):
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Document not in the graph")
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Document not found")
