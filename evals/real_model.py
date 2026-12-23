# The real language models an eval can run against (spec 11e): free local Ollama, or
# Google's Gemini with a key in the git-ignored .env. Both only on Nilesh's computer,
# never in CI or the cloud; "mock" is every other run.

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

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
