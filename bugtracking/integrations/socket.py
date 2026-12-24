import socket

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking._types import MYPY
from bugtracking.consts import OP
from bugtracking.integrations import Integration

if MYPY:
    from socket import AddressFamily, SocketKind
    from typing import List, Literal, Optional, Tuple, Union

    from bugtracking._types import Attributes

__all__ = ["SocketIntegration"]


class SocketIntegration(Integration):
    identifier = "socket"
    origin = f"auto.socket.{identifier}"

    @staticmethod
    def setup_once() -> None:
        """
        patches two of the most used functions of socket: create_connection and getaddrinfo(dns resolver)
        """
        _patch_create_connection()
        _patch_getaddrinfo()


def _get_span_description(
    host: "Union[bytes, str, None]", port: "Union[bytes, str, int, None]"
) -> str:
    try:
        host = host.decode()  # type: ignore
    except (UnicodeDecodeError, AttributeError):
        pass

    try:
        port = port.decode()  # type: ignore
    except (UnicodeDecodeError, AttributeError):
        pass

    description = "%s:%s" % (host, port)  # type: ignore
    return description


def _patch_create_connection() -> None:
    real_create_connection = socket.create_connection

    def create_connection(
        address: "Tuple[Optional[str], int]",
        timeout: "Optional[float]" = socket._GLOBAL_DEFAULT_TIMEOUT,  # type: ignore
        source_address: "Optional[Tuple[Union[bytearray, bytes, str], int]]" = None,
    ) -> "socket.socket":
        client = bugtracking.get_client()
        integration = client.get_integration(SocketIntegration)
        if integration is None:
            return real_create_connection(address, timeout, source_address)

        if bugtracking.get_current_span() is None:
            return real_create_connection(address, timeout, source_address)

        attributes: "Attributes" = {
            ATTRIBUTE.BUGTRACK_OP: OP.SOCKET_CONNECTION,
            ATTRIBUTE.BUGTRACK_ORIGIN: SocketIntegration.origin,
            ATTRIBUTE.SERVER_PORT: address[1],
        }
        if address[0] is not None:
            attributes[ATTRIBUTE.SERVER_ADDRESS] = address[0]

        with bugtracking.start_span(
            name=_get_span_description(address[0], address[1]),
            attributes=attributes,
        ):
            return real_create_connection(
                address=address, timeout=timeout, source_address=source_address
            )

    socket.create_connection = create_connection  # type: ignore


def _patch_getaddrinfo() -> None:
    real_getaddrinfo = socket.getaddrinfo

    def getaddrinfo(
        host: "Union[bytes, str, None]",
        port: "Union[bytes, str, int, None]",
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> "List[Tuple[Literal[AddressFamily.AF_INET], SocketKind, int, str, Tuple[str, int]] | Tuple[Literal[AddressFamily.AF_INET6], SocketKind, int, str, Union[Tuple[str, int, int, int], Tuple[int, bytes]]]]":
        client = bugtracking.get_client()
        integration = client.get_integration(SocketIntegration)
        if integration is None:
            return real_getaddrinfo(host, port, family, type, proto, flags)

        if bugtracking.get_current_span() is None:
            return real_getaddrinfo(host, port, family, type, proto, flags)

        attributes: "Attributes" = {
            ATTRIBUTE.BUGTRACK_OP: OP.SOCKET_DNS,
            ATTRIBUTE.BUGTRACK_ORIGIN: SocketIntegration.origin,
        }

        if isinstance(host, str):
            attributes[ATTRIBUTE.SERVER_ADDRESS] = host
        elif isinstance(host, bytes):
            attributes[ATTRIBUTE.SERVER_ADDRESS] = host.decode(errors="replace")

        if isinstance(port, int):
            attributes[ATTRIBUTE.SERVER_PORT] = port
        elif port is not None:
            try:
                attributes[ATTRIBUTE.SERVER_PORT] = int(port)
            except (ValueError, TypeError):
                pass

        with bugtracking.start_span(
            name=_get_span_description(host, port),
            attributes=attributes,
        ):
            return real_getaddrinfo(host, port, family, type, proto, flags)

    socket.getaddrinfo = getaddrinfo
