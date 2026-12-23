# Tests for the tracing module itself (spec 11d, R1 to R3): one module imports
# OpenTelemetry, the TRACING and TRACING_URL settings, and spans when tracing is on or off.

from pathlib import Path

import pytest

from observability import tracing
from observability.tracing import TracingSettingsError, read_tracing_settings

BACKEND = Path(__file__).resolve().parents[1]


# ---------- R1: one module, pinned libraries ----------


def test_only_the_tracing_module_imports_opentelemetry():
    # Built from two parts, so this file does not find itself.
    library = "open" + "telemetry"
    found = []
    for path in BACKEND.rglob("*.py"):
        if ".venv" in path.parts or "site-packages" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "import " + library in text or "from " + library in text:
            found.append(path.relative_to(BACKEND).as_posix())
    assert found == ["observability/tracing.py"]


def test_requirements_pin_the_three_libraries():
    lines = (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines()
    for name in ["opentelemetry-api", "opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"]:
        assert name + "==1.46.2" in lines


# ---------- R2: settings ----------


@pytest.mark.parametrize("text, on", [("on", True), ("off", False), ("", False)])
def test_tracing_switch_values(monkeypatch, text, on):
    monkeypatch.setenv("TRACING", text)
    monkeypatch.setenv("TRACING_URL", "")
    assert read_tracing_settings().on is on


def test_missing_tracing_means_off(monkeypatch):
    monkeypatch.delenv("TRACING", raising=False)
    assert read_tracing_settings().on is False


@pytest.mark.parametrize("text", ["yes", "ON", "On", "on ", " on", "true", "1", "ＯＮ", "off "])
def test_every_other_tracing_value_is_refused(monkeypatch, text):
    monkeypatch.setenv("TRACING", text)
    with pytest.raises(TracingSettingsError):
        read_tracing_settings()


def test_the_url_is_not_read_when_tracing_is_off(monkeypatch):
    monkeypatch.setenv("TRACING", "off")
    monkeypatch.setenv("TRACING_URL", "ftp://nothing")
    assert read_tracing_settings().on is False


def test_empty_url_means_the_default(monkeypatch):
    monkeypatch.setenv("TRACING", "on")
    monkeypatch.setenv("TRACING_URL", "")
    assert read_tracing_settings().url == "http://127.0.0.1:4318"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("http://127.0.0.1:4318/", "http://127.0.0.1:4318"),
        ("https://jaeger.local:4318", "https://jaeger.local:4318"),
        ("http://jaeger", "http://jaeger"),
    ],
)
def test_a_good_url_is_read_without_its_trailing_slash(monkeypatch, text, expected):
    monkeypatch.setenv("TRACING", "on")
    monkeypatch.setenv("TRACING_URL", text)
    assert read_tracing_settings().url == expected


@pytest.mark.parametrize(
    "text",
    [
        "ftp://127.0.0.1:4318",
        "127.0.0.1:4318",
        "http://",
        "http://user:secret@127.0.0.1:4318",
        "http://user@127.0.0.1:4318",
        "http://127.0.0.1:4318?key=1",
        "http://127.0.0.1:4318#part",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:abc",
    ],
)
def test_a_bad_url_is_refused(monkeypatch, text):
    monkeypatch.setenv("TRACING", "on")
    monkeypatch.setenv("TRACING_URL", text)
    with pytest.raises(TracingSettingsError) as error:
        read_tracing_settings()
    # The message names the setting, never the password.
    assert "TRACING_URL" in str(error.value)
    assert "secret" not in str(error.value)


def test_set_up_without_exporter_stays_off_when_tracing_is_off(monkeypatch):
    monkeypatch.setenv("TRACING", "")
    tracing.set_up_tracing("finsight-test")
    assert tracing.tracing_is_on() is False


def test_set_up_with_tracing_on_builds_the_otlp_exporter_and_stops(monkeypatch):
    monkeypatch.setenv("TRACING", "on")
    # Port 9: nothing listens, and nothing is sent because no span is made.
    monkeypatch.setenv("TRACING_URL", "http://127.0.0.1:9")
    tracing.set_up_tracing("finsight-test")
    assert tracing.tracing_is_on() is True
    tracing.stop_tracing()
    assert tracing.tracing_is_on() is False


# ---------- R3: spans, on and off ----------


def test_off_spans_do_nothing_and_record_nothing():
    assert tracing.tracing_is_on() is False
    with tracing.span("model.generate", {"finsight.case_id": "c"}) as span:
        span.set_attributes({"finsight.result": "ok"})
        span.rename("other")
        assert span.is_recording() is False


def test_on_off_and_on_again_in_one_process():
    exporter = tracing.use_memory_exporter("finsight-test")
    with tracing.span("first"):
        pass
    tracing.stop_tracing()
    with tracing.span("while-off"):
        pass
    exporter_two = tracing.use_memory_exporter("finsight-test")
    with tracing.span("second"):
        pass
    tracing.stop_tracing()
    first_names = [item["name"] for item in tracing.finished_spans(exporter)]
    second_names = [item["name"] for item in tracing.finished_spans(exporter_two)]
    assert first_names == ["first"]
    assert second_names == ["second"]


def test_a_span_without_parent_is_a_root_and_spans_nest():
    exporter = tracing.use_memory_exporter("finsight-test")
    with tracing.span("outer"):
        with tracing.span("inner"):
            tracing.add_event("cache.miss")
    spans = tracing.finished_spans(exporter)
    by_name = {}
    for item in spans:
        by_name[item["name"]] = item
    assert by_name["outer"]["parent"] is None
    assert by_name["inner"]["parent"] == by_name["outer"]["id"]
    assert by_name["inner"]["events"] == [{"name": "cache.miss", "attributes": {}}]


def test_an_error_gives_its_type_name_only_and_is_raised_unchanged():
    exporter = tracing.use_memory_exporter("finsight-test")
    original = ValueError("Dubai Star Trading secret text")
    with pytest.raises(ValueError) as raised:
        with tracing.span("model.generate"):
            raise original
    assert raised.value is original
    item = tracing.finished_spans(exporter)[0]
    assert item["status"] == "ERROR"
    assert item["status_description"] == "ValueError"
    # No exception event with the message or the stack trace.
    assert item["events"] == []


def test_a_base_exception_is_an_error_too():
    import asyncio

    exporter = tracing.use_memory_exporter("finsight-test")
    with pytest.raises(asyncio.CancelledError):
        with tracing.span("job process_document"):
            raise asyncio.CancelledError()
    assert tracing.finished_spans(exporter)[0]["status_description"] == "CancelledError"


def test_a_not_error_type_leaves_the_status_unset():
    class Later(Exception):
        pass

    exporter = tracing.use_memory_exporter("finsight-test")
    with pytest.raises(Later):
        with tracing.span("job index_document", not_errors=(Later,)):
            raise Later()
    assert tracing.finished_spans(exporter)[0]["status"] == "UNSET"


def test_none_attributes_are_left_out_and_rename_works():
    exporter = tracing.use_memory_exporter("finsight-test")
    with tracing.span("HTTP GET", {"a": "x", "b": None}) as span:
        span.set_attributes({"c": 3, "d": None})
        span.rename("HTTP GET /health")
    item = tracing.finished_spans(exporter)[0]
    assert item["name"] == "HTTP GET /health"
    assert item["attributes"] == {"a": "x", "c": 3}


def test_a_parent_context_from_another_thread_is_used():
    import threading

    exporter = tracing.use_memory_exporter("finsight-test")
    with tracing.span("job run_review"):
        parent = tracing.current_context()

    def in_thread():
        with tracing.span("review.node writer", parent=parent):
            pass

    thread = threading.Thread(target=in_thread)
    thread.start()
    thread.join()
    by_name = {}
    for item in tracing.finished_spans(exporter):
        by_name[item["name"]] = item
    assert by_name["review.node writer"]["parent"] == by_name["job run_review"]["id"]
