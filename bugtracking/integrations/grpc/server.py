from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.integrations import DidNotEnable
from bugtracking.integrations.grpc.consts import SPAN_ORIGIN
from bugtracking.traces import SegmentNameSource

if TYPE_CHECKING:
    from typing import Callable, Optional

    from google.protobuf.message import Message

try:
    import grpc
    from grpc import HandlerCallDetails, RpcMethodHandler, ServicerContext
except ImportError:
    raise DidNotEnable("grpcio is not installed")


class ServerInterceptor(grpc.ServerInterceptor):  # type: ignore
    def __init__(
        self: "ServerInterceptor",
        find_name: "Optional[Callable[[ServicerContext], str]]" = None,
    ) -> None:
        self._custom_find_name = find_name

        super().__init__()

    def intercept_service(
        self: "ServerInterceptor",
        continuation: "Callable[[HandlerCallDetails], RpcMethodHandler]",
        handler_call_details: "HandlerCallDetails",
    ) -> "RpcMethodHandler":
        handler = continuation(handler_call_details)
        if not handler or not handler.unary_unary:
            return handler

        method_name = handler_call_details.method
        custom_find_name = self._custom_find_name

        def behavior(request: "Message", context: "ServicerContext") -> "Message":
            with bugtracking.isolation_scope():
                name = custom_find_name(context) if custom_find_name else method_name

                if name:
                    metadata = dict(context.invocation_metadata())

                    bugtracking.continue_trace(metadata)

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
                            return handler.unary_unary(request, context)
                        except BaseException as e:
                            raise e

                else:
                    return handler.unary_unary(request, context)

        return grpc.unary_unary_rpc_method_handler(
            behavior,
            request_deserializer=handler.request_deserializer,
            response_serializer=handler.response_serializer,
        )
