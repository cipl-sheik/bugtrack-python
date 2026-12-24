from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.integrations import (
    DidNotEnable,
    Integration,
    _DEFAULT_FAILED_REQUEST_STATUS_CODES,
    _check_minimum_version,
)
from bugtracking.integrations._wsgi_common import (
    DEFAULT_HTTP_METHODS_TO_CAPTURE,
    RequestExtractor,
)
from bugtracking.integrations.wsgi import WsgiMiddleware
from bugtracking.traces import SegmentNameSource
from bugtracking.utils import (
    capture_internal_exceptions,
    ensure_integration_enabled,
    event_from_exception,
    package_version,
)

if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Optional, Set, Union

    from werkzeug.datastructures import FileStorage, ImmutableMultiDict

    from bugtracking._types import Event, EventProcessor
    from bugtracking.integrations.wsgi import _ScopedResponse


try:
    import flask_login  # type: ignore
except ImportError:
    flask_login = None

try:
    from flask import Flask, Request  # type: ignore
    from flask import request as flask_request
    from flask.signals import (
        before_render_template,
        got_request_exception,
        request_started,
    )
    from markupsafe import Markup
except ImportError:
    raise DidNotEnable("Flask is not installed or incompatible")

try:
    import blinker  # noqa
except ImportError:
    raise DidNotEnable("blinker is not installed or incompatible")


class FlaskIntegration(Integration):
    identifier = "flask"
    origin = f"auto.http.{identifier}"

    def __init__(
        self,
        http_methods_to_capture: "tuple[str, ...]" = DEFAULT_HTTP_METHODS_TO_CAPTURE,
        failed_request_status_codes: "Set[int]" = _DEFAULT_FAILED_REQUEST_STATUS_CODES,
    ) -> None:
        self.http_methods_to_capture = tuple(map(str.upper, http_methods_to_capture))
        self.failed_request_status_codes = failed_request_status_codes

    @staticmethod
    def setup_once() -> None:
        try:
            from quart import Quart  # type: ignore  # noqa: PLC0415

            if Flask == Quart:
                # This is Quart masquerading as Flask, don't enable the Flask
                # integration. See https://github.com/cipl-sheik/bugtrack-python/issues/2709
                raise DidNotEnable(
                    "This is not a Flask app but rather Quart pretending to be Flask"
                )
        except ImportError:
            pass

        version = package_version("flask")
        _check_minimum_version(FlaskIntegration, version)

        before_render_template.connect(_add_bugtrack_trace)
        request_started.connect(_request_started)
        got_request_exception.connect(_capture_exception)

        # Flask turns abort(404), abort(403) and abort(401) into responses
        # without sending got_request_exception, so those have to be captured here.
        old_handle_http_exception = Flask.handle_http_exception

        def bugtrack_patched_handle_http_exception(self: "Flask", e: "BaseException") -> "Any":
            integration = bugtracking.get_client().get_integration(FlaskIntegration)
            if integration is not None:
                code = getattr(e, "code", None)
                if (
                    isinstance(code, int)
                    and code in integration.failed_request_status_codes
                    and not _is_routing_exception(e)
                ):
                    _capture_http_exception(e)
            return old_handle_http_exception(self, e)

        Flask.handle_http_exception = bugtrack_patched_handle_http_exception  # type: ignore[method-assign]

        old_app = Flask.__call__

        def bugtrack_patched_wsgi_app(
            self: "Any", environ: "Dict[str, str]", start_response: "Callable[..., Any]"
        ) -> "_ScopedResponse":
            integration = bugtracking.get_client().get_integration(FlaskIntegration)
            if integration is None:
                return old_app(self, environ, start_response)

            middleware = WsgiMiddleware(
                lambda *a, **kw: old_app(self, *a, **kw),
                span_origin=FlaskIntegration.origin,
                http_methods_to_capture=(
                    integration.http_methods_to_capture
                    if integration
                    else DEFAULT_HTTP_METHODS_TO_CAPTURE
                ),
            )
            return middleware(environ, start_response)

        Flask.__call__ = bugtrack_patched_wsgi_app


def _add_bugtrack_trace(
    sender: "Flask", template: "Any", context: "Dict[str, Any]", **extra: "Any"
) -> None:
    if "bugtrack_trace" in context:
        return

    scope = bugtracking.get_current_scope()
    trace_meta = Markup(scope.trace_propagation_meta())
    context["bugtrack_trace"] = trace_meta  # for backwards compatibility
    context["bugtrack_trace_meta"] = trace_meta


def _request_started(app: "Flask", **kwargs: "Any") -> None:
    client = bugtracking.get_client()
    integration = client.get_integration(FlaskIntegration)
    if integration is None:
        return

    request = flask_request._get_current_object()

    route_path: "Optional[str]" = None
    try:
        route_path = request.url_rule.rule
    except Exception:
        pass

    server_span = bugtracking.get_current_scope()._server_segment_span
    if server_span is not None and route_path is not None:
        server_span.set_attribute(ATTRIBUTE.HTTP_ROUTE, route_path)

    # Set the transaction name and source here,
    # but rely on WSGI middleware to actually start the transaction
    try:
        bugtracking.get_current_scope().set_transaction_name(
            request.url_rule.rule,
            source=SegmentNameSource.ROUTE,
        )
    except Exception:
        pass

    scope = bugtracking.get_isolation_scope()

    if client.options["data_collection"]["user_info"]:
        with capture_internal_exceptions():
            user_properties = _get_flask_user_properties()
            if user_properties:
                scope.set_user(user_properties)

    evt_processor = _make_request_event_processor(app, request, integration)
    scope.add_event_processor(evt_processor)


class FlaskRequestExtractor(RequestExtractor):
    def env(self) -> "Dict[str, str]":
        return self.request.environ

    def cookies(self) -> "Dict[Any, Any]":
        return {
            k: v[0] if isinstance(v, list) and len(v) == 1 else v
            for k, v in self.request.cookies.items()
        }

    def raw_data(self) -> bytes:
        return self.request.get_data()

    def form(self) -> "ImmutableMultiDict[str, Any]":
        return self.request.form

    def files(self) -> "ImmutableMultiDict[str, Any]":
        return self.request.files

    def is_json(self) -> bool:
        return self.request.is_json

    def json(self) -> "Any":
        return self.request.get_json(silent=True)

    def size_of_file(self, file: "FileStorage") -> int:
        return file.content_length


def _make_request_event_processor(
    app: "Flask", request: "Callable[[], Request]", integration: "FlaskIntegration"
) -> "EventProcessor":
    def inner(event: "Event", hint: "dict[str, Any]") -> "Event":
        # if the request is gone we are fine not logging the data from
        # it.  This might happen if the processor is pushed away to
        # another thread.
        if request is None:
            return event

        with capture_internal_exceptions():
            FlaskRequestExtractor(request).extract_into_event(event)

        client_options = bugtracking.get_client().options
        if client_options["data_collection"]["user_info"]:
            with capture_internal_exceptions():
                _add_user_to_event(event)

        return event

    return inner


@ensure_integration_enabled(FlaskIntegration)
def _capture_exception(
    sender: "Flask", exception: "Union[ValueError, BaseException]", **kwargs: "Any"
) -> None:
    event, hint = event_from_exception(
        exception,
        mechanism={"type": "flask", "handled": False},
    )

    bugtracking.capture_event(event, hint=hint)


@ensure_integration_enabled(FlaskIntegration)
def _capture_http_exception(exception: "BaseException") -> None:
    event, hint = event_from_exception(
        exception,
        mechanism={"type": "flask", "handled": True},
    )
    bugtracking.capture_event(event, hint=hint)


def _is_routing_exception(exception: "BaseException") -> bool:
    try:
        from werkzeug.routing import RoutingException
    except ImportError:
        return False
    return isinstance(exception, RoutingException)


def _get_flask_user_properties() -> "Dict[str, str]":
    if flask_login is None:
        return {}

    user = flask_login.current_user
    if user is None:
        return {}

    properties = {}

    try:
        user_id = user.get_id()
        if user_id is not None:
            properties["id"] = user_id
    except AttributeError:
        # might happen if:
        # - flask_login could not be imported
        # - flask_login is not configured
        # - no user is logged in
        pass

    # The following attribute accesses are ineffective for the general
    # Flask-Login case, because the User interface of Flask-Login does not
    # care about anything but the ID. However, Flask-User (based on
    # Flask-Login) documents a few optional extra attributes.
    #
    # https://github.com/lingthio/Flask-User/blob/a379fa0a281789618c484b459cb41236779b95b1/docs/source/data_models.rst#fixed-data-model-property-names
    try:
        if user.email is not None:
            properties["email"] = user.email
    except Exception:
        pass

    try:
        if user.username is not None:
            properties["username"] = user.username
    except Exception:
        pass

    return properties


def _add_user_to_event(event: "Event") -> None:
    with capture_internal_exceptions():
        user_properties = _get_flask_user_properties()
        if user_properties:
            user_info = event.setdefault("user", {})
            for key, value in user_properties.items():
                user_info.setdefault(key, value)
