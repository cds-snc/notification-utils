"""Hostname resolution and validation for safe HTTPS.

This module owns the resolver boundary: one hostname lookup, conversion to
numeric address records, and validation of the complete answer set. It does
not open sockets or perform HTTP work, so resolver behavior remains isolated
from connection and client orchestration.
"""

from __future__ import annotations

import itertools
import socket
import threading
import time
from typing import Iterable

import dns.exception
import dns.name
import dns.rdatatype
import dns.resolver

from .address import validate_resolved_addresses
from .errors import (
    DNS_NO_ADDRESSES,
    DNS_RESOLUTION_FAILED,
    HTTPSSecurityError,
    HTTPSTransportError,
    _transport_error,
)
from .policy import _normalize_allowed_hosts, _validate_target, _validate_timeout, parse_https_url
from .types import AddressResolver, HTTPSRequestTarget, ResolvedAddress

_DEFAULT_DNS_TIMEOUT_SECONDS = 2.0
_DEFAULT_DNS_LIFETIME_SECONDS = 5.0
_MAX_CACHED_DNS_RESOLVERS = 8
_STDLIB_DNS_RESOLVER_CLS = dns.resolver.Resolver
_configured_dns_resolvers: dict[tuple[object, float, float], dns.resolver.Resolver] = {}
_resolver_cache_lock = threading.Lock()


def _get_configured_dns_resolver(timeout: float, lifetime: float) -> dns.resolver.Resolver:
    """Build or reuse a stateless ``dnspython`` resolver for ``(timeout, lifetime)``."""
    resolver_cls = dns.resolver.Resolver
    cache_key = (resolver_cls, timeout, lifetime)
    if resolver_cls is _STDLIB_DNS_RESOLVER_CLS:
        with _resolver_cache_lock:
            cached = _configured_dns_resolvers.get(cache_key)
            if cached is not None:
                return cached

    configured = resolver_cls()
    configured.cache = None
    configured.search = []
    configured.use_search_by_default = False
    configured.timeout = timeout
    configured.lifetime = lifetime

    if resolver_cls is _STDLIB_DNS_RESOLVER_CLS:
        with _resolver_cache_lock:
            if len(_configured_dns_resolvers) < _MAX_CACHED_DNS_RESOLVERS:
                _configured_dns_resolvers.setdefault(cache_key, configured)
                return _configured_dns_resolvers[cache_key]
    return configured


def _parse_dns_query_name(hostname: str) -> dns.name.Name:
    """Convert an ASCII hostname into a root-anchored DNS query name."""
    if not isinstance(hostname, str) or not hostname or not hostname.isascii() or "\\" in hostname or "\x00" in hostname:
        raise ValueError("invalid DNS hostname")
    query_name = dns.name.from_text(hostname, dns.name.root)
    if query_name == dns.name.root:
        raise ValueError("invalid DNS hostname")
    return query_name


def _remaining_lifetime(deadline: float) -> float:
    """Return remaining seconds until ``deadline`` or raise ``LifetimeTimeout``."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise dns.resolver.LifetimeTimeout()
    return remaining


def _resolved_addresses_from_dns_answer(
    answer: Iterable[object],
    *,
    expected_family: int,
    port: int,
) -> list[ResolvedAddress]:
    """Convert one DNS RRset answer into unique numeric addresses."""
    addresses: list[ResolvedAddress] = []
    for record in answer:
        raw_address = getattr(record, "address", None)
        if not isinstance(raw_address, str):
            raise ValueError("invalid DNS resolver address")
        resolved = ResolvedAddress.from_ip(raw_address, port)
        if resolved.family != expected_family:
            raise ValueError("mismatched DNS resolver address family")
        addresses.append(resolved)
    return list(dict.fromkeys(addresses))


class DNSAddressResolver:
    """Resolve hostnames with bounded, uncached A and AAAA DNS lookups.

    This default resolver queries the system's configured recursive DNS
    servers through ``dnspython`` with search-domain expansion and in-process
    caching disabled, enforces both a per-attempt ``timeout`` and a shared
    wall-clock ``lifetime`` across ``A`` and ``AAAA`` queries, interleaves
    IPv4 and IPv6 answers, and maps malformed or failed lookups to structured
    transport errors.

    Callers that need platform ``socket.getaddrinfo`` resolution (such as
    ``/etc/hosts`` or custom NSS sources) can provide
    :class:`SystemAddressResolver` or another :class:`AddressResolver` to
    :func:`validate` or :class:`SafeHTTPSClient`.
    """

    def __init__(
        self,
        *,
        timeout: float = _DEFAULT_DNS_TIMEOUT_SECONDS,
        lifetime: float = _DEFAULT_DNS_LIFETIME_SECONDS,
    ) -> None:
        _validate_timeout(timeout)
        _validate_timeout(lifetime)
        self.timeout = float(timeout)
        self.lifetime = float(lifetime)
        self._dns_resolver: dns.resolver.Resolver | None = None

    def _get_dns_resolver(self) -> dns.resolver.Resolver:
        if self._dns_resolver is None:
            self._dns_resolver = _get_configured_dns_resolver(self.timeout, self.lifetime)
        return self._dns_resolver

    def resolve(self, hostname: str, port: int) -> tuple[ResolvedAddress, ...]:
        """Resolve ``hostname`` within ``lifetime`` and return unique addresses.

        Args:
            hostname: Hostname to resolve.
            port: Destination port copied into each returned address.

        Returns:
            Unique numeric IPv4 and IPv6 answers interleaved in order.

        Raises:
            HTTPSTransportError: If resolution times out, fails, returns
                malformed records, or yields no usable Internet addresses.
        """
        try:
            query_name = _parse_dns_query_name(hostname)
            dns_resolver = self._get_dns_resolver()
            deadline = time.monotonic() + self.lifetime
            ipv4_answer = dns_resolver.resolve(
                query_name,
                dns.rdatatype.A,
                raise_on_no_answer=False,
                lifetime=_remaining_lifetime(deadline),
                search=False,
            )
            ipv6_answer = dns_resolver.resolve(
                query_name,
                dns.rdatatype.AAAA,
                raise_on_no_answer=False,
                lifetime=_remaining_lifetime(deadline),
                search=False,
            )
        except dns.resolver.NoAnswer:
            raise HTTPSTransportError(
                DNS_NO_ADDRESSES,
                details={"hostname": hostname, "port": port},
            ) from None
        except (dns.exception.DNSException, OSError, TypeError, ValueError) as error:
            raise _transport_error(
                DNS_RESOLUTION_FAILED,
                error,
                details={"hostname": hostname, "port": port},
            ) from None

        try:
            ipv4_addresses = _resolved_addresses_from_dns_answer(
                ipv4_answer,
                expected_family=socket.AF_INET,
                port=port,
            )
            ipv6_addresses = _resolved_addresses_from_dns_answer(
                ipv6_answer,
                expected_family=socket.AF_INET6,
                port=port,
            )
        except (TypeError, ValueError, HTTPSSecurityError) as error:
            raise _transport_error(
                DNS_RESOLUTION_FAILED,
                error,
                details={"hostname": hostname, "port": port},
            ) from None

        unique_addresses = tuple(
            dict.fromkeys(
                address
                for pair in itertools.zip_longest(ipv4_addresses, ipv6_addresses)
                for address in pair
                if address is not None
            )
        )
        if not unique_addresses:
            raise HTTPSTransportError(
                DNS_NO_ADDRESSES,
                details={"hostname": hostname, "port": port},
            )
        return unique_addresses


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

    This implementation has no DNS timeout of its own; :class:`DNSAddressResolver`
    is used by default when no resolver is supplied. Callers that need platform
    ``socket.getaddrinfo`` resolution can pass :class:`SystemAddressResolver`
    explicitly to :func:`validate` or :class:`SafeHTTPSClient`.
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

    active_resolver = resolver if resolver is not None else DNSAddressResolver()
    _resolve_and_validate(active_resolver, target.hostname, target.port)
    return target
