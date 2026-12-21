"""The round log: counts the rounds of a feature and says CONTINUE or STOP.

The rules are in specs/01-loop-safeguards.md. Examples:
    rounds.py start 01 --size M
    rounds.py add 01 --check verifier --open "R3, test_login"
    rounds.py show 01
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

START_BUDGET = {"S": 3, "M": 4, "L": 5}
MAX_STAGE_ROUNDS = 6
MAX_FEATURE_ROUNDS = 12
MAX_ROUNDS_WITHOUT_PROGRESS = 2
MAX_RETURNS = 2
CHECKS = ("verifier", "judge", "review")

RUNS = Path(os.environ.get("LOOP_RUNS_DIR") or Path(__file__).parent / "runs")


# Exit code 2 means wrong use. The log is not changed.
def fail(message):
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(2)


# ---------- Reading and writing the log ----------


def log_path(feature):
    # The feature becomes a file name, so it must not contain "/" or "..".
    if not re.fullmatch(r"[A-Za-z0-9-]+", feature):
        fail("a feature number has only letters, digits and '-'")
    return RUNS / f"{feature}.json"


def load(feature):
    path = log_path(feature)
    if not path.exists():
        fail(f"feature {feature} has no log yet, use 'start' first")
    try:
        return json.loads(path.read_text())
    except ValueError:
        fail(f"the log {path} is damaged")


def load_running(feature):
    log = load(feature)
    if log["ended"]:
        fail("this log has ended, only 'show' and 'resume' work")
    return log


# Write a second file and swap it in, so an interrupted write never damages the log.
def save(feature, log):
    path = log_path(feature)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(log, indent=2))
    temporary.replace(path)


# ---------- The rules ----------


# Each check has its own stage, because the checks look for different things.
def new_stage(size):
    return {
        "open": [],
        "budget": START_BUDGET[size],
        "rounds": 0,
        "best": None,  # The lowest number of open problems in this stage.
        "without_progress": 0,
    }


# Used by "start" and "resume".
def reset_limits(log):
    log["feature_rounds"] = 0
    log["returns"] = {}  # How many times each problem came back.
    log["ended"] = False
    # After "resume" the limits are new, but the open problems are still open.
    old_stages = log.get("stages", {})
    log["stages"] = {}
    for check in CHECKS:
        log["stages"][check] = new_stage(log["size"])
        if check in old_stages:
            log["stages"][check]["open"] = old_stages[check]["open"]


def rounds_left(log, stage):
    left_in_stage = stage["budget"] - stage["rounds"]
    left_in_feature = MAX_FEATURE_ROUNDS - log["feature_rounds"]
    return min(left_in_stage, left_in_feature)


def continue_answer(left):
    word = "round" if left == 1 else "rounds"
    return f"CONTINUE ({left} {word} left)"


def read_problems(text):
    problems = []
    for part in text.split(","):
        problem = " ".join(part.split()).lower()  # No line breaks inside an id.
        if not problem:
            fail("a problem id is empty, write '--open none' if nothing is open")
        if "|" in problem:
            fail("a problem id cannot contain '|', because it would break the table")
        if problem not in problems:
            problems.append(problem)
    if problems == ["none"]:
        return []
    if "none" in problems:
        fail("'none' cannot be used together with a problem id")
    return problems


# The open problems of all checks together.
def all_open(log):
    problems = []
    for check in CHECKS:
        problems += log["stages"][check]["open"]
    return problems


# Compare with the last time this check ran, and remember the problems for the next time.
def compare(log, stage, problems):
    fixed = [problem for problem in stage["open"] if problem not in problems]
    open_before = all_open(log)
    new = []
    returned = []
    for problem in problems:
        if problem not in log["seen"]:
            new.append(problem)
            log["seen"].append(problem)
        elif problem not in open_before:
            returned.append(problem)
            log["returns"][problem] = log["returns"].get(problem, 0) + 1
    stage["open"] = problems
    return {"Open": problems, "Fixed": fixed, "New": new, "Returned": returned}


def count_round(log, stage):
    stage["rounds"] += 1
    log["feature_rounds"] += 1
    number = len(stage["open"])
    if stage["best"] is None:  # The first round has nothing to compare with.
        stage["best"] = number
    elif number < stage["best"]:
        stage["best"] = number
        stage["without_progress"] = 0
        stage["budget"] = min(stage["budget"] + 1, MAX_STAGE_ROUNDS)
    else:
        stage["without_progress"] += 1


# The order matters: the first rule that fits is the reason. None means go on.
def stop_reason(log, stage):
    for times in log["returns"].values():
        if times >= MAX_RETURNS:
            return "REPEATED"
    if stage["without_progress"] >= MAX_ROUNDS_WITHOUT_PROGRESS:
        return "NO_PROGRESS"
    if rounds_left(log, stage) <= 0:
        return "BUDGET"
    return None


# A clean check has "-" as its round number in the history.
def was_clean_before(log, check):
    for row in log["history"]:
        if row["step"] == check and row["round"] == "-":
            return True
    return False


def everything_is_clean(log):
    # A check that never ran also has no open problems, so that alone is not enough.
    if not was_clean_before(log, "verifier") or not was_clean_before(log, "judge"):
        return False
    return not all_open(log)


def answer_for_clean_check(log, check):
    log["stages"][check] = new_stage(log["size"])
    # The review must come last, so that it has seen every fix.
    if check == "review" and everything_is_clean(log):
        log["ended"] = True
        return "STOP: DONE"
    return f"CONTINUE ({check} is clean)"


def answer_for_round(log, stage):
    count_round(log, stage)
    reason = stop_reason(log, stage)
    if reason:
        log["ended"] = True
        return f"STOP: {reason}"
    return continue_answer(rounds_left(log, stage))


# ---------- Printing ----------


def add_row(log, number, step, details, answer):
    row = {"round": number, "step": step, "details": details, "answer": answer}
    log["history"].append(row)
    log["answer"] = answer


# A Markdown table, so it can be copied into the spec. The answer is the last line.
def print_rows(log, rows):
    if rows:
        print("| Round | Step | Details | Answer |")
        print("|---|---|---|---|")
    for row in rows:
        print(f"| {row['round']} | {row['step']} | {row['details']} | {row['answer']} |")
    print(log["answer"])


def describe(changes):
    parts = []
    for name, problems in changes.items():
        parts.append(f"{name}: {', '.join(problems) or 'none'}")
    return "; ".join(parts)


def read_why(text):
    # One line without "|", so it fits in the table.
    why = " ".join(text.replace("|", "/").split())
    if not why:
        fail("--why needs a reason")
    return why


# ---------- The commands ----------


def start(words):
    if log_path(words.feature).exists():
        fail(f"feature {words.feature} was already started")
    log = {"size": words.size, "seen": [], "history": []}
    reset_limits(log)
    log["answer"] = continue_answer(START_BUDGET[log["size"]])
    save(words.feature, log)
    print_rows(log, [])


def add(words):
    log = load_running(words.feature)
    problems = read_problems(words.open)
    stage = log["stages"][words.check]
    changes = compare(log, stage, problems)
    if problems:
        answer = answer_for_round(log, stage)
        number = log["feature_rounds"]
    else:
        answer = answer_for_clean_check(log, words.check)
        number = "-"  # A clean check uses no round.
    add_row(log, number, words.check, describe(changes), answer)
    save(words.feature, log)
    print_rows(log, log["history"][-1:])


def stop(words):
    log = load_running(words.feature)
    log["ended"] = True
    add_row(log, "-", "stop", read_why(words.why), "STOP: BLOCKED")
    save(words.feature, log)
    print_rows(log, log["history"][-1:])


def resume(words):
    log = load(words.feature)
    if not log["ended"]:
        fail("this log has not ended, so there is nothing to resume")
    reset_limits(log)
    answer = continue_answer(START_BUDGET[log["size"]])
    add_row(log, "-", "resume", read_why(words.why), answer)
    save(words.feature, log)
    print_rows(log, log["history"][-1:])


def show(words):
    log = load(words.feature)
    print_rows(log, log["history"])


COMMANDS = {"start": start, "add": add, "stop": stop, "resume": resume, "show": show}


# argparse also uses exit code 2 for wrong use.
def read_words():
    parser = argparse.ArgumentParser(description="The round log of a feature.")
    commands = parser.add_subparsers(dest="command", required=True)
    options = {}
    for name in COMMANDS:
        options[name] = commands.add_parser(name)
        options[name].add_argument("feature")
    options["start"].add_argument("--size", required=True, choices=list(START_BUDGET))
    options["add"].add_argument("--check", required=True, choices=CHECKS)
    options["add"].add_argument("--open", required=True, help="problem ids with commas, or none")
    options["stop"].add_argument("--why", required=True)
    options["resume"].add_argument("--why", required=True)
    return parser.parse_args()


if __name__ == "__main__":
    words = read_words()
    COMMANDS[words.command](words)
