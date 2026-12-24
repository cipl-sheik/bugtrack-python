from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.integrations import DidNotEnable, Integration, _check_minimum_version
from bugtracking.integrations._wsgi_common import RequestExtractor
from bugtracking.integrations.wsgi import WsgiMiddleware
from bugtracking.traces import SegmentNameSource
from bugtracking.utils import (
    capture_internal_exceptions,
    ensure_integration_enabled,
    event_from_exception,
    parse_version,
)

if TYPE_CHECKING:
    from typing import Any, Dict, Optional, Union

    from bugtracking._types import Event, EventProcessor

# In Falcon 3.0 `falcon.api_helpers` is renamed to `falcon.app_helpers`
# and `falcon.API` to `falcon.App`

try:
    import falcon  # type: ignore
    from falcon import App, app_helpers
    from falcon import __version__ as FALCON_VERSION
    from falcon.request import _UNSET as _FALCON_UNSET  # type: ignore
except ImportError:
    raise DidNotEnable("Falcon not installed or incompatible")


class FalconRequestExtractor(RequestExtractor):
    def env(self) -> "Dict[str, Any]":
        return self.request.env

    def cookies(self) -> "Dict[str, Any]":
        return self.request.cookies

    def form(self) -> None:
        return None  # No such concept in Falcon

    def files(self) -> None:
        return None  # No such concept in Falcon

    def raw_data(self) -> "Optional[str]":
        # As request data can only be read once we won't make this available
        # to AppRadar. Just send back a dummy string in case there was a
        # content length.
        # TODO(jmagnusson): Figure out if there's a way to support this
        content_length = self.content_length()
        if content_length > 0:
            return "[REQUEST_CONTAINING_RAW_DATA]"
        else:
            return None

    def json(self) -> "Optional[Dict[str, Any]]":
        # fallback to cached_media = None if self.request._media is not available
        cached_media = None
        with capture_internal_exceptions():
            # self.request._media is the cached self.request.media
            # value. It is only available if self.request.media
            # has already been accessed. Therefore, reading
            # self.request._media will not exhaust the raw request
            # stream (self.request.bounded_stream) because it has
            # already been read if self.request._media is set.
            cached_media = self.request._media

        if cached_media is not _FALCON_UNSET:
            return cached_media

        return None


class FalconMiddleware:
    """Captures exceptions in Falcon requests and send to AppRadar"""

    def process_request(
        self, req: "Any", resp: "Any", *args: "Any", **kwargs: "Any"
    ) -> None:
        integration = bugtracking.get_client().get_integration(FalconIntegration)
        if integration is None:
            return

        scope = bugtracking.get_isolation_scope()
        scope._name = "falcon"
        scope.add_event_processor(_make_request_event_processor(req, integration))

    def process_resource(
        self, req: "Any", resp: "Any", resource: "Any", params: "Any"
    ) -> None:
        """
        Sets the segment name and source as the route is resolved when this runs.
        """
        client = bugtracking.get_client()
        integration = client.get_integration(FalconIntegration)
        if integration is None:
            return

        server_span = bugtracking.get_current_scope()._server_segment_span
        if server_span is not None:
            server_span.set_attribute(ATTRIBUTE.HTTP_ROUTE, req.uri_template)

        bugtracking.set_transaction_name(req.uri_template, SegmentNameSource.ROUTE)


class FalconIntegration(Integration):
    identifier = "falcon"
    origin = f"auto.http.{identifier}"

    @staticmethod
    def setup_once() -> None:
        _check_minimum_version(FalconIntegration, parse_version(FALCON_VERSION))

        _patch_wsgi_app()
        _patch_handle_exception()
        _patch_prepare_middleware()


def _patch_wsgi_app() -> None:
    original_wsgi_app = App.__call__

    def bugtrack_patched_wsgi_app(
        self: "falcon.API", env: "Any", start_response: "Any"
    ) -> "Any":
        integration = bugtracking.get_client().get_integration(FalconIntegration)
        if integration is None:
            return original_wsgi_app(self, env, start_response)

        bugtrack_wrapped = WsgiMiddleware(
            lambda envi, start_resp: original_wsgi_app(self, envi, start_resp),
            span_origin=FalconIntegration.origin,
        )

        return bugtrack_wrapped(env, start_response)

    App.__call__ = bugtrack_patched_wsgi_app


def _patch_handle_exception() -> None:
    original_handle_exception = App._handle_exception

    @ensure_integration_enabled(FalconIntegration, original_handle_exception)
    def bugtrack_patched_handle_exception(self: "falcon.API", *args: "Any") -> "Any":
        # NOTE(jmagnusson): falcon 2.0 changed falcon.API._handle_exception
        # method signature from `(ex, req, resp, params)` to
        # `(req, resp, ex, params)`
        ex = response = None
        with capture_internal_exceptions():
            ex = next(argument for argument in args if isinstance(argument, Exception))
            response = next(
                argument for argument in args if isinstance(argument, falcon.Response)
            )

        was_handled = original_handle_exception(self, *args)

        if ex is None or response is None:
            # Both ex and response should have a non-None value at this point; otherwise,
            # there is an error with the SDK that will have been captured in the
            # capture_internal_exceptions block above.
            return was_handled

        if _exception_leads_to_http_5xx(ex, response):
            event, hint = event_from_exception(
                ex,
                mechanism={"type": "falcon", "handled": False},
            )
            bugtracking.capture_event(event, hint=hint)

        return was_handled

    App._handle_exception = bugtrack_patched_handle_exception


def _patch_prepare_middleware() -> None:
    original_prepare_middleware = app_helpers.prepare_middleware

    def bugtrack_patched_prepare_middleware(
        middleware: "Any" = None,
        independent_middleware: "Any" = False,
        asgi: bool = False,
    ) -> "Any":
        if asgi:
            # We don't support ASGI Falcon apps, so we don't patch anything here
            return original_prepare_middleware(middleware, independent_middleware, asgi)

        integration = bugtracking.get_client().get_integration(FalconIntegration)
        if integration is not None:
            middleware = [FalconMiddleware()] + (middleware or [])

        return original_prepare_middleware(middleware, independent_middleware, asgi)

    app_helpers.prepare_middleware = bugtrack_patched_prepare_middleware


def _exception_leads_to_http_5xx(ex: Exception, response: "falcon.Response") -> bool:
    is_server_error = isinstance(ex, falcon.HTTPError) and _is_http_5xx_status(
        ex.status or ""
    )
    is_unhandled_error = not isinstance(
        ex, (falcon.HTTPError, falcon.http_status.HTTPStatus)
    )

    return (is_server_error or is_unhandled_error) and _is_http_5xx_status(
        response.status
    )


def _is_http_5xx_status(status: "Union[int, str]") -> bool:
    if isinstance(status, int):
        return 500 <= status < 600
    if isinstance(status, str):
        return status.startswith("5")


def _make_request_event_processor(
    req: "falcon.Request", integration: "FalconIntegration"
) -> "EventProcessor":
    def event_processor(event: "Event", hint: "dict[str, Any]") -> "Event":
        with capture_internal_exceptions():
            FalconRequestExtractor(req).extract_into_event(event)

        return event

    return event_processor
