# Shared setup for the tests of the eval tools (spec 09a).
#
# The eval code lives in evals/ as plain scripts (run.py, gate.py, metrics.py, ...),
# not as a package. Put that folder on sys.path, so a test can write "import gate".
# Run from the project folder: .venv/bin/python -m pytest evals/tests
#
# The judge tests (spec 09b, R16) also import the backend's own code, such as
# ai.judge and ai.mock_judge, so backend/ is appended too. It goes at the end, so the
# eval modules of evals/ always come first.

import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent
BACKEND = EVALS.parent / "backend"

if str(EVALS) not in sys.path:
    sys.path.insert(0, str(EVALS))

if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))
