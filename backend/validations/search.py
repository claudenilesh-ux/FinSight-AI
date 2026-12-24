# The rules for a search request and the shape of its answer (spec 05, R17).

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

MOST_QUESTION_CHARACTERS = 500
NEEDS_LETTER_OR_DIGIT = "The question must contain a letter or a digit."
HAS_NUL_CHARACTER = "The question must not contain a NUL character."
QUESTION_TOO_LONG = f"The question can have at most {MOST_QUESTION_CHARACTERS} characters."

# The three ways to search: both halves merged, or one half alone (for comparison).
SearchMode = Literal["hybrid", "vector", "keyword"]

# The reranker setting that ordered the results (spec 06b, R6).
RerankerName = Literal["none", "lexical", "cross_encoder"]

# Why a document of the case was not searched. The search checks them in this order.
NotSearchableReason = Literal[
    "not_read", "index_failed", "not_indexed_yet", "other_company", "needs_checking"
]


# The rules for a question, shared by search and ask (spec 06, R1), so the two never disagree.
# The question is stripped, must hold a letter or a digit, and is at most 500 long.
# A NUL character is refused: PostgreSQL text cannot hold it, so the query would fail.
# Returns the stripped question; raises ValueError with the message the client sees.
def clean_question(question: str) -> str:
    if "\x00" in question:
        raise ValueError(HAS_NUL_CHARACTER)
    question = question.strip()
    if len(question) > MOST_QUESTION_CHARACTERS:
        raise ValueError(QUESTION_TOO_LONG)
    has_letter_or_digit = False
    for character in question:
        if character.isalnum():
            has_letter_or_digit = True
            break
    if not has_letter_or_digit:
        raise ValueError(NEEDS_LETTER_OR_DIGIT)
    return question


# The query parameters of GET /cases/{case_id}/search.
# extra="forbid" answers 422 for an unknown parameter, for example ?top=3.
class SearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    q: str
    k: int = Field(default=5, ge=1, le=20)
    mode: SearchMode = "hybrid"

    @field_validator("q")
    @classmethod
    def check_question(cls, question: str) -> str:
        return clean_question(question)


# A document of the case that was not searched, and why.
class NotSearchable(BaseModel):
    document_id: UUID
    filename: str
    reason: NotSearchableReason


# One chunk found by the search, with its place (file, page, section) for a citation.
# A rank or score is empty when the chunk is not in that half's list.
class SearchResult(BaseModel):
    chunk_id: UUID
    document_id: UUID
    filename: str
    page_number: int
    section: str | None
    chunk_index: int
    text: str
    rrf_score: float
    keyword_rank: int | None
    keyword_score: float | None
    vector_rank: int | None
    vector_score: float | None
    # The reranker's score (spec 06b), rounded to 6 decimals; empty when the result was
    # not reranked (no reranker, a failed reranker, or past RERANK_CANDIDATES).
    rerank_score: float | None = None


# The whole answer of a search.
class SearchAnswer(BaseModel):
    question: str
    mode: SearchMode
    k: int
    embedding_model: str
    reranker: RerankerName = "none"
    # True when the reranker failed and the results keep the hybrid search's order.
    reranker_failed: bool = False
    documents_searched: int
    documents_not_searchable: int
    not_searchable: list[NotSearchable]
    results: list[SearchResult]
