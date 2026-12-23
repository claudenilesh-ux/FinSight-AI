# Shared setup for the tests of the eval tools (spec 09a).
#
# The eval code lives in evals/ as plain scripts (run.py, gate.py, metrics.py, ...),
# not as a package. Put that folder on sys.path, so a test can write "import gate".
# Run from the project folder: .venv/bin/python -m pytest evals/tests

import sys
from pathlib import Path

EVALS = Path(__file__).resolve().parent.parent

if str(EVALS) not in sys.path:
    sys.path.insert(0, str(EVALS))
