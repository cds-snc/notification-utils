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

from .errors import (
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
from .types import IPAddress, ResolvedAddress, _is_valid_port

_IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

# Known cloud metadata or platform endpoints. These receive the specific
# METADATA_ADDRESS error because reaching them can expose instance identity,
# temporary credentials, or other provider-controlled metadata.
_METADATA_NETWORKS: tuple[_IPNetwork, ...] = (
    # Alibaba Cloud instance metadata service.
    ipaddress.ip_network("100.100.100.200/32"),
    # Azure platform virtual IP used for metadata, health, and infrastructure services.
    ipaddress.ip_network("168.63.129.16/32"),
    # Cloud instance metadata services, including AWS, Azure, and GCP.
    ipaddress.ip_network("169.254.169.254/32"),
    # AWS ECS task metadata endpoint.
    ipaddress.ip_network("169.254.170.2/32"),
    # Cloud/platform metadata endpoint included in the provider denylist.
    ipaddress.ip_network("192.0.0.192/32"),
    # AWS EC2 instance metadata service over IPv6.
    ipaddress.ip_network("fd00:ec2::254/128"),
)

# General special-use and non-global ranges. These are blocked independently
# of metadata concerns because they are private, link-local, shared,
# documentation-only, protocol-reserved, or otherwise not safe public
# unicast destinations for caller-controlled requests.
_SPECIAL_USE_NETWORKS: tuple[_IPNetwork, ...] = (
    # Unspecified addresses; they do not identify a routable destination.
    ipaddress.ip_network("0.0.0.0/8"),
    # RFC 1918 private IPv4 space; it can identify internal services.
    ipaddress.ip_network("10.0.0.0/8"),
    # RFC 6598 shared carrier-grade NAT space; it is not globally routable.
    ipaddress.ip_network("100.64.0.0/10"),
    # IPv4 loopback; a request would target the local process or host.
    ipaddress.ip_network("127.0.0.0/8"),
    # IPv4 link-local space; metadata endpoints are listed separately above.
    ipaddress.ip_network("169.254.0.0/16"),
    # RFC 1918 private IPv4 space; it can identify internal services.
    ipaddress.ip_network("172.16.0.0/12"),
    # IETF protocol assignments; not ordinary public destinations.
    ipaddress.ip_network("192.0.0.0/24"),
    # RFC 5737 TEST-NET-1 documentation space.
    ipaddress.ip_network("192.0.2.0/24"),
    # Deprecated 6to4 relay anycast space; not a normal public endpoint.
    ipaddress.ip_network("192.88.99.0/24"),
    # Legacy 6to4 relay anycast address retained as an explicit special case.
    ipaddress.ip_network("192.88.99.2/32"),
    # RFC 1918 private IPv4 space; it can identify internal services.
    ipaddress.ip_network("192.168.0.0/16"),
    # RFC 2544 benchmarking space; it is reserved for test traffic.
    ipaddress.ip_network("198.18.0.0/15"),
    # RFC 5737 TEST-NET-2 documentation space.
    ipaddress.ip_network("198.51.100.0/24"),
    # RFC 5737 TEST-NET-3 documentation space.
    ipaddress.ip_network("203.0.113.0/24"),
    # IPv4 multicast space; it is not a single unicast destination.
    ipaddress.ip_network("224.0.0.0/4"),
    # Reserved IPv4 space for future use; it is not globally routable.
    ipaddress.ip_network("240.0.0.0/4"),
    # IPv6 unspecified address; it does not identify a destination.
    ipaddress.ip_network("::/128"),
    # IPv6 loopback; a request would target the local process or host.
    ipaddress.ip_network("::1/128"),
    # Well-known NAT64 prefix; it can represent an internal IPv4 destination.
    ipaddress.ip_network("64:ff9b::/96"),
    # IPv6 discard-only space; packets must not be delivered normally.
    ipaddress.ip_network("100::/64"),
    # IETF protocol assignments; not ordinary public destinations.
    ipaddress.ip_network("2001:1::/48"),
    # IPv6 benchmarking space; it is reserved for test traffic.
    ipaddress.ip_network("2001:2::/48"),
    # AS112 anycast/DNS infrastructure space; not a normal application endpoint.
    ipaddress.ip_network("2001:4:112::/48"),
    # ORCHID IPv6 identifiers; they are not globally routable destinations.
    ipaddress.ip_network("2001:10::/28"),
    # ORCHIDv2 IPv6 identifiers; they are not globally routable destinations.
    ipaddress.ip_network("2001:20::/28"),
    # RFC 3849 IPv6 documentation space.
    ipaddress.ip_network("2001:db8::/32"),
    # IPv6 documentation space for larger examples and documentation.
    ipaddress.ip_network("3fff::/20"),
    # IPv6 special-purpose/reserved space, not ordinary public unicast.
    ipaddress.ip_network("5f00::/16"),
    # Local-use NAT64 prefix; it can represent an internal IPv4 destination.
    ipaddress.ip_network("64:ff9b:1::/48"),
    # IPv6 discard-only space; packets must not be delivered normally.
    ipaddress.ip_network("100:0:0:1::/64"),
    # RFC 4193 unique-local IPv6 space; it can identify internal services.
    ipaddress.ip_network("fc00::/7"),
    # IPv6 link-local space; it is valid only on the local link.
    ipaddress.ip_network("fe80::/10"),
    # Deprecated IPv6 site-local space; it is not globally routable.
    ipaddress.ip_network("fec0::/10"),
    # IPv6 multicast space; it is not a single unicast destination.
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
    # Known provider endpoints are classified specifically before the broader
    # special-use/non-global checks below.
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
    """Validate one address against the outbound SSRF policy.

    Private, loopback, link-local, metadata, special-use, and otherwise
    non-global destinations are rejected before a caller-controlled request
    can connect to them.
    """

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
    """Validate every answer from one hostname resolution.

    The complete answer set is checked to prevent DNS-rebinding SSRF. A mix
    of safe and unsafe answers is rejected rather than reduced to the safe
    subset.
    """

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
