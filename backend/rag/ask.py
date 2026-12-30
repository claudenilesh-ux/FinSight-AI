# Answers one question about one case, as a stream of events (spec 06, R2).
#
# How to read this file: start at ask_events() at the bottom.
#
#   1. route the question (routing.py): decision, ratio, case or documents
#   2. decision: a fixed refusal, no search and no model (a person decides)
#      ratio:    the engine's value and limit, in sentences built by Python
#      case:     the loan request saved on the case, in sentences built by Python
#      documents: search the case, then the model answers and Python checks it
#   3. send "status" events on the way and exactly one "answer" event at the end
#
# Database sessions are short: one for the search or the analysis, closed before the
# model is called, so no pooled connection waits on a slow model.

import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID

from fastapi import HTTPException, status
from fastapi.sse import ServerSentEvent
from sqlalchemy.orm import Session

from ai.gateway import (
    ANSWER_CHECK_FAILED,
    CaseBudgetExceededError,
    ModelOutputError,
    ModelQuotaUsedUpError,
    ModelUnavailableError,
)
from ai.prompts import load_prompt
from ai.providers import Embedder, Provider
from audit import record_event
from database.connection import DATABASE_DOWN, DATABASE_DOWN_ERRORS, engine
from database.tables import CaseRow
from rag.answers import ASK_SOURCES, PROMPT_NAME, answer_from_documents, answer_parts
from rag.case_answers import case_answer
from rag.ratio_answers import failed_sentence, processing_sentence, ratio_answer
from rag.routing import Route, route_question
from rag.search import search_case
from routes.cases import analyse_case
from validations.ask import Answer
from validations.search import SearchAnswer

logger = logging.getLogger("ai.ask")

# The documented bound of one ask, in seconds (R15): the question embedding (15 s)
# plus one generate() call (60 s) plus database time.
ASK_MOST_SECONDS = 80

# The fixed message of each reason (R18). Only "answered" has no message.
# "not_in_searched_documents" and "not_found_by_keyword_search" build their message with
# a count, and "no_ratio_value" adds sentences for documents still being read or failed.
NO_SEARCHABLE_DOCUMENTS = (
    "No document of this case can be searched yet. Upload statements and wait until they "
    "are indexed."
)
NOT_IN_DOCUMENTS = "The documents of this case do not answer this question."
# The model read only the top passages of the search (ASK_SOURCES), so it cannot say the
# whole case has no answer (final PR 8 review, 2026-12-22).
NOT_IN_TOP_PASSAGES = (
    "The most relevant passages found do not answer this question. Try asking with other "
    "words."
)
NOT_SUPPORTED = (
    "An answer was drafted but it could not be matched to the documents, so it is not shown."
)
CREDIT_DECISION = (
    "FinSight does not approve or reject credit. A person decides, using the results and the "
    "documents."
)
NO_RATIO_VALUE = (
    "The engine could not calculate this ratio from the case's documents. The results table "
    "shows what is missing."
)
MODEL_UNAVAILABLE = "Answers are not available right now: the language model could not be reached."
MODEL_OUTPUT_UNUSABLE = (
    "Answers are not available right now: the language model did not give a usable answer."
)
CASE_NOT_FOUND = (
    "This case no longer exists. It may have been deleted while the question was being "
    "answered."
)
# Spec 11b: the case has used its daily token budget.
CASE_BUDGET = "This case has used its daily model budget. Try again tomorrow."
# The model's provider has used up its daily quota (Gemini's free tier).
MODEL_QUOTA = (
    "Answers are not available right now: the language model's daily quota is used up. "
    "Try again tomorrow."
)
MESSAGES = {
    "no_searchable_documents": NO_SEARCHABLE_DOCUMENTS,
    "not_in_documents": NOT_IN_DOCUMENTS,
    "not_in_top_passages": NOT_IN_TOP_PASSAGES,
    "not_supported": NOT_SUPPORTED,
    "credit_decision": CREDIT_DECISION,
    "no_ratio_value": NO_RATIO_VALUE,
    "model_unavailable": MODEL_UNAVAILABLE,
    "model_output_unusable": MODEL_OUTPUT_UNUSABLE,
    "case_not_found": CASE_NOT_FOUND,
    "case_budget": CASE_BUDGET,
    "model_quota": MODEL_QUOTA,
}


# The sentence that names the documents of the case that were not searched.
def not_searched_sentence(count: int) -> str:
    if count == 1:
        return "1 document of this case was not searched; the documents panel shows why."
    return f"{count} documents of this case were not searched; the documents panel shows why."


# The message of "not_in_searched_documents" (changed after the PR 8 review, 2026-12-22):
# the searched documents do not answer, but some documents of the case were not searched
# (still being read or indexed, failed, or need checking), so the answer may be there.
def not_searched_message(count: int) -> str:
    first = "The searched documents do not answer this question."
    return f"{first} {not_searched_sentence(count)}"


# The message of "not_found_by_keyword_search" (second PR 8 review, 2026-12-22): meaning
# search was down, so only keyword search ran, and a question worded differently from the
# documents may have been missed. Names the documents not searched, if any.
KEYWORD_ONLY = (
    "Only keyword search was used, because meaning search is not available right now, and "
    "it found no answer. The documents may still answer this question; try again later."
)


def keyword_only_message(count: int) -> str:
    if count == 0:
        return KEYWORD_ONLY
    return f"{KEYWORD_ONLY} {not_searched_sentence(count)}"


# The message of "no_ratio_value": the fixed text, then one sentence each when documents
# are still being read or could not be read (second PR 8 review, 2026-12-22), because the
# missing figures may be in them.
def no_ratio_value_message(documents_processing: int, documents_failed: int) -> str:
    message = NO_RATIO_VALUE
    if documents_processing > 0:
        message = f"{message} {processing_sentence(documents_processing)}"
    if documents_failed > 0:
        message = f"{message} {failed_sentence(documents_failed)}"
    return message


# The reason when the searched documents do not answer: "not_found_by_keyword_search"
# when only keyword search ran, "not_in_searched_documents" when some documents of the
# case were not searched. Else, when every document was searched: "not_in_documents" when
# the search found nothing, and "not_in_top_passages" when the model read the top
# passages and found no answer there (final PR 8 review, 2026-12-22).
def not_answered_reason(
    documents_not_searchable: int, retrieval_mode: str, model_read_passages: bool
) -> str:
    if retrieval_mode == "keyword":
        return "not_found_by_keyword_search"
    if documents_not_searchable > 0:
        return "not_in_searched_documents"
    if model_read_passages:
        return "not_in_top_passages"
    return "not_in_documents"


# The text of the "error" event after an unexpected failure.
GENERAL_ERROR = "Something went wrong while answering. Please try again."


class CaseDeleted(Exception):
    """The case was deleted while the question was being answered."""


# The answer and the tokens used to get it (for the log line).
@dataclass
class Outcome:
    answer: Answer
    tokens_in: int = 0
    tokens_out: int = 0


# The message of a reason (None for no reason). The two reasons with a count read it
# from the answer's fields.
def reason_message(reason: str | None, fields: dict) -> str | None:
    if reason is None:
        return None
    if reason == "not_in_searched_documents":
        return not_searched_message(fields["documents_not_searchable"])
    if reason == "not_found_by_keyword_search":
        return keyword_only_message(fields["documents_not_searchable"])
    return MESSAGES[reason]


# An answer with every field filled in; the message comes from the reason, unless
# the caller gives one (the "no_ratio_value" message with its document sentences).
def make_answer(question: str, route: str, trace_id: str, answer_status: str, **fields) -> Answer:
    reason = fields.get("reason")
    message = fields.get("message")
    if message is None:
        message = reason_message(reason, fields)
    return Answer(
        question=question,
        route=route,
        status=answer_status,
        reason=reason,
        message=message,
        sentences=fields.get("sentences", []),
        citations=fields.get("citations", []),
        retrieval_mode=fields.get("retrieval_mode"),
        documents_searched=fields.get("documents_searched"),
        documents_not_searchable=fields.get("documents_not_searchable"),
        sources_given=fields.get("sources_given", 0),
        model=fields.get("model"),
        prompt_version=fields.get("prompt_version"),
        attempts=fields.get("attempts", 0),
        trace_id=trace_id,
    )


def status_event(stage: str) -> ServerSentEvent:
    return ServerSentEvent(event="status", data={"stage": stage})


def answer_event(answer: Answer) -> ServerSentEvent:
    return ServerSentEvent(event="answer", data=answer.model_dump(mode="json"))


# ---------- Ratio route ----------


# The engine's answer. Raises CaseDeleted when analyse_case answers 404.
def ratio_outcome(
    session: Session, case_id: UUID, question: str, route: Route, trace_id: str
) -> Outcome:
    try:
        analysis = analyse_case(case_id, session)
    except HTTPException as error:
        if error.status_code != status.HTTP_404_NOT_FOUND:
            raise
        raise CaseDeleted() from None
    sentences, citations = ratio_answer(analysis, route.ratios, route.repayment, route.amounts)
    if not sentences:
        message = no_ratio_value_message(analysis.documents_processing, analysis.documents_failed)
        answer = make_answer(
            question, "ratio", trace_id, "abstained", reason="no_ratio_value", message=message
        )
        return Outcome(answer)
    answer = make_answer(
        question, "ratio", trace_id, "answered", sentences=sentences, citations=citations
    )
    return Outcome(answer)


# ---------- Case route ----------


# The facts of the loan request. Raises CaseDeleted when the case is gone.
def case_outcome(
    session: Session, case_id: UUID, question: str, route: Route, trace_id: str
) -> Outcome:
    case = session.get(CaseRow, case_id)
    if case is None:
        raise CaseDeleted()
    sentences, citations = case_answer(case, route.facts)
    answer = make_answer(
        question, "case", trace_id, "answered", sentences=sentences, citations=citations
    )
    return Outcome(answer)


# ---------- Documents route ----------


# One search. Raises CaseDeleted for exactly LookupError("Case not found"): a KeyError or
# IndexError is also a LookupError, but means a bug, so it goes on to the general handler.
def search_once(
    session: Session, case_id: UUID, question: str, mode: str, trace_id: str, embedder: Embedder
) -> SearchAnswer:
    try:
        return search_case(
            session, case_id, question, ASK_SOURCES, mode, trace_id=trace_id, provider=embedder
        )
    except LookupError as error:
        if type(error) is not LookupError:
            raise
        raise CaseDeleted() from None


# Hybrid search; when the embedding model fails, one keyword search (no model needed).
# Returns the search answer and the retrieval mode used.
def search_with_fallback(
    session: Session, case_id: UUID, question: str, trace_id: str, embedder: Embedder
) -> tuple[SearchAnswer, str]:
    try:
        found = search_once(session, case_id, question, "hybrid", trace_id, embedder)
        return found, "hybrid"
    except (ModelUnavailableError, ModelOutputError):
        pass
    found = search_once(session, case_id, question, "keyword", trace_id, embedder)
    return found, "keyword"


# The answer when the search leaves nothing for the model, or None when the model is needed.
def answer_without_model(
    question: str, found: SearchAnswer, retrieval_mode: str, trace_id: str
) -> Answer | None:
    reason = None
    if found.documents_searched == 0:
        reason = "no_searchable_documents"
    elif len(found.results) == 0:
        reason = not_answered_reason(found.documents_not_searchable, retrieval_mode, False)
    if reason is None:
        return None
    return make_answer(
        question,
        "documents",
        trace_id,
        "abstained",
        reason=reason,
        retrieval_mode=retrieval_mode,
        documents_searched=found.documents_searched,
        documents_not_searchable=found.documents_not_searchable,
    )


# The model's answer, checked, or the reason it is not shown.
def model_outcome(
    question: str,
    found: SearchAnswer,
    retrieval_mode: str,
    case_id: UUID,
    trace_id: str,
    provider: Provider,
) -> Outcome:
    search_fields = {
        "retrieval_mode": retrieval_mode,
        "documents_searched": found.documents_searched,
        "documents_not_searchable": found.documents_not_searchable,
        "sources_given": len(found.results),
    }
    # On a failure the gateway gives no result, so name the provider's model and the prompt.
    failure_fields = {
        **search_fields,
        "model": provider.model,
        "prompt_version": load_prompt(PROMPT_NAME).label,
    }
    try:
        result = answer_from_documents(question, found.results, case_id, trace_id, provider)
    except CaseBudgetExceededError as error:
        # Before ModelUnavailableError, which it is a kind of (spec 11b).
        answer = make_answer(
            question, "documents", trace_id, "unavailable", reason="case_budget",
            attempts=error.attempts, **failure_fields,
        )  # fmt: skip
        return Outcome(answer)
    except ModelQuotaUsedUpError as error:
        # Before ModelUnavailableError, which it is a kind of.
        answer = make_answer(
            question, "documents", trace_id, "unavailable", reason="model_quota",
            attempts=error.attempts, **failure_fields,
        )  # fmt: skip
        return Outcome(answer)
    except ModelUnavailableError as error:
        answer = make_answer(
            question, "documents", trace_id, "unavailable", reason="model_unavailable",
            attempts=error.attempts, **failure_fields,
        )  # fmt: skip
        return Outcome(answer)
    except ModelOutputError as error:
        if error.problem == ANSWER_CHECK_FAILED:
            answer = make_answer(
                question, "documents", trace_id, "abstained", reason="not_supported",
                attempts=error.attempts, **failure_fields,
            )  # fmt: skip
        else:
            answer = make_answer(
                question, "documents", trace_id, "unavailable", reason="model_output_unusable",
                attempts=error.attempts, **failure_fields,
            )  # fmt: skip
        return Outcome(answer)

    model_fields = {
        **search_fields,
        "model": result.model,
        "prompt_version": result.prompt_version,
        "attempts": result.attempts,
    }
    if result.output.answer_status == "not_in_sources":
        reason = not_answered_reason(found.documents_not_searchable, retrieval_mode, True)
        answer = make_answer(
            question, "documents", trace_id, "abstained", reason=reason, **model_fields
        )
    else:
        sentences, citations = answer_parts(result.output, found.results)
        answer = make_answer(
            question, "documents", trace_id, "answered", sentences=sentences,
            citations=citations, **model_fields,
        )  # fmt: skip
    return Outcome(answer, result.tokens_in, result.tokens_out)


# ---------- Logging ----------


# One line per ask (R20). Never the question, a sentence or any source text.
def log_ask(case_id: UUID, outcome: Outcome, started: float) -> None:
    answer = outcome.answer
    latency_ms = round((time.monotonic() - started) * 1000)
    logger.info(
        "ask: case_id=%s route=%s status=%s reason=%s retrieval_mode=%s documents_searched=%s "
        "sources=%d cited=%d attempts=%d tokens_in=%d tokens_out=%d latency_ms=%d trace_id=%s",
        case_id,
        answer.route,
        answer.status,
        answer.reason,
        answer.retrieval_mode,
        answer.documents_searched,
        answer.sources_given,
        len(answer.citations),
        answer.attempts,
        outcome.tokens_in,
        outcome.tokens_out,
        latency_ms,
        answer.trace_id,
    )


# ---------- The audit log (spec 02b, R9) ----------


# Writes the "question_asked" event in its own short session, just before the answer is
# sent. Only the final status word is kept, never the question. An answer for a case
# that no longer exists writes nothing. If the write fails, the error goes up to
# ask_events, which then sends the "error" event instead of the answer.
def record_question(case_id: UUID, answer: Answer) -> None:
    if answer.reason == "case_not_found":
        return
    with Session(engine) as audit_session:
        record_event(audit_session, case_id, "question_asked", detail=answer.status)
        audit_session.commit()


# ---------- The stream ----------


# The events of one ask: "status" events, then exactly one "answer" event, or one
# "error" event after an unexpected failure. Never a broken stream.
def ask_events(
    case_id: UUID,
    question: str,
    trace_id: str,
    provider: Provider,
    embedder: Embedder,
    company_name: str = "",
) -> Iterator[ServerSentEvent]:
    started = time.monotonic()
    session = None
    try:
        yield status_event("routing")
        route = route_question(question, company_name)
        try:
            if route.kind == "decision":
                # No search, no embedding and no model: a person decides (hard rule 6).
                answer = make_answer(
                    question, "decision", trace_id, "abstained", reason="credit_decision"
                )
                outcome = Outcome(answer)
            elif route.kind == "ratio":
                session = Session(engine)
                outcome = ratio_outcome(session, case_id, question, route, trace_id)
                session.close()
                session = None
            elif route.kind == "case":
                session = Session(engine)
                outcome = case_outcome(session, case_id, question, route, trace_id)
                session.close()
                session = None
            else:
                yield status_event("searching")
                session = Session(engine)
                found, retrieval_mode = search_with_fallback(
                    session, case_id, question, trace_id, embedder
                )
                # Closed before the model is called: this also ends the search's transaction.
                session.close()
                session = None
                answer = answer_without_model(question, found, retrieval_mode, trace_id)
                if answer is not None:
                    outcome = Outcome(answer)
                else:
                    yield status_event("answering")
                    outcome = model_outcome(
                        question, found, retrieval_mode, case_id, trace_id, provider
                    )
        except CaseDeleted:
            answer = make_answer(
                question, route.kind, trace_id, "unavailable", reason="case_not_found"
            )
            outcome = Outcome(answer)
        outcome.answer.read_as = route.read_as
        # No answer is shown without its record. Record first, so the log line is
        # written only for an answer that is really sent.
        record_question(case_id, outcome.answer)
        log_ask(case_id, outcome, started)
        yield answer_event(outcome.answer)
    except Exception as error:
        # Only the type of the error: its message could hold document or question text.
        logger.error(
            "ask failed: case_id=%s trace_id=%s error=%s", case_id, trace_id, type(error).__name__
        )
        detail = GENERAL_ERROR
        if isinstance(error, DATABASE_DOWN_ERRORS):
            detail = DATABASE_DOWN
        yield ServerSentEvent(event="error", data={"detail": detail})
    finally:
        if session is not None:
            session.close()
