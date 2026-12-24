# Spec 06b, R3 and R4: the lexical reranker and the cross-encoder reranker. The
# cross-encoder is a fake TextCrossEncoder here: no test ever downloads a model.

import threading
import time

import pytest

import ai.providers
import ai.reranker_download
from ai.providers import (
    CrossEncoderReranker,
    LexicalReranker,
    ProviderUnavailable,
    download_reranker_model,
    get_reranker,
)

PASSAGE = "The facility from Gulf Crescent Bank carries covenants."


# ---------- R3: the lexical reranker ----------


def test_bank_question_scores_two_fifths():
    # bank, provides, working, capital, facility: bank and facility are in the passage.
    question = "Which bank provides the working capital facility?"
    assert LexicalReranker().scores(question, [PASSAGE]) == [0.4]


def test_covenant_question_scores_one_quarter():
    # covenant matches covenants by same_word.
    question = "What covenant must the company meet?"
    assert LexicalReranker().scores(question, [PASSAGE]) == [0.25]


def test_a_question_without_content_words_scores_zero():
    assert LexicalReranker().scores("what is it?", [PASSAGE, "it is what it is"]) == [0.0, 0.0]


def test_text_is_normalised_and_lower_cased():
    # Full-width letters (NFKC) and capitals still match.
    question = "ＢＡＮＫ FACILITY"
    assert LexicalReranker().scores(question, ["gulf crescent ｂａｎｋ"]) == [0.5]


def test_one_score_per_passage_in_order():
    question = "bank facility"
    passages = ["nothing here", PASSAGE, "bank only"]
    assert LexicalReranker().scores(question, passages) == [0.0, 1.0, 0.5]


# ---------- get_reranker ----------


def test_get_reranker_follows_the_setting(monkeypatch, tmp_path):
    monkeypatch.setenv("RERANKER", "none")
    assert get_reranker() is None
    monkeypatch.setenv("RERANKER", "lexical")
    assert isinstance(get_reranker(), LexicalReranker)
    monkeypatch.setenv("RERANKER", "cross_encoder")
    monkeypatch.setenv("RERANKER_MODEL", "org/some-model")
    monkeypatch.setenv("RERANKER_CACHE_FOLDER", str(tmp_path))
    reranker = get_reranker()
    assert isinstance(reranker, CrossEncoderReranker)
    assert reranker.name == "cross_encoder"
    assert reranker.model == "org/some-model"
    assert reranker.folder == tmp_path


# ---------- R4: the cross-encoder, with a fake TextCrossEncoder ----------


# A fake of fastembed's TextCrossEncoder. It writes down how it was created, and its
# rerank() is a generator, like fastembed's.
class FakeTextCrossEncoder:
    created = []
    fail_creation = False
    fail_rerank = False

    def __init__(self, **arguments):
        FakeTextCrossEncoder.created.append(arguments)
        if FakeTextCrossEncoder.fail_creation:
            raise ValueError("Could not find model secret-path in cache_dir")

    def rerank(self, query: str, documents):
        for document in documents:
            if FakeTextCrossEncoder.fail_rerank:
                raise RuntimeError("onnx failed on secret passage text")
            yield FakeNumpyFloat(len(document) - len(query))


# fastembed gives numpy numbers, which are not Python floats.
class FakeNumpyFloat:
    def __init__(self, value: float):
        self.value = value

    def __float__(self) -> float:
        return float(self.value)


@pytest.fixture
def fake_fastembed(monkeypatch):
    FakeTextCrossEncoder.created = []
    FakeTextCrossEncoder.fail_creation = False
    FakeTextCrossEncoder.fail_rerank = False

    def give_fake_class():
        return FakeTextCrossEncoder

    monkeypatch.setattr(ai.providers, "cross_encoder_class", give_fake_class)
    monkeypatch.setattr(ai.providers, "CROSS_ENCODERS", {})
    return FakeTextCrossEncoder


def test_the_encoder_is_created_offline_with_one_thread(fake_fastembed, tmp_path):
    reranker = CrossEncoderReranker("org/model", tmp_path)
    scores = reranker.scores("abc", ["abcdef", "a"])
    assert scores == [3.0, -2.0]
    for score in scores:
        assert type(score) is float
    assert fake_fastembed.created == [
        {
            "model_name": "org/model",
            "cache_dir": str(tmp_path),
            "threads": 1,
            "local_files_only": True,
        }
    ]


def test_one_creation_for_two_calls(fake_fastembed, tmp_path):
    CrossEncoderReranker("org/model", tmp_path).scores("q", ["p"])
    CrossEncoderReranker("org/model", tmp_path).scores("q", ["p"])
    assert len(fake_fastembed.created) == 1


def test_another_model_gets_its_own_encoder(fake_fastembed, tmp_path):
    CrossEncoderReranker("org/model", tmp_path).scores("q", ["p"])
    CrossEncoderReranker("org/other", tmp_path).scores("q", ["p"])
    assert len(fake_fastembed.created) == 2


def test_a_failed_creation_is_tried_again(fake_fastembed, tmp_path):
    fake_fastembed.fail_creation = True
    reranker = CrossEncoderReranker("org/model", tmp_path)
    with pytest.raises(ProviderUnavailable) as caught:
        reranker.scores("q", ["p"])
    # Only the error type is named, never the library's message.
    assert str(caught.value) == "the reranker model could not be loaded: ValueError"
    fake_fastembed.fail_creation = False
    assert reranker.scores("q", ["pp"]) == [1.0]
    assert len(fake_fastembed.created) == 2
    # Now it is kept.
    reranker.scores("q", ["pp"])
    assert len(fake_fastembed.created) == 2


def test_an_error_inside_the_generator_is_caught_by_the_provider(fake_fastembed, tmp_path):
    fake_fastembed.fail_rerank = True
    with pytest.raises(ProviderUnavailable) as caught:
        CrossEncoderReranker("org/model", tmp_path).scores("q", ["p"])
    assert str(caught.value) == "the reranker model failed: RuntimeError"
    assert "secret" not in str(caught.value)


def test_two_threads_at_once_create_one_encoder(monkeypatch, tmp_path):
    created = []

    class SlowEncoder:
        def __init__(self, **arguments):
            created.append(arguments)
            time.sleep(0.3)

        def rerank(self, query, documents):
            for document in documents:
                yield 1.0

    def give_slow_class():
        return SlowEncoder

    monkeypatch.setattr(ai.providers, "cross_encoder_class", give_slow_class)
    monkeypatch.setattr(ai.providers, "CROSS_ENCODERS", {})
    reranker = CrossEncoderReranker("org/model", tmp_path)
    threads = []
    for _ in range(2):
        thread = threading.Thread(target=reranker.scores, args=("q", ["p"]))
        threads.append(thread)
        thread.start()
    for thread in threads:
        thread.join()
    assert len(created) == 1


# The real fastembed with an empty folder: the model is missing, so it fails at once
# without the network (local_files_only). It never downloads anything.
def test_the_real_library_fails_at_once_when_the_model_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setattr(ai.providers, "CROSS_ENCODERS", {})
    reranker = CrossEncoderReranker("Xenova/ms-marco-MiniLM-L-6-v2", tmp_path)
    started = time.monotonic()
    with pytest.raises(ProviderUnavailable) as caught:
        reranker.scores("q", ["p"])
    assert time.monotonic() - started < 10
    assert str(caught.value).startswith("the reranker model could not be loaded:")
    assert ai.providers.CROSS_ENCODERS == {}


# ---------- R4: the download command, with the fake ----------


def test_download_creates_the_model_without_local_files_only(fake_fastembed, tmp_path):
    folder = tmp_path / "new" / "reranker"
    download_reranker_model("org/model", folder)
    assert folder.is_dir()
    assert fake_fastembed.created == [
        {"model_name": "org/model", "cache_dir": str(folder), "threads": 1}
    ]


def test_download_command_uses_the_settings_and_prints_the_folder(
    fake_fastembed, monkeypatch, tmp_path, capsys
):
    calls = []

    def fake_download(model, folder):
        calls.append((model, folder))

    monkeypatch.setattr(ai.reranker_download, "download_reranker_model", fake_download)
    monkeypatch.setenv("RERANKER_CACHE_FOLDER", str(tmp_path))
    ai.reranker_download.main()
    assert calls == [("Xenova/ms-marco-MiniLM-L-6-v2", tmp_path)]
    assert str(tmp_path) in capsys.readouterr().out


def test_download_command_never_imports_fastembed_itself():
    source = open(ai.reranker_download.__file__).read()
    assert "fastembed" not in source
