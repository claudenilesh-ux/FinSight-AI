# Spec 06b, R1: the reranker settings. These tests need no database and no network.

from pathlib import Path

import pytest

from ai.settings import (
    DEFAULT_RERANKER_CACHE_FOLDER,
    DEFAULT_RERANKER_MODEL,
    REPO_FOLDER,
    SettingsError,
    read_settings,
)

RERANK_KEYS = [
    "RERANKER",
    "RERANKER_MODEL",
    "RERANKER_CACHE_FOLDER",
    "RERANK_CANDIDATES",
    "RERANK_TIMEOUT_SECONDS",
]


# Every reranker key missing; each test then sets the one it checks.
@pytest.fixture
def no_rerank_keys(monkeypatch):
    for name in RERANK_KEYS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def refused(text_in_message: str) -> None:
    with pytest.raises(SettingsError) as caught:
        read_settings()
    assert text_in_message in str(caught.value)


def test_the_repo_folder_is_the_one_above_backend():
    assert (REPO_FOLDER / "backend" / "ai" / "settings.py").is_file()


def test_defaults(no_rerank_keys):
    settings = read_settings()
    assert settings.reranker == "none"
    assert settings.reranker_model == "Xenova/ms-marco-MiniLM-L-6-v2"
    assert DEFAULT_RERANKER_MODEL == "Xenova/ms-marco-MiniLM-L-6-v2"
    assert settings.reranker_cache_folder == REPO_FOLDER / ".cache" / "reranker"
    assert settings.reranker_cache_folder == DEFAULT_RERANKER_CACHE_FOLDER
    assert settings.rerank_candidates == 20
    assert settings.rerank_timeout_seconds == 10.0


def test_conftest_sets_the_keys_so_env_cannot_reach_the_tests():
    import os

    assert os.environ["RERANKER"] == "none"
    assert os.environ["RERANKER_MODEL"] == ""
    assert os.environ["RERANK_CANDIDATES"] == "20"
    assert os.environ["RERANK_TIMEOUT_SECONDS"] == "10"


@pytest.mark.parametrize("value", ["none", "lexical", "cross_encoder"])
def test_each_reranker_is_accepted(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANKER", value)
    assert read_settings().reranker == value


@pytest.mark.parametrize("value", ["", "None", "cross-encoder", "colbert", " lexical"])
def test_another_reranker_is_refused(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANKER", value)
    refused("RERANKER must be one of none, lexical, cross_encoder")


def test_empty_model_means_the_default(no_rerank_keys):
    no_rerank_keys.setenv("RERANKER_MODEL", "")
    assert read_settings().reranker_model == DEFAULT_RERANKER_MODEL


@pytest.mark.parametrize(
    "value", ["a", "BAAI/bge-reranker-base", "jinaai/jina-reranker-v1-tiny-en", "x" * 100]
)
def test_a_good_model_name_is_accepted(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANKER_MODEL", value)
    assert read_settings().reranker_model == value


@pytest.mark.parametrize(
    "value", ["x" * 101, "a b", "model?x", "a\\b", "~/model", "modèle", "a:b"]
)
def test_a_wrong_model_name_is_refused(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANKER_MODEL", value)
    refused("RERANKER_MODEL must be 1 to 100 letters")


def test_empty_cache_folder_means_the_default(no_rerank_keys):
    no_rerank_keys.setenv("RERANKER_CACHE_FOLDER", "")
    assert read_settings().reranker_cache_folder == DEFAULT_RERANKER_CACHE_FOLDER


def test_a_relative_cache_folder_is_taken_from_the_repo(no_rerank_keys):
    no_rerank_keys.setenv("RERANKER_CACHE_FOLDER", "models/reranker")
    assert read_settings().reranker_cache_folder == REPO_FOLDER / "models" / "reranker"


def test_an_absolute_cache_folder_is_kept(no_rerank_keys, tmp_path):
    no_rerank_keys.setenv("RERANKER_CACHE_FOLDER", str(tmp_path))
    assert read_settings().reranker_cache_folder == Path(tmp_path)


@pytest.mark.parametrize("value, expected", [("1", 1), ("20", 20), ("100", 100)])
def test_rerank_candidates_from_1_to_100(no_rerank_keys, value, expected):
    no_rerank_keys.setenv("RERANK_CANDIDATES", value)
    assert read_settings().rerank_candidates == expected


@pytest.mark.parametrize("value", ["0", "101", "", "-1", "2.5", "ten", "２０", " 20"])
def test_wrong_rerank_candidates_are_refused(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANK_CANDIDATES", value)
    refused("RERANK_CANDIDATES must be a whole number from 1 to 100")


@pytest.mark.parametrize("value, expected", [("0.5", 0.5), ("10", 10.0), ("30", 30.0)])
def test_rerank_timeout_above_zero(no_rerank_keys, value, expected):
    no_rerank_keys.setenv("RERANK_TIMEOUT_SECONDS", value)
    assert read_settings().rerank_timeout_seconds == expected


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "", "ten"])
def test_wrong_rerank_timeout_is_refused(no_rerank_keys, value):
    no_rerank_keys.setenv("RERANK_TIMEOUT_SECONDS", value)
    refused("RERANK_TIMEOUT_SECONDS")


def test_env_example_documents_every_reranker_key():
    example = (REPO_FOLDER / ".env.example").read_text()
    for name in RERANK_KEYS:
        assert f"\n{name}=" in example, name


def test_gitignore_ignores_the_model_cache():
    lines = (REPO_FOLDER / ".gitignore").read_text().splitlines()
    assert ".cache/" in lines
