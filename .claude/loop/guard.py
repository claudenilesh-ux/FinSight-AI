"""Block an agent that repeats the same action again and again.

Claude Code runs this script before and after an action (see .claude/settings.json).
It sends the action as JSON on stdin and reads the exit code:
0 allows the action, 2 blocks it, and 1 only shows a warning.
"""

import fcntl
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ALLOW = 0
WARN = 1
BLOCK = 2

MAX_SAME_ACTIONS = 3

# These counts start again after a successful change. Counts for changes never do.
CHECK_TOOLS = ("Bash", "Read", "Grep", "Glob")
CHANGE_TOOLS = ("Edit", "Write")


def fingerprint(value):
    """Turn any value into a short code, so that the value itself is never stored."""
    text = json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def action_key(tool, tool_input):
    """The same action always gives the same key, for example "Bash:3f2a..."."""
    if tool == "Bash":
        # The description and the timeout do not make it a different action.
        tool_input = tool_input["command"].strip()
    return tool + ":" + fingerprint(tool_input)


def count_file_path(message):
    """Each agent has its own file. Its name is a hash, so an id cannot change the path."""
    folder = os.environ.get("LOOP_COUNTS_DIR")
    if not folder:
        folder = os.path.join(tempfile.gettempdir(), "finsight-loop-counts")
    # 0o700 means that only this user can open the folder.
    os.makedirs(folder, mode=0o700, exist_ok=True)
    name = fingerprint([message["session_id"], message["agent_id"]])
    return Path(folder) / (name + ".json")


def read_counts(file):
    """Read the saved counts. An empty or damaged file starts again from zero."""
    file.seek(0)
    try:
        counts = json.loads(file.read())
    except ValueError:
        return {}
    if not isinstance(counts, dict):
        return {}
    for number in counts.values():
        if not isinstance(number, int):
            return {}
    return counts


def save_counts(file, counts):
    file.seek(0)
    file.truncate()
    file.write(json.dumps(counts).encode())


def add_one(path, key):
    """Count this action and return how many times the agent has tried it."""
    with open(path, "a+b") as file:
        # Wait for other calls of this agent. Closing the file opens the lock again.
        fcntl.flock(file, fcntl.LOCK_EX)
        counts = read_counts(file)
        counts[key] = counts.get(key, 0) + 1
        save_counts(file, counts)
    return counts[key]


def reset_checks(path):
    """Forget the counts for checks, and keep the counts for Edit and Write."""
    with open(path, "a+b") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        kept = {}
        for key, number in read_counts(file).items():
            tool = key.split(":")[0]
            if tool in CHANGE_TOOLS:
                kept[key] = number
        save_counts(file, kept)


def check_action(message):
    """Return the exit code for one message from Claude Code."""
    # Only subagents have an agent_id. The main session is never blocked.
    if not message.get("agent_id"):
        return ALLOW
    if message.get("agent_type") == "orchestrator":
        return ALLOW

    event = message["hook_event_name"]
    tool = message["tool_name"]

    # This message comes only after an action that succeeded.
    if event == "PostToolUse":
        if tool in CHANGE_TOOLS:
            reset_checks(count_file_path(message))
        return ALLOW

    if tool not in CHECK_TOOLS + CHANGE_TOOLS:
        return ALLOW

    key = action_key(tool, message["tool_input"])
    attempts = add_one(count_file_path(message), key)
    if attempts <= MAX_SAME_ACTIONS:
        return ALLOW

    print(
        f"Blocked: this is attempt {attempts} of the same {tool} action. "
        "Do not try it again. Change your approach, or stop and report "
        "that you are stuck and why.",
        file=sys.stderr,
    )
    return BLOCK


def main():
    # A problem in this script must never stop the work, so every error is only a warning.
    try:
        message = json.loads(sys.stdin.buffer.read())
        if not isinstance(message, dict):
            raise ValueError("the input is not a JSON object")
        return check_action(message)
    except Exception as error:
        print(f"Loop guard skipped: {type(error).__name__}: {error}", file=sys.stderr)
        return WARN


if __name__ == "__main__":
    sys.exit(main())
