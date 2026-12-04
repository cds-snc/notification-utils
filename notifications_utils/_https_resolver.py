"""Hostname resolution and validation for safe HTTPS."""

from __future__ import annotations

import socket
from typing import Iterable

from ._https_address import validate_resolved_addresses
from ._https_errors import (
    DNS_NO_ADDRESSES,
    DNS_RESOLUTION_FAILED,
    HTTPSSecurityError,
    HTTPSTransportError,
    _transport_error,
)
from ._https_policy import _normalize_allowed_hosts, _validate_target, parse_https_url
from ._https_types import AddressResolver, HTTPSRequestTarget, ResolvedAddress


def _resolved_address_from_record(family: int, sockaddr: object) -> ResolvedAddress | None:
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
    """Resolve hostnames with uncached A and AAAA lookups."""

    def resolve(self, hostname: str, port: int) -> tuple[ResolvedAddress, ...]:
        try:
            records = socket.getaddrinfo(
                hostname,
                port,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
                proto=socket.IPPROTO_TCP,
            )
        except (OSError, ValueError) as error:
            raise _transport_error(DNS_RESOLUTION_FAILED, error) from None

        addresses: list[ResolvedAddress] = []
        try:
            for family, _socktype, _protocol, _canonname, sockaddr in records:
                address = _resolved_address_from_record(family, sockaddr)
                if address is not None:
                    addresses.append(address)
        except (TypeError, ValueError, HTTPSSecurityError) as error:
            raise _transport_error(DNS_RESOLUTION_FAILED, error) from None

        unique_addresses = tuple(dict.fromkeys(addresses))
        if not unique_addresses:
            raise HTTPSTransportError(DNS_NO_ADDRESSES)
        return unique_addresses


def _resolve_and_validate(
    resolver: AddressResolver,
    hostname: str,
    port: int,
) -> tuple[ResolvedAddress, ...]:
    try:
        addresses = tuple(resolver.resolve(hostname, port))
    except HTTPSSecurityError:
        raise
    except Exception as error:
        raise _transport_error(DNS_RESOLUTION_FAILED, error) from None
    if not addresses:
        raise HTTPSTransportError(DNS_NO_ADDRESSES)
    return validate_resolved_addresses(addresses)


def validate(
    url: str,
    *,
    resolver: AddressResolver | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> HTTPSRequestTarget:
    """Validate an HTTPS URL and its current resolved addresses."""

    target = _validate_target(parse_https_url(url), _normalize_allowed_hosts(allowed_hosts))
    if target.ip_address is not None:
        return target

    active_resolver = resolver if resolver is not None else SystemAddressResolver()
    _resolve_and_validate(active_resolver, target.hostname, target.port)
    return target
