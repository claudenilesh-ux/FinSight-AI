# The endpoints of the credit memo: read it, edit it, approve it or reject it
# (spec 07, R16).
#
# A memo is a list of claims written as templates ("Debt service coverage is
# {ratio:debt_service_coverage}."). Python fills the numbers in from the engine every time
# the memo is read (agents/claims.py), so a draft always shows the current values.
# Approving freezes the rendered text: an approved memo never changes again.
#
# Approving the memo makes its text final. It is NOT a credit decision: FinSight never
# approves or rejects credit (hard rule 6).

import hashlib
import json
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from agents.claims import (
    SECTION_TITLES,
    SECTIONS,
    Facts,
    check_section,
    no_risks_not_allowed,
    render_memo,
    says_no_risks,
)
from audit import record_event
from calculations.corrections import entered_sentence
from database.connection import DbSession
from database.tables import CaseRow, MemoApprovalRow, MemoRow, PageRow
from rag.ratio_answers import failed_sentence, processing_sentence, warnings_sentence
from rag.search import searchable_documents
from routes.cases import analyse_case, get_case
from validations.memos import (
    CitationOut,
    Memo,
    MemoAction,
    MemoDecision,
    MemoEdit,
    SectionIn,
    SectionOut,
)
from validations.results import Analysis

router = APIRouter(prefix="/cases/{case_id}/memos")

MEMO_NOT_FOUND = "Memo not found"
CHANGED_BY_SOMEONE_ELSE = "The memo was changed by someone else. Reload it."
CHECKS_FAILED = "The memo did not pass the checks."
EACH_SECTION_ONCE = (
    "The memo needs the sections overview, ratios and document_findings, each exactly once."
)
COMMENT_NEEDED = "A comment is needed to reject a memo."
# Approval freezes only the text the reviewer read (changed after the PR 9 review,
# 2026-12-22): the request names that text by its rendered_hash.
HASH_NEEDED = "The memo's rendered_hash is needed to approve it."
VALUES_CHANGED = "The memo's values changed since you opened it. Read it again before approving."


# ---------- What the checks and the rendering know ----------


# Every page a person may cite: each page of a document the case's search may read,
# plus the pages the analysis's figures come from. Page -> text.
def pages_a_person_may_cite(session: DbSession, case: CaseRow, analysis: Analysis) -> dict:
    # searchable_documents gives (searchable ids, the others with their reasons).
    searchable = searchable_documents(session, case)[0]
    document_ids = list(searchable)
    for figure in analysis.figures:
        if figure.document_id is not None and figure.document_id not in document_ids:
            document_ids.append(figure.document_id)

    texts = {}
    if len(document_ids) == 0:
        return texts
    query = select(PageRow.document_id, PageRow.page_number, PageRow.text).where(
        PageRow.document_id.in_(document_ids)
    )
    for document_id, page_number, text in session.execute(query):
        texts[(document_id, page_number)] = text

    allowed = {}
    for place, text in texts.items():
        if place[0] in searchable:
            allowed[place] = text
    # A figure's page counts even when its document is not searchable.
    for figure in analysis.figures:
        if figure.document_id is None or figure.page_number is None:
            continue
        place = (figure.document_id, figure.page_number)
        if place in texts:
            allowed[place] = texts[place]
    return allowed


# The facts of a person's check: the current analysis and every page of the case.
def facts_for_person(session: DbSession, case: CaseRow) -> Facts:
    analysis = analyse_case(case.id, session)
    # loan_months stays None for a case without a term: {case:loan_months} then has no
    # value and is a problem, never "0 months" (hard rule 2).
    return Facts(
        analysis=analysis,
        company_name=case.company_name,
        currency=case.currency,
        requested_amount=case.requested_amount,
        loan_months=case.loan_months,
        allowed_pages=pages_a_person_may_cite(session, case, analysis),
    )


# Python sentences about the analysis, the same as answers to questions (spec 06).
def notes_for(analysis: Analysis) -> list[str]:
    notes = []
    if analysis.documents_processing > 0:
        notes.append(processing_sentence(analysis.documents_processing))
    if analysis.documents_failed > 0:
        notes.append(failed_sentence(analysis.documents_failed))
    entered = entered_sentence(analysis.figures)
    if entered is not None:
        notes.append(entered)
    if len(analysis.warnings) > 0:
        notes.append(warnings_sentence(len(analysis.warnings)))
    return notes


# "claim 1 has a digit; ..." becomes "Ratios against sample limits: claim 1 has a digit; ...".
# A problem that already starts with the title ("Overview needs 1 to 4 claims") stays.
def with_title(title: str, problem: str) -> str:
    if problem.startswith(title):
        return problem
    return f"{title}: {problem}"


# The person-check of R10 on every section, each problem named with its section title.
def person_problems(sections: list, facts: Facts) -> list[str]:
    problems = []
    for item in sections:
        section = SectionIn.model_validate(item)
        title = SECTION_TITLES[section.section]
        for problem in check_section(section.section, section.claims, facts, "person"):
            problems.append(with_title(title, problem))
    return problems


# A person may keep the review's "no risks" claim exactly as it is, but not write it or
# change its pages: it says what the risk analyst did.
#   before    the memo's sections as saved
#   sections  the edited sections
def new_no_risks_problems(before: list, sections: list[SectionIn]) -> list[str]:
    for section in sections:
        if not says_no_risks(section.section, section.claims):
            continue
        if section.model_dump(mode="json") not in before:
            return [with_title(SECTION_TITLES[section.section], no_risks_not_allowed(1))]
    return []


# ---------- Building the answer ----------


def history_of(memo: MemoRow) -> list[MemoAction]:
    history = []
    for row in memo.approvals:
        history.append(
            MemoAction(
                action=row.action,
                reviewer=row.reviewer,
                comment=row.comment,
                memo_version=row.memo_version,
                created_at=row.created_at,
            )
        )
    return history


# The latest "approved" or "rejected" row. Edits never count.
def decision_row(memo: MemoRow) -> MemoApprovalRow | None:
    found = None
    for row in memo.approvals:
        if row.action == "approved" or row.action == "rejected":
            found = row
    return found


# The memo's text as it is frozen at approval: the rendered sections, the citations and
# the notes, as plain JSON values.
def rendered_text(sections: list[SectionOut], citations: list[CitationOut], notes: list[str]) -> dict:
    frozen_sections = []
    for section in sections:
        frozen_sections.append(section.model_dump(mode="json"))
    frozen_citations = []
    for citation in citations:
        frozen_citations.append(citation.model_dump(mode="json"))
    return {"sections": frozen_sections, "citations": frozen_citations, "notes": list(notes)}


# A fingerprint of that text: sha256 of its JSON with sorted keys, so the same text
# always gives the same hash. If a value, a file name or a note changes, the hash changes.
def hash_of(text: dict) -> str:
    stable_json = json.dumps(text, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(stable_json.encode("utf-8")).hexdigest()


# The text of a draft or rejected memo as it reads now, with the current analysis.
def current_text(memo: MemoRow, facts: Facts) -> dict:
    sections, citations = render_memo(memo.sections, facts)
    return rendered_text(sections, citations, notes_for(facts.analysis))


# A draft or rejected memo is rendered with the current analysis; an approved one gives
# back the text frozen at approval.
def memo_out(memo: MemoRow, facts: Facts, with_history: bool) -> Memo:
    if memo.status == "approved":
        text = memo.approved_sections
        problems = []
    else:
        text = current_text(memo, facts)
        problems = person_problems(memo.sections, facts)
    sections = []
    for item in text["sections"]:
        sections.append(SectionOut.model_validate(item))
    citations = []
    for item in text["citations"]:
        citations.append(CitationOut.model_validate(item))
    notes = list(text["notes"])

    decided_by = None
    decision_comment = None
    row = decision_row(memo)
    if row is not None:
        decided_by = row.reviewer
        decision_comment = row.comment

    history = []
    if with_history:
        history = history_of(memo)

    return Memo(
        id=memo.id,
        case_id=memo.case_id,
        run_id=memo.run_id,
        status=memo.status,
        version=memo.version,
        sections=sections,
        citations=citations,
        notes=notes,
        problems=problems,
        can_approve=memo.status == "draft" and len(problems) == 0,
        rendered_hash=hash_of(text),
        decided_by=decided_by,
        decision_comment=decision_comment,
        decided_at=memo.decided_at,
        created_at=memo.created_at,
        updated_at=memo.updated_at,
        history=history,
    )


# ---------- Finding and guarding a memo ----------


# The memo of this case, or 404. A memo of another case answers exactly like an unknown
# id. lock=True locks its row until the request ends, so two writes at the same moment
# go one after the other: the second then sees the first one's change (409).
def find_memo(session: DbSession, case_id: UUID, memo_id: UUID, lock: bool = False) -> MemoRow:
    query = select(MemoRow).where(MemoRow.id == memo_id, MemoRow.case_id == case_id)
    if lock:
        query = query.with_for_update()
    memo = session.scalar(query)
    if memo is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=MEMO_NOT_FOUND)
    return memo


# Only a draft of the version the person saw may change.
def check_can_change(memo: MemoRow, version: int) -> None:
    if memo.status != "draft":
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"This memo is final ({memo.status})."
        )
    if memo.version != version:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=CHANGED_BY_SOMEONE_ELSE)


def checks_failed(status_code: int, problems: list[str]) -> HTTPException:
    return HTTPException(status_code, detail={"message": CHECKS_FAILED, "problems": problems})


# The edited sections in the fixed order, or 422 when one is missing or named twice.
def sections_in_order(sections: list[SectionIn]) -> list[SectionIn]:
    ordered = []
    for name in SECTIONS:
        found = []
        for section in sections:
            if section.section == name:
                found.append(section)
        if len(found) != 1:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=EACH_SECTION_ONCE)
        ordered.append(found[0])
    return ordered


def add_action(session: DbSession, memo: MemoRow, action: str, reviewer: str, comment, before=None):
    session.add(
        MemoApprovalRow(
            memo_id=memo.id,
            action=action,
            reviewer=reviewer,
            comment=comment,
            memo_version=memo.version,
            sections_before=before,
        )
    )


# ---------- Reading ----------


@router.get("", response_model=list[Memo])
def list_memos(case_id: UUID, session: DbSession) -> list[Memo]:
    case = get_case(case_id, session)
    query = (
        select(MemoRow)
        .where(MemoRow.case_id == case_id)
        .order_by(MemoRow.created_at.desc(), MemoRow.id)
    )
    memos = list(session.scalars(query))
    if len(memos) == 0:
        return []
    facts = facts_for_person(session, case)
    answers = []
    for memo in memos:
        answers.append(memo_out(memo, facts, with_history=False))
    return answers


@router.get("/{memo_id}", response_model=Memo)
def get_memo(case_id: UUID, memo_id: UUID, session: DbSession) -> Memo:
    case = get_case(case_id, session)
    memo = find_memo(session, case_id, memo_id)
    return memo_out(memo, facts_for_person(session, case), with_history=True)


# ---------- Edit, approve, reject ----------


@router.put("/{memo_id}", response_model=Memo)
def edit_memo(case_id: UUID, memo_id: UUID, edit: MemoEdit, session: DbSession) -> Memo:
    case = get_case(case_id, session)
    memo = find_memo(session, case_id, memo_id, lock=True)
    check_can_change(memo, edit.version)
    sections = sections_in_order(edit.sections)

    # The same checks as the agent's drafts, as a person (R10). Nothing is saved on a problem.
    facts = facts_for_person(session, case)
    problems = person_problems(sections, facts)
    problems = problems + new_no_risks_problems(memo.sections, sections)
    if len(problems) > 0:
        raise checks_failed(status.HTTP_422_UNPROCESSABLE_CONTENT, problems)

    before = memo.sections
    saved = []
    for section in sections:
        saved.append(section.model_dump(mode="json"))
    memo.sections = saved
    memo.version = memo.version + 1
    add_action(session, memo, "edited", edit.reviewer, edit.comment, before=before)
    record_event(session, case_id, "memo_edited", subject_id=memo.id)
    session.commit()
    return memo_out(memo, facts, with_history=True)


@router.post("/{memo_id}/approve", response_model=Memo)
def approve_memo(case_id: UUID, memo_id: UUID, decision: MemoDecision, session: DbSession) -> Memo:
    case = get_case(case_id, session)
    memo = find_memo(session, case_id, memo_id, lock=True)
    check_can_change(memo, decision.version)

    # The text as it reads now must be the text the reviewer read: same hash. A draft is
    # rendered with the current analysis, so a new or deleted document can change it.
    # (Checked after the 404 and the 409s above, so those answers stay the same.)
    if decision.rendered_hash is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=HASH_NEEDED)
    facts = facts_for_person(session, case)
    text = current_text(memo, facts)
    if hash_of(text) != decision.rendered_hash:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=VALUES_CHANGED)

    # The checks run again on the current analysis: a memo with problems stays a draft.
    problems = person_problems(memo.sections, facts)
    if len(problems) > 0:
        raise checks_failed(status.HTTP_409_CONFLICT, problems)

    # Freeze exactly that text, so a later change of the documents never changes it.
    memo.approved_sections = text
    memo.status = "approved"
    memo.decided_at = func.now()
    add_action(session, memo, "approved", decision.reviewer, decision.comment)
    # The reviewer's name as saved in memo_approvals; record_event cuts it to 255.
    record_event(session, case_id, "memo_approved", subject_id=memo.id, detail=decision.reviewer)
    session.commit()
    return memo_out(memo, facts, with_history=True)


@router.post("/{memo_id}/reject", response_model=Memo)
def reject_memo(case_id: UUID, memo_id: UUID, decision: MemoDecision, session: DbSession) -> Memo:
    # The comment is optional in MemoDecision (approve shares it) but required here.
    # Spaces are already stripped, so "   " arrives as "".
    if decision.comment is None or decision.comment == "":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=COMMENT_NEEDED)
    case = get_case(case_id, session)
    memo = find_memo(session, case_id, memo_id, lock=True)
    check_can_change(memo, decision.version)

    memo.status = "rejected"
    memo.decided_at = func.now()
    add_action(session, memo, "rejected", decision.reviewer, decision.comment)
    record_event(session, case_id, "memo_rejected", subject_id=memo.id, detail=decision.reviewer)
    session.commit()
    return memo_out(memo, facts_for_person(session, case), with_history=True)
