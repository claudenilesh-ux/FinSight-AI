# Traces (spec 11d): one request or one background job as a tree of timed spans, sent to
# Jaeger. Metrics (metrics.py) say THAT something is slow or failing; a trace says WHERE.
#
# This is the only file in backend/ that imports opentelemetry. It keeps its own
# TracerProvider here and never sets the global one: a global provider would switch on
# FastAPI's built-in tracing, which records the query string (such as a search question).
#
# Only safe values go into a span: ids, fixed words, counts and times. Never prompt text,
# document text, model output, a question, a file name, a URL or an exception message
# (hard rule 4). An exception gives the span the status ERROR with the TYPE name only.

import atexit
import os
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http import Compression
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

DEFAULT_TRACING_URL = "http://127.0.0.1:4318"
EXPORT_TIMEOUT_SECONDS = 5
TRACING_SWITCH = ["on", "off"]

# The provider while tracing is on, else None. Set only by set_up_tracing.
provider = None
tracer = None
# Used while tracing is off: its spans record nothing and cost almost nothing.
NO_OP_TRACER = trace.NoOpTracer()


class TracingSettingsError(Exception):
    """A tracing setting in .env is wrong. The API and the worker refuse to start."""


@dataclass(frozen=True)
class TracingSettings:
    on: bool
    url: str  # the OTLP HTTP base address, without "/" at its end


# ---------- Settings ----------


# TRACING: on or off; empty or missing means off; anything else is refused.
# TRACING_URL is read and checked only when tracing is on.
def read_tracing_settings() -> TracingSettings:
    switch = os.environ.get("TRACING", "")
    if switch == "":
        switch = "off"
    if switch not in TRACING_SWITCH:
        raise TracingSettingsError(f"TRACING must be on, off or empty, not '{switch}'.")
    if switch == "off":
        return TracingSettings(on=False, url=DEFAULT_TRACING_URL)
    return TracingSettings(on=True, url=read_tracing_url())


def read_tracing_url() -> str:
    url = os.environ.get("TRACING_URL", "")
    if url == "":
        url = DEFAULT_TRACING_URL
    message = (
        "TRACING_URL must be an http or https address with a host and no user, "
        f"password, query or fragment, such as {DEFAULT_TRACING_URL}."
    )
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        # A port such as 99999 or "abc".
        raise TracingSettingsError(message) from None
    if parts.scheme not in ["http", "https"]:
        raise TracingSettingsError(message)
    if parts.hostname is None or parts.hostname == "":
        raise TracingSettingsError(message)
    if parts.username is not None or parts.password is not None:
        raise TracingSettingsError(message)
    if parts.query != "" or parts.fragment != "":
        raise TracingSettingsError(message)
    if port == 0:
        raise TracingSettingsError(message)
    return url.rstrip("/")


# ---------- On and off ----------


def set_up_tracing(service_name: str, exporter=None) -> None:
    """Switch tracing on for this process.

    Without an exporter it only switches on when TRACING is on, and sends the spans in
    batches, from a thread of their own, to TRACING_URL. With an exporter (tests, evals)
    it always switches on and sends each span to it at once.
    """
    if exporter is None:
        settings = read_tracing_settings()
        if not settings.on:
            return
        # Address, headers and compression are set here, so the OTEL_EXPORTER_OTLP_*
        # variables cannot change them.
        otlp = OTLPSpanExporter(
            endpoint=settings.url + "/v1/traces",
            headers={},
            timeout=EXPORT_TIMEOUT_SECONDS,
            compression=Compression.NoCompression,
        )
        processor = BatchSpanProcessor(otlp)
    else:
        processor = SimpleSpanProcessor(exporter)

    # A second call replaces the first provider.
    stop_tracing()
    global provider, tracer
    new_provider = TracerProvider(
        resource=Resource.create({"service.name": service_name}), shutdown_on_exit=False
    )
    new_provider.add_span_processor(processor)
    provider = new_provider
    tracer = new_provider.get_tracer("finsight")


def stop_tracing() -> None:
    """Send the spans still waiting (at most about 10 s) and switch tracing off."""
    global provider, tracer
    if provider is None:
        return
    old_provider = provider
    provider = None
    tracer = None
    old_provider.shutdown()


def tracing_is_on() -> bool:
    return provider is not None


atexit.register(stop_tracing)


# ---------- For tests and evals ----------


def use_memory_exporter(service_name: str):
    """Switch tracing on with an exporter that keeps the spans in memory, and return it."""
    exporter = InMemorySpanExporter()
    set_up_tracing(service_name, exporter)
    return exporter


def clear_spans(exporter) -> None:
    exporter.clear()


def status_word(span) -> str:
    if span.status.status_code == StatusCode.ERROR:
        return "ERROR"
    if span.status.status_code == StatusCode.OK:
        return "OK"
    return "UNSET"


# The finished spans as plain dictionaries, so a test needs no opentelemetry import.
def finished_spans(exporter) -> list[dict]:
    spans = []
    for span in exporter.get_finished_spans():
        parent = None
        if span.parent is not None:
            parent = format(span.parent.span_id, "016x")
        events = []
        for event in span.events:
            events.append({"name": event.name, "attributes": dict(event.attributes)})
        spans.append(
            {
                "id": format(span.context.span_id, "016x"),
                "trace": format(span.context.trace_id, "032x"),
                "name": span.name,
                "parent": parent,
                "attributes": dict(span.attributes),
                "events": events,
                "status": status_word(span),
                "status_description": span.status.description,
            }
        )
    return spans


# ---------- Spans ----------


class SpanHandle:
    """What span() gives the code inside it: values known only at the end, a new name."""

    def __init__(self, otel_span):
        self.otel_span = otel_span

    def set_attributes(self, attributes: dict) -> None:
        for key, value in attributes.items():
            if value is None:
                continue
            self.otel_span.set_attribute(key, value)

    def rename(self, name: str) -> None:
        self.otel_span.update_name(name)

    def is_recording(self) -> bool:
        return self.otel_span.is_recording()


# Only str and int values; None is left out.
def plain_attributes(attributes: dict | None) -> dict:
    found = {}
    if attributes is None:
        return found
    for key, value in attributes.items():
        if value is None:
            continue
        found[key] = value
    return found


@contextmanager
def span(name: str, attributes: dict | None = None, parent=None, not_errors: tuple = ()):
    """A span around the code inside the `with`, made current, so spans inside nest.

    parent is a context from current_context() (another thread's span), or None for the
    current one. An exception gives ERROR with its type name only, and goes on unchanged;
    the types in not_errors (such as arq's Retry) do not.
    """
    active_tracer = tracer
    if active_tracer is None:
        active_tracer = NO_OP_TRACER
    with active_tracer.start_as_current_span(
        name,
        context=parent,
        attributes=plain_attributes(attributes),
        record_exception=False,
        set_status_on_exception=False,
    ) as otel_span:
        try:
            yield SpanHandle(otel_span)
        except BaseException as error:
            if not isinstance(error, not_errors):
                otel_span.set_status(Status(StatusCode.ERROR, type(error).__name__))
            raise


def add_event(name: str, attributes: dict | None = None) -> None:
    """An event on the current span (nothing when there is none or tracing is off)."""
    trace.get_current_span().add_event(name, plain_attributes(attributes))


def set_current_attributes(attributes: dict) -> None:
    """Attributes on the current span (an agent step sets its tool and outcome this way)."""
    current = trace.get_current_span()
    for key, value in plain_attributes(attributes).items():
        current.set_attribute(key, value)


def current_context():
    """The current context, to give a span in another thread as its parent."""
    return otel_context.get_current()
