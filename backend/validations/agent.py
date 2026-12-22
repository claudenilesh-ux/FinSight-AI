# The shape of an agent run, its steps and its agents, as the API sends them back
# (spec 07 and spec 08a, Shared contract). Starting a run takes no body, so there is
# no request model.

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from agents.safeguards import AGENT_TOKEN_BUDGET, MOST_STEPS

RunStatus = Literal["queued", "running", "completed", "stopped"]
# "single": spec 07's memo agent. "review": spec 08a's team of agents.
RunKind = Literal["single", "review"]
TaskStatus = Literal["running", "completed", "stopped", "skipped"]
StepOutcome = Literal["ok", "tool_error", "refused", "repeated", "stopped", "model_error"]

# The fixed limits of a single run, sent with it so the screen can show "step 3 of at
# most 16". Taken from agents/safeguards.py, so the screen and the loop never differ.
# A review run has its own limits (agents/review_agents.py); the route picks by kind.
MOST_STEPS_SHOWN = MOST_STEPS
TOKEN_BUDGET_SHOWN = AGENT_TOKEN_BUDGET


# One model call of the run: the agent that made it, the tool it chose, what came of
# it, and its cost. summary never holds page or chunk text (R14).
class AgentStep(BaseModel):
    # "memo_agent" for a single run, else one of the review's agents.
    agent: str
    # The agent's name as the screen shows it, so the web app needs no copy of the labels.
    agent_label: str
    # Which execution of the agent (the writer runs again when the critic sends it back).
    execution: int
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


# One execution of one agent of a review: its status, its use and its times.
class AgentTask(BaseModel):
    agent: str
    label: str
    execution: int
    status: TaskStatus
    # Both empty while the agent is running; one fixed message per reason.
    stop_reason: str | None
    stop_message: str | None
    steps_used: int
    step_budget: int
    tokens_in: int
    tokens_out: int
    # From the execution's first successful model call. Empty for the critic and a
    # skipped agent.
    model: str | None
    prompt_version: str | None
    started_at: datetime
    finished_at: datetime | None


class AgentRun(BaseModel):
    id: UUID
    case_id: UUID
    kind: RunKind
    status: RunStatus
    # Both empty while the run is queued or running; one fixed message per reason.
    stop_reason: str | None
    stop_message: str | None
    # The review agent that stopped the run; set exactly when the reason is "agent_stopped".
    stopped_agent: str | None
    trace_id: str
    model: str | None
    prompt_version: str | None
    steps_used: int
    step_budget: int
    # No defaults: the route sets both from the run's kind (16 and 60,000 for a single
    # run, 32 and 69,000 for a review).
    most_steps: int
    tokens_in: int
    tokens_out: int
    token_budget: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # The memo of a completed run; empty for every other run.
    memo_id: UUID | None
    # How many times a review was resumed after its worker died (0 to 2, spec 08b).
    # Always 0 for a single run. The lease and the claim count are never shown.
    resumes: int


# One run with every step and, for a review, every agent execution, in order.
# A single run has no agents (an empty list).
class AgentRunDetail(AgentRun):
    steps: list[AgentStep]
    agents: list[AgentTask]
