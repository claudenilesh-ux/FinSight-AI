"""Cut the pages of one document into small, cited pieces (chunks).

Pure Python: no database and no AI. The rules are in spec 05, "Chunking rules".
Page text is untrusted, so nothing here may raise on any string.

In short:
- each page on its own (a chunk never holds text from two pages),
- lines are cleaned (every run of whitespace becomes one space),
- a heading line starts a new block, and its text is the block's section,
- a block is one chunk, or several windows of at most 1,000 characters
  with up to 150 characters of overlap when it is longer.
"""

import re
from dataclasses import dataclass

# The longest chunk text, in characters.
MOST_CHARACTERS = 1000
# The most characters a window carries over into the next window.
OVERLAP_CHARACTERS = 150
# A line longer than this is never a heading.
MOST_HEADING_CHARACTERS = 120

# Every run of whitespace (spaces, tabs, non-breaking spaces...).
WHITESPACE = re.compile(r"\s+")

# Two of the three heading patterns (rule 3). They are case-sensitive.
HEADING_PATTERNS = [
    # "Note 5. Bank facilities and covenants"
    re.compile(r"^Note \d+[.:]?\s+\S"),
    # "Statement of profit or loss"
    re.compile(r"^Statement of \S"),
]

# The third: numbered headings such as "3.1 Revenue" or "12. Borrowings".
# Each number part has one or two digits ("310,000" and "2025 Revenue" do not match).
# The first word after the number is kept, to check that it is not a month.
NUMBERED_HEADING = re.compile(r"^\d{1,2}(\.\d{1,2})*\.?\s+(?P<word>[A-Z][A-Za-z]*)")

# Month names, full and short. "31 December 2025 31 December 2024" is the
# column header of a statement, not a heading. Compared in lower case.
MONTH_NAMES = {
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
}  # fmt: skip


# One chunk before it is stored: where it comes from, and its text.
@dataclass
class ChunkDraft:
    page_number: int
    chunk_index: int
    section: str | None
    text: str


# A block is a heading's lines on one page. Its section is the heading text,
# or None for a page without a heading (filled in later, rule 5).
@dataclass
class Block:
    section: str | None
    lines: list[str]


# A numbered heading, unless the word after the number is a month (a date).
def is_numbered_heading(line: str) -> bool:
    found = NUMBERED_HEADING.match(line)
    if found is None:
        return False
    first_word = found.group("word").lower()
    if first_word in MONTH_NAMES:
        return False
    return True


def is_heading(line: str) -> bool:
    if len(line) > MOST_HEADING_CHARACTERS:
        return False
    for pattern in HEADING_PATTERNS:
        if pattern.match(line):
            return True
    return is_numbered_heading(line)


# The text that is turned into a vector: the section, then the chunk text (rule 9).
def embedding_input(chunk: ChunkDraft) -> str:
    if chunk.section is None:
        return chunk.text
    return chunk.section + "\n" + chunk.text


# Rule 2: split into lines, squeeze whitespace, strip, drop empty lines.
def clean_lines(page_text: str) -> list[str]:
    lines = []
    for raw_line in page_text.splitlines():
        line = WHITESPACE.sub(" ", raw_line).strip()
        if line != "":
            lines.append(line)
    return lines


# Rule 4: a new block starts at every heading.
# Lines before the page's first heading belong to the first block.
def split_into_blocks(lines: list[str]) -> list[Block]:
    blocks = []
    lead_lines = []
    for line in lines:
        if is_heading(line):
            if len(blocks) == 0:
                # The first heading: the lead lines come along into its block.
                blocks.append(Block(section=line, lines=lead_lines + [line]))
            else:
                blocks.append(Block(section=line, lines=[line]))
        elif len(blocks) == 0:
            lead_lines.append(line)
        else:
            blocks[-1].lines.append(line)

    # A page without any heading is one block without a section.
    if len(blocks) == 0 and len(lead_lines) > 0:
        blocks.append(Block(section=None, lines=lead_lines))
    return blocks


# Rule 7: cut a line longer than 1,000 characters into pieces.
def cut_long_line(line: str) -> list[str]:
    pieces = []
    rest = line
    while len(rest) > MOST_CHARACTERS:
        # The last space among the first 1,001 characters (positions 0 to 1,000).
        space_at = rest.rfind(" ", 0, MOST_CHARACTERS + 1)
        if space_at > 0:
            # Cut at the space and drop the space itself.
            pieces.append(rest[:space_at])
            rest = rest[space_at + 1 :]
        else:
            # No space: cut after exactly 1,000 characters.
            pieces.append(rest[:MOST_CHARACTERS])
            rest = rest[MOST_CHARACTERS:]
    pieces.append(rest)
    return pieces


# The length of some lines joined with "\n".
def joined_length(lines: list[str]) -> int:
    return len("\n".join(lines))


# The last whole lines of a window whose joined length is at most 150 characters.
def overlap_of(window: list[str]) -> list[str]:
    overlap = []
    for line in reversed(window):
        longer_overlap = [line] + overlap
        if joined_length(longer_overlap) > OVERLAP_CHARACTERS:
            break
        overlap = longer_overlap
    return overlap


# Rule 6: pack the lines of one block into windows of at most 1,000 characters.
def pack_lines(lines: list[str]) -> list[list[str]]:
    windows = []
    window = []
    for line in lines:
        if len(window) > 0 and joined_length(window + [line]) > MOST_CHARACTERS:
            # The window is full: close it and start the next with its overlap.
            windows.append(window)
            window = overlap_of(window)
            # Drop the first overlap line while the new line does not fit.
            while len(window) > 0 and joined_length(window + [line]) > MOST_CHARACTERS:
                window = window[1:]
        window.append(line)
    if len(window) > 0:
        windows.append(window)
    return windows


# The lines of a block, with every line over 1,000 characters cut into pieces.
def lines_with_long_lines_cut(lines: list[str]) -> list[str]:
    result = []
    for line in lines:
        for piece in cut_long_line(line):
            result.append(piece)
    return result


def make_chunks(pages: list[tuple[int, str]]) -> list[ChunkDraft]:
    chunks = []
    # The section of the last block made so far in this document (rule 5).
    last_section = None
    for page_number, page_text in pages:
        lines = clean_lines(page_text)
        for block in split_into_blocks(lines):
            if block.section is None:
                # A page without a heading continues the last section.
                block.section = last_section
            last_section = block.section

            block_lines = lines_with_long_lines_cut(block.lines)
            for window in pack_lines(block_lines):
                chunk = ChunkDraft(
                    page_number=page_number,
                    chunk_index=len(chunks),
                    section=block.section,
                    text="\n".join(window),
                )
                chunks.append(chunk)
    return chunks
