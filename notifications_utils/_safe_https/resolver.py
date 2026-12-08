"""Hostname resolution and validation for safe HTTPS.

This module owns the resolver boundary: one hostname lookup, conversion to
numeric address records, and validation of the complete answer set. It does
not open sockets or perform HTTP work, so resolver behavior remains isolated
from connection and client orchestration.
"""

from __future__ import annotations

import socket
from typing import Iterable

from .address import validate_resolved_addresses
from .errors import (
    DNS_NO_ADDRESSES,
    DNS_RESOLUTION_FAILED,
    HTTPSSecurityError,
    HTTPSTransportError,
    _transport_error,
)
from .policy import _normalize_allowed_hosts, _validate_target, parse_https_url
from .types import AddressResolver, HTTPSRequestTarget, ResolvedAddress


def _resolved_address_from_record(family: int, sockaddr: object) -> ResolvedAddress | None:
    """Convert one getaddrinfo record into a resolved address."""
    if family == socket.AF_INET:
        label, min_length = "IPv4", 2
    elif family == socket.AF_INET6:
        label, min_length = "IPv6", 4
    else:
        return None

    if not isinstance(sockaddr, tuple) or len(sockaddr) < min_length:
        raise ValueError(f"invalid {label} resolver answer")
    if not isinstance(sockaddr[0], str):
        raise ValueError(f"invalid {label} resolver address")
    port = int(sockaddr[1])
    scope_id = int(sockaddr[3]) if family == socket.AF_INET6 else 0
    return ResolvedAddress.from_ip(sockaddr[0], port, scope_id)


class SystemAddressResolver:
    """Resolve hostnames with uncached A and AAAA lookups.

    The resolver uses ``socket.getaddrinfo`` for the platform's normal
    resolver configuration, removes duplicate Internet addresses, and maps
    malformed or failed lookups to structured transport errors. It does not
    decide whether an address is safe; the complete answer set is validated by
    :func:`validate_resolved_addresses` before connection.

    This implementation has no DNS timeout of its own. Callers that need a
    different resolver can provide an :class:`AddressResolver` to
    :func:`validate` or :class:`SafeHTTPSClient`.
    """

    def resolve(self, hostname: str, port: int) -> tuple[ResolvedAddress, ...]:
        """Resolve ``hostname`` and return unique numeric Internet addresses.

        Args:
            hostname: Hostname to resolve.
            port: Destination port copied into each returned address.

        Returns:
            Resolver answers in platform order, with duplicates removed.

        Raises:
            HTTPSTransportError: If resolution fails, returns malformed
                records, or yields no usable Internet addresses.
        """
        try:
            records = socket.getaddrinfo(
                hostname,
                port,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
                proto=socket.IPPROTO_TCP,
            )
        except (OSError, ValueError) as error:
            raise _transport_error(
                DNS_RESOLUTION_FAILED,
                error,
                details={"hostname": hostname, "port": port},
            ) from None

        addresses: list[ResolvedAddress] = []
        try:
            for family, _socktype, _protocol, _canonname, sockaddr in records:
                address = _resolved_address_from_record(family, sockaddr)
                if address is not None:
                    addresses.append(address)
        except (TypeError, ValueError, HTTPSSecurityError) as error:
            raise _transport_error(
                DNS_RESOLUTION_FAILED,
                error,
                details={"hostname": hostname, "port": port},
            ) from None

        unique_addresses = tuple(dict.fromkeys(addresses))
        if not unique_addresses:
            raise HTTPSTransportError(
                DNS_NO_ADDRESSES,
                details={"hostname": hostname, "port": port},
            )
        return unique_addresses


def _resolve_and_validate(
    resolver: AddressResolver,
    hostname: str,
    port: int,
) -> tuple[ResolvedAddress, ...]:
    """Resolve a hostname once and validate its complete answer set."""
    try:
        addresses = tuple(resolver.resolve(hostname, port))
    except HTTPSSecurityError:
        raise
    except Exception as error:
        raise _transport_error(
            DNS_RESOLUTION_FAILED,
            error,
            details={"hostname": hostname, "port": port},
        ) from None
    if not addresses:
        raise HTTPSTransportError(DNS_NO_ADDRESSES)
    return validate_resolved_addresses(addresses)


def validate(
    url: str,
    *,
    resolver: AddressResolver | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> HTTPSRequestTarget:
    """Perform an SSRF preflight check for an HTTPS URL and its addresses.

    The URL is parsed and normalized first. Hostname targets are resolved and
    every answer is checked against the outbound address policy. IP literals
    are already checked by URL parsing and do not trigger DNS resolution.
    This function is a point-in-time preflight check; request execution still
    performs fresh DNS resolution and address validation immediately before
    selecting or opening a connection.

    Args:
        url: An absolute HTTPS URL.
        resolver: Optional resolver used for hostname validation. Injected
            resolvers are used even when they are falsey.
        allowed_hosts: Optional exact normalized host allowlist.

    Returns:
        The validated and normalized request target.

    Raises:
        HTTPSPolicyError: If URL parsing, host allowlisting, or address-policy
            checks fail.
        HTTPSTransportError: If hostname resolution fails or returns no
            addresses.
    """

    target = _validate_target(parse_https_url(url), _normalize_allowed_hosts(allowed_hosts))
    if target.ip_address is not None:
        return target

    active_resolver = resolver if resolver is not None else SystemAddressResolver()
    _resolve_and_validate(active_resolver, target.hostname, target.port)
    return target
