# Answers to document questions, written by the language model and checked by Python
# (spec 06, R7 to R11).
#
#   build_data            what the model gets: the question and the numbered sources
#   answer_from_documents asks the gateway, with the answer check of answer_checks.py
#   answer_parts          turns a checked answer into sentences and citations
#
# The model only ever sees the chunks the search of this case returned, as data inside
# the escaped <data> block. Nothing else: no other case, no ratios.

from uuid import UUID

from ai.gateway import ANSWER_CHECK_FAILED, GatewayResult, generate
from ai.providers import Provider
from rag.answer_checks import AnswerOutput, check_answer, distinct_sources
from validations.ask import AnswerSentenceOut, Citation
from validations.search import SearchResult

PROMPT_NAME = "answer_question"
# How many chunks the model gets (the search's k).
ASK_SOURCES = 5
# The most tokens (in and out, all attempts) before no new attempt starts (R15).
ASK_TOKEN_BUDGET = 8000


# The data for the prompt: the cleaned question and the results in rank order,
# numbered from 1.
def build_data(question: str, results: list[SearchResult]) -> dict:
    sources = []
    for number, result in enumerate(results, start=1):
        sources.append(
            {
                "number": number,
                "file": result.filename,
                "page": result.page_number,
                "section": result.section,
                "text": result.text,
            }
        )
    return {"question": question, "sources": sources}


# Asks the gateway for an answer. The check runs inside the gateway, so a failed check
# uses one of the attempts and its problems go into the repair note.
# Raises the gateway's ModelUnavailableError or ModelOutputError if no answer is usable.
def answer_from_documents(
    question: str,
    results: list[SearchResult],
    case_id: UUID,
    trace_id: str,
    provider: Provider,
) -> GatewayResult:
    data = build_data(question, results)
    sources = data["sources"]

    def check(output: AnswerOutput) -> list[str]:
        return check_answer(output, sources)

    return generate(
        PROMPT_NAME,
        data,
        AnswerOutput,
        str(case_id),
        trace_id,
        check=check,
        provider=provider,
        check_result=ANSWER_CHECK_FAILED,
        token_budget=ASK_TOKEN_BUDGET,
        # The same question over the same passages gets the same answer (spec 11b).
        cache=True,
    )


def document_citation(number: int, result: SearchResult) -> Citation:
    return Citation(
        number=number,
        kind="document",
        document_id=result.document_id,
        filename=result.filename,
        page_number=result.page_number,
        section=result.section,
        chunk_id=result.chunk_id,
        text=result.text,
    )


# The answer's sentences (each with its distinct source numbers, in the model's order)
# and the citations of the cited sources only, by number. The source numbers are the
# ones the model was given, so the list may show [1] and [4] without [2].
def answer_parts(
    output: AnswerOutput, results: list[SearchResult]
) -> tuple[list[AnswerSentenceOut], list[Citation]]:
    sentences = []
    cited = set()
    for sentence in output.sentences:
        numbers = distinct_sources(sentence)
        sentences.append(AnswerSentenceOut(text=sentence.text, citations=numbers))
        for number in numbers:
            cited.add(number)

    citations = []
    for number in sorted(cited):
        citations.append(document_citation(number, results[number - 1]))
    return sentences, citations
