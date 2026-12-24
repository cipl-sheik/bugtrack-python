from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.integrations import DidNotEnable
from bugtracking.integrations.grpc.consts import SPAN_ORIGIN
from bugtracking.traces import SegmentNameSource
from bugtracking.utils import event_from_exception

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from typing import Any, Optional


try:
    import grpc
    from grpc import HandlerCallDetails, RpcMethodHandler
    from grpc.aio import AbortError, ServicerContext
except ImportError:
    raise DidNotEnable("grpcio is not installed")


class ServerInterceptor(grpc.aio.ServerInterceptor):  # type: ignore
    def __init__(
        self: "ServerInterceptor",
        find_name: "Callable[[ServicerContext], str] | None" = None,
    ) -> None:
        self._custom_find_name = find_name

        super().__init__()

    async def intercept_service(
        self: "ServerInterceptor",
        continuation: "Callable[[HandlerCallDetails], Awaitable[RpcMethodHandler]]",
        handler_call_details: "HandlerCallDetails",
    ) -> "Optional[Awaitable[RpcMethodHandler]]":
        handler = await continuation(handler_call_details)
        if handler is None:
            return None

        method_name = handler_call_details.method
        custom_find_name = self._custom_find_name

        if not handler.request_streaming and not handler.response_streaming:
            handler_factory = grpc.unary_unary_rpc_method_handler

            async def wrapped(request: "Any", context: "ServicerContext") -> "Any":
                with bugtracking.isolation_scope():
                    name = (
                        custom_find_name(context) if custom_find_name else method_name
                    )
                    if not name:
                        return await handler(request, context)

                    # What if the headers are empty?
                    bugtracking.continue_trace(dict(context.invocation_metadata()))

                    with bugtracking.start_span(
                        name=name,
                        attributes={
                            ATTRIBUTE.BUGTRACK_OP: OP.GRPC_SERVER,
                            ATTRIBUTE.BUGTRACK_SEGMENT_NAME_SOURCE: SegmentNameSource.CUSTOM.value,
                            ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                        },
                        parent_span=None,
                    ):
                        try:
                            return await handler.unary_unary(request, context)
                        except AbortError:
                            raise
                        except Exception as exc:
                            event, hint = event_from_exception(
                                exc,
                                mechanism={"type": "grpc", "handled": False},
                            )
                            bugtracking.capture_event(event, hint=hint)
                            raise

        elif not handler.request_streaming and handler.response_streaming:
            handler_factory = grpc.unary_stream_rpc_method_handler

            async def wrapped(request: "Any", context: "ServicerContext") -> "Any":  # type: ignore
                async for r in handler.unary_stream(request, context):
                    yield r

        elif handler.request_streaming and not handler.response_streaming:
            handler_factory = grpc.stream_unary_rpc_method_handler

            async def wrapped(request: "Any", context: "ServicerContext") -> "Any":
                response = handler.stream_unary(request, context)
                return await response

        elif handler.request_streaming and handler.response_streaming:
            handler_factory = grpc.stream_stream_rpc_method_handler

            async def wrapped(request: "Any", context: "ServicerContext") -> "Any":  # type: ignore
                async for r in handler.stream_stream(request, context):
                    yield r

        # The four branches above cover every streaming combination, so both
        # names are always bound here.
        return handler_factory(  # type: ignore[possibly-undefined]
            wrapped,  # type: ignore[possibly-undefined]
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )
