"""Convert AppRadar protocol events into the AppRadar `POST /api/v1/ingest` payload,
and traces into the `POST /api/v1/performance/transactions` payload.

The limits mirror the backend's `services.DefaultIngestLimits()` and the
constants in its `perf_ingest_request.go`. Payloads are trimmed here so the SDK
decides what is dropped from an oversize event.
"""

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from typing import Any, Dict, List, Optional

    from bugtracking._types import Event

MAX_REQUEST_BODY_BYTES = 2 * 1024 * 1024
MAX_EXCEPTION_MESSAGE = 2000
MAX_STACK_FRAMES = 128
MAX_CONTEXT_LINES_PER_SIDE = 32
MAX_BREADCRUMB_ITEMS = 100
MAX_TAG_ENTRIES = 64
MAX_JSON_FIELD_BYTES = 256 * 1024

MAX_PERF_SPANS = 200
MAX_PERF_ID = 64
MAX_PERF_SPAN_ID = 32
MAX_PERF_NAME = 255
MAX_PERF_OP = 80
MAX_PERF_DESCRIPTION = 500
MAX_PERF_SPAN_STATUS = 40

# Span attributes repeated on every streamed span. They are left out of a span's
# `data`: the transaction already carries them, or they describe the SDK.
_SPAN_DATA_SKIP_PREFIXES = (
    "bugtrack.",
    "process.runtime.",
    "thread.",
    "server.address",
    "user.",
    "user_agent.",
)

_FRAME_KEYS = (
    "filename",
    "abs_path",
    "function",
    "module",
    "lineno",
    "colno",
    "context_line",
    "pre_context",
    "post_context",
    "in_app",
)

_OPAQUE_FIELDS = ("request", "response", "user", "runtime", "extra")

SDK_NAME = "ciplnew.bugtracking.python"

# Integrations that name a web framework. `starlette` is listed after `fastapi`
# because FastAPI apps have both active.
_WEB_FRAMEWORKS = (
    "django",
    "flask",
    "fastapi",
    "starlette",
    "quart",
    "bottle",
    "falcon",
    "sanic",
    "litestar",
    "starlite",
    "pyramid",
    "tornado",
    "aiohttp",
    "chalice",
)


def event_to_ingest(event: "Event") -> "Dict[str, Any]":
    exc = _last_exception(event)
    frames = _frames(exc)

    exception: "Dict[str, Any]" = {
        "type": exc.get("type") or "",
        "message": exc.get("value") or "",
    }
    if frames:
        top = frames[0]
        exception["file"] = top.get("filename") or top.get("abs_path")
        exception["line"] = top.get("lineno")
        exception["function"] = top.get("function")
    if not exception["type"]:
        exception["type"] = "Message"
    if not exception["message"]:
        exception["message"] = _message(event) or exception["type"]
    exception["message"] = _truncate(exception["message"], MAX_EXCEPTION_MESSAGE)

    breadcrumbs = event.get("breadcrumbs")
    if isinstance(breadcrumbs, dict):
        breadcrumbs = breadcrumbs.get("values")

    sdk = event.get("sdk") or {}
    framework = _framework(event, exc)
    payload: "Dict[str, Any]" = {
        "event_id": event.get("event_id"),
        "level": event.get("level") or "error",
        "environment": event.get("environment"),
        "platform": event.get("platform") or "python",
        "framework": framework,
        "release": event.get("release"),
        "culprit": event.get("culprit") or event.get("transaction"),
        "timestamp": event.get("timestamp"),
        "transaction": event.get("transaction"),
        "server_name": event.get("server_name"),
        "exception": {k: v for k, v in exception.items() if v is not None},
        "stacktrace": frames,
        "breadcrumbs": breadcrumbs[-MAX_BREADCRUMB_ITEMS:] if breadcrumbs else None,
        "request": event.get("request"),
        "response": _response_payload(event),
        "user": event.get("user"),
        "runtime": (event.get("contexts") or {}).get("runtime"),
        "tags": _limit_tags(event.get("tags")),
        "extra": event.get("extra"),
        # Named after the framework the event came from, not after whichever
        # framework packages happen to be installed.
        "sdk": {
            "name": "%s.%s" % (SDK_NAME, framework) if framework else SDK_NAME,
            "version": sdk.get("version"),
        },
    }

    for field in _OPAQUE_FIELDS:
        if payload[field] is not None and _json_size(payload[field]) > MAX_JSON_FIELD_BYTES:
            payload[field] = None

    payload = {k: v for k, v in payload.items() if v not in (None, [], {}, "")}
    return _fit_body(payload)


def transaction_to_ingest(event: "Any") -> "Optional[Dict[str, Any]]":
    """Build the performance payload for a transaction event (a dict).

    Returns None when the trace id, the transaction id or the name is missing:
    the backend rejects such a payload, so it is not sent.
    """
    contexts = event.get("contexts")
    if not isinstance(contexts, dict):
        contexts = {}
    trace = contexts.get("trace")
    if not isinstance(trace, dict):
        trace = {}

    fallback_id = str(event.get("event_id") or "").replace("-", "")
    trace_id = str(trace.get("trace_id") or fallback_id).strip()
    transaction_id = str(trace.get("span_id") or fallback_id).strip()
    name = str(event.get("transaction") or "").strip()
    if not trace_id or not transaction_id or not name:
        return None
    if len(trace_id) > MAX_PERF_ID or len(transaction_id) > MAX_PERF_ID:
        return None

    started = _to_datetime(event.get("start_timestamp"))
    ended = _to_datetime(event.get("timestamp"))
    request = event.get("request")

    payload: "Dict[str, Any]" = {
        "trace_id": trace_id,
        "transaction_id": transaction_id,
        "transaction_name": _clip(name, MAX_PERF_NAME),
        "operation": _clip(str(trace.get("op") or ""), MAX_PERF_OP),
        "duration_ms": _duration_ms(started, ended),
        "status": str(trace.get("status") or "ok"),
        "environment": event.get("environment"),
        "release": event.get("release"),
        "http_method": request.get("method") if isinstance(request, dict) else None,
        "http_status_code": _as_http_status(contexts.get("response")),
        "measurements": event.get("measurements"),
        "tags": _limit_tags(event.get("tags")),
        "started_at": _iso(started),
        "ended_at": _iso(ended),
        "spans": _perf_spans(event.get("spans")),
    }
    payload = {k: v for k, v in payload.items() if v not in (None, [], {}, "")}
    return _fit_perf_body(payload)


def spans_to_ingest(batch: "Any") -> "List[Dict[str, Any]]":
    """Build performance payloads from one batch of streamed spans.

    The SDK streams spans instead of sending transaction events. A segment span
    is the root of a request or task, so each one becomes a transaction, and
    the other spans of the batch that belong to it become its spans. A span
    whose segment is not in the batch (it was flushed before the segment
    ended) has no transaction to attach to and is left out.
    """
    items = batch.get("items") if isinstance(batch, dict) else None
    if not isinstance(items, list):
        return []
    items = [item for item in items if isinstance(item, dict)]

    payloads = []
    for segment in items:
        if not segment.get("is_segment"):
            continue
        attrs = _span_attributes(segment)
        children = []
        for span in items:
            if span is segment or span.get("is_segment"):
                continue
            segment_id = _span_attributes(span).get("bugtrack.segment.id")
            if segment_id is None:
                if span.get("trace_id") != segment.get("trace_id"):
                    continue
            elif segment_id != segment.get("span_id"):
                continue
            span_attrs = _span_attributes(span)
            children.append(
                {
                    "span_id": span.get("span_id"),
                    "parent_span_id": span.get("parent_span_id"),
                    "op": span_attrs.get("bugtrack.op"),
                    "description": span.get("name"),
                    "status": span.get("status"),
                    "start_timestamp": span.get("start_timestamp"),
                    "timestamp": span.get("end_timestamp"),
                    "data": {
                        k: v
                        for k, v in span_attrs.items()
                        if not k.startswith(_SPAN_DATA_SKIP_PREFIXES)
                    },
                }
            )

        # A streamed span is only "ok" or "error", and a 4xx response marks it
        # "error". AppRadar's failure rate counts server failures, not requests
        # the caller got wrong, so a 4xx is reported as ok with its status code.
        status = segment.get("status")
        http_status = _as_http_status(attrs.get("http.response.status_code"))
        if http_status is not None and 400 <= http_status < 500:
            status = "ok"

        payload = transaction_to_ingest(
            {
                "transaction": segment.get("name"),
                "contexts": {
                    "trace": {
                        "trace_id": segment.get("trace_id"),
                        "span_id": segment.get("span_id"),
                        "op": attrs.get("bugtrack.op"),
                        "status": status,
                    },
                    "response": {
                        "status_code": attrs.get("http.response.status_code")
                    },
                },
                "request": {"method": attrs.get("http.request.method")},
                "environment": attrs.get("bugtrack.environment"),
                "release": attrs.get("bugtrack.release"),
                "start_timestamp": segment.get("start_timestamp"),
                "timestamp": segment.get("end_timestamp"),
                "spans": children,
            }
        )
        if payload is not None:
            payloads.append(payload)
    return payloads


def _span_attributes(span: "Dict[str, Any]") -> "Dict[str, Any]":
    """Attributes of a streamed span as plain values (`{"value": v, "type": t}` unwrapped)."""
    attributes = span.get("attributes")
    if not isinstance(attributes, dict):
        return {}
    return {
        k: v["value"] if isinstance(v, dict) and "value" in v else v
        for k, v in attributes.items()
    }


def _perf_spans(spans: "Any") -> "List[Dict[str, Any]]":
    out: "List[Dict[str, Any]]" = []
    if not isinstance(spans, list):
        return out
    for span in spans:
        if len(out) >= MAX_PERF_SPANS:
            break
        if not isinstance(span, dict):
            continue
        span_id = str(span.get("span_id") or "").strip()
        if not span_id or len(span_id) > MAX_PERF_SPAN_ID:
            continue
        parent_id = str(span.get("parent_span_id") or "").strip()
        started = _to_datetime(span.get("start_timestamp"))
        ended = _to_datetime(span.get("timestamp"))
        item = {
            "span_id": span_id,
            "parent_span_id": parent_id if len(parent_id) <= MAX_PERF_SPAN_ID else None,
            "operation": _clip(str(span.get("op") or "").strip(), MAX_PERF_OP) or "span",
            "description": _clip(str(span.get("description") or "").strip(), MAX_PERF_DESCRIPTION),
            "duration_ms": _duration_ms(started, ended),
            "status": _clip(str(span.get("status") or "ok"), MAX_PERF_SPAN_STATUS),
            "data": span.get("data"),
            "started_at": _iso(started),
            "ended_at": _iso(ended),
        }
        out.append({k: v for k, v in item.items() if v not in (None, [], {}, "")})
    return out


def _to_datetime(value: "Any") -> "Optional[datetime]":
    """Accept epoch seconds, a datetime or an ISO string; naive values are UTC."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value, timezone.utc)
        if isinstance(value, str):
            text = value.strip()
            if text.endswith(("Z", "z")):
                text = text[:-1] + "+00:00"
            value = datetime.fromisoformat(text)
    except (ValueError, OverflowError, OSError):
        return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: "Optional[datetime]") -> "Optional[str]":
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ") if value is not None else None


def _duration_ms(started: "Optional[datetime]", ended: "Optional[datetime]") -> "Optional[int]":
    if started is None or ended is None:
        return None
    return max(0, int(round((ended - started).total_seconds() * 1000)))


def _clip(value: str, limit: int) -> str:
    """Cut to `limit` UTF-8 bytes, which is how the backend measures length."""
    raw = value.encode("utf-8")
    if len(raw) <= limit:
        return value
    return raw[:limit].decode("utf-8", "ignore")


def _fit_perf_body(payload: "Dict[str, Any]") -> "Dict[str, Any]":
    """Drop detail until the body fits the request limit; the timing is kept."""
    if _json_size(payload) <= MAX_REQUEST_BODY_BYTES:
        return payload
    for span in payload.get("spans", []):
        span.pop("data", None)
    for field in ("spans", "measurements", "tags"):
        if _json_size(payload) <= MAX_REQUEST_BODY_BYTES:
            break
        payload.pop(field, None)
    return payload


def serialize(payload: "Dict[str, Any]") -> bytes:
    return json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8")


def _last_exception(event: "Event") -> "Dict[str, Any]":
    values = (event.get("exception") or {}).get("values") or []
    return values[-1] if values else {}


def _frames(exc: "Dict[str, Any]") -> "List[Dict[str, Any]]":
    raw = (exc.get("stacktrace") or {}).get("frames") or []
    # Keep the innermost frames: they are at the end and carry the crash site.
    raw = raw[-MAX_STACK_FRAMES:]
    out = []
    for f in raw:
        frame = {k: f.get(k) for k in _FRAME_KEYS if f.get(k) not in (None, [], "")}
        if "pre_context" in frame:
            frame["pre_context"] = frame["pre_context"][-MAX_CONTEXT_LINES_PER_SIDE:]
        if "post_context" in frame:
            frame["post_context"] = frame["post_context"][:MAX_CONTEXT_LINES_PER_SIDE]
        out.append(frame)
    # AppRadar expects the crash site first (it blames the first in-app frame).
    out.reverse()
    return out


def _framework(event: "Event", exc: "Dict[str, Any]") -> "Optional[str]":
    """Name the web framework this event came from, or None.

    An integration is active whenever its package is importable, so the list of
    active integrations alone would tag a plain script as "flask" just because
    Flask is installed. The exception's mechanism says which integration caught
    the error; without one, a framework is only named for an event that carries
    request data and when a single framework is active.
    """
    active = (event.get("sdk") or {}).get("integrations") or []
    frameworks = [name for name in _WEB_FRAMEWORKS if name in active]
    if "fastapi" in frameworks and "starlette" in frameworks:
        frameworks.remove("starlette")

    mechanism = (exc.get("mechanism") or {}).get("type")
    if mechanism == "starlette" and "fastapi" in active:
        return "fastapi"
    if mechanism in _WEB_FRAMEWORKS:
        return mechanism

    if event.get("request") and len(frameworks) == 1:
        return frameworks[0]
    return None


def attach_http_status(event: "Event", hint: "Optional[Dict[str, Any]]" = None) -> "Event":
    """Record the HTTP status so AppRadar can show it as the service code.

    Framework integrations capture the exception, not the finished response.
    The status is taken from the exception when it has one (`HTTPException`,
    Werkzeug `HTTPException.code`). An unhandled error in a web request is
    reported as 500, which is the status the framework returns.
    """
    if _http_status(event) is not None:
        return event

    status = _status_from_hint(hint)
    if status is None and event.get("exception") and _is_http_event(event):
        status = 500
    if status is None:
        return event

    contexts = event.get("contexts")
    if not isinstance(contexts, dict):
        contexts = {}
        event["contexts"] = contexts
    response = contexts.get("response")
    if not isinstance(response, dict):
        response = {}
        contexts["response"] = response
    response["status_code"] = status
    return event


def _is_http_event(event: "Event") -> bool:
    if event.get("request"):
        return True
    mechanism = (_last_exception(event).get("mechanism") or {}).get("type")
    return mechanism in _WEB_FRAMEWORKS


def _response_payload(event: "Event") -> "Optional[Dict[str, Any]]":
    status = _http_status(event)
    if status is None:
        return None
    existing = event.get("response")
    payload = dict(existing) if isinstance(existing, dict) else {}
    payload["status"] = status
    return payload


def _http_status(event: "Event") -> "Optional[int]":
    candidates = [event.get("response")]
    contexts = event.get("contexts")
    if isinstance(contexts, dict):
        candidates.append(contexts.get("response"))
    for candidate in candidates:
        status = _as_http_status(candidate)
        if status is not None:
            return status
    tags = event.get("tags")
    if isinstance(tags, dict):
        return _as_http_status(tags.get("status_code") or tags.get("http.status_code"))
    return None


def _status_from_hint(hint: "Optional[Dict[str, Any]]") -> "Optional[int]":
    if not hint:
        return None
    exc_info = hint.get("exc_info")
    exc = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) > 1 else None
    seen = 0
    while exc is not None and seen < 5:
        for attr in ("status_code", "code", "status"):
            status = _as_http_status(getattr(exc, attr, None))
            if status is not None:
                return status
        status = _status_from_exception_type(exc)
        if status is not None:
            return status
        exc = getattr(exc, "__cause__", None) or getattr(exc, "__context__", None)
        seen += 1
    return None


def _status_from_exception_type(exc: "Any") -> "Optional[int]":
    """Django's Http404 and PermissionDenied carry no status attribute."""
    for cls in type(exc).__mro__:
        module = getattr(cls, "__module__", "") or ""
        if cls.__name__ in ("Http404", "Resolver404") and module.startswith("django"):
            return 404
        if cls.__name__ == "PermissionDenied" and module.startswith("django"):
            return 403
    return None


def _as_http_status(value: "Any") -> "Optional[int]":
    if isinstance(value, dict):
        for key in ("status", "status_code", "statusCode", "code"):
            status = _as_http_status(value.get(key))
            if status is not None:
                return status
        return None
    if isinstance(value, bool) or value is None:
        return None
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    if 100 <= status <= 599:
        return status
    return None


def _message(event: "Event") -> str:
    msg = event.get("logentry") or event.get("message") or ""
    if isinstance(msg, dict):
        return msg.get("formatted") or msg.get("message") or ""
    return str(msg)


def _limit_tags(tags: "Any") -> "Any":
    if isinstance(tags, dict) and len(tags) > MAX_TAG_ENTRIES:
        return dict(list(tags.items())[:MAX_TAG_ENTRIES])
    if isinstance(tags, list) and len(tags) > MAX_TAG_ENTRIES:
        return tags[:MAX_TAG_ENTRIES]
    return tags


def _truncate(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 3] + "..."


def _json_size(value: "Any") -> int:
    return len(serialize(value))


def _fit_body(payload: "Dict[str, Any]") -> "Dict[str, Any]":
    """Drop the least important fields until the body fits the request limit."""
    for field in ("extra", "breadcrumbs", "request", "runtime", "user"):
        if _json_size(payload) <= MAX_REQUEST_BODY_BYTES:
            break
        payload.pop(field, None)
    for frame in payload.get("stacktrace", []):
        if _json_size(payload) <= MAX_REQUEST_BODY_BYTES:
            break
        frame.pop("pre_context", None)
        frame.pop("post_context", None)
    return payload


def dsn_from_url(url: str, api_key: str) -> str:
    """Build an internal DSN from BUGTRACK_URL + BUGTRACK_KEY.

    The project is inferred from the key by the backend, so the DSN's project
    segment is a placeholder; the transport posts to `url` as given.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("BUGTRACK_URL must be an absolute http(s) URL, got %r" % (url,))
    return "%s://%s@%s/0" % (parts.scheme, api_key.strip(), parts.netloc)


def api_key_from_dsn(public_key: str, secret_key: "Optional[str]") -> str:
    """DSNs carry either `btk_<prefix>_<secret>` as the username or `<prefix>:<secret>`."""
    if secret_key and not public_key.startswith("btk_"):
        return "btk_%s_%s" % (public_key, secret_key)
    return public_key
