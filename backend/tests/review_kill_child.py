"""The child process of the SIGKILL test (spec 08b, R13 (a)). Not a test: its name does
not start with "test_", so pytest never collects it.

It runs the first job of one review run, the way the worker does, until the parent kills
it with SIGKILL. The parent gives it its environment: the finsight_test database, the
mock provider and LLM_MOCK_MODE=slow_cash_flow.

    python tests/review_kill_child.py <run id>
"""

import sys
from pathlib import Path
from uuid import UUID

# The backend folder first on the import path, as when the worker starts there.
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from ai.providers import MockEmbedder, get_provider  # noqa: E402
from jobs.review import run_review  # noqa: E402


def main() -> None:
    run_id = UUID(sys.argv[1])
    result = run_review(run_id, get_provider(), MockEmbedder(), 300)
    # Only reached when nobody killed the child: the parent's setup check then fails.
    print(f"the review ended without a kill: {result}", flush=True)


if __name__ == "__main__":
    main()
