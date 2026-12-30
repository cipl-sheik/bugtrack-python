import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import bugtracking
from bugtracking._ingest import MAX_EXCEPTION_MESSAGE, MAX_STACK_FRAMES

KEY = "btk_0123456789abcdef_" + "ab" * 32


class _Server:
    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def _record(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer.requests.append(
                    {"method": self.command, "path": self.path, "headers": dict(self.headers), "body": self.rfile.read(n)}
                )
                self.send_response(202)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"event_id":1,"issue_id":1}')

            do_POST = _record
            do_GET = _record

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def ingest(self):
        return [r for r in self.requests if r["path"] == "/api/v1/ingest"]


@pytest.fixture
def server():
    s = _Server()
    yield s
    bugtracking.get_client().close()
    s.httpd.shutdown()
    s.httpd.server_close()


def _init(server, dsn=None, **opts):
    bugtracking.init(
        dsn=dsn or "http://%s@127.0.0.1:%d/42" % (KEY, server.port),
        environment="staging",
        release="demo@1.2.3",
        **opts,
    )


def _flush():
    bugtracking.flush(timeout=5)


def handler():
    return 1 / 0


def test_exception_is_sent_as_ingest_json(server):
    _init(server)
    try:
        handler()
    except ZeroDivisionError:
        bugtracking.capture_exception()
    _flush()

    (req,) = server.ingest()
    assert req["method"] == "POST"
    assert req["headers"]["X-BugTrack-Key"] == KEY
    assert req["headers"]["Content-Type"] == "application/json"
    assert "Content-Encoding" not in req["headers"]
    assert "X-Sentry-Auth" not in req["headers"]

    body = json.loads(req["body"])
    assert body["exception"]["type"] == "ZeroDivisionError"
    assert body["exception"]["message"] == "division by zero"
    assert body["exception"]["function"] == "handler"
    assert body["exception"]["file"].endswith("test_appradar_ingest.py")
    assert isinstance(body["exception"]["line"], int)
    assert body["environment"] == "staging"
    assert body["release"] == "demo@1.2.3"
    assert body["platform"] == "python"
    assert body["sdk"]["name"].startswith("ciplnew.bugtracking.python")
    assert body["stacktrace"][0]["function"] == "handler"
    assert body["stacktrace"][0]["context_line"].strip() == "return 1 / 0"


def test_http_status_is_sent_as_service_code():
    from bugtracking._ingest import attach_http_status, event_to_ingest

    class HTTPError(Exception):
        status_code = 503

    event = attach_http_status(
        {"exception": {"values": [{"type": "HTTPError", "value": "down"}]}, "request": {"url": "http://app/"}},
        {"exc_info": (HTTPError, HTTPError("down"), None)},
    )
    assert event_to_ingest(event)["response"]["status"] == 503

    plain = attach_http_status({"exception": {"values": [{"type": "RuntimeError", "value": "x"}]}})
    assert "response" not in event_to_ingest(plain)


def test_message_event(server):
    _init(server)
    bugtracking.capture_message("hello world", level="warning")
    _flush()

    body = json.loads(server.ingest()[0]["body"])
    assert body["exception"] == {"type": "Message", "message": "hello world"}
    assert body["level"] == "warning"


def test_chained_exception_reports_outermost(server):
    _init(server)
    try:
        try:
            raise KeyError("inner")
        except KeyError as e:
            raise ValueError("outer") from e
    except ValueError:
        bugtracking.capture_exception()
    _flush()

    body = json.loads(server.ingest()[0]["body"])
    assert body["exception"]["type"] == "ValueError"
    assert body["exception"]["message"] == "outer"


def test_limits_are_enforced(server):
    _init(server)

    def recurse(n):
        if n == 0:
            raise RuntimeError("x" * 10000)
        return recurse(n - 1)

    try:
        recurse(200)
    except RuntimeError:
        bugtracking.capture_exception()
    _flush()

    body = json.loads(server.ingest()[0]["body"])
    assert len(body["exception"]["message"]) <= MAX_EXCEPTION_MESSAGE
    assert len(body["stacktrace"]) <= MAX_STACK_FRAMES
    assert body["stacktrace"][0]["function"] == "recurse"


def test_traces_and_sessions_are_not_sent_to_ingest(server):
    _init(server, traces_sample_rate=1.0)
    with bugtracking.start_span(name="work"):
        pass
    _flush()
    assert server.ingest() == []
    # The trace goes to the performance endpoint, see test_appradar_performance.py.
    assert [r["path"] for r in server.requests] == ["/api/v1/performance/transactions"]


def test_prefix_secret_dsn_rebuilds_full_key(server):
    prefix, secret = "0123456789abcdef", "cd" * 32
    _init(server, dsn="http://%s:%s@127.0.0.1:%d/42" % (prefix, secret, server.port))
    bugtracking.capture_message("hi")
    _flush()
    assert server.ingest()[0]["headers"]["X-BugTrack-Key"] == "btk_%s_%s" % (prefix, secret)


def test_dsn_path_prefix_is_kept(server):
    _init(server, dsn="http://%s@127.0.0.1:%d/backend/42" % (KEY, server.port))
    bugtracking.capture_message("hi")
    _flush()
    assert server.requests[0]["path"] == "/backend/api/v1/ingest"


def test_no_trace_headers_on_outgoing_requests(server):
    _init(server, traces_sample_rate=1.0)
    with bugtracking.start_span(name="outgoing"):
        with urllib.request.urlopen("http://127.0.0.1:%d/other" % server.port) as resp:
            resp.read()
    _flush()
    other = [r for r in server.requests if r["path"] == "/other"][0]
    assert "sentry-trace" not in {k.lower() for k in other["headers"]}
    assert "baggage" not in {k.lower() for k in other["headers"]}


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("BUGTRACK_DSN", "BUGTRACK_URL", "BUGTRACK_KEY", "BUGTRACK_ENABLED", "BUGTRACK_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_url_and_key_from_env(server, clean_env):
    clean_env.setenv("BUGTRACK_ENABLED", "true")
    clean_env.setenv("BUGTRACK_URL", "http://127.0.0.1:%d/api/v1/ingest" % server.port)
    clean_env.setenv("BUGTRACK_KEY", KEY)
    clean_env.setenv("BUGTRACK_ENVIRONMENT", "local")
    bugtracking.init()
    bugtracking.capture_message("from env url")
    _flush()

    (req,) = server.ingest()
    assert req["headers"]["X-BugTrack-Key"] == KEY
    assert json.loads(req["body"])["environment"] == "local"


def test_url_is_used_verbatim(server, clean_env):
    bugtracking.init(url="http://127.0.0.1:%d/api/bugtrack" % server.port, api_key=KEY)
    bugtracking.capture_message("legacy url")
    _flush()
    assert [r["path"] for r in server.requests] == ["/api/bugtrack"]


def test_disabled_sends_nothing(server, clean_env):
    clean_env.setenv("BUGTRACK_ENABLED", "false")
    clean_env.setenv("BUGTRACK_URL", "http://127.0.0.1:%d/api/v1/ingest" % server.port)
    clean_env.setenv("BUGTRACK_KEY", KEY)
    bugtracking.init()
    bugtracking.capture_message("should not be sent")
    _flush()
    assert server.requests == []


def test_dsn_from_env(server, monkeypatch):
    monkeypatch.setenv("BUGTRACK_DSN", "http://%s@127.0.0.1:%d/42" % (KEY, server.port))
    monkeypatch.setenv("BUGTRACK_ENVIRONMENT", "qa")
    bugtracking.init()
    bugtracking.capture_message("from env")
    _flush()
    assert json.loads(server.ingest()[0]["body"])["environment"] == "qa"


def test_rejected_key_is_reported_once_on_stderr(capsys):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(401)
            self.end_headers()

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        bugtracking.init(dsn="http://%s@127.0.0.1:%d/42" % (KEY, httpd.server_port))
        bugtracking.capture_message("first")
        bugtracking.capture_message("second")
        _flush()
    finally:
        bugtracking.get_client().close()
        httpd.shutdown()
        httpd.server_close()

    err = capsys.readouterr().err
    assert err.count("AppRadar rejected the API key (HTTP 401)") == 1
    assert KEY not in err
