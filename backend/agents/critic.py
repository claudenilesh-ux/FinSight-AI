# The critic of the multi-agent review (spec 08a, R10). Pure Python, no model.
#
# check_memo() checks the writer's whole draft and returns every problem it finds, in
# this order:
#   (a) the draft has the sections overview, ratios and document_findings once each
#       (if not, nothing else is checked);
#   (b) every section passes spec 07's claim checks (check_section): digits, labels,
#       results, citations, support, decision words, instructions, pages read; the
#       document claims also keep their lengths of time (durations.py);
#   (c) coverage: every ratio that needs review is in the ratios section;
#   (d) no repeats: no two claims of the draft render to the same text.
#
# An empty list means the draft passes. A problem names only section titles, claim
# numbers and ratio names, never a template or a document's text.

from agents.claims import (
    SECTION_TITLES,
    SECTIONS,
    Facts,
    check_section,
    placeholders_in,
    render_claim,
)
from agents.durations import duration_problems
from routes.memos import with_title

SECTIONS_PROBLEM = "the memo needs the sections overview, ratios and document_findings once each"


# (a) True when each of the three sections is in the draft exactly once (and no other).
def has_each_section_once(draft: list[dict]) -> bool:
    names = []
    for section in draft:
        names.append(section.get("section"))
    if len(names) != len(SECTIONS):
        return False
    for name in SECTIONS:
        if names.count(name) != 1:
            return False
    return True


# The claims of one section of the draft.
def claims_of(draft: list[dict], name: str) -> list:
    for section in draft:
        if section.get("section") == name:
            return section.get("claims", [])
    return []


# A claim may be a dict (as JSON) or a ClaimIn: its template either way.
def template_of(claim) -> str:
    if isinstance(claim, dict):
        return claim["template"]
    return claim.template


# What to write instead, for a refused document claim with a placeholder (Gemini retest,
# 2026-12-25: the writer put {figure:x} in place of a risk's number and was refused three
# times without learning that this section needs no placeholder).
def placeholder_hint(i: int) -> str:
    return f"claim {i} needs no placeholder: copy the risk's words and leave its digits out"


# The hints for the document claims that have a placeholder and a problem.
def placeholder_hints(claims: list, problems: list[str]) -> list[str]:
    hints = []
    for i, claim in enumerate(claims, start=1):
        if len(placeholders_in(template_of(claim))) == 0:
            continue
        for problem in problems:
            if problem.startswith(f"claim {i} "):
                hints.append(placeholder_hint(i))
                break
    return hints


# (b) Spec 07's checks of each section, each problem with its section title once.
def section_problems(draft: list[dict], facts: Facts, no_risks_found: bool) -> list[str]:
    problems = []
    hints = []
    for name in SECTIONS:
        title = SECTION_TITLES[name]
        claims = claims_of(draft, name)
        found = check_section(name, claims, facts, "agent", no_risks_found)
        if name == "document_findings":
            for hint in placeholder_hints(claims, found):
                hints.append(with_title(title, hint))
            found = found + duration_problems(claims, facts.allowed_pages)
        for problem in found:
            problems.append(with_title(title, problem))
    # The hints go first: a long problem list is cut at its end before the writer sees it.
    return hints + problems


# (c) Each ratio the engine marks "needs review" must be named as {ratio:x} in the
# ratios section.
def coverage_problems(draft: list[dict], facts: Facts) -> list[str]:
    ratio_templates = []
    for claim in claims_of(draft, "ratios"):
        ratio_templates.append(template_of(claim))
    title = SECTION_TITLES["ratios"]

    problems = []
    for ratio in facts.analysis.ratios:
        if ratio.needs_review is not True:
            continue
        placeholder = "{ratio:" + ratio.name + "}"
        found = False
        for template in ratio_templates:
            if placeholder in template:
                found = True
        if not found:
            problems.append(f"{title}: ratio {ratio.name} needs review but is not in the memo")
    return problems


# (d) Two claims of the whole draft with the same rendered text. The later claim is
# named first: "<title>: claim i repeats <title>: claim j".
def repeat_problems(draft: list[dict], facts: Facts) -> list[str]:
    seen = []  # (rendered text, "<title>: claim j") of every earlier claim
    problems = []
    for name in SECTIONS:
        title = SECTION_TITLES[name]
        for i, claim in enumerate(claims_of(draft, name), start=1):
            text = render_claim(template_of(claim), facts)
            here = f"{title}: claim {i}"
            for earlier_text, earlier in seen:
                if earlier_text == text:
                    problems.append(f"{here} repeats {earlier}")
                    break
            seen.append((text, here))
    return problems


# Every problem of the draft; [] means it passes.
#   draft  the writer's sections: [{"section": ..., "claims": [...]}, ...]
#   facts  the current analysis and the pages any agent of this run read (only of
#          documents still in this case)
#   no_risks_found  True when the risk analyst looked and found nothing: only then may
#                   "From the documents" say so
def check_memo(draft: list[dict], facts: Facts, no_risks_found: bool = False) -> list[str]:
    if not has_each_section_once(draft):
        return [SECTIONS_PROBLEM]
    problems = section_problems(draft, facts, no_risks_found)
    problems = problems + coverage_problems(draft, facts)
    problems = problems + repeat_problems(draft, facts)
    return problems
