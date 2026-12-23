# The stored copy of an agent step's arguments (spec 10b, R10).
#
# The trace (agent_steps.arguments) is shown to people. A draft or a submit that was
# NOT accepted may hold text the checks refused: a credit decision, an instruction
# copied from a document, a personal identifier. So the stored copy of such a step
# gets a fixed text in place of each claim's template. Its citations stay, and its
# problems stay in the step's summary.
#
# Only the stored copy changes. The loop keeps the model's own arguments in its
# history, because the model needs its draft to fix it.

import copy

REFUSED_TEXT = "[refused text removed]"

# The tools whose arguments carry claims written by the model.
REDACTED_TOOLS = ["draft_memo_section", "submit_findings", "submit_risks"]


# True when the stored copy of this step must lose its claim texts.
def needs_redaction(tool: str | None, outcome: str) -> bool:
    if tool not in REDACTED_TOOLS:
        return False
    if outcome == "ok":
        return False
    return True


# The arguments to store for a step. Returns a copy; the given arguments are never
# changed. Arguments of an odd shape (not a dict, claims not a list, a claim that is not
# a dict or has no template) are returned unchanged where they are odd.
def stored_arguments(tool: str | None, arguments, outcome: str):
    if not needs_redaction(tool, outcome):
        return arguments
    if not isinstance(arguments, dict):
        return arguments
    claims = arguments.get("claims")
    if not isinstance(claims, list):
        return arguments

    stored = copy.deepcopy(arguments)
    for claim in stored["claims"]:
        if isinstance(claim, dict) and "template" in claim:
            claim["template"] = REFUSED_TEXT
    return stored
