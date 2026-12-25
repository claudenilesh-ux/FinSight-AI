# The endpoint for trends: how each figure moved over the years (spec 13a).

from uuid import UUID

from fastapi import APIRouter, Depends

from calculations.trends import case_trends
from database.connection import DbSession
from routes.cases import get_case, list_case_documents, usable_case_pages
from routes.common import reject_body
from validations.trends import CaseTrends

# A router is a group of endpoints. main.py adds it to the app.
router = APIRouter()


# Return the trends of one case. It takes no body; query parameters are ignored.
@router.get(
    "/cases/{case_id}/trends",
    response_model=CaseTrends,
    dependencies=[Depends(reject_body)],
)
def get_case_trends(case_id: UUID, session: DbSession) -> CaseTrends:
    """Each figure's amount in every year the statements show, with the change."""
    # Step 1: get the case. This stops with a 404 error if it does not exist.
    case = get_case(case_id, session)

    # Step 2: the usable pages of this case only, as for the analysis.
    case_pages = usable_case_pages(session, case, list_case_documents(session, case_id))

    # Step 3: read every year of every figure. Python does all the maths.
    result = case_trends(case_pages.pages)
    return CaseTrends(
        figures=result.figures,
        skipped_figures=result.skipped_figures,
        documents_processing=case_pages.documents_processing,
        documents_failed=case_pages.documents_failed,
    )
