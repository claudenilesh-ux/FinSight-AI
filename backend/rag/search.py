# Finds the chunks of one case that best match a question (spec 05, "Search rules").
#
# Two halves, each giving a ranked list of chunks:
#   keyword  PostgreSQL full-text search: the question's words joined with OR,
#            ranked with ts_rank_cd.
#   vector   the question's embedding compared with every chunk's embedding
#            (cosine distance, HNSW index).
# Reciprocal Rank Fusion (RRF) merges the two lists using only the ranks, so the two
# kinds of score never have to be put on one scale.
#
# Hard rule 5: both halves only ever read chunks of the asked case, of the current
# embedding model, and of the documents that may be searched (searchable_documents).
# No model is asked to calculate anything: every score here is worked out in Python or
# in the database, and the search never calls a chat model.
#
# A reranker (spec 06b) can then reorder the first RERANK_CANDIDATES merged results: it
# reads the question and each passage together. It only ever sees this case's results.

import logging
import time
from dataclasses import dataclass
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from ai.gateway import ModelOutputError, ModelUnavailableError, embed_texts, rerank_scores
from ai.mock_embedding import DIMENSIONS
from ai.providers import Embedder, get_embedder
from ai.settings import read_settings
from checks.document_checks import check_document
from database.tables import CaseRow, ChunkRow, DocumentRow, PageRow
from validations.search import NotSearchable, SearchAnswer, SearchResult

logger = logging.getLogger("ai.search")

# How many chunks each half gives to the merge.
CANDIDATES = 50
# The constant of Reciprocal Rank Fusion (Cormack et al., 2009).
RRF_CONSTANT = 60
# The most time the embedding of one question may take, all attempts together.
QUERY_DEADLINE_SECONDS = 15
# How carefully the HNSW index searches: a larger value finds more true neighbours.
HNSW_EF_SEARCH = 100
# Scores are rounded to this many decimals in the answer. They are search scores,
# not financial figures.
SCORE_DECIMALS = 6

# Why a document was not searched, in the order they are checked.
NOT_SEARCHABLE_REASONS = [
    "not_read",
    "index_failed",
    "not_indexed_yet",
    "other_company",
    "needs_checking",
]

# Keyword half (Search rule 1). plainto_tsquery joins the words with AND (" & "), so a
# natural question would almost never match; the replace() turns AND into OR (" | ").
# Ties follow the document's upload order (upload time, then document id only when two
# documents have the same time), then chunk_index. The random document id alone would
# give a different order on every run.
KEYWORD_SQL = text(
    """
    SELECT c.id, c.document_id, c.chunk_index, ts_rank_cd(c.search_vector, q.query) AS score
    FROM chunks c
         JOIN case_documents d ON d.id = c.document_id,
         (SELECT CAST(replace(CAST(plainto_tsquery('english', :question) AS text),
                              ' & ', ' | ') AS tsquery) AS query) q
    WHERE c.case_id = :case_id AND c.embedding_model = :model
      AND c.document_id = ANY(:document_ids) AND c.search_vector @@ q.query
    ORDER BY score DESC, d.uploaded_at, d.id, c.chunk_index
    LIMIT :limit
    """
)

# Vector half (Search rule 2). Only the distance is in ORDER BY, so the HNSW index can
# be used. The vector is bound as a pgvector value, never as plain text.
VECTOR_SQL = text(
    """
    SELECT c.id, c.document_id, c.chunk_index, c.embedding <=> :vector AS distance
    FROM chunks c
    WHERE c.case_id = :case_id AND c.embedding_model = :model
      AND c.document_id = ANY(:document_ids)
    ORDER BY c.embedding <=> :vector
    LIMIT :limit
    """
).bindparams(bindparam("vector", type_=Vector(DIMENSIONS)))


# One chunk in one half's list.
@dataclass
class Candidate:
    chunk_id: UUID
    document_id: UUID
    chunk_index: int
    score: float  # ts_rank_cd for keyword, 1 - distance for vector


# One chunk after the merge.
@dataclass
class Merged:
    chunk_id: UUID
    rrf_score: float
    keyword_rank: int | None
    vector_rank: int | None


# ---------- Which documents may be searched (R17) ----------


# The saved page texts of one document, in page order.
def page_texts_of(session: Session, document_id: UUID) -> list[str]:
    query = (
        select(PageRow.text)
        .where(PageRow.document_id == document_id)
        .order_by(PageRow.page_number)
    )
    return list(session.scalars(query))


# The first reason that applies to this document, or None when it may be searched.
def reason_not_searchable(
    session: Session, document: DocumentRow, case: CaseRow, model: str
) -> str | None:
    if document.status != "ready":
        return "not_read"
    if document.search_status == "failed":
        return "index_failed"
    if document.search_status != "indexed":
        return "not_indexed_yet"
    if document.search_model != model:
        return "not_indexed_yet"

    # The same document check as the results screen, worked out now from the pages.
    page_texts = page_texts_of(session, document.id)
    if len(page_texts) == 0:
        return "needs_checking"
    check = check_document(document.id, document.filename, page_texts, case.company_name)
    if check.use_for_questions == "no":
        return "other_company"
    if check.use_for_questions == "pending":
        return "needs_checking"
    return None


# Splits the case's documents into those that may be searched and the others, with a
# reason for each other one. Upload order. No embedding call is made here.
# model is the current embedding model; without it, the configured one is used.
def searchable_documents(
    session: Session, case: CaseRow, model: str | None = None
) -> tuple[list[UUID], list[NotSearchable]]:
    if model is None:
        model = get_embedder().model
    query = (
        select(DocumentRow)
        .where(DocumentRow.case_id == case.id)
        .order_by(DocumentRow.uploaded_at, DocumentRow.id)
    )
    searchable = []
    not_searchable = []
    for document in session.scalars(query):
        reason = reason_not_searchable(session, document, case, model)
        if reason is None:
            searchable.append(document.id)
        else:
            entry = NotSearchable(
                document_id=document.id, filename=document.filename, reason=reason
            )
            not_searchable.append(entry)
    return searchable, not_searchable


# ---------- The two halves ----------


def keyword_candidates(
    session: Session,
    case_id: UUID,
    model: str,
    document_ids: list[UUID],
    question: str,
    limit: int = CANDIDATES,
) -> list[Candidate]:
    parameters = {
        "question": question,
        "case_id": case_id,
        "model": model,
        "document_ids": document_ids,
        "limit": limit,
    }
    candidates = []
    for row in session.execute(KEYWORD_SQL, parameters):
        candidate = Candidate(row.id, row.document_id, row.chunk_index, float(row.score))
        candidates.append(candidate)
    return candidates


# The upload time of each of the given documents, by document id. It decides the order
# of chunks that tie (Search rules 2 and 5).
def upload_times(session: Session, document_ids: list[UUID]) -> dict:
    if len(document_ids) == 0:
        return {}
    query = select(DocumentRow.id, DocumentRow.uploaded_at).where(
        DocumentRow.id.in_(document_ids)
    )
    times = {}
    for document_id, uploaded_at in session.execute(query):
        times[document_id] = uploaded_at
    return times


# The sort key of a vector row: nearest first; ties by the document's upload order
# (upload time, then document id), then chunk_index.
def vector_row_order(row, times: dict) -> tuple:
    return (row.distance, times[row.document_id], str(row.document_id), row.chunk_index)


# The first item of a (sort key, value) pair.
def sort_key_of(pair: tuple) -> tuple:
    return pair[0]


# The vector half alone. It sets the two HNSW settings itself, for the open transaction
# of the given session only (SET LOCAL), before its query:
#   iterative_scan = strict_order  keeps a filtered search (one case) from returning
#                                  too few rows: the index scan goes on until it has them.
#   ef_search = 100                how many neighbours the index looks at.
def vector_candidates(
    session: Session,
    case_id: UUID,
    model: str,
    document_ids: list[UUID],
    vector: list[float],
    limit: int = CANDIDATES,
) -> list[Candidate]:
    session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    session.execute(text(f"SET LOCAL hnsw.ef_search = {HNSW_EF_SEARCH}"))
    parameters = {
        "vector": vector,
        "case_id": case_id,
        "model": model,
        "document_ids": document_ids,
        "limit": limit,
    }
    # Read before the chunks: a document deleted in between has lost its chunks too,
    # so every chunk found below has an upload time here.
    times = upload_times(session, document_ids)
    rows = list(session.execute(VECTOR_SQL, parameters))
    # Python sorts again, so chunks at the same distance always come in the same order.
    # (The SQL orders by distance only, so the HNSW index can be used.)
    keyed_rows = []
    for row in rows:
        keyed_rows.append((vector_row_order(row, times), row))
    keyed_rows.sort(key=sort_key_of)
    candidates = []
    for key, row in keyed_rows:
        vector_score = 1 - float(row.distance)
        candidates.append(Candidate(row.id, row.document_id, row.chunk_index, vector_score))
    return candidates


# ---------- Merge ----------


# Reciprocal Rank Fusion: each chunk gets 1 / (60 + rank) from every list it is in.
# Ranks start at 1. Returns (chunk id, rrf score, keyword rank, vector rank), best first;
# ties by the best single rank. build_results breaks the remaining ties by the
# document's upload order and chunk_index.
def rrf_merge(keyword_ids: list, vector_ids: list) -> list[tuple]:
    merged = {}
    rank = 0
    for chunk_id in keyword_ids:
        rank = rank + 1
        merged[chunk_id] = Merged(chunk_id, 1 / (RRF_CONSTANT + rank), rank, None)
    rank = 0
    for chunk_id in vector_ids:
        rank = rank + 1
        score = 1 / (RRF_CONSTANT + rank)
        if chunk_id in merged:
            merged[chunk_id].rrf_score = merged[chunk_id].rrf_score + score
            merged[chunk_id].vector_rank = rank
        else:
            merged[chunk_id] = Merged(chunk_id, score, None, rank)

    entries = list(merged.values())
    entries.sort(key=merge_order)
    answer = []
    for entry in entries:
        answer.append((entry.chunk_id, entry.rrf_score, entry.keyword_rank, entry.vector_rank))
    return answer


# The best (lowest) rank a chunk has in any list.
def best_rank(keyword_rank: int | None, vector_rank: int | None) -> int:
    ranks = []
    if keyword_rank is not None:
        ranks.append(keyword_rank)
    if vector_rank is not None:
        ranks.append(vector_rank)
    return min(ranks)


# Highest RRF score first, then the best single rank.
def merge_order(entry: Merged) -> tuple:
    return (-entry.rrf_score, best_rank(entry.keyword_rank, entry.vector_rank))


# ---------- Rerank (spec 06b, R5) ----------


# The results after reranking, and whether the reranker failed (then the order is the
# merge's order and every rerank_score is empty).
@dataclass
class RerankOutcome:
    results: list[SearchResult]
    failed: bool


# The text a reranker reads for one result: the section, a new line, then the text.
def passage_of(result: SearchResult) -> str:
    if result.section is None:
        return result.text
    return result.section + "\n" + result.text


# Highest score first; equal scores keep the merge's order (the position).
# entry is (exact score, position in the merge's order, SearchResult).
def rerank_order(entry: tuple) -> tuple:
    score, position, result = entry
    return (-score, position)


# Reorders the first RERANK_CANDIDATES results by the reranker's score; the rest follow
# unchanged with an empty rerank_score. With no reranker, or fewer than two results,
# no reranker is asked. When the reranker fails, the merge's order is kept and one
# WARNING line names the error type only (never the question or a passage).
def rerank(
    question: str, results: list[SearchResult], case_id: UUID, trace_id: str
) -> RerankOutcome:
    settings = read_settings()
    if settings.reranker == "none":
        return RerankOutcome(results, False)
    if len(results) < 2:
        return RerankOutcome(results, False)

    head = results[: settings.rerank_candidates]
    tail = results[settings.rerank_candidates :]
    passages = []
    for result in head:
        passages.append(passage_of(result))

    try:
        scored = rerank_scores(question, passages, case_id=str(case_id), trace_id=trace_id)
    except (ModelUnavailableError, ModelOutputError) as error:
        logger.warning(
            "rerank failed: case_id=%s trace_id=%s error=%s; the search order is kept",
            case_id,
            trace_id,
            type(error).__name__,
        )
        return RerankOutcome(results, True)

    entries = []
    position = 0
    for result, score in zip(head, scored.scores):
        # The exact score decides the order; the answer shows it rounded.
        with_score = result.model_copy(update={"rerank_score": rounded(float(score))})
        entries.append((score, position, with_score))
        position = position + 1
    entries.sort(key=rerank_order)

    reordered = []
    for entry in entries:
        reordered.append(entry[2])
    for result in tail:
        reordered.append(result)
    return RerankOutcome(reordered, False)


# ---------- The whole search ----------


# The chunk rows (with their document's filename and upload time) for the given
# chunk ids.
def load_chunks(session: Session, chunk_ids: list[UUID]) -> dict:
    if len(chunk_ids) == 0:
        return {}
    query = (
        select(ChunkRow, DocumentRow.filename, DocumentRow.uploaded_at)
        .join(DocumentRow, DocumentRow.id == ChunkRow.document_id)
        .where(ChunkRow.id.in_(chunk_ids))
    )
    chunks = {}
    for chunk, filename, uploaded_at in session.execute(query):
        chunks[chunk.id] = (chunk, filename, uploaded_at)
    return chunks


# None stays None; a number is rounded to SCORE_DECIMALS.
def rounded(score: float | None) -> float | None:
    if score is None:
        return None
    return round(score, SCORE_DECIMALS)


# Builds the results in merge order: RRF score, best rank, the document's upload order,
# chunk_index.
def build_results(
    session: Session,
    merged: list[tuple],
    keyword_list: list[Candidate],
    vector_list: list[Candidate],
) -> list[SearchResult]:
    keyword_scores = {}
    for candidate in keyword_list:
        keyword_scores[candidate.chunk_id] = candidate.score
    vector_scores = {}
    for candidate in vector_list:
        vector_scores[candidate.chunk_id] = candidate.score

    chunk_ids = []
    for entry in merged:
        chunk_ids.append(entry[0])
    chunks = load_chunks(session, chunk_ids)

    results = []
    for chunk_id, rrf_score, keyword_rank, vector_rank in merged:
        # Another request may have deleted the document since the candidate queries
        # ran. Its chunks are gone, so they are skipped, not an error.
        if chunk_id not in chunks:
            continue
        chunk, filename, uploaded_at = chunks[chunk_id]
        result = SearchResult(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            filename=filename,
            page_number=chunk.page_number,
            section=chunk.section,
            chunk_index=chunk.chunk_index,
            text=chunk.text,
            rrf_score=rounded(rrf_score),
            keyword_rank=keyword_rank,
            keyword_score=rounded(keyword_scores.get(chunk_id)),
            vector_rank=vector_rank,
            vector_score=rounded(vector_scores.get(chunk_id)),
        )
        # The exact (unrounded) score decides the order, not the rounded one.
        results.append((rrf_score, uploaded_at, result))

    results.sort(key=result_order)
    ordered = []
    for entry in results:
        ordered.append(entry[2])
    return ordered


# Search rule 5: rrf score descending, then best single rank, then the document's upload
# order (upload time, then document id only for the same time), then chunk_index.
# entry is (exact rrf score, the document's upload time, SearchResult).
def result_order(entry: tuple) -> tuple:
    rrf_score, uploaded_at, result = entry
    rank = best_rank(result.keyword_rank, result.vector_rank)
    return (-rrf_score, rank, uploaded_at, str(result.document_id), result.chunk_index)


def chunk_ids_of(candidates: list[Candidate]) -> list[UUID]:
    chunk_ids = []
    for candidate in candidates:
        chunk_ids.append(candidate.chunk_id)
    return chunk_ids


# Embeds the question (one text, at most QUERY_DEADLINE_SECONDS) and returns its vector.
# Raises ModelUnavailableError or ModelOutputError from the gateway.
def question_vector(
    question: str, case_id: UUID, trace_id: str, provider: Embedder
) -> list[float]:
    result = embed_texts(
        [question],
        purpose="query",
        case_id=str(case_id),
        trace_id=trace_id,
        deadline_seconds=QUERY_DEADLINE_SECONDS,
        provider=provider,
    )
    return result.vectors[0]


def log_search(
    case_id: UUID,
    mode: str,
    k: int,
    result_count: int,
    searched: int,
    not_searchable: int,
    started: float,
    trace_id: str,
    outcome: str,
) -> None:
    latency_ms = round((time.monotonic() - started) * 1000)
    # Never the question or any chunk text.
    logger.info(
        "search: case_id=%s mode=%s k=%d results=%d documents_searched=%d "
        "documents_not_searchable=%d latency_ms=%d trace_id=%s outcome=%s",
        case_id,
        mode,
        k,
        result_count,
        searched,
        not_searchable,
        latency_ms,
        trace_id,
        outcome,
    )


# Searches one case. Uses only the session it is given and never commits: the
# SET LOCAL settings end with the session's transaction.
# Raises LookupError for an unknown case, and the gateway's ModelUnavailableError or
# ModelOutputError when the question cannot be embedded (hybrid and vector only).
def search_case(
    session: Session,
    case_id: UUID,
    question: str,
    k: int,
    mode: str,
    *,
    trace_id: str,
    provider: Embedder | None = None,
) -> SearchAnswer:
    started = time.monotonic()
    if provider is None:
        provider = get_embedder()
    model = provider.model

    case = session.get(CaseRow, case_id)
    if case is None:
        raise LookupError("Case not found")

    # Step 1: which documents may be searched. No embedding call yet.
    document_ids, not_searchable = searchable_documents(session, case, model)
    answer = SearchAnswer(
        question=question,
        mode=mode,
        k=k,
        embedding_model=model,
        reranker=read_settings().reranker,
        documents_searched=len(document_ids),
        documents_not_searchable=len(not_searchable),
        not_searchable=not_searchable,
        results=[],
    )

    # Step 2: nothing to search, so the embedding model is not needed at all.
    if len(document_ids) == 0:
        log_search(case_id, mode, k, 0, 0, len(not_searchable), started, trace_id, "ok")
        return answer

    # Step 3: the two halves. Each one is skipped in the other half's mode.
    keyword_list = []
    if mode != "vector":
        keyword_list = keyword_candidates(session, case_id, model, document_ids, question)
    vector_list = []
    if mode != "keyword":
        try:
            vector = question_vector(question, case_id, trace_id, provider)
        except Exception as error:
            outcome = type(error).__name__
            log_search(
                case_id, mode, k, 0, len(document_ids), len(not_searchable),
                started, trace_id, outcome,
            )
            raise
        vector_list = vector_candidates(session, case_id, model, document_ids, vector)

    # Step 4: merge, rerank (spec 06b), then keep the first k.
    merged = rrf_merge(chunk_ids_of(keyword_list), chunk_ids_of(vector_list))
    results = build_results(session, merged, keyword_list, vector_list)
    reranked = rerank(question, results, case_id, trace_id)
    answer.results = reranked.results[:k]
    answer.reranker_failed = reranked.failed

    log_search(
        case_id, mode, k, len(answer.results), len(document_ids), len(not_searchable),
        started, trace_id, "ok",
    )
    return answer
