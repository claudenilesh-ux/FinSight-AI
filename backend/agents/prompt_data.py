# What the agent's model gets at each step (spec 07, R8).
#
# build_step_data() makes the dictionary that goes between <data> and </data> in the
# prompt: the case, the tools, the sections still needed, what the run has learnt, the
# history of its steps and the full result of the last step.
#
# Document text appears only in fields named "untrusted_text" and "untrusted_section".
# The gateway writes the data as JSON with < and > escaped (ai/prompts.py), so a
# document cannot close the <data> tag.
#
# Size: Ollama's window is 4,096 tokens, so the whole prompt is kept at or below
# MOST_PROMPT_CHARACTERS. If it is longer, the oldest history entries are dropped first;
# if that is not enough, the longest document text of the last result is cut.

import copy
import json
from dataclasses import dataclass, field

from ai.prompts import build_prompt, load_prompt

PROMPT_NAME = "agent_step"
MOST_PROMPT_CHARACTERS = 9000
MOST_KNOWN_PAGES = 12
MOST_SECTION_CHARACTERS = 80
CUT_MARKER = " [cut]"

SECTIONS_NEEDED = ["overview", "ratios", "document_findings"]

# The characters that take more than one character in the prompt: "<" and ">" are
# written as \u003c and \u003e (6 characters); json.dumps writes '"', "\" and a line
# break as two (\", \\, \n), and other control characters as \u00xx (6).
ESCAPED_BRACKET_LENGTH = 6


# ---------- Counting and cutting text as it appears in the prompt ----------


def character_length(character: str) -> int:
    if character == "<" or character == ">":
        return ESCAPED_BRACKET_LENGTH
    # json.dumps puts the character between two quotes: take those away.
    return len(json.dumps(character, ensure_ascii=False)) - 2


# How many characters the text takes in the prompt.
def escaped_length(text: str) -> int:
    total = 0
    for character in text:
        total = total + character_length(character)
    return total


# The longest start of the text that takes at most `most` characters in the prompt.
# It cuts between characters, never inside an escape such as \u003c.
def cut_for_prompt(text: str, most: int) -> str:
    total = 0
    kept = 0
    for character in text:
        length = character_length(character)
        if total + length > most:
            break
        total = total + length
        kept = kept + 1
    return text[:kept]


# ---------- The state of a run, as the loop gives it ----------


@dataclass
class StepState:
    company_name: str
    currency: str
    step_budget: int
    steps_used: int
    # False when the case has no loan term: {case:loan_months} cannot be filled.
    has_loan_months: bool = True
    # The accepted sections, in the fixed order of SECTIONS_NEEDED.
    sections_accepted: list = field(default_factory=list)
    known_ratios: list = field(default_factory=list)
    known_figures: list = field(default_factory=list)
    # Pages seen, oldest first (tools.RunContext.known_pages).
    known_pages: list = field(default_factory=list)
    # Every step: {"step", "tool", "arguments", "outcome", "summary"}.
    history: list = field(default_factory=list)
    # The full result of the last step, or None.
    last_result: dict | None = None


# An accepted draft shows only its section and claim count: its claims are in the memo
# already. A refused draft keeps its claims, so the model can see what to fix.
def entry_for_prompt(entry: dict) -> dict:
    arguments = entry["arguments"]
    accepted = entry["summary"].get("accepted") is True
    if entry["tool"] == "draft_memo_section" and accepted and arguments is not None:
        arguments = {
            "section": arguments["section"],
            "claim_count": len(arguments["claims"]),
        }
    return {
        "step": entry["step"],
        "tool": entry["tool"],
        "arguments": arguments,
        "outcome": entry["outcome"],
        "summary": entry["summary"],
    }


def history_for_prompt(history: list) -> list:
    entries = []
    for entry in history:
        entries.append(entry_for_prompt(entry))
    return entries


def newest_pages(pages: list) -> list:
    if len(pages) <= MOST_KNOWN_PAGES:
        return list(pages)
    return pages[len(pages) - MOST_KNOWN_PAGES :]


def assemble(state: StepState, tools: list, history: list, last_result: dict | None) -> dict:
    return {
        "case": {
            "company_name": state.company_name,
            "currency": state.currency,
            "has_loan_months": state.has_loan_months,
        },
        "tools": tools,
        "sections_needed": list(SECTIONS_NEEDED),
        "sections_accepted": list(state.sections_accepted),
        "steps_left": state.step_budget - state.steps_used,
        "known_ratios": state.known_ratios,
        "known_figures": state.known_figures,
        "known_pages": newest_pages(state.known_pages),
        "history": history,
        "last_result": last_result,
    }


# ---------- Keeping the prompt within MOST_PROMPT_CHARACTERS ----------


def prompt_length(data: dict) -> int:
    return len(build_prompt(load_prompt(PROMPT_NAME), data))


# The places in the last result that hold an "untrusted_text": the result itself
# (get_page) and each search result.
def places_with_text(last_result: dict | None) -> list[dict]:
    places = []
    if last_result is None:
        return places
    if isinstance(last_result.get("untrusted_text"), str):
        places.append(last_result)
    results = last_result.get("results")
    if isinstance(results, list):
        for result in results:
            if isinstance(result, dict) and isinstance(result.get("untrusted_text"), str):
                places.append(result)
    return places


# Cuts the longest untrusted_text of the last result by `over` characters (plus the
# marker), and ends it with CUT_MARKER. Returns False when nothing could be cut.
def cut_longest_text(last_result: dict | None, over: int) -> bool:
    longest = None
    longest_length = 0
    for place in places_with_text(last_result):
        length = escaped_length(place["untrusted_text"])
        if longest is None or length > longest_length:
            longest = place
            longest_length = length
    if longest is None:
        return False

    most = longest_length - over - escaped_length(CUT_MARKER)
    if most < 0:
        most = 0
    old_text = longest["untrusted_text"]
    new_text = cut_for_prompt(old_text, most) + CUT_MARKER
    if escaped_length(new_text) >= longest_length:
        return False
    longest["untrusted_text"] = new_text
    return True


# The data for one step (R8), at most MOST_PROMPT_CHARACTERS long as a prompt.
def build_step_data(state: StepState) -> dict:
    # Imported here, not at the top: tools.py imports this file for cut_for_prompt.
    from agents.tools import TOOL_CATALOGUE

    history = history_for_prompt(state.history)
    # A copy, so cutting never changes the run's own last result.
    last_result = copy.deepcopy(state.last_result)
    data = assemble(state, TOOL_CATALOGUE, history, last_result)

    # (1) Drop the oldest history entries, one at a time.
    while prompt_length(data) > MOST_PROMPT_CHARACTERS and len(data["history"]) > 0:
        data["history"].pop(0)

    # (2) Cut the longest document text of the last result until the prompt fits.
    while prompt_length(data) > MOST_PROMPT_CHARACTERS:
        over = prompt_length(data) - MOST_PROMPT_CHARACTERS
        if not cut_longest_text(data["last_result"], over):
            break
    return data
