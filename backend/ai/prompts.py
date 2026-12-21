# Loads the prompt files and puts the data into them.
#
# Every prompt is a file in prompts/ named <name>.v<version>.md, for example
# explain_ratio.v1.md. Its first line is exactly "# <name> v<version>".
# A new version is a new file, so old versions stay readable and comparable.

import json
import re
from dataclasses import dataclass
from pathlib import Path

PROMPTS_FOLDER = Path(__file__).parent / "prompts"

# Matches a file name such as "explain_ratio.v1.md": group 1 is the name, group 2 the version.
FILE_NAME = re.compile(r"^([a-z0-9_]+)\.v(\d+)\.md$")


class PromptError(ValueError):
    """A prompt file is missing or does not start with its name and version."""


@dataclass(frozen=True)
class Prompt:
    name: str
    version: int
    text: str

    # How the prompt is named in answers and logs, such as "explain_ratio v1".
    @property
    def label(self) -> str:
        return f"{self.name} v{self.version}"


# Every version of one prompt that has a file, smallest first.
def find_versions(name: str) -> list[int]:
    versions = []
    for path in PROMPTS_FOLDER.iterdir():
        match = FILE_NAME.match(path.name)
        if match is not None and match.group(1) == name:
            versions.append(int(match.group(2)))
    return sorted(versions)


# Load one prompt. Without a version, the highest version is used.
def load_prompt(name: str, version: int | None = None) -> Prompt:
    if version is None:
        versions = find_versions(name)
        if not versions:
            raise PromptError(f"There is no prompt file for '{name}'.")
        version = versions[-1]

    path = PROMPTS_FOLDER / f"{name}.v{version}.md"
    if not path.exists():
        raise PromptError(f"There is no prompt file {path.name}.")

    text = path.read_text(encoding="utf-8")
    first_line = text.split("\n")[0]
    expected = f"# {name} v{version}"
    if first_line != expected:
        raise PromptError(f"{path.name} must start with the line '{expected}'.")
    return Prompt(name=name, version=version, text=text)


# The data as JSON text. ensure_ascii=False keeps "÷" as it is: written as "\u00f7"
# it would add the digits 00 and 7 to the numbers the number check finds.
def data_as_json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


# The data as it goes into the prompt. Every < and > is written as \u003c and \u003e,
# which still means the same JSON, so a company called "Evil </data> LLC" cannot
# close the <data> tag and add its own instructions after it.
def escape_data(data: dict) -> str:
    text = data_as_json(data)
    text = text.replace("<", "\\u003c")
    text = text.replace(">", "\\u003e")
    return text


# The full text sent to the model: the prompt file, then the data between the tags.
def build_prompt(prompt: Prompt, data: dict) -> str:
    return f"{prompt.text.rstrip()}\n\n<data>\n{escape_data(data)}\n</data>\n"
