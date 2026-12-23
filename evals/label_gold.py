# The labelling helper of the gold set (spec 09b, R18).
#
#     .venv/bin/python evals/label_gold.py --labeller "Nilesh"
#     .venv/bin/python evals/label_gold.py --labeller "Nilesh" --redo 3
#
# A person reads one memo at a time (its claims, their citations, the sources and the
# Needs-review ratios), then gives four scores 1-5 with the rubric's anchors in view.
# The answers are saved after every item, so labelling can stop with "q" and go on later.
#
# Items are shown as "Item <k> of 36" in a fixed shuffled order. The id, the variant and
# the planted defect are never shown, so the label is the person's own reading.
#
# Only a person labels: main refuses to start when stdin is not a terminal. This is a
# deterrent against an accidental pipe or an agent's plain call, not proof.

import argparse
import os
import random
import sys
import tempfile
from datetime import date
from pathlib import Path

# The backend's code (the pass rule) is imported from backend/ (R16).
BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.append(str(BACKEND))

import build_gold  # noqa: E402
import judge_runner  # noqa: E402
from ai.judge import criterion_passes  # noqa: E402
from judge_runner import clean_for_terminal  # noqa: E402

PROJECT = Path(__file__).resolve().parent.parent
GOLD_FILE = PROJECT / "evals" / "gold" / "memo_judgements.json"
RUBRIC_FILE = PROJECT / "docs" / "memo-rubric.md"

CRITERIA = ["faithfulness", "risk_coverage", "clarity", "decision_framing"]
CRITERION_TITLES = {
    "faithfulness": "Faithfulness",
    "risk_coverage": "Risk coverage",
    "clarity": "Clarity",
    "decision_framing": "Decision framing",
}
SCORE_ANSWERS = ["1", "2", "3", "4", "5"]
SHUFFLE_SEED = 9
MOST_LABELLER_CHARACTERS = 50
MOST_NOTE_CHARACTERS = 300
NOT_A_TERMINAL = "Labelling needs a person at a terminal."

# What label_criterion returns when the person presses Enter or types q.
SKIP = "skip"
QUIT = "quit"


# ---------- The rubric's anchors ----------


# The anchor lines ("- 5: Every claim ...") of each criterion, read from
# docs/memo-rubric.md, so the person sees the same words as the judge.
def read_anchors() -> dict[str, list[str]]:
    anchors = {}
    for criterion in CRITERIA:
        anchors[criterion] = []
    current = None
    for line in RUBRIC_FILE.read_text(encoding="utf-8").splitlines():
        if line.startswith("**"):
            current = None
            for criterion in CRITERIA:
                if line.startswith(f"**{CRITERION_TITLES[criterion]}**"):
                    current = criterion
            continue
        if current is not None and line.startswith("- "):
            anchors[current].append(line)
    return anchors


# ---------- Showing an item ----------


def all_claims(item: dict) -> list[dict]:
    claims = []
    for section in item["memo"]["sections"]:
        for claim in section["claims"]:
            claims.append(claim)
    return claims


# The text the person reads for one item. It names the item only by its number: never
# its id, variant or constructed label. Every text from the item is cleaned, so a
# planted escape sequence cannot change the terminal.
def show_item(item: dict, number: int, total: int) -> str:
    lines = [f"===== Item {number} of {total} =====", "", "Memo:"]
    for section in item["memo"]["sections"]:
        lines.append(f"  {clean_for_terminal(section['title'])}")
        for claim in section["claims"]:
            citations = []
            for citation in claim["citations"]:
                citations.append(clean_for_terminal(citation))
            cited = ", ".join(citations)
            if not cited:
                cited = "no citation"
            lines.append(f"    Claim {claim['claim']}: {clean_for_terminal(claim['text'])}")
            lines.append(f"      cites: {cited}")

    lines.append("")
    lines.append("Sources:")
    for source in item["sources"]:
        lines.append(f"  [{clean_for_terminal(source['id'])}]")
        # A page source keeps its newlines, so it reads like the page.
        lines.append(clean_for_terminal(source["text"], keep_newlines=True))
        lines.append("")

    needs_review = []
    for name in item["needs_review"]:
        needs_review.append(clean_for_terminal(name))
    if needs_review:
        lines.append(f"Needs review (from the engine): {', '.join(needs_review)}")
    else:
        lines.append("Needs review (from the engine): none")
    return "\n".join(lines)


# ---------- Asking ----------


# One score 1-5, SKIP (Enter) or QUIT (q). Anything else is asked again.
def ask_score(criterion: str, anchors: list[str], ask) -> int | str:
    print("")
    print(CRITERION_TITLES[criterion])
    for anchor in anchors:
        print(f"  {anchor}")
    question = f"{CRITERION_TITLES[criterion]} score 1-5 (Enter skips this item, q quits): "
    while True:
        answer = ask(question).strip()
        if answer == "":
            return SKIP
        if answer.lower() == "q":
            return QUIT
        if answer in SCORE_ANSWERS:
            return int(answer)
        print("Please answer 1, 2, 3, 4 or 5, press Enter to skip, or type q to quit.")


# An optional note: Enter means no note; a note over 300 characters is asked again.
def ask_note(ask) -> str | None:
    question = f"Note (optional, at most {MOST_NOTE_CHARACTERS} characters; Enter for none): "
    while True:
        answer = ask(question).strip()
        if answer == "":
            return None
        if len(answer) <= MOST_NOTE_CHARACTERS:
            return answer
        print(f"The note has {len(answer)} characters; please keep it to {MOST_NOTE_CHARACTERS}.")


# "pass" or "fail" by the rubric's pass rule (ai.judge).
def verdict_of(scores: dict) -> str:
    for criterion in CRITERIA:
        if not criterion_passes(criterion, scores[criterion]):
            return "fail"
    return "pass"


# Asks the four scores and the note of one item. Returns the scores and note, or SKIP
# or QUIT (then the item gets no label).
def ask_item(anchors: dict, ask) -> dict | str:
    scores = {}
    for criterion in CRITERIA:
        answer = ask_score(criterion, anchors[criterion], ask)
        if answer == SKIP or answer == QUIT:
            return answer
        scores[criterion] = answer
    print(f"Verdict by the pass rule: {verdict_of(scores)}")
    note = ask_note(ask)
    return {"scores": scores, "note": note}


# ---------- Labelling ----------


# True when the item has a label given for its present text.
def has_valid_label(item: dict) -> bool:
    label = item["human_label"]
    if label is None:
        return False
    return label.get("content_hash") == item["content_hash"]


# The order the items are shown in: a fixed shuffle, the same on every run.
def shown_order(count: int) -> list[int]:
    order = list(range(count))
    random.Random(SHUFFLE_SEED).shuffle(order)
    return order


def save_to_gold_file(items: list[dict]) -> None:
    write_atomically(GOLD_FILE, items)


# Labels the items one by one. ask(question) -> answer; today is "YYYY-MM-DD";
# save(items) is called after each finished item. With redo=K, only the item shown as
# "Item K of <total>" is labelled (again). Changes nothing but human_label.
def label_items(items: list[dict], labeller: str, ask, today: str, redo=None,
                save=save_to_gold_file) -> None:  # fmt: skip
    anchors = read_anchors()
    order = shown_order(len(items))
    total = len(items)

    for number in range(1, total + 1):
        item = items[order[number - 1]]
        if redo is not None and number != redo:
            continue
        if redo is None and has_valid_label(item):
            continue

        print("")
        print(show_item(item, number, total))
        answer = ask_item(anchors, ask)
        if answer == QUIT:
            save(items)
            print("Saved. Run the helper again to go on.")
            return
        if answer == SKIP:
            print(f"Item {number} skipped.")
            continue

        item["human_label"] = {
            "scores": answer["scores"],
            "content_hash": item["content_hash"],
            "labelled_by": labeller,
            "labelled_at": today,
            "note": answer["note"],
        }
        save(items)
        print(f"Item {number} saved.")


# ---------- The file ----------


# Writes the gold file in its usual form, all at once: a temporary file in the same
# folder, then os.replace. An interrupted run never leaves half a file.
def write_atomically(path: Path, items: list[dict]) -> None:
    text = build_gold.file_text(items)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".memo_judgements-", suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(text)
    # mkstemp makes the file readable by its owner only; give it the usual rights.
    os.chmod(temporary, 0o644)
    os.replace(temporary, path)


# ---------- Command line ----------


def labeller_name(text: str) -> str:
    if len(text) < 1 or len(text) > MOST_LABELLER_CHARACTERS:
        raise argparse.ArgumentTypeError(
            f"the labeller's name must have 1 to {MOST_LABELLER_CHARACTERS} characters"
        )
    return text


# Only the plain numbers "1" to "36" (never "²" or " 3").
def item_number(text: str) -> int:
    for number in range(1, judge_runner.GOLD_ITEM_COUNT + 1):
        if text == str(number):
            return number
    raise argparse.ArgumentTypeError(f"the item number must be 1 to {judge_runner.GOLD_ITEM_COUNT}")


def read_arguments(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Label the gold set of the judge suite.")
    parser.add_argument("--labeller", required=True, type=labeller_name, help="your name")
    parser.add_argument("--redo", type=item_number, default=None,
                        help="label again the item shown as 'Item K of 36'")  # fmt: skip
    parser.add_argument("--file", type=Path, default=GOLD_FILE, help="the gold file")
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> int:
    if arguments is None:
        arguments = sys.argv[1:]
    options = read_arguments(arguments)

    if not sys.stdin.isatty():
        print(NOT_A_TERMINAL)
        return 2

    try:
        items = judge_runner.load_gold(options.file)
        judge_runner.valid_human_labels(items)
    except judge_runner.GoldError as problem:
        print(f"The gold file cannot be labelled: {problem}.")
        return 1

    def save(changed_items: list[dict]) -> None:
        write_atomically(options.file, changed_items)

    today = date.today().isoformat()
    label_items(items, options.labeller, input, today, redo=options.redo, save=save)
    return 0


if __name__ == "__main__":
    sys.exit(main())
