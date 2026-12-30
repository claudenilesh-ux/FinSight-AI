# The shape of a credit memo: what a person sends to edit, approve or reject it,
# and what the API sends back (spec 07, Shared contract).
#
# A memo claim is a template with placeholders such as {ratio:debt_service_coverage}.
# Python fills the numbers in (agents/claims.py); these models only check the shape.

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

SectionName = Literal["overview", "ratios", "document_findings"]
MemoStatus = Literal["draft", "approved", "rejected"]
MemoActionName = Literal["edited", "approved", "rejected"]

# A sha256 in lower-case hex: the fingerprint of the memo's text (see Memo.rendered_hash).
RENDERED_HASH_PATTERN = r"^[0-9a-f]{64}$"


# ---------------------------------------------------------------------------
# Text that PostgreSQL can store (changed after the PR 9 review, 2026-12-22).
# A NUL character (U+0000) or a lone surrogate (U+D800 to U+DFFF, half of a pair that
# is missing its other half) cannot be saved in a text or JSONB column: the save fails
# with a 500. So every text a person or the model sends is checked here first, and
# refused with a plain 422 (or, for the agent, an argument problem the model can fix).
# ---------------------------------------------------------------------------


def is_lone_surrogate(character: str) -> bool:
    return "\ud800" <= character <= "\udfff"


def refuse_unstorable_text(text: str) -> str:
    for character in text:
        if character == "\x00":
            raise ValueError("The text must not contain a NUL character.")
        if is_lone_surrogate(character):
            raise ValueError("The text must not contain a lone surrogate character.")
    return text


# A str field that refuses NUL and lone surrogates. Use it for every text that is saved.
StorableText = Annotated[str, AfterValidator(refuse_unstorable_text)]


# ---------------------------------------------------------------------------
# Input: a citation is exactly one of three shapes. Each refuses unknown fields,
# so {"ratio": "x", "page": 1} matches none of them and answers 422.
# ---------------------------------------------------------------------------


# A page of one of the case's documents.
class DocumentCitationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    page: int = Field(ge=1)


# A ratio of the engine, by its name (for example "debt_service_coverage").
# Whether the name exists is checked by agents/claims.py, not here.
class RatioCitationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ratio: StorableText


# The case's own loan request (company name, amount, months).
class CaseCitationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case: Literal["loan_request"]


CitationIn = DocumentCitationIn | RatioCitationIn | CaseCitationIn


# One memo sentence as a template, with the sources it rests on.
# Counts and lengths are checked by agents/claims.py, so it can name every problem.
class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template: StorableText
    citations: list[CitationIn]


class SectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: SectionName
    claims: list[ClaimIn]


# The body of PUT /cases/{case_id}/memos/{memo_id}.
# version is the version the person edited, so a change made meanwhile is noticed (409).
class MemoEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reviewer: StorableText = Field(min_length=1, max_length=100)
    comment: StorableText | None = Field(default=None, max_length=1000)
    version: int = Field(ge=1)
    sections: list[SectionIn]


# The body of .../approve and .../reject.
# The comment is optional here; the reject route requires it (1 to 1,000 characters).
# rendered_hash is the Memo.rendered_hash the person last read. The approve route
# requires it and answers 409 when the text changed since (changed after the PR 9
# review, 2026-12-22); it is checked there, after the 404 and the other 409s.
class MemoDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reviewer: StorableText = Field(min_length=1, max_length=100)
    comment: StorableText | None = Field(default=None, max_length=1000)
    version: int = Field(ge=1)
    rendered_hash: str | None = Field(default=None, pattern=RENDERED_HASH_PATTERN)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


# One source of the memo. Citations are numbered per memo from 1.
# label: "Ratio: debt service coverage", "Case: loan request" or "<filename>, page <n>".
# Only the fields of the citation's kind are filled; the others are empty.
class CitationOut(BaseModel):
    number: int
    # "figure": a figure the analyst entered by hand. Python adds it (spec 17).
    kind: Literal["document", "ratio", "case", "figure"]
    label: str
    document_id: UUID | None = None
    filename: str | None = None
    page: int | None = None
    ratio: str | None = None


# One memo sentence: its template, the text Python rendered from it,
# and the numbers of its citations in the memo's citation list.
class ClaimOut(BaseModel):
    template: str
    text: str
    citations: list[int]


# title: "Overview", "Ratios against sample limits" or "From the documents".
class SectionOut(BaseModel):
    section: str
    title: str
    claims: list[ClaimOut]


# One row of the memo's history: an edit, the approval or the rejection.
class MemoAction(BaseModel):
    action: MemoActionName
    reviewer: str
    comment: str | None
    memo_version: int
    created_at: datetime


class Memo(BaseModel):
    id: UUID
    case_id: UUID
    run_id: UUID
    status: MemoStatus
    version: int
    sections: list[SectionOut]
    citations: list[CitationOut]
    # Python sentences about the analysis (documents still being read, failed, warnings).
    notes: list[str]
    # The person-check's problems on the current content; empty for an approved memo.
    problems: list[str]
    can_approve: bool
    # sha256 of the rendered sections, citations and notes (sorted-key JSON). Send it
    # back to approve: it proves the reviewer read the text that is frozen.
    rendered_hash: str
    # From the latest "approved" or "rejected" history row; empty while a draft.
    decided_by: str | None
    decision_comment: str | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # Empty in the list of memos; filled in the detail.
    history: list[MemoAction]
