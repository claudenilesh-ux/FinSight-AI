# Decides, for each document of a case, whether its figures may be used. No AI is used.
#
# A document is used for the ratios only when both checks pass:
#   1. it is a financial document (see document_type.py), and
#   2. it names the case's company (see ownership.py).
# Everything else is listed on the screen with the reason, and left out.

from uuid import UUID

from checks.document_type import classify_document, is_financial
from checks.ownership import check_ownership
from validations.results import DocumentCheck

TYPE_WORDS = {
    "credit_policy": "a credit policy",
    "analyst_notes": "analyst notes",
}


# Check one document. page_texts holds the text of each of its pages.
def check_document(
    document_id: UUID, filename: str, page_texts: list[str], case_company: str
) -> DocumentCheck:
    document_type = classify_document(page_texts)
    ownership, company_found = check_ownership(case_company, "\n".join(page_texts))

    # Step 1: may its figures be used for the ratios?
    problem = None
    if ownership == "mismatch":
        problem = f"It names {company_found}, not {case_company}."
    elif document_type in TYPE_WORDS:
        problem = f"It looks like {TYPE_WORDS[document_type]}, not a financial statement."
    elif document_type == "unknown":
        problem = "Its type could not be recognised from its headings, so it needs checking."
    elif ownership == "unverified":
        problem = f"It does not name {case_company}, so it needs checking."
    use_for_calculations = problem is None and is_financial(document_type)

    # Step 2: may the questions-and-answers feature (coming later) read it?
    # Another company's document never: it does not belong to this case.
    if ownership == "mismatch":
        use_for_questions = "no"
    elif document_type == "unknown" or ownership == "unverified":
        use_for_questions = "pending"
    else:
        use_for_questions = "yes"

    return DocumentCheck(
        document_id=document_id,
        filename=filename,
        document_type=document_type,
        company_found=company_found,
        ownership=ownership,
        use_for_calculations=use_for_calculations,
        use_for_questions=use_for_questions,
        problem=problem,
    )
