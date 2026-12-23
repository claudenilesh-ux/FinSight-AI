# The agent.step span (spec 11d): one per step of the memo agent and of each review agent.
# Its model.generate span is a child. The tool and the outcome are fixed words, set when
# the step is recorded; a step that ends before a tool is chosen keeps the tool "none".

from contextlib import contextmanager
from uuid import UUID

from observability import tracing


@contextmanager
def step_span(run_id: UUID, step_number: int):
    start_attributes = {
        "finsight.run_id": str(run_id),
        "finsight.step": step_number,
        "finsight.tool": "none",
    }
    with tracing.span("agent.step", start_attributes) as span:
        yield span


def step_span_attributes(tool: str | None, outcome: str) -> None:
    tool_word = tool
    if tool_word is None:
        tool_word = "none"
    tracing.set_current_attributes({"finsight.tool": tool_word, "finsight.outcome": outcome})
