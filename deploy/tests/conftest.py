# Shared setup for the tests of the deploy scripts (spec 12c).
#
# deploy/ holds plain scripts (smoke.py, perf.py), not a package. Put that folder on
# sys.path, so a test can write "import perf".
# Run from the project folder: python -m pytest deploy/tests

import sys
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent.parent

if str(DEPLOY) not in sys.path:
    sys.path.insert(0, str(DEPLOY))
