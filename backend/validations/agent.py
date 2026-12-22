# The shape of an agent run and its steps, as the API sends them back
# (spec 07, Shared contract). Starting a run takes no body, so there is no request model.

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from agents.safeguards import AGENT_TOKEN_BUDGET, MOST_STEPS

RunStatus = Literal["queued", "running", "completed", "stopped"]
StepOutcome = Literal["ok", "tool_error", "refused", "repeated", "stopped", "model_error"]

# The fixed limits of every run, sent with it so the screen can show "step 3 of at most 16".
# Taken from agents/safeguards.py, so the screen and the loop never differ.
MOST_STEPS_SHOWN = MOST_STEPS
TOKEN_BUDGET_SHOWN = AGENT_TOKEN_BUDGET


# One model call of the run: the tool it chose, what came of it, and its cost.
# summary never holds page or chunk text (R14).
class AgentStep(BaseModel):
    step_number: int
    # Empty when the model gave no usable action (outcome "model_error").
    tool: str | None
    arguments: dict | None
    outcome: StepOutcome
    progress: bool
    summary: dict
    tokens_in: int
    tokens_out: int
    attempts: int
    latency_ms: int
    created_at: datetime


class AgentRun(BaseModel):
    id: UUID
    case_id: UUID
    status: RunStatus
    # Both empty while the run is queued or running; one fixed message per reason.
    stop_reason: str | None
    stop_message: str | None
    trace_id: str
    model: str | None
    prompt_version: str | None
    steps_used: int
    step_budget: int
    most_steps: int = MOST_STEPS_SHOWN
    tokens_in: int
    tokens_out: int
    token_budget: int = TOKEN_BUDGET_SHOWN
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # The memo of a completed run; empty for every other run.
    memo_id: UUID | None


# One run with every step, in order.
class AgentRunDetail(AgentRun):
    steps: list[AgentStep]
