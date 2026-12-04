"""Numeric address construction and outbound address policy.

This module owns the address-level safety boundary after URL policy and before
resolution or connection. It validates complete resolver answer sets so the
connector can receive only numeric candidates that have already passed the
same centralized policy.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Callable, Iterable

from ._https_errors import (
    INVALID_PORT,
    INVALID_RESOLVED_ADDRESS,
    IPV4_MAPPED_IPV6,
    METADATA_ADDRESS,
    MIXED_DNS_ANSWERS,
    NO_ADDRESSES,
    UNSAFE_ADDRESS,
    HTTPSPolicyError,
    _policy_error,
)
from ._https_types import IPAddress, ResolvedAddress, _is_valid_port

_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_METADATA_NETWORKS: tuple[_IPNetwork, ...] = (
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("168.63.129.16/32"),
    ipaddress.ip_network("169.254.169.254/32"),
    ipaddress.ip_network("169.254.170.2/32"),
    ipaddress.ip_network("192.0.0.192/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)
_SPECIAL_USE_NETWORKS: tuple[_IPNetwork, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("192.88.99.2/32"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001:1::/48"),
    ipaddress.ip_network("2001:2::/48"),
    ipaddress.ip_network("2001:4:112::/48"),
    ipaddress.ip_network("2001:10::/28"),
    ipaddress.ip_network("2001:20::/28"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("3fff::/20"),
    ipaddress.ip_network("5f00::/16"),
    ipaddress.ip_network("64:ff9b:1::/48"),
    ipaddress.ip_network("100:0:0:1::/64"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fec0::/10"),
    ipaddress.ip_network("ff00::/8"),
)

_UNSUPPORTED_FAMILY = "unsupported_family"
_FAMILY_MISMATCH = "family_mismatch"
_SCOPED_ADDRESS = "scoped_address"
_SPECIAL_USE_ADDRESS = "special_use"
_MULTICAST_ADDRESS = "multicast"
_LOOPBACK_ADDRESS = "loopback"
_LINK_LOCAL_ADDRESS = "link_local"
_UNSPECIFIED_ADDRESS = "unspecified"
_RESERVED_ADDRESS = "reserved"
_PRIVATE_ADDRESS = "private"
_MALFORMED_RECORD_REASONS = frozenset({_UNSUPPORTED_FAMILY, _FAMILY_MISMATCH, INVALID_PORT})


def _in_any_network(address: IPAddress, networks: Iterable[_IPNetwork]) -> bool:
    """Return whether an address belongs to a same-family policy network."""
    return any(address in network for network in networks if address.version == network.version)


_ADDRESS_REASON_CHECKS: tuple[tuple[str, Callable[[ResolvedAddress], bool]], ...] = (
    (
        IPV4_MAPPED_IPV6,
        lambda candidate: isinstance(candidate.address, ipaddress.IPv6Address) and candidate.address.ipv4_mapped is not None,
    ),
    (
        _SCOPED_ADDRESS,
        lambda candidate: isinstance(candidate.address, ipaddress.IPv6Address) and bool(candidate.scope_id),
    ),
    (
        METADATA_ADDRESS,
        lambda candidate: _in_any_network(candidate.address, _METADATA_NETWORKS),
    ),
    (
        _SPECIAL_USE_ADDRESS,
        lambda candidate: _in_any_network(candidate.address, _SPECIAL_USE_NETWORKS),
    ),
    (_MULTICAST_ADDRESS, lambda candidate: candidate.address.is_multicast),
    (_LOOPBACK_ADDRESS, lambda candidate: candidate.address.is_loopback),
    (_LINK_LOCAL_ADDRESS, lambda candidate: candidate.address.is_link_local),
    (_UNSPECIFIED_ADDRESS, lambda candidate: candidate.address.is_unspecified),
    (_RESERVED_ADDRESS, lambda candidate: candidate.address.is_reserved),
    (_PRIVATE_ADDRESS, lambda candidate: candidate.address.is_private),
)


def _address_reason(address: ResolvedAddress) -> str | None:
    """Return the first policy or record-integrity reason for an address."""
    expected_type: type[IPAddress]
    if address.family == socket.AF_INET:
        expected_type = ipaddress.IPv4Address
    elif address.family == socket.AF_INET6:
        expected_type = ipaddress.IPv6Address
    else:
        return _UNSUPPORTED_FAMILY
    if not isinstance(address.address, expected_type):
        return _FAMILY_MISMATCH
    if not _is_valid_port(address.port):
        return INVALID_PORT
    for reason, check in _ADDRESS_REASON_CHECKS:
        if check(address):
            return reason
    if not address.address.is_global:
        return UNSAFE_ADDRESS
    return None


def validate_address(address: ResolvedAddress) -> ResolvedAddress:
    """Validate one resolved address against the outbound HTTPS policy."""

    if not isinstance(address, ResolvedAddress):
        raise _policy_error(INVALID_RESOLVED_ADDRESS)
    reason = _address_reason(address)
    if reason is None:
        return address
    if reason in _MALFORMED_RECORD_REASONS:
        raise _policy_error(INVALID_RESOLVED_ADDRESS, reason=reason)
    if reason in {IPV4_MAPPED_IPV6, METADATA_ADDRESS}:
        raise _policy_error(reason, address=str(address.address))
    raise _policy_error(UNSAFE_ADDRESS, address=str(address.address), reason=reason)


def validate_resolved_addresses(addresses: Iterable[ResolvedAddress]) -> tuple[ResolvedAddress, ...]:
    """Validate all answers from one hostname resolution."""

    resolved_addresses = tuple(addresses)
    if not resolved_addresses:
        raise _policy_error(NO_ADDRESSES)

    unique_addresses: list[ResolvedAddress] = []
    seen_addresses: set[ResolvedAddress] = set()
    for address in resolved_addresses:
        if not isinstance(address, ResolvedAddress):
            raise _policy_error(INVALID_RESOLVED_ADDRESS)
        if address not in seen_addresses:
            seen_addresses.add(address)
            unique_addresses.append(address)

    safe_addresses: list[ResolvedAddress] = []
    unsafe_errors: list[HTTPSPolicyError] = []
    for address in unique_addresses:
        try:
            safe_addresses.append(validate_address(address))
        except HTTPSPolicyError as error:
            unsafe_errors.append(error)

    if safe_addresses and unsafe_errors:
        raise _policy_error(
            MIXED_DNS_ANSWERS,
            answer_count=len(unique_addresses),
            unsafe_answer_count=len(unsafe_errors),
        )
    if unsafe_errors:
        raise unsafe_errors[0]
    return tuple(safe_addresses)
