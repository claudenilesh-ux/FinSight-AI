# The audit log of a case (spec 02b): one row per action, in the action's own session.
#
# record_event only adds the row; the route's own commit saves it together with the
# action. So an action that is refused writes no event, and a saved one always has one.
# The database refuses any UPDATE or DELETE of a saved event (a trigger, R4).
#
# Never put a question, a memo text or a comment in detail: only a file name, a ratio
# name with its outcome, an entered amount, an ask's status word, a reviewer's name, or the
# company name of a deleted case (without it nobody could tell which case it was).

from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from database.tables import AUDIT_ACTIONS, AuditEventRow

# There is no login, so every action is done by "analyst".
ACTOR = "analyst"
# The detail column holds at most 255 characters.
MOST_DETAIL_CHARACTERS = 255


# The detail cut to 255 characters, or None.
def short_detail(detail: str | None) -> str | None:
    if detail is None:
        return None
    return detail[:MOST_DETAIL_CHARACTERS]


# Adds one event to the session. The caller commits it with its own change.
def record_event(
    session: Session,
    case_id: UUID,
    action: str,
    subject_id: UUID | None = None,
    detail: str | None = None,
) -> AuditEventRow:
    # A wrong action word is a bug in our code: stop before the database does.
    if action not in AUDIT_ACTIONS:
        raise ValueError(f"Unknown audit action: {action}")
    event = AuditEventRow(
        id=uuid4(),
        case_id=case_id,
        actor=ACTOR,
        action=action,
        subject_id=subject_id,
        detail=short_detail(detail),
    )
    session.add(event)
    return event
