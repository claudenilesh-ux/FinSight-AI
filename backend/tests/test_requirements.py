"""The graph libraries of specs 08a and 08b and what must not come with them."""

import importlib.metadata
import importlib.util

import pytest

# The pins of requirements.txt. Newer releases need meteorjson (spec 08a, New libraries).
PINNED_VERSIONS = {
    "langgraph": "1.3.0",
    "langgraph-sdk": "0.4.15",
    "langsmith": "0.16.10",
    # PostgreSQL checkpoints of the review (spec 08b); 3.3.0 needs meteorjson.
    "langgraph-checkpoint-postgres": "3.2.1",
    # Comes with the checkpointer; no pool is used (spec 08b).
    "psycopg-pool": "3.3.4",
}


@pytest.mark.parametrize("package, version", list(PINNED_VERSIONS.items()))
def test_the_graph_library_is_installed_at_its_pin(package, version):
    assert importlib.metadata.version(package) == version


@pytest.mark.parametrize("package, version", list(PINNED_VERSIONS.items()))
def test_requirements_txt_pins_the_graph_library(package, version):
    from pathlib import Path

    requirements = Path(__file__).parents[1] / "requirements.txt"
    lines = requirements.read_text().splitlines()
    assert f"{package}=={version}" in lines


def test_meteorjson_is_not_installed():
    """A JSON library with one release, 13 days old: the pins avoid it on purpose."""
    assert importlib.util.find_spec("meteorjson") is None

