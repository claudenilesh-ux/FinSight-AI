# What each model agent of the review gets between <data> and </data> (spec 08a, R16).
#
#   build_analyst_data()  a statement analyst, at each step
#   build_risk_data()     the risk analyst, at each step
#   build_writer_data()   the writer, once per round
#
# Document text appears only in fields named "untrusted_text" and "untrusted_section".
# The writer gets no page text, but it gets the claims of the other agents, and those
# may hold copied document words (the risks ARE copied page lines). So every claim
# template reaches the writer only as an "untrusted_text" field (hard rule 4).
#
# Each data dict is kept within its prompt's size: 9,000 characters for the analysts and
# the risk analyst (spec 07's cap), 16,000 for the writer. The history, the known pages
# and the cutting reuse spec 07's functions of agents/prompt_data.py unchanged.

import copy

from agents.claims import FIGURE_PLACEHOLDERS, SECTIONS
from agents.prompt_data import (
    MOST_PROMPT_CHARACTERS,
    cut_longest_text,
    history_for_prompt,
    newest_pages,
)
from agents.review_agents import (
    AGENT_PROMPTS,
    AGENT_TOOLS,
    ANALYSTS,
    CRITIC_ROUNDS,
    MOST_PROBLEMS_FOR_WRITER,
    MOST_WRITER_PROMPT_CHARACTERS,
)
from agents.tools import REVIEW_TOOL_CATALOGUE, RunContext
from ai.prompts import build_prompt, load_prompt


def prompt_length(prompt_name: str, data: dict) -> int:
    return len(build_prompt(load_prompt(prompt_name), data))


# The catalogue entries of the agent's own tools only (least privilege, R8).
def tools_for(agent: str) -> list[dict]:
    tools = []
    for entry in REVIEW_TOOL_CATALOGUE:
        if entry["name"] in AGENT_TOOLS[agent]:
            tools.append(entry)
    return tools


# The figures of the analyst's scope that a placeholder can name (no digit in the
# name, as spec 07's known_figures).
def placeholder_figures(figure_names: list[str]) -> list[str]:
    names = []
    for name in figure_names:
        if name in FIGURE_PLACEHOLDERS:
            names.append(name)
    return names


# ---------- The tool agents (analysts and risk analyst) ----------


# Keeps a tool agent's data within MOST_PROMPT_CHARACTERS, as spec 07 does: first the
# oldest history entries go, then the longest document text of the last result is cut.
def fit_step_data(prompt_name: str, data: dict) -> dict:
    while prompt_length(prompt_name, data) > MOST_PROMPT_CHARACTERS and len(data["history"]) > 0:
        data["history"].pop(0)

    while prompt_length(prompt_name, data) > MOST_PROMPT_CHARACTERS:
        over = prompt_length(prompt_name, data) - MOST_PROMPT_CHARACTERS
        if not cut_longest_text(data["last_result"], over):
            break
    return data


# A statement analyst's data. The context's ratio_names and figure_names are its scope
# (set from ANALYST_RATIOS and ANALYST_FIGURES).
def build_analyst_data(
    context: RunContext, steps_left: int, history: list, last_result: dict | None
) -> dict:
    agent = context.agent
    data = {
        "agent": agent,
        "case": {"company_name": context.company_name, "currency": context.currency},
        "scope": {
            "ratios": list(context.ratio_names),
            "figures": placeholder_figures(context.figure_names),
        },
        "tools": tools_for(agent),
        "steps_left": steps_left,
        "known_ratios": context.known_ratios,
        "known_figures": context.known_figures,
        "known_pages": newest_pages(context.known_pages),
        "history": history_for_prompt(history),
        # A copy, so cutting never changes the agent's own last result.
        "last_result": copy.deepcopy(last_result),
    }
    return fit_step_data(AGENT_PROMPTS[agent], data)


# The risk analyst's data. ratios_needing_review: the plan's names, in RATIOS order.
def build_risk_data(
    context: RunContext,
    ratios_needing_review: list[str],
    steps_left: int,
    history: list,
    last_result: dict | None,
) -> dict:
    agent = context.agent
    data = {
        "agent": agent,
        "case": {"company_name": context.company_name, "currency": context.currency},
        "ratios_needing_review": list(ratios_needing_review),
        "tools": tools_for(agent),
        "steps_left": steps_left,
        "known_pages": newest_pages(context.known_pages),
        "history": history_for_prompt(history),
        "last_result": copy.deepcopy(last_result),
    }
    return fit_step_data(AGENT_PROMPTS[agent], data)


# ---------- The writer (R11) ----------


# One claim as the writer sees it: its template only as untrusted_text.
def claim_for_writer(claim: dict) -> dict:
    return {"untrusted_text": claim["template"], "citations": copy.deepcopy(claim["citations"])}


def claims_for_writer(claims: list) -> list[dict]:
    entries = []
    for claim in claims:
        entries.append(claim_for_writer(claim))
    return entries


# The findings of the analysts that completed, in ANALYSTS order (whatever order they
# finished in).
def findings_for_writer(state: dict) -> list[dict]:
    findings = state.get("findings", {})
    ends = state.get("agent_ends", {})
    entries = []
    for agent in ANALYSTS:
        if ends.get(agent) != "completed":
            continue
        entries.append({"agent": agent, "claims": claims_for_writer(findings.get(agent, []))})
    return entries


# Every untrusted_text of the writer's data: the places that may be cut.
def writer_texts(data: dict) -> list[dict]:
    places = []
    for finding in data["findings"]:
        for claim in finding["claims"]:
            places.append(claim)
    for claim in data["risks"]:
        places.append(claim)
    return places


# Keeps the writer's data within MOST_WRITER_PROMPT_CHARACTERS: first the last critic
# problems go, then the longest claim text is cut (spec 07's cut_longest_text).
def fit_writer_data(data: dict) -> dict:
    name = AGENT_PROMPTS["writer"]
    while (
        prompt_length(name, data) > MOST_WRITER_PROMPT_CHARACTERS
        and len(data["critic_problems"]) > 0
    ):
        data["critic_problems"].pop()

    while prompt_length(name, data) > MOST_WRITER_PROMPT_CHARACTERS:
        over = prompt_length(name, data) - MOST_WRITER_PROMPT_CHARACTERS
        if not cut_longest_text({"results": writer_texts(data)}, over):
            break
    return data


# The writer's data for its next draft.
#   state  the review's state (agents/review_graph.py, ReviewState)
#   case   {"company_name", "currency", "has_loan_months"} of the run's case
def build_writer_data(state: dict, case: dict) -> dict:
    problems = list(state.get("critic_problems", []))
    data = {
        "case": {
            "company_name": case["company_name"],
            "currency": case["currency"],
            "has_loan_months": case["has_loan_months"],
        },
        "round": state.get("rounds", 0) + 1,
        "most_rounds": CRITIC_ROUNDS,
        "findings": findings_for_writer(state),
        "risks": claims_for_writer(state.get("risks", [])),
        "ratios_needing_review": list(state.get("needs_review", [])),
        # Empty in round 1; the critic's problems (at most 10) in rounds 2 and 3.
        "critic_problems": problems[:MOST_PROBLEMS_FOR_WRITER],
        "sections_needed": list(SECTIONS),
    }
    return fit_writer_data(data)
