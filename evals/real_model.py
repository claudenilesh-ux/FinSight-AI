# The real language models an eval can run against (spec 11e): free local Ollama, or
# Google's Gemini with a key in the git-ignored .env. Both only on Nilesh's computer,
# never in CI or the cloud; "mock" is every other run.

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

from agents.problem_codes import problem_codes, summary_problems  # noqa: E402
from ai.providers import Provider, main_provider  # noqa: E402
from ai.settings import read_settings  # noqa: E402

REAL_MODELS = ["ollama", "gemini"]


def is_real_model(provider: str) -> bool:
    return provider in REAL_MODELS


# The main model of the settings, with LLM_PROVIDER set to `provider` only while the
# settings are read, so a suite in this process gets exactly the model it names.
def real_model_provider(provider: str) -> Provider:
    if not is_real_model(provider):
        raise ValueError(f"Not a real model: {provider!r}.")
    old_value = os.environ.get("LLM_PROVIDER")
    os.environ["LLM_PROVIDER"] = provider
    try:
        settings = read_settings()
    finally:
        if old_value is None:
            del os.environ["LLM_PROVIDER"]
        else:
            os.environ["LLM_PROVIDER"] = old_value
    return main_provider(settings)


# For a real-model run: one line per refused step, with the problems as fixed codes,
# such as "critic 1 check_memo: unsupported:3,digits:1" (Gemini real runs, 2026-12-23).
# The codes say why drafts were refused without printing the model's text.
def refused_step_lines(run: dict) -> list[str]:
    lines = []
    for step in run.get("steps", []):
        problems = summary_problems(step.get("summary"))
        if len(problems) == 0:
            continue
        agent_name = step.get("agent", "memo_agent")
        execution = step.get("execution", 1)
        tool = step.get("tool")
        lines.append(f"{agent_name} {execution} {tool}: {problem_codes(problems)}")
    return lines


def print_refused_steps(provider: str, run: dict) -> None:
    if not is_real_model(provider):
        return
    for line in refused_step_lines(run):
        print(f"          refused {line}")
