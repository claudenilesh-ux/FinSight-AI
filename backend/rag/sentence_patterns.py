# Small sentence patterns for questions the router understands (spec 18).
#
# A pattern describes a WHOLE question, so the order of the words counts: "Are its
# customers paying late?" is not "Is it paying its customers late?". A pattern is written
# as plain words, with
#   {company}      a part from PARTS below
#   (a|b)          one of these
#   [word]         may be left out
#
# A set of known words was tried first and answered the wrong question too often.

import re

COMPANY_NOUNS = "company|business|borrower|client|applicant|firm"

# {own} is whose bills, customers or loans they are; {loan} is a loan to pay back.
PARTS = {
    "own": "(its|their|the|{company} s)",
    "customers": "[{own}] (customers|clients|buyers)",
    "late": "(late|slowly|on time|in time)",
    "amount": "[of] [the] [amount] [of] [aed|usd] NUMBER [aed|usd]",
    "loan_name": "[bank] (loan|loans|debt|debts|borrowing|borrowings|facility|facilities)",
    "loan_parts": "(payments|repayments|instalments|installments|obligations|amount)",
    "one_loan": "[all] [of] [{own}|this|that|a|an|any|both] [new|requested|existing|current] "
    "({loan_name} [{loan_parts}] [{amount}]|instalments|installments|repayments)",
    "loan": "{one_loan} [and {one_loan}]",
    "often": "[also|still|easily|comfortably|fully|really|actually]",
    "pay": "(pay [back|off]|repay|service|cover|meet|afford|settle)",
    # "pay back the loan", "pay the loan back", "repay", "pay it back", "repay the bank"
    "pay_loan": "{often} ({pay} {loan} [back|off]|(repay|pay back) "
    "[it|the bank|{amount}]|pay it (back|off))",
    # "within 36 months". The first word may be mistyped ("withing"), so it is any word.
    "in_time": "[[ANYWORD] [the] [next] NUMBER (month|months|year|years)] [in full] "
    "[on time|in time] [over (its|the) [full|whole] term] [(each|every) month] "
    "[from (its|their) [own] [operating] cash [flow]] [or not] [too|as well]",
    "request": "[the|this|that|its|their|our|a] "
    "([new] (loan|credit) (request|application)|request|application)",
    "asked": "(request|requested|requesting|ask for|asked for|asking for|apply for|applied for|"
    "applying for)",
    "new_loan": "([the|this|its|their|a] (new|requested) loan|this loan|"
    "the loan {company} [has|is] {asked})",
}  # fmt: skip

# A first word that does not name the company by itself.
NOT_A_NAME = ["the", "bank", "customers", "clients", "loan", "all", "this", "new"]

# Polite words around a question that change nothing.
OPENINGS = "[please] [tell me|show me|do you think|so] "
ENDINGS = " [please]"


# The words of a text, lower case. \w also keeps letters of other alphabets, so a word
# in Arabic is an unknown word and is not skipped in silence.
def words_of(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


# The most words of a company name that are looked at, so a pattern stays small.
MOST_NAME_WORDS = 8


# The ways to say the company's name: its first word, or any words of it in a row:
# "dubai", "dubai star", "star trading llc". Another single word ("bank" in "Gulf Bank
# Supplies") could mean somebody else.
def name_forms(company_name: str) -> list[str]:
    words = words_of(company_name)[:MOST_NAME_WORDS]
    forms = []
    if words and words[0] not in NOT_A_NAME:
        forms.append(words[0])
    for start in range(len(words)):
        for end in range(start + 2, len(words) + 1):
            forms.append(" ".join(words[start:end]))
    return forms


# The pattern of the case's company: "it", "the company" or a part of its name.
def company_part(company_name: str) -> str:
    choices = ["it", "they", f"[the|this|our] ({COMPANY_NOUNS})"]
    for form in name_forms(company_name):
        choices.append(form)
    return "(" + "|".join(choices) + ")"


# Puts the parts into a pattern until none is left.
def with_parts(pattern: str, company_name: str) -> str:
    company = company_part(company_name)
    while "{" in pattern:
        for name, part in PARTS.items():
            pattern = pattern.replace("{" + name + "}", part)
        pattern = pattern.replace("{company}", company)
    return pattern


# Turns a pattern into a regular expression. Every word takes the space after it, so a
# word that is left out leaves no double space.
def to_expression(pattern: str) -> str:
    expression = ""
    for token in re.findall(r"[^\W_]+|[\[\]()|]", pattern):
        if token in "([":
            expression += "(?:"
        elif token == "]":
            expression += ")?"
        elif token in ")|":
            expression += token
        elif token == "NUMBER":
            expression += r"(?:(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|twelve) )+"
        elif token == "ANYWORD":
            expression += r"[^\W_]+ "
        else:
            expression += token + " "
    return expression


# True when the whole question fits one of the patterns.
def fits(question: str, patterns: list[str], company_name: str = "") -> bool:
    text = "".join(word + " " for word in words_of(question))
    for pattern in patterns:
        whole = OPENINGS + pattern + ENDINGS
        if re.fullmatch(to_expression(with_parts(whole, company_name)), text):
            return True
    return False


# Every word the patterns use, for the spelling repair.
def words_in(patterns: list[str]) -> set[str]:
    words = set()
    for pattern in patterns:
        text = with_parts(OPENINGS + pattern, "")
        for word in re.findall(r"[a-z]+", text):
            words.add(word)
    return words
