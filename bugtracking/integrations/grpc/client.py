from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.integrations import DidNotEnable
from bugtracking.integrations.grpc.consts import SPAN_ORIGIN

if TYPE_CHECKING:
    from typing import Any, Callable, Iterable, Iterator, Union

try:
    import grpc
    from google.protobuf.message import Message
    from grpc import Call, ClientCallDetails
    from grpc._interceptor import _UnaryOutcome
    from grpc.aio._interceptor import UnaryStreamCall
except ImportError:
    raise DidNotEnable("grpcio is not installed")


class ClientInterceptor(
    grpc.UnaryUnaryClientInterceptor,  # type: ignore
    grpc.UnaryStreamClientInterceptor,  # type: ignore
):
    def intercept_unary_unary(
        self: "ClientInterceptor",
        continuation: "Callable[[ClientCallDetails, Message], _UnaryOutcome]",
        client_call_details: "ClientCallDetails",
        request: "Message",
    ) -> "_UnaryOutcome":
        method = client_call_details.method

        if bugtracking.get_current_span() is None:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )
            return continuation(client_call_details, request)
        with bugtracking.start_span(
            name="unary unary call to %s" % method,
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.GRPC_CLIENT,
                ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                ATTRIBUTE.RPC_METHOD: method,
            },
        ) as span:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )

            response = continuation(client_call_details, request)
            span.set_attribute(ATTRIBUTE.RPC_RESPONSE_STATUS_CODE, response.code().name)

            return response

    def intercept_unary_stream(
        self: "ClientInterceptor",
        continuation: "Callable[[ClientCallDetails, Message], Union[Iterable[Any], UnaryStreamCall]]",
        client_call_details: "ClientCallDetails",
        request: "Message",
    ) -> "Union[Iterator[Message], Call]":
        method = client_call_details.method

        if bugtracking.get_current_span() is None:
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )
            return continuation(client_call_details, request)

        with bugtracking.start_span(
            name="unary stream call to %s" % method,
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.GRPC_CLIENT,
                ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                ATTRIBUTE.RPC_METHOD: method,
            },
        ):
            client_call_details = self._update_client_call_details_metadata_from_scope(
                client_call_details
            )

            return continuation(client_call_details, request)

    @staticmethod
    def _update_client_call_details_metadata_from_scope(
        client_call_details: "ClientCallDetails",
    ) -> "ClientCallDetails":
        metadata = (
            list(client_call_details.metadata) if client_call_details.metadata else []
        )
        for (
            key,
            value,
        ) in bugtracking.get_current_scope().iter_trace_propagation_headers():
            metadata.append((key, value))

        client_call_details = grpc._interceptor._ClientCallDetails(
            method=client_call_details.method,
            timeout=client_call_details.timeout,
            metadata=metadata,
            credentials=client_call_details.credentials,
            wait_for_ready=client_call_details.wait_for_ready,
            compression=client_call_details.compression,
        )

        return client_call_details
