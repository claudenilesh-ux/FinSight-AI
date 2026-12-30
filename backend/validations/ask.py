# The shape of an ask request and of its answer (spec 06, Shared contract).
# The answer is sent as the data of the stream's last event, "answer".

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator

from validations.search import clean_question

AskRoute = Literal["documents", "ratio", "decision", "case"]
AskStatus = Literal["answered", "abstained", "unavailable"]
AskReason = Literal[
    "no_searchable_documents",
    "not_in_documents",
    "not_in_top_passages",
    "not_in_searched_documents",
    "not_found_by_keyword_search",
    "not_supported",
    "credit_decision",
    "no_ratio_value",
    "model_unavailable",
    "model_output_unusable",
    "case_not_found",
    "case_budget",
    "model_quota",
]
AskStage = Literal["routing", "searching", "answering"]


# The body of POST /cases/{case_id}/ask. An unknown field (such as "k") answers 422.
class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str

    # The same rules as the search question (clean_question), with the same messages.
    @field_validator("question")
    @classmethod
    def check_question(cls, question: str) -> str:
        return clean_question(question)


# One sentence of an answer and the numbers of the citations it rests on.
class AnswerSentenceOut(BaseModel):
    text: str
    citations: list[int]


# One source of an answer: a page of a document, a ratio of the engine, or the loan
# request saved on the case (spec 18; every other field is then empty).
# For a ratio, every document field is empty. For a ratio's figure page,
# section, chunk_id and text are empty.
class Citation(BaseModel):
    number: int
    kind: Literal["document", "ratio", "case"]
    ratio: str | None = None
    document_id: UUID | None = None
    filename: str | None = None
    page_number: int | None = None
    section: str | None = None
    chunk_id: UUID | None = None
    text: str | None = None


# The whole answer. Every field is always sent, also when it is empty.
class Answer(BaseModel):
    question: str
    # The question with its spelling repaired, when it was routed that way (spec 18).
    read_as: str | None = None
    route: AskRoute
    status: AskStatus
    reason: AskReason | None
    message: str | None
    sentences: list[AnswerSentenceOut]
    citations: list[Citation]
    retrieval_mode: Literal["hybrid", "keyword"] | None
    documents_searched: int | None
    documents_not_searchable: int | None
    sources_given: int
    model: str | None
    prompt_version: str | None
    attempts: int
    trace_id: str


# The data of a "status" event: what the ask is doing now.
class StatusEvent(BaseModel):
    stage: AskStage
