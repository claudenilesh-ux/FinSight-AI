# The limits of one agent run (spec 07, R5 and R6). Pure Python: no database, no model.
#
# Before each model call (R5, in this order):
#   (a) time    the run has used its time              -> "timeout"
#   (b) steps   the run has used its step budget       -> "step_budget"
#   (c) tokens  the run has used its token budget      -> "token_budget"
# After each step:
#   (d) no progress in NO_PROGRESS_LIMIT steps in a row -> "no_progress"
#
# The step budget starts small and grows by one for each step that brought new
# information, never above MOST_STEPS. So a run that keeps learning may go on, and a
# run that goes round in circles stops early. A review agent has its own start, most
# steps and token budget (spec 08a, R7).
#
# Repeated calls (R6): the same tool with the same arguments. The second one is not run
# (the model gets a short "you already did this" result), the third ends the run.

import json

STEP_BUDGET_START = 6
MOST_STEPS = 16
NO_PROGRESS_LIMIT = 3
AGENT_TOKEN_BUDGET = 60000

# The second identical call is answered with this, the third ends the run.
REPEATS_BEFORE_STOP = 2


# The result the model gets for a second identical call, naming the first step.
def repeated_call_result(first_step: int) -> dict:
    return {
        "error": "repeated_call",
        "message": (
            f"You already made this call in step {first_step}. "
            "Use its result or do something else."
        ),
    }


class RunLimits:
    """What one run has used so far, and the checks of R5 and R6."""

    # The last three arguments are spec 07's numbers by default. A review agent gives
    # its own (spec 08a, R7: agents/review_agents.py, AGENT_LIMITS).
    def __init__(
        self,
        started_seconds: float,
        timeout_seconds: float,
        step_budget_start: int = STEP_BUDGET_START,
        most_steps: int = MOST_STEPS,
        token_budget: int = AGENT_TOKEN_BUDGET,
    ):
        # When the run started, on the clock the loop uses (loop.now()).
        self.started_seconds = started_seconds
        self.timeout_seconds = timeout_seconds
        self.most_steps = most_steps
        self.token_budget = token_budget
        self.step_budget = step_budget_start
        self.steps_used = 0
        # Steps in a row that brought nothing new.
        self.steps_without_progress = 0
        # Each call key, with the step numbers it was made in.
        self.calls = {}
        # Everything the run has already learnt, as progress keys (see tools.py):
        # "get_ratios", "get_figures", "chunk:<id>", "page:<document id>:<page>",
        # "section:<name>".
        self.known_keys = set()

    # ---------- Repeated calls (R6) ----------

    # The tool name plus its arguments as JSON with sorted keys, so arguments that
    # differ only in key order give the same key.
    @staticmethod
    def call_key(tool: str, arguments: dict) -> str:
        return tool + " " + json.dumps(arguments, sort_keys=True)

    # How many times this exact call was made before.
    def seen_count(self, key: str) -> int:
        if key not in self.calls:
            return 0
        return len(self.calls[key])

    # The step in which this call was first made (only for a call seen before).
    def first_step(self, key: str) -> int:
        return self.calls[key][0]

    def record_call(self, key: str, step: int) -> None:
        if key not in self.calls:
            self.calls[key] = []
        self.calls[key].append(step)

    # ---------- Progress (R5 d) ----------

    # True when at least one of the keys is new to the run. The new keys are remembered,
    # so the same information never counts twice.
    def is_progress(self, progress_keys: list[str]) -> bool:
        progress = False
        for key in progress_keys:
            if key not in self.known_keys:
                self.known_keys.add(key)
                progress = True
        return progress

    # Counts one step. A step with progress makes the budget one bigger, up to most_steps.
    def record_step(self, progress: bool) -> None:
        self.steps_used = self.steps_used + 1
        if progress:
            self.steps_without_progress = 0
            if self.step_budget < self.most_steps:
                self.step_budget = self.step_budget + 1
        else:
            self.steps_without_progress = self.steps_without_progress + 1

    # ---------- The stops ----------

    # R5 (a) to (c), in this order, before each model call. None means "go on".
    #   now_seconds  the current time on the loop's clock
    #   tokens       tokens in plus tokens out of the whole run so far
    def budget_stop(self, now_seconds: float, tokens: int) -> str | None:
        if now_seconds - self.started_seconds >= self.timeout_seconds:
            return "timeout"
        if self.steps_used >= self.step_budget:
            return "step_budget"
        if tokens >= self.token_budget:
            return "token_budget"
        return None

    # R5 (d), after each executed step. None means "go on".
    def progress_stop(self) -> str | None:
        if self.steps_without_progress >= NO_PROGRESS_LIMIT:
            return "no_progress"
        return None

    # The tokens the next model call may still use.
    def tokens_left(self, tokens: int) -> int:
        return self.token_budget - tokens
