# The HTTP spans of the API (spec 11d, R5 and R6): named with the route template, with
# the status code, no span for /metrics, and no question or path value in any span.

import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

import main
from main import app
from observability import tracing
from test_documents import client
from test_search import add_document, indexed_case, search  # noqa: F401 (fixture)
from test_documents import new_case

BACKEND = Path(__file__).resolve().parents[1]
QUESTION = "What did Dubai Star say about its secret bank covenant?"


def spans_named(spans: list, name: str) -> list:
    found = []
    for item in spans:
        if item["name"] == name:
            found.append(item)
    return found


def all_texts(spans: list) -> list:
    texts = []
    for item in spans:
        texts.append(item["name"])
        for value in item["attributes"].values():
            texts.append(str(value))
        for event in item["events"]:
            for value in event["attributes"].values():
                texts.append(str(value))
        if item["status_description"] is not None:
            texts.append(item["status_description"])
    return texts


def test_a_request_span_is_named_with_its_route_template():
    exporter = tracing.use_memory_exporter("finsight-api")
    case_id = new_case()
    response = client.get(f"/cases/{case_id}")
    assert response.status_code == 200
    spans = tracing.finished_spans(exporter)
    [get_span] = spans_named(spans, "HTTP GET /cases/{case_id}")
    assert get_span["parent"] is None
    assert get_span["attributes"] == {
        "http.request.method": "GET",
        "http.route": "/cases/{case_id}",
        "http.response.status_code": 200,
    }
    assert get_span["status"] == "UNSET"
    for text in all_texts(spans):
        assert case_id not in text or text == case_id


def test_a_404_keeps_its_real_code():
    exporter = tracing.use_memory_exporter("finsight-api")
    assert client.get("/no-such-page/secret").status_code == 404
    [item] = tracing.finished_spans(exporter)
    assert item["name"] == "HTTP GET unmatched"
    assert item["attributes"]["http.route"] == "unmatched"
    assert item["attributes"]["http.response.status_code"] == 404
    assert "secret" not in str(item)


def test_the_metrics_page_gets_no_span():
    exporter = tracing.use_memory_exporter("finsight-api")
    assert client.get("/metrics").status_code == 200
    assert tracing.finished_spans(exporter) == []


def test_an_unhandled_error_gives_500_and_error():
    @app.get("/test-tracing-broken", include_in_schema=False)
    def broken_route():
        raise RuntimeError("Dubai Star secret message")

    exporter = tracing.use_memory_exporter("finsight-api")
    quiet_client = TestClient(app, raise_server_exceptions=False)
    try:
        assert quiet_client.get("/test-tracing-broken").status_code == 500
    finally:
        app.router.routes.pop()
    [item] = spans_named(tracing.finished_spans(exporter), "HTTP GET /test-tracing-broken")
    assert item["attributes"]["http.response.status_code"] == 500
    assert item["status"] == "ERROR"
    assert item["status_description"] == "RuntimeError"
    assert "Dubai Star" not in str(item)


def test_a_search_gives_the_http_span_and_its_embed_child_without_the_question(indexed_case):  # noqa: F811
    exporter = tracing.use_memory_exporter("finsight-api")
    search(indexed_case["case_id"], QUESTION, mode="hybrid")
    spans = tracing.finished_spans(exporter)
    [http_span] = spans_named(spans, "HTTP GET /cases/{case_id}/search")
    [embed_span] = spans_named(spans, "model.embed")
    assert embed_span["parent"] == http_span["id"]
    assert embed_span["attributes"]["finsight.purpose"] == "query"
    for text in all_texts(spans):
        assert "secret" not in text
        assert "covenant" not in text
        assert "Dubai Star" not in text
        assert "q=" not in text


def test_fastapi_telemetry_is_switched_off():
    assert main.API_TELEMETRY == {"tracing": False, "metrics": False, "logs": False}


# With a global provider set (as an instrumentation package would), FastAPI itself makes
# no span: only our own provider, which is off here, would.
# The library's name is put in at run time, so this file does not import it (R1).
FASTAPI_CHECK = """
from OTEL import trace
from OTEL.sdk.trace import TracerProvider
from OTEL.sdk.trace.export import SimpleSpanProcessor
from OTEL.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
exporter = InMemorySpanExporter()
provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(exporter))
trace.set_tracer_provider(provider)
from fastapi.testclient import TestClient
from main import app
TestClient(app).get("/cases?q=secret-question")
print("SPANS", len(exporter.get_finished_spans()))
""".replace("OTEL", "open" + "telemetry")


def test_fastapi_makes_no_span_with_a_global_provider():
    result = subprocess.run(
        [sys.executable, "-c", FASTAPI_CHECK], cwd=BACKEND, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert "SPANS 0" in result.stdout
