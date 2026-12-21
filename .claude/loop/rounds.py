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


def start_stage(log):
    log["budget"] = START_BUDGET[log["size"]]
    log["stage_rounds"] = 0
    log["best"] = None  # The lowest number of open problems in this stage.
    log["without_progress"] = 0


# Used by "start" and "resume".
def reset_limits(log):
    log["feature_rounds"] = 0
    log["returns"] = {}  # How many times each problem came back.
    log["ended"] = False
    start_stage(log)


def rounds_left(log):
    left_in_stage = log["budget"] - log["stage_rounds"]
    left_in_feature = MAX_FEATURE_ROUNDS - log["feature_rounds"]
    return min(left_in_stage, left_in_feature)


def continue_answer(log):
    left = rounds_left(log)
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


# Compare with the check before, and remember the problems for the next one.
def compare(log, problems):
    fixed = [problem for problem in log["open"] if problem not in problems]
    new = []
    returned = []
    for problem in problems:
        if problem not in log["seen"]:
            new.append(problem)
            log["seen"].append(problem)
        elif problem not in log["open"]:
            returned.append(problem)
            log["returns"][problem] = log["returns"].get(problem, 0) + 1
    log["open"] = problems
    return {"Open": problems, "Fixed": fixed, "New": new, "Returned": returned}


def count_round(log):
    log["stage_rounds"] += 1
    log["feature_rounds"] += 1
    number = len(log["open"])
    if log["best"] is None:  # The first round has nothing to compare with.
        log["best"] = number
    elif number < log["best"]:
        log["best"] = number
        log["without_progress"] = 0
        log["budget"] = min(log["budget"] + 1, MAX_STAGE_ROUNDS)
    else:
        log["without_progress"] += 1


# The order matters: the first rule that fits is the reason. None means go on.
def stop_reason(log):
    for times in log["returns"].values():
        if times >= MAX_RETURNS:
            return "REPEATED"
    if log["without_progress"] >= MAX_ROUNDS_WITHOUT_PROGRESS:
        return "NO_PROGRESS"
    if rounds_left(log) <= 0:
        return "BUDGET"
    return None


def answer_for_clean_check(log, check):
    if check == "review":
        log["ended"] = True
        return "STOP: DONE"
    start_stage(log)
    return f"CONTINUE ({check} is clean)"


def answer_for_round(log):
    count_round(log)
    reason = stop_reason(log)
    if reason:
        log["ended"] = True
        return f"STOP: {reason}"
    return continue_answer(log)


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
    log = {"size": words.size, "open": [], "seen": [], "history": []}
    reset_limits(log)
    log["answer"] = continue_answer(log)
    save(words.feature, log)
    print_rows(log, [])


def add(words):
    log = load_running(words.feature)
    problems = read_problems(words.open)
    changes = compare(log, problems)
    if problems:
        answer = answer_for_round(log)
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
    add_row(log, "-", "resume", read_why(words.why), continue_answer(log))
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
    options["add"].add_argument("--check", required=True, choices=["verifier", "judge", "review"])
    options["add"].add_argument("--open", required=True, help="problem ids with commas, or none")
    options["stop"].add_argument("--why", required=True)
    options["resume"].add_argument("--why", required=True)
    return parser.parse_args()


if __name__ == "__main__":
    words = read_words()
    COMMANDS[words.command](words)
