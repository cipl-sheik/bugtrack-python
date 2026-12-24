import json
from typing import TypeVar

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.api import get_baggage, get_traceparent
from bugtracking.consts import OP
from bugtracking.integrations import DidNotEnable, Integration, _check_minimum_version
from bugtracking.integrations._wsgi_common import request_body_within_bounds
from bugtracking.traces import (
    BAGGAGE_HEADER_NAME,
    BUGTRACK_TRACE_HEADER_NAME,
    SegmentNameSource,
)
from bugtracking.utils import (
    AnnotatedValue,
    capture_internal_exceptions,
    event_from_exception,
    parse_version,
)

R = TypeVar("R")

try:
    from dramatiq import __version__ as DRAMATIQ_VERSION
    from dramatiq.broker import Broker
    from dramatiq.errors import Retry
    from dramatiq.message import Message
    from dramatiq.middleware import Middleware, default_middleware
except ImportError:
    raise DidNotEnable("Dramatiq is not installed or incompatible")

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Callable, Dict, Optional, Union

    from bugtracking._types import Event, Hint


class DramatiqIntegration(Integration):
    """
    Dramatiq integration for AppRadar

    Please make sure that you call `bugtracking.init` *before* initializing
    your broker, as it monkey patches `Broker.__init__`.

    This integration was originally developed and maintained
    by https://github.com/jacobsvante and later donated to the AppRadar
    project.
    """

    identifier = "dramatiq"
    origin = f"auto.queue.{identifier}"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(DRAMATIQ_VERSION)
        _check_minimum_version(DramatiqIntegration, version)

        _patch_dramatiq_broker()


def _patch_dramatiq_broker() -> None:
    original_broker__init__ = Broker.__init__

    def bugtrack_patched_broker__init__(
        self: "Broker", *args: "Any", **kw: "Any"
    ) -> None:
        integration = bugtracking.get_client().get_integration(DramatiqIntegration)

        try:
            middleware = kw.pop("middleware")
        except KeyError:
            # Unfortunately Broker and StubBroker allows middleware to be
            # passed in as positional arguments, whilst RabbitmqBroker and
            # RedisBroker does not.
            if len(args) == 1:
                middleware = args[0]
                args = ()
            else:
                middleware = None

        if middleware is None:
            middleware = list(m() for m in default_middleware)
        else:
            middleware = list(middleware)

        if integration is not None:
            middleware = [m for m in middleware if not isinstance(m, DramatiqMiddleware)]
            middleware.insert(0, DramatiqMiddleware())

        kw["middleware"] = middleware
        original_broker__init__(self, *args, **kw)

    Broker.__init__ = bugtrack_patched_broker__init__


class DramatiqMiddleware(Middleware):  # type: ignore[misc]
    """
    A Dramatiq middleware that automatically captures and sends
    exceptions to AppRadar.

    This is automatically added to every instantiated broker via the
    DramatiqIntegration.
    """

    BUGTRACK_HEADERS_NAME = "_bugtrack_headers"

    def before_enqueue(
        self, broker: "Broker", message: "Message[R]", delay: int
    ) -> None:
        integration = bugtracking.get_client().get_integration(DramatiqIntegration)
        if integration is None:
            return

        message.options[self.BUGTRACK_HEADERS_NAME] = {
            BAGGAGE_HEADER_NAME: get_baggage(),
            BUGTRACK_TRACE_HEADER_NAME: get_traceparent(),
        }

    def before_process_message(self, broker: "Broker", message: "Message[R]") -> None:
        client = bugtracking.get_client()
        integration = client.get_integration(DramatiqIntegration)
        if integration is None:
            return

        message._scope_manager = bugtracking.isolation_scope()
        scope = message._scope_manager.__enter__()
        scope.clear_breadcrumbs()
        scope.set_extra("dramatiq_message_id", message.message_id)
        scope.add_event_processor(_make_message_event_processor(message, integration))

        bugtrack_headers = message.options.get(self.BUGTRACK_HEADERS_NAME) or {}
        if "retries" in message.options:
            # start new trace in case of retrying
            bugtrack_headers = {}

        scope.set_transaction_name(message.actor_name, source=SegmentNameSource.TASK)

        bugtracking.continue_trace(bugtrack_headers)
        span = bugtracking.start_span(
            name=message.actor_name,
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.QUEUE_PROCESS,
                ATTRIBUTE.BUGTRACK_ORIGIN: DramatiqIntegration.origin,
                ATTRIBUTE.BUGTRACK_SEGMENT_NAME_SOURCE: SegmentNameSource.TASK.value,
                ATTRIBUTE.MESSAGING_DESTINATION_NAME: message.queue_name,
            },
            parent_span=None,
        )
        message._bugtrack_span = span

    def after_process_message(
        self,
        broker: "Broker",
        message: "Message[R]",
        *,
        result: "Optional[Any]" = None,
        exception: "Optional[Exception]" = None,
    ) -> None:
        integration = bugtracking.get_client().get_integration(DramatiqIntegration)
        if integration is None:
            return

        actor = broker.get_actor(message.actor_name)
        throws = message.options.get("throws") or actor.options.get("throws")

        scope_manager = message._scope_manager
        span = getattr(message, "_bugtrack_span", None)
        if span is None:
            return None

        is_event_capture_required = (
            exception is not None
            and not (throws and isinstance(exception, throws))
            and not isinstance(exception, Retry)
        )
        if not is_event_capture_required:
            # normal transaction finish
            span.end()
            scope_manager.__exit__(None, None, None)
            return

        event, hint = event_from_exception(
            exception,  # type: ignore[arg-type]
            mechanism={
                "type": DramatiqIntegration.identifier,
                "handled": False,
            },
        )
        bugtracking.capture_event(event, hint=hint)
        # transaction error
        span.__exit__(type(exception), exception, None)
        scope_manager.__exit__(type(exception), exception, None)

    after_skip_message = after_process_message


def _make_message_event_processor(
    message: "Message[R]", integration: "DramatiqIntegration"
) -> "Callable[[Event, Hint], Optional[Event]]":
    def inner(event: "Event", hint: "Hint") -> "Optional[Event]":
        with capture_internal_exceptions():
            DramatiqMessageExtractor(message).extract_into_event(event)

        return event

    return inner


class DramatiqMessageExtractor:
    def __init__(self, message: "Message[R]") -> None:
        self.message_data = dict(message.asdict())

    def content_length(self) -> int:
        return len(json.dumps(self.message_data))

    def extract_into_event(self, event: "Event") -> None:
        client = bugtracking.get_client()
        if not client.is_active():
            return

        contexts = event.setdefault("contexts", {})
        request_info = contexts.setdefault("dramatiq", {})
        request_info["type"] = "dramatiq"

        if client.options["data_collection"]["queues"]:
            data: "Optional[Union[AnnotatedValue, Dict[str, Any]]]" = None
            if not request_body_within_bounds(client, self.content_length()):
                data = AnnotatedValue.removed_because_over_size_limit()
            else:
                data = self.message_data

            request_info["data"] = data
