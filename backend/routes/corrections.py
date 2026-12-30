# The endpoints for figures entered by hand (spec 17): save one, or take it back.
# How a correction changes the results is in calculations/corrections.py.

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select

from ai.explanations import format_amount
from audit import record_event
from database.connection import DbSession
from database.tables import CaseRow, FigureCorrectionRow
from pdf.figures import FIGURES
from routes.common import reject_body
from validations.corrections import Correction, CorrectionIn

router = APIRouter()

# Only these can really be below zero: a loss, more debts than assets, or cash going out.
MAY_BE_NEGATIVE = ("net_profit", "total_equity", "operating_cash_flow")
NOT_NEGATIVE = "This figure cannot be below zero. Enter payments without a minus sign."


# Stops with 404 for a figure we do not read, such as the new loan's payments.
def check_figure_name(figure_name: str) -> None:
    if figure_name not in FIGURES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Figure not found")


# Lock the case until the commit, so two saves at the same time wait for each other.
def lock_case(session: DbSession, case_id: UUID) -> None:
    query = select(CaseRow.id).where(CaseRow.id == case_id).with_for_update()
    if session.scalar(query) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Case not found")


# Take back the correction that counts now. It stays in the table, with the time.
# Returns False when there is none.
def remove_active(session: DbSession, case_id: UUID, figure_name: str, now: datetime) -> bool:
    query = select(FigureCorrectionRow).where(
        FigureCorrectionRow.case_id == case_id,
        FigureCorrectionRow.figure_name == figure_name,
        FigureCorrectionRow.removed_at.is_(None),
    )
    active = session.scalar(query)
    if active is None:
        return False
    active.removed_at = now
    # Write it now: the database allows the new row only after the old one is removed.
    session.flush()
    return True


@router.put("/cases/{case_id}/corrections/{figure_name}", response_model=Correction)
def save_correction(
    case_id: UUID, figure_name: str, entered: CorrectionIn, session: DbSession
) -> Correction:
    """Enter one figure by hand. It replaces an earlier correction of the same figure."""
    check_figure_name(figure_name)
    lock_case(session, case_id)
    if entered.amount < 0 and figure_name not in MAY_BE_NEGATIVE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=NOT_NEGATIVE)

    now = datetime.now(UTC)
    remove_active(session, case_id, figure_name, now)
    row = FigureCorrectionRow(
        id=uuid4(),
        case_id=case_id,
        figure_name=figure_name,
        amount=entered.amount,
        currency=entered.currency,
        period_end=entered.period_end,
        reason=entered.reason,
        created_at=now,
    )
    session.add(row)
    # The history gets the amount but never the reason: it is free text.
    detail = f"{figure_name}: {entered.currency} {format_amount(entered.amount)}"
    record_event(session, case_id, "figure_corrected", subject_id=row.id, detail=detail)
    # Built before the commit: right after it, the case may be deleted (spec 19). Read back
    # first, so the amount has its two decimals (150.00).
    session.flush()
    session.refresh(row)
    answer = Correction.model_validate(row, from_attributes=True)
    session.commit()
    return answer


@router.delete(
    "/cases/{case_id}/corrections/{figure_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(reject_body)],
)
def remove_correction(case_id: UUID, figure_name: str, session: DbSession) -> None:
    """Use the figure from the documents again."""
    check_figure_name(figure_name)
    lock_case(session, case_id)
    if not remove_active(session, case_id, figure_name, datetime.now(UTC)):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Correction not found")
    record_event(session, case_id, "correction_removed", detail=figure_name)
    session.commit()
