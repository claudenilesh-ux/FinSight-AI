"""The proof that the eval gate blocks a worse prompt (spec 09a, R15).

    python evals/prove_gate.py

It changes only a prompt, as a real regression would:
  1. copies backend/ai/prompts/*.md and evals/worse_prompts/explain_ratio.v900.md
     (explain_ratio without its rule "do not invent a number") into a temporary folder,
  2. runs the explanations suite with that folder:
     run.py explanations --prompts-folder <folder> --no-record --results <file>
     (that run fails its rows, which proves nothing about the gate yet),
  3. runs the gate on its results file: gate.py <file>,
  4. passes only if the gate failed (exit 1) with the expected lines.

Exit 0: "Proof: PASS". Exit 1: the gate did not block the prompt, or the proof could
not be set up ("Proof: NOT RUN"; never checked is not a pass).
"""

# How to read this file: start at the bottom with main().

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EVALS = Path(__file__).resolve().parent
PROJECT = EVALS.parent
DEFAULT_PROMPTS = PROJECT / "backend" / "ai" / "prompts"
WORSE_PROMPT = EVALS / "worse_prompts" / "explain_ratio.v900.md"
WORSE_VERSION = 900

# What the gate must print, worked out by hand in the spec (Evals, P1): 4 of 7 rows pass,
# no explanation is "ok" and all 7 are withheld.
PROMPT_LINE = "prompt changed: explain_ratio v1 -> v900"
EXPECTED_FAIL_LINES = [
    "FAIL  explanations/rows_passed: 1.0000 -> 0.5714 (allowed: >= 1.0000)",
    "FAIL  explanations/rows_passed: 0.5714 is below its pass mark 1.0000",
    "FAIL  explanations/explanations_ok: 1.0000 -> 0.0000 (allowed: >= 1.0000)",
    "FAIL  explanations/explanations_ok: 0.0000 is below its pass mark 1.0000",
    "FAIL  explanations/explanations_withheld: 0.0000 -> 7.0000 (allowed: <= 0.0000)",
    "FAIL  explanations/explanations_withheld: 7.0000 is above its pass mark 0.0000",
]


# The default prompts plus the worse explain_ratio, in a new folder.
def make_prompts_folder(folder: Path) -> None:
    folder.mkdir()
    for path in DEFAULT_PROMPTS.glob("*.md"):
        shutil.copy(path, folder / path.name)
    shutil.copy(WORSE_PROMPT, folder / WORSE_PROMPT.name)


# Run a Python script of this folder. Its output is shown as it comes and also returned.
def run_script(arguments: list[str]) -> tuple[int, str]:
    finished = subprocess.run(
        [sys.executable, *arguments],
        cwd=PROJECT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    print(finished.stdout, end="")
    return finished.returncode, finished.stdout


# Why the eval run cannot prove anything, or None when it is set up as planned.
def setup_problem(results_path: Path) -> str | None:
    if not results_path.exists():
        return "the eval run wrote no results file"
    try:
        results = json.loads(results_path.read_text())
    except ValueError:
        return "the results file is not JSON"
    version = results.get("prompt_versions", {}).get("explain_ratio")
    if version != WORSE_VERSION:
        return f"the run used explain_ratio v{version}, not v{WORSE_VERSION}"
    if results.get("prompts_folder_default") is not False:
        return "the run says it used the default prompts folder"
    return None


# The problems with the gate's answer; an empty list means it blocked the worse prompt.
def gate_problems(exit_code: int, output: str) -> list[str]:
    problems = []
    if exit_code != 1:
        problems.append(f"the gate exited with {exit_code}, not 1 (a score problem)")
    # The gate indents its report lines, so compare them without the spaces around.
    lines = []
    for line in output.splitlines():
        lines.append(line.strip())
    if PROMPT_LINE not in lines:
        problems.append(f"no line '{PROMPT_LINE}'")
    for expected in EXPECTED_FAIL_LINES:
        if expected not in lines:
            problems.append(f"missing: {expected}")
    # Exactly the three expected FAIL groups, nothing else.
    fail_lines = []
    for line in lines:
        if line.startswith("FAIL "):
            fail_lines.append(line)
    if len(fail_lines) != len(EXPECTED_FAIL_LINES):
        problems.append(f"{len(fail_lines)} FAIL lines, expected {len(EXPECTED_FAIL_LINES)}")
    if "Gate: FAIL (" not in output:
        problems.append("no 'Gate: FAIL' verdict")
    return problems


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="finsight-prove-gate-") as temporary:
        folder = Path(temporary).resolve()
        prompts = folder / "prompts"
        results_path = folder / "eval-results.json"
        make_prompts_folder(prompts)

        print("1. The explanations suite with the worse explain_ratio prompt (v900):")
        run_arguments = [
            str(EVALS / "run.py"), "explanations", "--prompts-folder", str(prompts),
            "--no-record", "--results", str(results_path),
        ]  # fmt: skip
        run_script(run_arguments)

        problem = setup_problem(results_path)
        if problem is not None:
            print(f"\nProof: NOT RUN ({problem})")
            return 1

        print("\n2. The gate on that run:")
        exit_code, output = run_script([str(EVALS / "gate.py"), str(results_path)])

    problems = gate_problems(exit_code, output)
    if problems:
        print("\nProof: FAIL (the gate did not block the worse prompt as expected)")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print("\nProof: PASS (the gate blocked the worse prompt)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
