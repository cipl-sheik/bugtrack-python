"""Traces are sent to AppRadar's `POST /api/v1/performance/transactions`."""

import asyncio
import json

import pytest

import bugtracking
from bugtracking._ingest import (
    MAX_PERF_SPANS,
    MAX_REQUEST_BODY_BYTES,
    serialize,
    spans_to_ingest,
    transaction_to_ingest,
)
from bugtracking.consts import EndpointType
from bugtracking.envelope import Envelope, Item, PayloadRef
from bugtracking.transport import (
    ASYNC_TRANSPORT_AVAILABLE,
    AsyncHttpTransport,
    Http2Transport,
    HttpTransport,
)
from tests.test_appradar_ingest import KEY, _Server

PERF_PATH = "/api/v1/performance/transactions"
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
ROOT_ID = "b7ad6b7169203331"


@pytest.fixture
def server():
    s = _Server()
    yield s
    bugtracking.get_client().close()
    s.httpd.shutdown()
    s.httpd.server_close()


def _dsn(server):
    return "http://%s@127.0.0.1:%d/42" % (KEY, server.port)


def _perf(server):
    bugtracking.flush(timeout=5)
    return [r for r in server.requests if r["path"] == PERF_PATH]


def _transaction_event(**overrides):
    event = {
        "type": "transaction",
        "event_id": "9f3c1e7a-52d4-4b0e-8a61-0c2d3e4f5a6b",
        "transaction": "GET /orders/{id}",
        "start_timestamp": 1767052800.0,
        "timestamp": 1767052800.25,
        "environment": "staging",
        "release": "demo@1.2.3",
        "request": {"method": "GET", "url": "http://shop.example/orders/7"},
        "contexts": {
            "trace": {"trace_id": TRACE_ID, "span_id": ROOT_ID, "op": "http.server", "status": "ok"},
            "response": {"status_code": 200},
        },
        "measurements": {"ttfb": {"value": 12.5, "unit": "millisecond"}},
        "tags": {"region": "in"},
        "spans": [
            {
                "span_id": "00f067aa0ba902b7",
                "parent_span_id": ROOT_ID,
                "op": "db.query",
                "description": "SELECT * FROM orders",
                "status": "ok",
                "start_timestamp": 1767052800.05,
                "timestamp": 1767052800.15,
                "data": {"db.system": "postgresql"},
            },
            {"span_id": "53995c3f42cd8ad8", "start_timestamp": 1767052800.2, "timestamp": 1767052800.21},
        ],
    }
    event.update(overrides)
    return event


def _streamed(span_id, name, is_segment=False, parent=None, start=1767052800.0, end=1767052800.25, **attrs):
    span = {
        "trace_id": TRACE_ID,
        "span_id": span_id,
        "name": name,
        "status": "ok",
        "is_segment": is_segment,
        "start_timestamp": start,
        "end_timestamp": end,
        "attributes": {k.replace("__", "."): {"value": v, "type": "string"} for k, v in attrs.items()},
    }
    if parent:
        span["parent_span_id"] = parent
    return span


def _span_batch():
    return {
        "version": 2,
        "items": [
            _streamed(
                "00f067aa0ba902b7",
                "SELECT * FROM orders",
                parent=ROOT_ID,
                start=1767052800.05,
                end=1767052800.15,
                bugtrack__op="db.query",
                bugtrack__segment__id=ROOT_ID,
                db__system="postgresql",
            ),
            _streamed("53995c3f42cd8ad8", "render", parent=ROOT_ID, bugtrack__segment__id=ROOT_ID),
            _streamed(
                ROOT_ID,
                "/orders/<int:id>",
                is_segment=True,
                bugtrack__op="http.server",
                bugtrack__environment="staging",
                bugtrack__release="demo@1.2.3",
                http__request__method="GET",
                http__response__status_code=200,
            ),
        ],
    }


# --- transaction_to_ingest -------------------------------------------------


def test_transaction_event_is_mapped():
    payload = transaction_to_ingest(_transaction_event())

    assert payload == {
        "trace_id": TRACE_ID,
        "transaction_id": ROOT_ID,
        "transaction_name": "GET /orders/{id}",
        "operation": "http.server",
        "duration_ms": 250,
        "status": "ok",
        "environment": "staging",
        "release": "demo@1.2.3",
        "http_method": "GET",
        "http_status_code": 200,
        "measurements": {"ttfb": {"value": 12.5, "unit": "millisecond"}},
        "tags": {"region": "in"},
        "started_at": "2025-12-30T00:00:00.000000Z",
        "ended_at": "2025-12-30T00:00:00.250000Z",
        "spans": [
            {
                "span_id": "00f067aa0ba902b7",
                "parent_span_id": ROOT_ID,
                "operation": "db.query",
                "description": "SELECT * FROM orders",
                "duration_ms": 100,
                "status": "ok",
                "data": {"db.system": "postgresql"},
                "started_at": "2025-12-30T00:00:00.050000Z",
                "ended_at": "2025-12-30T00:00:00.150000Z",
            },
            {
                "span_id": "53995c3f42cd8ad8",
                "operation": "span",
                "duration_ms": 10,
                "status": "ok",
                "started_at": "2025-12-30T00:00:00.200000Z",
                "ended_at": "2025-12-30T00:00:00.210000Z",
            },
        ],
    }


def test_ids_fall_back_to_event_id_and_status_defaults_to_ok():
    payload = transaction_to_ingest(_transaction_event(contexts={}))

    assert payload["trace_id"] == "9f3c1e7a52d44b0e8a610c2d3e4f5a6b"
    assert payload["transaction_id"] == "9f3c1e7a52d44b0e8a610c2d3e4f5a6b"
    assert payload["status"] == "ok"
    assert "operation" not in payload
    assert "http_status_code" not in payload


@pytest.mark.parametrize(
    "overrides",
    [
        {"transaction": None},
        {"transaction": "   "},
        {"contexts": {}, "event_id": None},
        {"contexts": {"trace": {"trace_id": TRACE_ID}}, "event_id": None},
        {"contexts": {"trace": {"span_id": ROOT_ID}}, "event_id": None},
    ],
)
def test_missing_ids_or_name_skip_the_transaction(overrides):
    assert transaction_to_ingest(_transaction_event(**overrides)) is None


def test_name_is_cut_to_255_bytes_and_spans_to_200():
    spans = [{"span_id": "%016x" % i} for i in range(MAX_PERF_SPANS + 50)]
    payload = transaction_to_ingest(_transaction_event(transaction="é" * 300, spans=spans))

    assert len(payload["transaction_name"].encode("utf-8")) <= 255
    assert payload["transaction_name"] == "é" * 127
    assert len(payload["spans"]) == MAX_PERF_SPANS


def test_spans_the_backend_cannot_store_are_left_out():
    spans = [{"span_id": "a" * 33}, {"op": "db"}, "junk", {"span_id": "ok1", "op": "x" * 200}]
    payload = transaction_to_ingest(_transaction_event(spans=spans))

    (span,) = payload["spans"]
    assert span["span_id"] == "ok1"
    assert len(span["operation"]) == 80


def test_iso_string_timestamps_are_accepted():
    payload = transaction_to_ingest(
        _transaction_event(start_timestamp="2025-12-30T00:00:00Z", timestamp="2025-12-30T00:00:01.5+00:00")
    )
    assert payload["duration_ms"] == 1500
    assert payload["started_at"] == "2025-12-30T00:00:00.000000Z"


def test_oversize_transaction_keeps_its_timing():
    spans = [{"span_id": "%016x" % i, "data": {"blob": "x" * 20000}} for i in range(MAX_PERF_SPANS)]
    payload = transaction_to_ingest(_transaction_event(spans=spans))

    assert len(serialize(payload)) <= MAX_REQUEST_BODY_BYTES
    assert payload["duration_ms"] == 250
    assert all("data" not in span for span in payload.get("spans", []))


# --- spans_to_ingest -------------------------------------------------------


def test_segment_span_becomes_a_transaction_with_its_child_spans():
    (payload,) = spans_to_ingest(_span_batch())

    assert payload["trace_id"] == TRACE_ID
    assert payload["transaction_id"] == ROOT_ID
    assert payload["transaction_name"] == "/orders/<int:id>"
    assert payload["operation"] == "http.server"
    assert payload["duration_ms"] == 250
    assert payload["http_method"] == "GET"
    assert payload["http_status_code"] == 200
    assert payload["environment"] == "staging"
    assert payload["release"] == "demo@1.2.3"
    assert payload["spans"][0] == {
        "span_id": "00f067aa0ba902b7",
        "parent_span_id": ROOT_ID,
        "operation": "db.query",
        "description": "SELECT * FROM orders",
        "duration_ms": 100,
        "status": "ok",
        "data": {"db.system": "postgresql"},
        "started_at": "2025-12-30T00:00:00.050000Z",
        "ended_at": "2025-12-30T00:00:00.150000Z",
    }
    assert payload["spans"][1]["operation"] == "span"


@pytest.mark.parametrize("code, expected", [(404, "ok"), (401, "ok"), (500, "error"), (None, "error")])
def test_4xx_response_is_not_a_failed_transaction(code, expected):
    batch = _span_batch()
    segment = batch["items"][-1]
    segment["status"] = "error"
    segment["attributes"]["http.response.status_code"] = {"value": code, "type": "integer"}

    (payload,) = spans_to_ingest(batch)
    assert payload["status"] == expected
    assert payload.get("http_status_code") == code


def test_attributes_repeated_on_every_span_are_left_out_of_span_data():
    batch = _span_batch()
    batch["items"][0]["attributes"].update(
        {
            "user.ip_address": {"value": "10.0.0.1", "type": "string"},
            "thread.name": {"value": "MainThread", "type": "string"},
            "bugtrack.sdk.version": {"value": "3.1.2", "type": "string"},
        }
    )
    (payload,) = spans_to_ingest(batch)
    assert payload["spans"][0]["data"] == {"db.system": "postgresql"}


def test_spans_without_their_segment_are_not_sent():
    batch = _span_batch()
    batch["items"] = batch["items"][:2]
    assert spans_to_ingest(batch) == []
    assert spans_to_ingest({}) == []
    assert spans_to_ingest(None) == []


# --- transport -------------------------------------------------------------


def test_streamed_trace_is_posted_to_the_performance_url(server):
    bugtracking.init(dsn=_dsn(server), environment="staging", release="demo@1.2.3", traces_sample_rate=1.0)
    with bugtracking.start_span(name="nightly-report", attributes={"bugtrack.op": "task"}):
        with bugtracking.start_span(name="load rows", attributes={"bugtrack.op": "db.query"}):
            pass

    (req,) = _perf(server)
    assert req["method"] == "POST"
    assert req["headers"]["X-BugTrack-Key"] == KEY
    assert req["headers"]["Content-Type"] == "application/json"
    assert "Content-Encoding" not in req["headers"]
    body = json.loads(req["body"])
    assert body["transaction_name"] == "nightly-report"
    assert body["operation"] == "task"
    assert body["environment"] == "staging"
    assert body["release"] == "demo@1.2.3"
    assert body["trace_id"] and body["transaction_id"]
    (span,) = body["spans"]
    assert span["operation"] == "db.query"
    assert span["description"] == "load rows"
    assert span["parent_span_id"] == body["transaction_id"]
    assert [r["path"] for r in server.requests] == [PERF_PATH]


def test_tracing_is_off_by_default(server):
    bugtracking.init(dsn=_dsn(server))
    with bugtracking.start_span(name="work"):
        pass
    bugtracking.capture_message("still reported")

    assert _perf(server) == []
    assert [r["path"] for r in server.requests] == ["/api/v1/ingest"]


def test_performance_url_is_on_the_origin_of_bugtrack_url(server, monkeypatch):
    for name in ("BUGTRACK_DSN", "BUGTRACK_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    bugtracking.init(
        url="http://127.0.0.1:%d/api/bugtrack" % server.port, api_key=KEY, traces_sample_rate=1.0
    )
    with bugtracking.start_span(name="work"):
        pass

    assert len(_perf(server)) == 1


def test_dsn_path_prefix_is_kept(server):
    bugtracking.init(
        dsn="http://%s@127.0.0.1:%d/backend/42" % (KEY, server.port), traces_sample_rate=1.0
    )
    with bugtracking.start_span(name="work"):
        pass
    bugtracking.flush(timeout=5)

    assert [r["path"] for r in server.requests] == ["/backend" + PERF_PATH]


def test_transaction_item_and_event_item_go_to_their_own_urls(server):
    bugtracking.init(dsn=_dsn(server))
    envelope = Envelope()
    envelope.add_item(Item(payload=PayloadRef(json=_transaction_event()), type="transaction"))
    envelope.add_event({"event_id": "a" * 32, "message": "boom", "level": "error"})
    envelope.add_item(Item(payload=PayloadRef(json={"sid": "1"}), type="session"))
    bugtracking.get_client().transport.capture_envelope(envelope)

    (req,) = _perf(server)
    assert json.loads(req["body"])["transaction_name"] == "GET /orders/{id}"
    assert sorted(r["path"] for r in server.requests) == ["/api/v1/ingest", PERF_PATH]


def test_transaction_without_a_name_is_not_sent(server):
    bugtracking.init(dsn=_dsn(server))
    envelope = Envelope()
    envelope.add_item(Item(payload=PayloadRef(json=_transaction_event(transaction=None)), type="transaction"))
    bugtracking.get_client().transport.capture_envelope(envelope)
    bugtracking.flush(timeout=5)

    assert server.requests == []


def test_rate_limit_backoff_covers_performance(server):
    bugtracking.init(dsn=_dsn(server), traces_sample_rate=1.0)
    transport = bugtracking.get_client().transport

    class Response:
        status = 429
        headers = {"Retry-After": "60"}

    transport._update_rate_limits(Response())
    with bugtracking.start_span(name="work"):
        pass
    bugtracking.flush(timeout=5)

    assert server.requests == []


class _FakeResponse:
    status = 202
    headers = []

    def close(self):
        pass

    async def aclose(self):
        pass


def _mixed_envelope():
    envelope = Envelope()
    envelope.add_item(Item(payload=PayloadRef(json=_transaction_event()), type="transaction"))
    envelope.add_item(Item(payload=PayloadRef(json=_span_batch()), type="span"))
    return envelope


@pytest.mark.parametrize("transport_cls", [HttpTransport, Http2Transport])
def test_sync_transports_route_traces_to_performance(transport_cls):
    options = bugtracking.Client(dsn="https://%s@appradar.example/1" % KEY, transport=transport_cls).options
    transport = transport_cls(options)
    sent = []

    def request(method, endpoint_type, body, headers):
        sent.append((endpoint_type, transport._auth.get_api_url(endpoint_type), headers["X-BugTrack-Key"]))
        return _FakeResponse()

    transport._request = request
    transport._get_header_value = lambda response, header: None
    try:
        transport._send_envelope(_mixed_envelope())
    finally:
        transport.kill()

    assert sent == [(EndpointType.PERFORMANCE, "https://appradar.example" + PERF_PATH, KEY)] * 2


@pytest.mark.skipif(not ASYNC_TRANSPORT_AVAILABLE, reason="needs httpcore[asyncio]")
def test_async_transport_routes_traces_to_performance():
    options = bugtracking.Client(dsn="https://%s@appradar.example/1" % KEY).options
    sent = []

    async def run():
        transport = AsyncHttpTransport(options)

        async def request(method, endpoint_type, body, headers):
            sent.append((endpoint_type, transport._auth.get_api_url(endpoint_type)))
            return _FakeResponse()

        transport._request = request
        transport._get_header_value = lambda response, header: None
        try:
            await transport._send_envelope(_mixed_envelope())
        finally:
            await transport.kill()

    asyncio.run(run())

    assert sent == [(EndpointType.PERFORMANCE, "https://appradar.example" + PERF_PATH)] * 2
