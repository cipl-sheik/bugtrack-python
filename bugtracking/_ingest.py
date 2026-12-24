"""Convert AppRadar protocol events into the AppRadar `POST /api/v1/ingest` payload.

The limits mirror the backend's `services.DefaultIngestLimits()`. Payloads are
trimmed here so the SDK decides what is dropped from an oversize event.
"""

import json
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
