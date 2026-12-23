"""The eval gate (spec 09a, R8 to R10 and R19). Pure: no database and no network.

    python evals/gate.py RESULTS [--baseline PATH]
        Compares a run's results file with the baseline. Exit 0 pass, 1 a score
        problem, 2 not comparable or a file that cannot be read.

    python evals/gate.py --update-baseline RESULTS [--allow-drop] [--baseline PATH]
        Writes the baseline from a full, clean mock run.

    python evals/gate.py --check-baseline-change OLD NEW
        Checks that NEW (this pull request's baseline) did not lower OLD (main's),
        or change a metric's direction, without an accepted_drops entry.

The default baseline is evals/baseline.json. See evals/README.md.
"""

# How to read this file: start at the bottom with main().

import argparse
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASELINE = Path(__file__).parent / "baseline.json"
DECIMALS = 4
ID_PATTERN = r"[a-z0-9_]+"
COMMIT_PATTERN = r"[0-9a-f]{40}"
# "direction": higher_is_better changed; its from and to are true or false, not numbers.
DROP_KINDS = ["value", "pass_mark", "removed", "direction"]

RUN_KEYS = {
    "format", "started_at", "finished_at", "duration_seconds", "git_commit", "git_dirty",
    "provider", "llm_model", "embedding_model", "prompt_versions", "prompts_folder_default",
    "suites", "full_run", "suite_seconds", "rows_passed", "rows_total", "passed", "metrics",
}  # fmt: skip

BASELINE_KEYS = {
    "format", "git_commit", "provider", "llm_model", "embedding_model", "prompt_versions",
    "metrics", "accepted_drops",
}  # fmt: skip

METRIC_KEYS = {"suite", "metric", "value", "detail", "pass_mark", "higher_is_better"}
DROP_KEYS = {"suite", "metric", "kind", "from", "to"}


class GateError(Exception):
    """A file that cannot be read or two runs that cannot be compared (exit 2)."""


@dataclass
class GateReport:
    problems: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    better: list[str] = field(default_factory=list)
    prompt_changes: list[str] = field(default_factory=list)
    not_compared: list[str] = field(default_factory=list)
    unchanged: int = 0
    compared: int = 0
    passed: bool = True


# ---------- Small helpers ----------


def metric_id(item: dict) -> str:
    return f"{item['suite']}/{item['metric']}"


def four(number: float) -> str:
    """A value as printed by the gate: 4 decimals."""
    return f"{number:.{DECIMALS}f}"


def mark_text(pass_mark: float | None) -> str:
    if pass_mark is None:
        return "none"
    return four(pass_mark)


def rounded(number: float | None) -> float | None:
    # Values are compared after rounding to 4 decimals (spec, Decisions, "Margins").
    if number is None:
        return None
    return round(number, DECIMALS)


def short_commit(commit: str | None) -> str:
    if commit is None:
        return "unknown"
    return commit[:7]


def metrics_by_id(document: dict) -> dict[str, dict]:
    found = {}
    for item in document["metrics"]:
        found[metric_id(item)] = item
    return found


def is_worse(old_value: float, new_value: float, higher_is_better: bool) -> bool:
    if higher_is_better:
        return rounded(new_value) < rounded(old_value)
    return rounded(new_value) > rounded(old_value)


def is_better(old_value: float, new_value: float, higher_is_better: bool) -> bool:
    if higher_is_better:
        return rounded(new_value) > rounded(old_value)
    return rounded(new_value) < rounded(old_value)


def is_weaker_mark(old_mark: float | None, new_mark: float | None, higher_is_better: bool) -> bool:
    """A pass mark that lets more through: lower (higher for lower-is-better), or gone."""
    if old_mark is None:
        return False
    if new_mark is None:
        return True
    if higher_is_better:
        return rounded(new_mark) < rounded(old_mark)
    return rounded(new_mark) > rounded(old_mark)


def misses_pass_mark(value: float, pass_mark: float | None, higher_is_better: bool) -> bool:
    if pass_mark is None:
        return False
    if higher_is_better:
        return rounded(value) < rounded(pass_mark)
    return rounded(value) > rounded(pass_mark)


# ---------- Reading and checking files ----------


def is_number(value) -> bool:
    # A bool is an int in Python, but True is not a score.
    if isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)


def is_whole_number(value) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int)


def check_keys(document: dict, expected: set, where: str) -> None:
    if not isinstance(document, dict):
        raise GateError(f"{where} is not a JSON object.")
    unknown = sorted(set(document) - expected)
    missing = sorted(expected - set(document))
    if unknown:
        raise GateError(f"{where} has unknown keys: {', '.join(unknown)}.")
    if missing:
        raise GateError(f"{where} lacks the keys: {', '.join(missing)}.")


def check_text(document: dict, key: str, where: str) -> None:
    if not isinstance(document[key], str):
        raise GateError(f"{where}: '{key}' must be text.")


def check_bool(document: dict, key: str, where: str, null_allowed: bool = False) -> None:
    value = document[key]
    if value is None and null_allowed:
        return
    if not isinstance(value, bool):
        raise GateError(f"{where}: '{key}' must be true or false.")


def check_commit(document: dict, where: str) -> None:
    commit = document["git_commit"]
    if commit is None:
        return
    if not isinstance(commit, str) or re.fullmatch(COMMIT_PATTERN, commit) is None:
        raise GateError(f"{where}: 'git_commit' must be 40 hex characters or null.")


def check_prompt_versions(document: dict, where: str) -> None:
    versions = document["prompt_versions"]
    if not isinstance(versions, dict):
        raise GateError(f"{where}: 'prompt_versions' must be an object.")
    for name, version in versions.items():
        if not is_whole_number(version):
            raise GateError(f"{where}: prompt '{name}' must have a whole version number.")


def check_metric(item, where: str) -> None:
    check_keys(item, METRIC_KEYS, f"{where}, a metric")
    for key in ["suite", "metric"]:
        if not isinstance(item[key], str) or re.fullmatch(ID_PATTERN, item[key]) is None:
            raise GateError(f"{where}: a metric's '{key}' may use only a-z, 0-9 and _.")
    name = metric_id(item)
    if not is_number(item["value"]):
        raise GateError(f"{where}: {name} has a value that is not a finite number.")
    if item["pass_mark"] is not None and not is_number(item["pass_mark"]):
        raise GateError(f"{where}: {name} has a pass mark that is not a finite number.")
    if not isinstance(item["detail"], str):
        raise GateError(f"{where}: {name} has a detail that is not text.")
    if not isinstance(item["higher_is_better"], bool):
        raise GateError(f"{where}: {name} has a 'higher_is_better' that is not true or false.")


def check_metrics(document: dict, where: str) -> None:
    items = document["metrics"]
    if not isinstance(items, list):
        raise GateError(f"{where}: 'metrics' must be a list.")
    seen = set()
    for item in items:
        check_metric(item, where)
        name = metric_id(item)
        if name in seen:
            raise GateError(f"{where}: {name} appears twice.")
        seen.add(name)


def check_drop(entry, where: str) -> None:
    check_keys(entry, DROP_KEYS, f"{where}, an accepted_drops entry")
    for key in ["suite", "metric"]:
        if not isinstance(entry[key], str) or re.fullmatch(ID_PATTERN, entry[key]) is None:
            raise GateError(f"{where}: an accepted_drops entry's '{key}' is not a valid id.")
    if entry["kind"] not in DROP_KINDS:
        raise GateError(f"{where}: an accepted_drops entry has an unknown kind.")
    for key in ["from", "to"]:
        if entry["kind"] == "direction":
            # A direction entry names the old and the new higher_is_better.
            if not isinstance(entry[key], bool):
                raise GateError(f"{where}: a direction entry's '{key}' must be true or false.")
        elif entry[key] is not None and not is_number(entry[key]):
            raise GateError(f"{where}: an accepted_drops entry's '{key}' is not a finite number.")


def check_common(document: dict, where: str) -> None:
    # The keys a results file and a baseline file share.
    if document["format"] != 1 or isinstance(document["format"], bool):
        raise GateError(f"{where}: 'format' must be 1.")
    check_commit(document, where)
    for key in ["provider", "llm_model", "embedding_model"]:
        check_text(document, key, where)
    check_prompt_versions(document, where)
    check_metrics(document, where)


def check_results(document, where: str) -> None:
    check_keys(document, RUN_KEYS, where)
    check_common(document, where)
    for key in ["started_at", "finished_at"]:
        check_text(document, key, where)
    for key in ["prompts_folder_default", "full_run", "passed"]:
        check_bool(document, key, where)
    check_bool(document, "git_dirty", where, null_allowed=True)
    if not is_number(document["duration_seconds"]):
        raise GateError(f"{where}: 'duration_seconds' must be a finite number.")
    for key in ["rows_passed", "rows_total"]:
        if not is_whole_number(document[key]):
            raise GateError(f"{where}: '{key}' must be a whole number.")
    if not isinstance(document["suites"], list):
        raise GateError(f"{where}: 'suites' must be a list.")
    for suite in document["suites"]:
        if not isinstance(suite, str) or re.fullmatch(ID_PATTERN, suite) is None:
            raise GateError(f"{where}: 'suites' holds a name that is not a valid id.")
    if not isinstance(document["suite_seconds"], dict):
        raise GateError(f"{where}: 'suite_seconds' must be an object.")


def check_baseline(document, where: str) -> None:
    check_keys(document, BASELINE_KEYS, where)
    check_common(document, where)
    if len(document["metrics"]) == 0:
        raise GateError(f"{where} has no metrics: an empty baseline proves nothing.")
    if not isinstance(document["accepted_drops"], list):
        raise GateError(f"{where}: 'accepted_drops' must be a list.")
    for entry in document["accepted_drops"]:
        check_drop(entry, where)


def refuse_nan_text(text: str):
    # json.loads accepts NaN, Infinity and -Infinity; a score must be finite.
    raise GateError(f"the value {text} is not a finite number")


def read_json(path, kind: str) -> dict:
    """Read and check a results file (kind "results") or a baseline file (kind "baseline")."""
    where = f"The {kind} file {path}"
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise GateError(f"{where} cannot be read ({type(error).__name__}).") from None
    try:
        document = json.loads(text, parse_constant=refuse_nan_text)
    except GateError as error:
        raise GateError(f"{where}: {error}.") from None
    except ValueError:
        raise GateError(f"{where} is not valid JSON.") from None

    if kind == "results":
        check_results(document, where)
    elif kind == "baseline":
        check_baseline(document, where)
    else:
        raise GateError(f"Unknown file kind {kind!r}.")
    return document


# ---------- Comparing a run with the baseline (R8) ----------


def check_comparable(run: dict, baseline: dict) -> None:
    if run["provider"] != baseline["provider"]:
        raise GateError(
            f"Not comparable: the run used provider {run['provider']}, "
            f"the baseline {baseline['provider']}."
        )
    if run["embedding_model"] != baseline["embedding_model"]:
        raise GateError(
            f"Not comparable: the run used embedding {run['embedding_model']}, "
            f"the baseline {baseline['embedding_model']}."
        )


def prompt_change_lines(run: dict, baseline: dict) -> list[str]:
    old_versions = baseline["prompt_versions"]
    new_versions = run["prompt_versions"]
    names = sorted(set(old_versions) | set(new_versions))
    lines = []
    for name in names:
        if name not in new_versions:
            lines.append(f"prompt removed: {name} v{old_versions[name]}")
        elif name not in old_versions:
            lines.append(f"prompt added: {name} v{new_versions[name]}")
        elif old_versions[name] != new_versions[name]:
            lines.append(f"prompt changed: {name} v{old_versions[name]} -> v{new_versions[name]}")
    return lines


def compared_suites(run: dict, baseline: dict) -> tuple[set[str], list[str]]:
    """Which baseline suites this run is judged on, and which it is not (named suites)."""
    baseline_suites = set()
    for item in baseline["metrics"]:
        baseline_suites.add(item["suite"])

    # A full run is judged on every baseline suite, also one it lacks (missing).
    if run["full_run"]:
        return baseline_suites, []

    compared = set()
    not_compared = []
    for suite in sorted(baseline_suites):
        if suite in run["suites"]:
            compared.add(suite)
        else:
            not_compared.append(suite)
    return compared, not_compared


def metric_problems(old: dict, new: dict) -> list[str]:
    """The FAIL lines for one metric that is in both the baseline and the run."""
    name = metric_id(old)
    direction = old["higher_is_better"]
    if new["higher_is_better"] != direction:
        return [f"FAIL  {name}: direction changed"]

    problems = []
    if is_worse(old["value"], new["value"], direction):
        sign = ">=" if direction else "<="
        problems.append(
            f"FAIL  {name}: {four(old['value'])} -> {four(new['value'])} "
            f"(allowed: {sign} {four(old['value'])})"
        )
    if misses_pass_mark(new["value"], new["pass_mark"], direction):
        side = "below" if direction else "above"
        problems.append(
            f"FAIL  {name}: {four(new['value'])} is {side} its pass mark {four(new['pass_mark'])}"
        )
    if is_weaker_mark(old["pass_mark"], new["pass_mark"], direction):
        problems.append(
            f"FAIL  {name}: pass mark weakened "
            f"{mark_text(old['pass_mark'])} -> {mark_text(new['pass_mark'])}"
        )
    return problems


def compare(run: dict, baseline: dict) -> GateReport:
    """Compare a checked results file with a checked baseline (R8). Pure."""
    check_comparable(run, baseline)
    report = GateReport()
    report.prompt_changes = prompt_change_lines(run, baseline)

    suites, not_compared = compared_suites(run, baseline)
    report.not_compared = not_compared
    run_metrics = metrics_by_id(run)
    baseline_metrics = metrics_by_id(baseline)

    for name, old in baseline_metrics.items():
        if old["suite"] not in suites:
            continue
        report.compared += 1
        new = run_metrics.get(name)
        if new is None:
            report.problems.append(f"FAIL  {name}: missing from this run")
            continue

        problems = metric_problems(old, new)
        report.problems.extend(problems)
        if problems:
            continue
        if is_better(old["value"], new["value"], old["higher_is_better"]):
            report.better.append(
                f"better {name}: {four(old['value'])} -> {four(new['value'])} "
                "(update the baseline with --update-baseline)"
            )
        else:
            report.unchanged += 1

    for name, new in run_metrics.items():
        if name not in baseline_metrics:
            report.new.append(
                f"new   {name}: {four(new['value'])} "
                "(not gated yet; add it with --update-baseline)"
            )

    report.passed = len(report.problems) == 0
    return report


def problems_text(number: int) -> str:
    if number == 1:
        return "1 problem"
    return f"{number} problems"


def report_lines(run: dict, baseline: dict, report: GateReport) -> list[str]:
    """The gate's printed report, in the line forms of the spec (R9)."""
    lines = [
        f"Eval gate: run {short_commit(run['git_commit'])} "
        f"vs baseline {short_commit(baseline['git_commit'])} "
        f"(provider {run['provider']}, embedding {run['embedding_model']})"
    ]
    if run["llm_model"] != baseline["llm_model"]:
        lines.append(
            f"  model: {baseline['llm_model']} -> {run['llm_model']} (information only)"
        )
    for line in report.prompt_changes:
        lines.append("  " + line)
    for line in report.problems:
        lines.append("  " + line)
    for line in report.new:
        lines.append("  " + line)
    for line in report.better:
        lines.append("  " + line)
    if report.not_compared:
        names = ", ".join(report.not_compared)
        lines.append(f"  not compared: {names} (this run did not include them)")
    lines.append(f"  unchanged: {report.unchanged}")

    if report.passed:
        lines.append(f"Gate: PASS ({report.compared} metrics compared)")
    else:
        lines.append(f"Gate: FAIL ({problems_text(len(report.problems))})")
    return lines


def run_gate(results_path, baseline_path) -> tuple[int, list[str]]:
    """Run the gate on two files without printing. Returns (exit code, lines to print).

    run.py calls this before recording, so the record carries the gate's result:
    exit code 0 is "pass", 1 is "fail" and 2 is "error".
    """
    try:
        run = read_json(results_path, "results")
        baseline = read_json(baseline_path, "baseline")
        report = compare(run, baseline)
    except GateError as error:
        return 2, [f"Gate: ERROR: {error}"]

    lines = report_lines(run, baseline, report)
    if report.passed:
        return 0, lines
    return 1, lines


# ---------- Writing the baseline (R10) ----------


def drop_entry(old: dict, kind: str, to_value: float | None) -> dict:
    if kind == "pass_mark":
        from_value = old["pass_mark"]
    else:
        from_value = old["value"]
    return {
        "suite": old["suite"],
        "metric": old["metric"],
        "kind": kind,
        "from": rounded(from_value),
        "to": rounded(to_value),
    }


def direction_entry(old: dict, new: dict) -> dict:
    # A changed direction: from and to are the old and the new higher_is_better.
    return {
        "suite": old["suite"],
        "metric": old["metric"],
        "kind": "direction",
        "from": old["higher_is_better"],
        "to": new["higher_is_better"],
    }


def baseline_drops(old_baseline: dict, new_metrics: dict[str, dict]) -> list[dict]:
    """Every metric of the old baseline that the new metrics lower, weaken, drop or flip.

    "Worse" is judged by the old baseline's direction, the same rule as R19. A changed
    direction is a change of its own (kind "direction"): under a flipped direction a
    worse value looks better, so the values are not compared then.
    """
    drops = []
    old_items = sorted(old_baseline["metrics"], key=suite_then_metric)
    for old in old_items:
        new = new_metrics.get(metric_id(old))
        if new is None:
            drops.append(drop_entry(old, "removed", None))
            continue
        if new["higher_is_better"] != old["higher_is_better"]:
            drops.append(direction_entry(old, new))
            continue
        direction = old["higher_is_better"]
        if is_worse(old["value"], new["value"], direction):
            drops.append(drop_entry(old, "value", new["value"]))
        if is_weaker_mark(old["pass_mark"], new["pass_mark"], direction):
            drops.append(drop_entry(old, "pass_mark", new["pass_mark"]))
    return drops


def bool_text(value: bool) -> str:
    if value:
        return "true"
    return "false"


def drop_text(entry: dict) -> str:
    name = f"{entry['suite']}/{entry['metric']}"
    if entry["kind"] == "direction":
        return (
            f"{name}: baseline direction changed "
            f"higher_is_better {bool_text(entry['from'])} -> {bool_text(entry['to'])}"
        )
    if entry["kind"] == "removed":
        to_text = "missing"
    else:
        to_text = mark_text(entry["to"])
    return f"{name}: baseline {entry['kind']} lowered {mark_text(entry['from'])} -> {to_text}"


def suite_then_metric(item: dict) -> tuple[str, str]:
    return (item["suite"], item["metric"])


def baseline_metric(item: dict) -> dict:
    # The run's metric, with its numbers rounded to 4 decimals.
    return {
        "suite": item["suite"],
        "metric": item["metric"],
        "value": rounded(item["value"]),
        "detail": item["detail"],
        "pass_mark": rounded(item["pass_mark"]),
        "higher_is_better": item["higher_is_better"],
    }


def baseline_document(run: dict, accepted_drops: list[dict]) -> dict:
    items = []
    for item in sorted(run["metrics"], key=suite_then_metric):
        items.append(baseline_metric(item))
    return {
        "format": 1,
        "git_commit": run["git_commit"],
        "provider": run["provider"],
        "llm_model": run["llm_model"],
        "embedding_model": run["embedding_model"],
        "prompt_versions": run["prompt_versions"],
        "metrics": items,
        "accepted_drops": accepted_drops,
    }


# The embedding model of every CI run (the same name as in run.py).
MOCK_EMBEDDING_MODEL = "mock-hash-v1"


def refusal_reason(run: dict) -> str | None:
    """Why a run cannot become the baseline, or None when it can."""
    if not run["full_run"]:
        return "it is not a full run (it named suites)"
    if run["provider"] != "mock":
        return f"its provider is {run['provider']}, not mock"
    # CI always uses the mock embedding; a baseline from another one could never be compared.
    if run["embedding_model"] != MOCK_EMBEDDING_MODEL:
        return f"its embedding model is {run['embedding_model']}, not {MOCK_EMBEDDING_MODEL}"
    if not run["prompts_folder_default"]:
        return "it used another prompts folder (--prompts-folder)"
    if not run["passed"] or run["rows_passed"] != run["rows_total"]:
        return "some rows failed"
    if len(run["metrics"]) == 0:
        return "it has no metrics"
    return None


def write_text_safely(path: Path, text: str) -> None:
    # Write a temporary file first, then swap it in, so a crash never leaves half a file.
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def update_baseline(results_path, baseline_path, allow_drop: bool) -> int:
    try:
        run = read_json(results_path, "results")
        previous = None
        # A missing baseline is allowed only here: the first baseline is written.
        if Path(baseline_path).exists():
            previous = read_json(baseline_path, "baseline")
    except GateError as error:
        print(f"Baseline not written: {error}")
        return 2

    reason = refusal_reason(run)
    if reason is not None:
        print(f"Baseline not written: {reason}.")
        return 2

    drops = []
    if previous is not None:
        drops = baseline_drops(previous, metrics_by_id(run))
    if drops and not allow_drop:
        print("Baseline not written: this run would lower the baseline.")
        for entry in drops:
            print(f"  {drop_text(entry)}")
        print("To accept these drops on purpose, add --allow-drop (they are named in accepted_drops).")
        return 2

    document = baseline_document(run, drops)
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    write_text_safely(Path(baseline_path), text)
    print(f"Baseline written: {baseline_path} ({len(document['metrics'])} metrics).")
    for entry in drops:
        print(f"  accepted drop: {drop_text(entry)}")
    return 0


# ---------- Checking a baseline change against main's (R19) ----------


def same_number(first, second) -> bool:
    # true and false (a direction entry) are compared as they are, never as 1 and 0.
    if isinstance(first, bool) or isinstance(second, bool):
        return first is second
    if first is None or second is None:
        return first is None and second is None
    return rounded(first) == rounded(second)


def is_accepted(entry: dict, accepted_drops: list[dict]) -> bool:
    for accepted in accepted_drops:
        if accepted["suite"] != entry["suite"]:
            continue
        if accepted["metric"] != entry["metric"]:
            continue
        if accepted["kind"] != entry["kind"]:
            continue
        if same_number(accepted["from"], entry["from"]) and same_number(accepted["to"], entry["to"]):
            return True
    return False


def check_baseline_change(old: dict | None, new: dict) -> list[str]:
    """The FAIL lines for every lowering of OLD that NEW's accepted_drops does not name."""
    if old is None:
        return []
    problems = []
    for entry in baseline_drops(old, metrics_by_id(new)):
        if not is_accepted(entry, new["accepted_drops"]):
            problems.append(f"FAIL  {drop_text(entry)} without an accepted_drops entry")
    return problems


def read_old_baseline(path) -> dict | None:
    # CI writes an empty file when main has no baseline yet (R16).
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as error:
        raise GateError(f"The baseline file {path} cannot be read ({type(error).__name__}).") from None
    if text.strip() == "":
        return None
    return read_json(path, "baseline")


def check_change(old_path, new_path) -> int:
    try:
        old = read_old_baseline(old_path)
        new = read_json(new_path, "baseline")
    except GateError as error:
        print(f"Baseline change: ERROR: {error}")
        return 2

    if old is None:
        print("No baseline on main yet; nothing to compare.")
        return 0

    problems = check_baseline_change(old, new)
    for line in problems:
        print(line)
    if problems:
        print(f"Baseline change: FAIL ({problems_text(len(problems))})")
        return 1
    print("Baseline change: PASS")
    return 0


# ---------- Command line ----------


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="evals/gate.py", description="The eval gate (spec 09a).")
    parser.add_argument("results", nargs="?", help="the results file of a run")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE), help="the baseline file")
    parser.add_argument("--update-baseline", metavar="RESULTS", help="write the baseline from a run")
    parser.add_argument("--allow-drop", action="store_true", help="accept lower values or a changed direction on purpose")
    parser.add_argument(
        "--check-baseline-change",
        nargs=2,
        metavar=("OLD", "NEW"),
        help="check NEW did not lower OLD without an accepted_drops entry",
    )
    return parser.parse_args(arguments)


def count_modes(options: argparse.Namespace) -> int:
    modes = 0
    if options.results is not None:
        modes += 1
    if options.update_baseline is not None:
        modes += 1
    if options.check_baseline_change is not None:
        modes += 1
    return modes


def main(arguments: list[str]) -> int:
    try:
        options = parse_arguments(arguments)
    except SystemExit as stop:
        # argparse prints its own message; a wrong command line is exit 2.
        return 2 if stop.code else 0

    if count_modes(options) != 1:
        print("Give exactly one of: RESULTS, --update-baseline RESULTS, --check-baseline-change OLD NEW.")
        return 2
    if options.allow_drop and options.update_baseline is None:
        print("--allow-drop goes only with --update-baseline.")
        return 2

    if options.update_baseline is not None:
        return update_baseline(options.update_baseline, options.baseline, options.allow_drop)
    if options.check_baseline_change is not None:
        old_path, new_path = options.check_baseline_change
        return check_change(old_path, new_path)

    code, lines = run_gate(options.results, options.baseline)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
