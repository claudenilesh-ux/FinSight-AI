# The endpoint that reads the audit log of one case (spec 02b, R5).
# The events are written by the routes that change a case (see audit.py).

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select

from database.connection import DbSession
from database.tables import AuditEventRow
from routes.cases import get_case
from routes.common import reject_body
from validations.audit import AuditEvent

router = APIRouter()


def event_out(row: AuditEventRow) -> AuditEvent:
    return AuditEvent(
        id=row.id,
        seq=row.seq,
        happened_at=row.happened_at,
        actor=row.actor,
        action=row.action,
        subject_id=row.subject_id,
        detail=row.detail,
    )


# The events of one case, newest first, at most 100 at a time.
@router.get(
    "/cases/{case_id}/audit-events",
    response_model=list[AuditEvent],
    dependencies=[Depends(reject_body)],
)
def list_audit_events(
    case_id: UUID,
    session: DbSession,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=100_000),
) -> list[AuditEvent]:
    # 404 for an unknown case, so the events of a deleted case stay hidden.
    get_case(case_id, session)
    # seq, not the time or the id, gives the order: it only ever counts up.
    query = (
        select(AuditEventRow)
        .where(AuditEventRow.case_id == case_id)
        .order_by(AuditEventRow.seq.desc())
        .offset(offset)
        .limit(limit)
    )
    events = []
    for row in session.scalars(query):
        events.append(event_out(row))
    return events
