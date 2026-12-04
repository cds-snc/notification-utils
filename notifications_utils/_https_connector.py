"""Numeric socket connection and TLS setup for safe HTTPS.

This module owns the connection boundary after address validation. It accepts
numeric endpoints rather than hostnames, verifies the connected peer, and
provides the verified TLS-context seam used by the client without owning HTTP
request or redirect behavior.
"""

from __future__ import annotations

import ipaddress
import socket
import ssl

import certifi

from ._https_address import validate_address
from ._https_errors import (
    CONNECTION_FAILED,
    CONNECTION_TIMEOUT,
    HTTP_IO_FAILED,
    INSECURE_TLS_CONTEXT,
    PEER_ADDRESS_MISMATCH,
    HTTPSTransportError,
    _policy_error,
    _transport_error,
)
from ._https_types import AddressConnector, IPAddress, ResolvedAddress, _is_valid_port

_INVALID_CONNECTED_PEER_REASON = "invalid_connected_peer"


def _connection_error(error: OSError) -> HTTPSTransportError:
    """Map a socket exception to the stable connection error taxonomy."""
    code = CONNECTION_TIMEOUT if isinstance(error, (socket.timeout, TimeoutError)) else CONNECTION_FAILED
    return _transport_error(code, error)


def _invalid_connected_peer_error() -> HTTPSTransportError:
    """Create the non-retryable error for malformed peer information."""
    return HTTPSTransportError(
        HTTP_IO_FAILED,
        retryable=False,
        details={"reason": _INVALID_CONNECTED_PEER_REASON},
    )


def _parse_connected_peer(peer: object) -> tuple[IPAddress, int]:
    """Parse and validate the peer tuple returned by a connected socket."""
    if not isinstance(peer, tuple) or len(peer) < 2 or not isinstance(peer[0], str) or not _is_valid_port(peer[1]):
        raise _invalid_connected_peer_error()
    try:
        peer_address = ipaddress.ip_address(peer[0])
    except ValueError:
        raise _invalid_connected_peer_error() from None
    return peer_address, peer[1]


class SocketAddressConnector:
    """Open a TCP socket to a validated numeric address without proxy handling.

    The connector accepts only a :class:`ResolvedAddress`, validates it again
    immediately before opening the socket, connects to its numeric
    ``sockaddr``, and verifies that the connected peer matches the expected
    address and port. It never performs hostname resolution or consults proxy
    environment variables.

    Connection and peer failures are converted to
    :class:`HTTPSTransportError` instances and sockets are closed on every
    failed attempt.
    """

    def connect(self, address: ResolvedAddress, timeout: float) -> socket.socket:
        """Connect to ``address`` and verify the connected peer.

        Args:
            address: Numeric endpoint already accepted by address policy.
            timeout: Positive timeout applied to socket connection setup.

        Returns:
            The connected raw socket, ready for TLS wrapping.

        Raises:
            HTTPSPolicyError: If ``address`` is malformed or unsafe.
            HTTPSTransportError: If socket creation, connection, or peer
                verification fails.
        """
        validate_address(address)
        connected_socket: socket.socket | None = None
        try:
            connected_socket = socket.socket(address.family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            connected_socket.settimeout(timeout)
            connected_socket.connect(address.sockaddr)
            peer_address, peer_port = _parse_connected_peer(connected_socket.getpeername())
            if peer_address != address.address or peer_port != address.port:
                raise HTTPSTransportError(
                    PEER_ADDRESS_MISMATCH,
                    retryable=False,
                    details={
                        "expected_address": str(address.address),
                        "actual_address": str(peer_address),
                        "expected_port": address.port,
                        "actual_port": peer_port,
                    },
                )
            return connected_socket
        except HTTPSTransportError:
            if connected_socket is not None:
                connected_socket.close()
            raise
        except OSError as error:
            if connected_socket is not None:
                connected_socket.close()
            raise _connection_error(error) from None


def _default_ssl_context() -> ssl.SSLContext:
    """Create the module's verified TLS 1.2-or-newer default context."""
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _validate_ssl_context(context: object) -> None:
    """Reject caller-supplied TLS contexts that weaken certificate checks."""
    if not isinstance(context, ssl.SSLContext):
        return
    if context.minimum_version < ssl.TLSVersion.TLSv1_2 or context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise _policy_error(INSECURE_TLS_CONTEXT)


__all__ = ["AddressConnector", "SocketAddressConnector", "_connection_error", "_default_ssl_context", "_validate_ssl_context"]
