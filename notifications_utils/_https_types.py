"""Shared value objects and interfaces for safe HTTPS requests."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Protocol, TypeAlias

from ._https_errors import INVALID_PORT, INVALID_RESOLVED_ADDRESS, HTTPSPolicyError

IPAddress: TypeAlias = ipaddress.IPv4Address | ipaddress.IPv6Address
SocketAddress: TypeAlias = tuple[str, int] | tuple[str, int, int, int]
_DEFAULT_HTTPS_PORT = 443
_MIN_PORT = 1
_MAX_PORT = 65535


def _is_valid_port(port: object) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and _MIN_PORT <= port <= _MAX_PORT


@dataclass(frozen=True, slots=True)
class ResolvedAddress:
    """An address returned by an address resolver."""

    family: int
    address: IPAddress
    port: int
    scope_id: int = 0

    @classmethod
    def from_ip(
        cls,
        address: str | IPAddress,
        port: int = _DEFAULT_HTTPS_PORT,
        scope_id: int = 0,
    ) -> ResolvedAddress:
        """Create a resolved address from an IPv4 or IPv6 address.

        ``address`` may be an :mod:`ipaddress` object or its textual form.
        The port must be in the range 1 through 65535. IPv6 scope identifiers
        are not accepted in textual addresses; ``scope_id`` is retained only
        for socket-address compatibility and is rejected by address policy
        validation when non-zero.

        Raises:
            HTTPSPolicyError: If the address or port is malformed.
        """
        if isinstance(address, str) and "%" in address:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)
        try:
            parsed_address = (
                address if isinstance(address, (ipaddress.IPv4Address, ipaddress.IPv6Address)) else ipaddress.ip_address(address)
            )
        except ValueError:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS) from None
        if isinstance(parsed_address, ipaddress.IPv6Address) and parsed_address.scope_id:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)

        if not _is_valid_port(port):
            raise HTTPSPolicyError(INVALID_PORT)
        if not isinstance(scope_id, int) or isinstance(scope_id, bool) or scope_id < 0:
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)

        family = socket.AF_INET6 if isinstance(parsed_address, ipaddress.IPv6Address) else socket.AF_INET
        return cls(family=family, address=parsed_address, port=port, scope_id=scope_id)

    @property
    def sockaddr(self) -> SocketAddress:
        if not _is_valid_port(self.port):
            raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)
        if self.family == socket.AF_INET:
            return (str(self.address), self.port)
        if self.family == socket.AF_INET6:
            return (str(self.address).split("%", 1)[0], self.port, 0, self.scope_id)
        raise HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)


@dataclass(frozen=True, slots=True)
class HTTPSRequestTarget:
    """A normalized HTTPS request target."""

    hostname: str
    port: int
    path: str
    query: str
    explicit_port: bool = False
    ip_address: IPAddress | None = None

    @property
    def scheme(self) -> str:
        return "https"

    @property
    def is_ip_literal(self) -> bool:
        return self.ip_address is not None

    @property
    def request_target(self) -> str:
        return self.path + (f"?{self.query}" if self.query else "")

    @property
    def host_header(self) -> str:
        host = f"[{self.hostname}]" if isinstance(self.ip_address, ipaddress.IPv6Address) else self.hostname
        return f"{host}:{self.port}" if self.explicit_port else host


class HTTPMethod(str, Enum):
    """Common HTTP methods accepted by :class:`SafeHTTPSClient`."""

    CONNECT = "CONNECT"
    DELETE = "DELETE"
    GET = "GET"
    HEAD = "HEAD"
    OPTIONS = "OPTIONS"
    PATCH = "PATCH"
    POST = "POST"
    PUT = "PUT"
    TRACE = "TRACE"


@dataclass(frozen=True, slots=True)
class HTTPSRedirectPolicy:
    """Redirect behavior for :class:`SafeHTTPSClient` requests."""

    follow_redirects: bool = False
    max_redirects: int = 5
    allow_cross_origin_redirects: bool = False


class AddressResolver(Protocol):
    """Resolve a hostname to numeric socket addresses."""

    def resolve(self, hostname: str, port: int) -> Iterable[ResolvedAddress]: ...


class AddressConnector(Protocol):
    """Connect to a previously validated numeric address."""

    def connect(self, address: ResolvedAddress, timeout: float) -> socket.socket: ...


@dataclass(frozen=True, slots=True)
class HTTPSResponse:
    """A fully read HTTPS response."""

    status_code: int
    reason: str
    headers: tuple[tuple[str, str], ...]
    body: bytes

    @property
    def status(self) -> int:
        return self.status_code
