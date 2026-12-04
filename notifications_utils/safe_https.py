"""Secure, policy-enforced HTTPS requests for caller-controlled destinations.

The public functional API consists of :func:`parse_https_url`,
:func:`validate`, :func:`validate_target`, :func:`validate_address`, and
:func:`validate_resolved_addresses`. Use ``parse_https_url`` to validate and
normalize an HTTPS URL without resolving hostnames; IP literals are still
checked against address policy. Use ``validate`` for point-in-time preflight
checks that parse and normalize the URL, resolve hostname targets, and
validate every current resolver answer without opening a socket or making an
HTTP request. Use ``validate_target`` to re-check a prebuilt
:class:`HTTPSRequestTarget` without DNS or transport I/O. Use the address
validation functions when resolving or inspecting numeric socket addresses
independently of a request.

For a complete HTTPS exchange, construct :class:`SafeHTTPSClient` and call
``request`` (or convenience methods like ``get`` and ``post``) with either the
original URL or an :class:`HTTPSRequestTarget`. Request methods may be provided
as strings or :class:`HTTPMethod` values. Redirect behavior can be configured
with scalar arguments or :class:`HTTPSRedirectPolicy`. The client resolves
hostnames before opening a connection, validates every resolved address, and
either reuses an idle connection pinned to its original validated address or
connects directly to a validated numeric address before verifying TLS. By
default, pooled connections are reused without a fresh DNS lookup; set
``revalidate_dns_on_reuse=True`` when each request must revalidate the current
resolver answers. It returns an :class:`HTTPSResponse`. The default
:class:`SystemAddressResolver` and :class:`SocketAddressConnector` can be
replaced with implementations of :class:`AddressResolver` and
:class:`AddressConnector` for tests.

Redirects are disabled by default and 3xx responses are returned unchanged.
Set ``redirect_policy=HTTPSRedirectPolicy(follow_redirects=True)`` to enable
bounded redirect handling for ``301``, ``302``, ``303``, ``307``, and ``308``
responses. Relative and absolute ``Location`` values are supported. Each
redirect hop is parsed as a fresh HTTPS target and policy-validated. A new
connection is resolved, address-validated, connected, and TLS-validated; a
matching pooled connection may be reused without a new DNS lookup. Redirect
loops and excessive redirect chains are rejected. Cross-origin redirects are
blocked by default and require explicit opt-in; when allowed, sensitive
headers are stripped before the cross-origin hop.

Policy violations raise :class:`HTTPSPolicyError`; DNS, connection, TLS, and
HTTP failures raise :class:`HTTPSTransportError`. Both expose a stable
``code``, ``category``, ``retryable`` flag, and safe structured ``details``.
The exported names, including error-code constants and public classes, are
listed in ``__all__``.
"""

from __future__ import annotations

import http.client
import ipaddress
import math
import re
import socket
import ssl
import time
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Callable, Iterable, Mapping, Protocol, TypeAlias
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi

IPAddress: TypeAlias = ipaddress.IPv4Address | ipaddress.IPv6Address
_IPNetwork: TypeAlias = ipaddress.IPv4Network | ipaddress.IPv6Network
SocketAddress: TypeAlias = tuple[str, int] | tuple[str, int, int, int]

INVALID_URL = "invalid_url"
UNSUPPORTED_SCHEME = "unsupported_scheme"
USERINFO_NOT_ALLOWED = "userinfo_not_allowed"
FRAGMENT_NOT_ALLOWED = "fragment_not_allowed"
AMBIGUOUS_ENCODING = "ambiguous_encoding"
INVALID_HOST = "invalid_host"
NON_ASCII_HOSTNAME = "non_ascii_hostname"
INVALID_PORT = "invalid_port"
INVALID_RESOLVED_ADDRESS = "invalid_resolved_address"
NO_ADDRESSES = "no_addresses"
UNSAFE_ADDRESS = "unsafe_address"
METADATA_ADDRESS = "metadata_address"
IPV4_MAPPED_IPV6 = "ipv4_mapped_ipv6"
MIXED_DNS_ANSWERS = "mixed_dns_answers"
DNS_RESOLUTION_FAILED = "dns_resolution_failed"
DNS_NO_ADDRESSES = "dns_no_addresses"
CONNECTION_FAILED = "connection_failed"
CONNECTION_TIMEOUT = "connection_timeout"
TLS_CERTIFICATE_FAILED = "tls_certificate_failed"
TLS_FAILED = "tls_failed"
HTTP_IO_FAILED = "http_io_failed"
HTTP_TIMEOUT = "http_timeout"
HTTP_PROTOCOL_FAILED = "http_protocol_failed"
RESPONSE_TOO_LARGE = "response_too_large"
INVALID_METHOD = "invalid_method"
INVALID_HEADER = "invalid_header"
HOST_HEADER_NOT_ALLOWED = "host_header_not_allowed"
INVALID_BODY = "invalid_body"
INVALID_TIMEOUT = "invalid_timeout"
INVALID_MAX_RESPONSE_BYTES = "invalid_max_response_bytes"
INVALID_FOLLOW_REDIRECTS = "invalid_follow_redirects"
INVALID_MAX_REDIRECTS = "invalid_max_redirects"
INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS = "invalid_allow_cross_origin_redirects"
INVALID_REDIRECT_POLICY = "invalid_redirect_policy"
INVALID_REVALIDATE_DNS_ON_REUSE = "invalid_revalidate_dns_on_reuse"
INVALID_MAX_CONNECTION_ATTEMPTS = "invalid_max_connection_attempts"
URL_TOO_LONG = "url_too_long"
INVALID_ALLOWED_HOSTS = "invalid_allowed_hosts"
HOST_NOT_ALLOWED = "host_not_allowed"
INSECURE_TLS_CONTEXT = "insecure_tls_context"
PEER_ADDRESS_MISMATCH = "peer_address_mismatch"
REDIRECT_LIMIT_EXCEEDED = "redirect_limit_exceeded"
REDIRECT_LOOP = "redirect_loop"
REDIRECT_LOCATION_INVALID = "redirect_location_invalid"
CROSS_ORIGIN_REDIRECT = "cross_origin_redirect"

_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HTTP_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_DEFAULT_HTTPS_PORT = 443
_MIN_PORT = 1
_MAX_PORT = 65535
_MAX_HOSTNAME_LENGTH = 253
_MAX_URL_LENGTH = 8192
_DEFAULT_TIMEOUT_SECONDS = 10.0
_DEFAULT_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_MAX_REDIRECTS = 5
_DEFAULT_MAX_CONNECTION_ATTEMPTS = 4
_MAX_IDLE_CONNECTIONS = 8
_IDLE_CONNECTION_TIMEOUT_SECONDS = 30.0
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_SENSITIVE_CROSS_ORIGIN_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
_BODY_FRAMING_HEADERS = frozenset({"content-length", "transfer-encoding"})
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
_INVALID_CONNECTED_PEER_REASON = "invalid_connected_peer"
_MALFORMED_RECORD_REASONS = frozenset({_UNSUPPORTED_FAMILY, _FAMILY_MISMATCH, INVALID_PORT})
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


def _is_valid_port(port: object) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and _MIN_PORT <= port <= _MAX_PORT


class HTTPSSecurityError(Exception):
    """Base class for HTTPS policy and transport failures."""

    def __init__(
        self,
        code: str,
        *,
        category: str,
        retryable: bool,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.code = code
        self.category = category
        self.retryable = retryable
        self.details = MappingProxyType(dict(details or {}))
        super().__init__(code)


class HTTPSPolicyError(HTTPSSecurityError):
    """A permanent HTTPS policy violation."""

    def __init__(self, code: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(code, category="policy", retryable=False, details=details)


class HTTPSTransportError(HTTPSSecurityError):
    """A network, TLS, or HTTP transport failure."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = True,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(code, category="transport", retryable=retryable, details=details)


@dataclass(frozen=True, slots=True)
class ResolvedAddress:
    """An address returned by an address resolver."""

    family: int
    address: IPAddress
    port: int
    scope_id: int = 0

    @classmethod
    def from_ip(cls, address: str | IPAddress, port: int = _DEFAULT_HTTPS_PORT, scope_id: int = 0) -> ResolvedAddress:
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
    max_redirects: int = _DEFAULT_MAX_REDIRECTS
    allow_cross_origin_redirects: bool = False


class AddressResolver(Protocol):
    """Resolve a hostname to numeric socket addresses."""

    def resolve(self, hostname: str, port: int) -> Iterable[ResolvedAddress]: ...


class AddressConnector(Protocol):
    """Connect to a previously validated numeric address."""

    def connect(self, address: ResolvedAddress, timeout: float) -> socket.socket: ...


def _policy_error(code: str, **details: object) -> HTTPSPolicyError:
    return HTTPSPolicyError(code, details=details)


def _transport_error(code: str, error: BaseException, *, retryable: bool = True) -> HTTPSTransportError:
    return HTTPSTransportError(code, retryable=retryable, details={"exception_type": type(error).__name__})


def _connection_error(error: OSError) -> HTTPSTransportError:
    code = CONNECTION_TIMEOUT if isinstance(error, (socket.timeout, TimeoutError)) else CONNECTION_FAILED
    return _transport_error(code, error)


def _is_control_code(code: int) -> bool:
    return code < 0x20 or code == 0x7F


def _require_ascii(code: str, *components: str) -> None:
    if not all(component.isascii() for component in components):
        raise _policy_error(code)


def _is_valid_header_value(value: str) -> bool:
    return value.isascii() and not any(_is_control_code(ord(character)) and character != "\t" for character in value)


def _validate_percent_encoding(component: str) -> None:
    index = 0
    while index < len(component):
        if component[index] != "%":
            index += 1
            continue

        if index + 2 >= len(component) or component[index + 1] not in _HEX_DIGITS or component[index + 2] not in _HEX_DIGITS:
            raise _policy_error(AMBIGUOUS_ENCODING)

        if _is_control_code(int(component[index + 1 : index + 3], 16)):
            raise _policy_error(AMBIGUOUS_ENCODING)
        index += 3


def _validate_hostname(hostname: str, *, bracketed: bool) -> IPAddress | None:
    _require_ascii(NON_ASCII_HOSTNAME, hostname)

    if not hostname or len(hostname) > _MAX_HOSTNAME_LENGTH or hostname.endswith("."):
        raise _policy_error(INVALID_HOST)

    try:
        ip_address = ipaddress.ip_address(hostname)
    except ValueError:
        ip_address = None

    if ip_address is not None:
        if isinstance(ip_address, ipaddress.IPv6Address) and not bracketed:
            raise _policy_error(INVALID_HOST)
        return ip_address

    if ":" in hostname or (hostname.count(".") == 3 and all(part.isdigit() for part in hostname.split("."))):
        raise _policy_error(INVALID_HOST)

    labels = hostname.lower().split(".")
    if any(not _HOST_LABEL.fullmatch(label) for label in labels) or all(label.isdigit() for label in labels):
        raise _policy_error(INVALID_HOST)
    return None


def _parse_port(netloc: str) -> tuple[int, bool]:
    if netloc.startswith("["):
        closing_bracket = netloc.find("]")
        if closing_bracket == -1:
            raise _policy_error(INVALID_HOST)
        suffix = netloc[closing_bracket + 1 :]
        if not suffix:
            return _DEFAULT_HTTPS_PORT, False
        if not suffix.startswith(":"):
            raise _policy_error(INVALID_PORT)
        port_text = suffix[1:]
    else:
        if netloc.count(":") > 1:
            raise _policy_error(INVALID_HOST)
        if ":" not in netloc:
            return _DEFAULT_HTTPS_PORT, False
        port_text = netloc.rsplit(":", 1)[1]

    if not port_text or not port_text.isascii() or not port_text.isdigit():
        raise _policy_error(INVALID_PORT)

    port = int(port_text)
    if not _is_valid_port(port):
        raise _policy_error(INVALID_PORT)
    return port, True


def _validate_url_characters(url: str) -> None:
    if any(character.isspace() or _is_control_code(ord(character)) for character in url):
        raise _policy_error(AMBIGUOUS_ENCODING)
    if "\\" in url:
        raise _policy_error(AMBIGUOUS_ENCODING)


def _validate_url_length(length: int) -> None:
    if length > _MAX_URL_LENGTH:
        raise _policy_error(URL_TOO_LONG, max_url_length=_MAX_URL_LENGTH, url_length=length)


def _normalize_allowed_hosts(allowed_hosts: Iterable[str] | None) -> frozenset[str]:
    if allowed_hosts is None:
        return frozenset()
    if isinstance(allowed_hosts, str):
        raise _policy_error(INVALID_ALLOWED_HOSTS)
    try:
        hosts = tuple(allowed_hosts)
    except TypeError:
        raise _policy_error(INVALID_ALLOWED_HOSTS) from None
    if not hosts:
        raise _policy_error(INVALID_ALLOWED_HOSTS)

    normalized_hosts: set[str] = set()
    for host in hosts:
        if not isinstance(host, str) or not host:
            raise _policy_error(INVALID_ALLOWED_HOSTS)
        try:
            parsed_address = _validate_hostname(host, bracketed=":" in host)
        except HTTPSPolicyError:
            raise _policy_error(INVALID_ALLOWED_HOSTS) from None
        normalized_hosts.add(str(parsed_address) if parsed_address is not None else host.lower())
    return frozenset(normalized_hosts)


def _validate_target_path_and_query(path: str, query: str) -> None:
    if not path.startswith("/") or "?" in path or "#" in path or "#" in query:
        raise _policy_error(INVALID_URL)
    _validate_percent_encoding(path)
    _validate_percent_encoding(query)


def _validate_target_components(
    hostname: str,
    path: str,
    query: str,
    *,
    bracketed_hostname: bool,
    require_ascii_hostname: bool,
) -> IPAddress | None:
    _validate_url_characters(hostname + path + query)
    if require_ascii_hostname:
        _require_ascii(AMBIGUOUS_ENCODING, hostname)
    _require_ascii(AMBIGUOUS_ENCODING, path, query)
    _validate_target_path_and_query(path, query)
    return _validate_hostname(hostname, bracketed=bracketed_hostname)


def parse_https_url(url: str) -> HTTPSRequestTarget:
    """Parse and normalize an HTTPS URL without performing DNS resolution.

    The returned target contains the normalized hostname, port, path, query,
    and host-header values used by :class:`SafeHTTPSClient`. Only HTTPS URLs
    with an ASCII hostname, no userinfo or fragment, and unambiguous URL
    encoding are accepted. IP-literal hosts are also checked against the
    global-address policy.

    Args:
        url: An absolute HTTPS URL.

    Returns:
        The validated and normalized request target.

    Raises:
        HTTPSPolicyError: If the URL is malformed or violates HTTPS policy.
    """

    if not isinstance(url, str) or not url:
        raise _policy_error(INVALID_URL)
    _validate_url_length(len(url))
    _validate_url_characters(url)

    try:
        parsed = urlsplit(url)
    except ValueError:
        raise _policy_error(INVALID_URL) from None

    if parsed.scheme.lower() != "https":
        raise _policy_error(UNSUPPORTED_SCHEME)
    if not parsed.netloc:
        raise _policy_error(INVALID_URL)
    if "#" in url:
        raise _policy_error(FRAGMENT_NOT_ALLOWED)
    if "@" in parsed.netloc:
        raise _policy_error(USERINFO_NOT_ALLOWED)
    if "%" in parsed.netloc:
        raise _policy_error(AMBIGUOUS_ENCODING)

    try:
        hostname = parsed.hostname
    except ValueError:
        raise _policy_error(INVALID_HOST) from None
    if hostname is None:
        raise _policy_error(INVALID_HOST)

    port, explicit_port = _parse_port(parsed.netloc)
    path = parsed.path or "/"
    ip_address = _validate_target_components(
        hostname,
        path,
        parsed.query,
        bracketed_hostname=parsed.netloc.startswith("["),
        require_ascii_hostname=False,
    )

    target = HTTPSRequestTarget(
        hostname=hostname.lower(),
        port=port,
        path=path,
        query=parsed.query,
        explicit_port=explicit_port,
        ip_address=ip_address,
    )
    if ip_address is not None:
        validate_address(ResolvedAddress.from_ip(ip_address, port))
    return target


def validate(
    url: str,
    *,
    resolver: AddressResolver | None = None,
    allowed_hosts: Iterable[str] | None = None,
) -> HTTPSRequestTarget:
    """Validate an HTTPS URL and its current resolved addresses.

    The URL is parsed and normalized first. Hostname targets are resolved and
    every answer is checked against the outbound address policy. IP literals
    are already checked by URL parsing and do not trigger DNS resolution.
    This function is a point-in-time preflight check; request execution still
    performs fresh DNS resolution and address validation immediately before
    selecting or opening a connection.

    Args:
        url: An absolute HTTPS URL.
        resolver: Optional resolver used for hostname validation.
        allowed_hosts: Optional exact normalized host allowlist.

    Returns:
        The validated and normalized request target.

    Raises:
        HTTPSPolicyError: If URL parsing or address-policy checks fail.
        HTTPSTransportError: If hostname resolution fails.
    """

    target = _validate_target(parse_https_url(url), _normalize_allowed_hosts(allowed_hosts))
    if target.ip_address is not None:
        return target

    active_resolver = resolver if resolver is not None else SystemAddressResolver()
    _resolve_and_validate(active_resolver, target.hostname, target.port)
    return target


def validate_target(
    target: HTTPSRequestTarget,
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> HTTPSRequestTarget:
    """Validate a prebuilt HTTPS request target against URL and host policy.

    This is the target-object equivalent of :func:`validate` and applies the
    same structural checks, IP-literal address policy, and optional exact host
    allowlist without performing DNS resolution or network I/O.

    Args:
        target: The request target to validate.
        allowed_hosts: Optional exact normalized host allowlist.

    Returns:
        The validated target.

    Raises:
        HTTPSPolicyError: If the target is malformed or violates policy.
    """

    return _validate_target(target, _normalize_allowed_hosts(allowed_hosts))


def _in_any_network(address: IPAddress, networks: Iterable[_IPNetwork]) -> bool:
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
    """Validate one resolved address against the outbound HTTPS policy.

    Globally routable, non-special IPv4 and IPv6 addresses are returned
    unchanged. Private, metadata, loopback, link-local, reserved, multicast,
    unspecified, mapped, scoped, and otherwise non-global addresses are
    rejected.

    Args:
        address: The numeric address and port to validate.

    Returns:
        The same address object when it is safe to use.

    Raises:
        HTTPSPolicyError: If the record is malformed or the address is not
            permitted by the policy.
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
    """Validate all answers from one hostname resolution.

    Every answer must be a valid, globally routable address. Duplicate answers
    are removed while preserving first-seen order. A mixture of safe and unsafe
    answers is rejected rather than reduced to the safe subset, so callers
    cannot accidentally bypass DNS rebinding or mixed-answer policy.

    Args:
        addresses: The complete set of numeric resolver answers.

    Returns:
        All validated addresses, preserving their input order.

    Raises:
        HTTPSPolicyError: If there are no answers, an answer is malformed, or
            any answer violates the address policy.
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
        except (TypeError, ValueError, HTTPSPolicyError) as error:
            raise _transport_error(DNS_RESOLUTION_FAILED, error) from None

        unique_addresses = tuple(dict.fromkeys(addresses))
        if not unique_addresses:
            raise HTTPSTransportError(DNS_NO_ADDRESSES)
        return unique_addresses


def _invalid_connected_peer_error() -> HTTPSTransportError:
    return HTTPSTransportError(
        HTTP_IO_FAILED,
        retryable=False,
        details={"reason": _INVALID_CONNECTED_PEER_REASON},
    )


def _parse_connected_peer(peer: object) -> tuple[IPAddress, int]:
    if not isinstance(peer, tuple) or len(peer) < 2 or not isinstance(peer[0], str) or not _is_valid_port(peer[1]):
        raise _invalid_connected_peer_error()
    try:
        peer_address = ipaddress.ip_address(peer[0])
    except ValueError:
        raise _invalid_connected_peer_error() from None
    return peer_address, peer[1]


class SocketAddressConnector:
    """Open a TCP socket to a validated numeric address without proxy handling."""

    def connect(self, address: ResolvedAddress, timeout: float) -> socket.socket:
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
    context = ssl.create_default_context(cafile=certifi.where())
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _validate_ssl_context(context: object) -> None:
    if not isinstance(context, ssl.SSLContext):
        return
    if (
        context.minimum_version < ssl.TLSVersion.TLSv1_2
        or context.verify_mode != ssl.CERT_REQUIRED
        or not context.check_hostname
    ):
        raise _policy_error(INSECURE_TLS_CONTEXT)


def _validate_timeout(timeout: float) -> None:
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise _policy_error(INVALID_TIMEOUT)


def _validate_max_response_bytes(max_response_bytes: int) -> None:
    if not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool) or max_response_bytes <= 0:
        raise _policy_error(INVALID_MAX_RESPONSE_BYTES)


def _validate_follow_redirects(follow_redirects: bool) -> None:
    if not isinstance(follow_redirects, bool):
        raise _policy_error(INVALID_FOLLOW_REDIRECTS)


def _validate_max_redirects(max_redirects: int) -> None:
    if not isinstance(max_redirects, int) or isinstance(max_redirects, bool) or max_redirects < 0:
        raise _policy_error(INVALID_MAX_REDIRECTS)


def _validate_allow_cross_origin_redirects(allow_cross_origin_redirects: bool) -> None:
    if not isinstance(allow_cross_origin_redirects, bool):
        raise _policy_error(INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS)


def _normalize_redirect_policy(
    redirect_policy: HTTPSRedirectPolicy | None,
) -> tuple[bool, int, bool]:
    if redirect_policy is None:
        redirect_policy = HTTPSRedirectPolicy()
    elif not isinstance(redirect_policy, HTTPSRedirectPolicy):
        raise _policy_error(INVALID_REDIRECT_POLICY)

    _validate_follow_redirects(redirect_policy.follow_redirects)
    _validate_max_redirects(redirect_policy.max_redirects)
    _validate_allow_cross_origin_redirects(redirect_policy.allow_cross_origin_redirects)
    return (
        redirect_policy.follow_redirects,
        redirect_policy.max_redirects,
        redirect_policy.allow_cross_origin_redirects,
    )


def _validate_revalidate_dns_on_reuse(revalidate_dns_on_reuse: bool) -> None:
    if not isinstance(revalidate_dns_on_reuse, bool):
        raise _policy_error(INVALID_REVALIDATE_DNS_ON_REUSE)


def _validate_max_connection_attempts(max_connection_attempts: int) -> None:
    if not isinstance(max_connection_attempts, int) or isinstance(max_connection_attempts, bool) or max_connection_attempts < 1:
        raise _policy_error(INVALID_MAX_CONNECTION_ATTEMPTS)


def _response_too_large(max_response_bytes: int) -> HTTPSTransportError:
    return HTTPSTransportError(RESPONSE_TOO_LARGE, retryable=False, details={"max_response_bytes": max_response_bytes})


def _read_limited_body(response: http.client.HTTPResponse, max_response_bytes: int) -> bytes:
    if response.length is not None and response.length > max_response_bytes:
        raise _response_too_large(max_response_bytes)
    body = response.read(max_response_bytes + 1)
    if len(body) > max_response_bytes:
        raise _response_too_large(max_response_bytes)
    return body


def _validate_method(method: HTTPMethod | str) -> str:
    if isinstance(method, HTTPMethod):
        return method.value
    if not isinstance(method, str) or not _HTTP_TOKEN.fullmatch(method):
        raise _policy_error(INVALID_METHOD)
    return method.upper()


def _validate_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    header_items: tuple[tuple[str, str], ...]
    if headers is None:
        header_items = ()
    else:
        try:
            header_items = tuple(headers.items())
        except (AttributeError, TypeError):
            raise _policy_error(INVALID_HEADER) from None

    normalized_headers: dict[str, str] = {}
    lower_names: set[str] = set()
    for name, value in header_items:
        if not isinstance(name, str) or not isinstance(value, str) or not _HTTP_TOKEN.fullmatch(name):
            raise _policy_error(INVALID_HEADER)
        if not _is_valid_header_value(value):
            raise _policy_error(INVALID_HEADER)
        if name.lower() == "host":
            raise _policy_error(HOST_HEADER_NOT_ALLOWED)
        lower_name = name.lower()
        if lower_name in lower_names:
            raise _policy_error(INVALID_HEADER)
        lower_names.add(lower_name)
        normalized_headers[name] = value
    return normalized_headers


def _headers_with_host(headers: Mapping[str, str], host_header: str) -> dict[str, str]:
    normalized_headers = dict(headers)
    normalized_headers["Host"] = host_header
    return normalized_headers


def _strip_cross_origin_sensitive_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in headers.items() if name.lower() not in _SENSITIVE_CROSS_ORIGIN_HEADERS}


def _strip_body_framing_headers(headers: Mapping[str, str]) -> dict[str, str]:
    return {name: value for name, value in headers.items() if name.lower() not in _BODY_FRAMING_HEADERS}


def _origin_for_target(target: HTTPSRequestTarget) -> tuple[str, str, int]:
    return (target.scheme, target.hostname, target.port)


def _origin_to_string(origin: tuple[str, str, int]) -> str:
    scheme, hostname, port = origin
    return f"{scheme}://{hostname}:{port}"


def _absolute_url_for_target(target: HTTPSRequestTarget) -> str:
    host = f"[{target.hostname}]" if isinstance(target.ip_address, ipaddress.IPv6Address) else target.hostname
    netloc = f"{host}:{target.port}" if target.explicit_port else host
    return urlunsplit((target.scheme, netloc, target.path, target.query, ""))


def _redirect_key(target: HTTPSRequestTarget) -> tuple[str, str, int, str, str]:
    return (target.scheme, target.hostname, target.port, target.path, target.query)


def _redirect_location(headers: tuple[tuple[str, str], ...]) -> str | None:
    redirect_locations = [value.strip() for name, value in headers if name.lower() == "location"]
    if not redirect_locations:
        return None

    unique_locations = set(redirect_locations)
    if len(unique_locations) > 1:
        raise HTTPSTransportError(
            REDIRECT_LOCATION_INVALID,
            retryable=False,
            details={"reason": "conflicting_location_headers"},
        )

    location = redirect_locations[0]
    return location if location else None


def _redirect_target(current_target: HTTPSRequestTarget, location: str) -> HTTPSRequestTarget:
    return parse_https_url(urljoin(_absolute_url_for_target(current_target), location))


def _redirect_method_and_body(status_code: int, method: str, body: bytes | None) -> tuple[str, bytes | None]:
    if status_code == 303 and method != "HEAD":
        return "GET", None
    if status_code in {301, 302} and method == "POST":
        return "GET", None
    return method, body


def _normalize_body(body: bytes | bytearray | memoryview | str | None) -> bytes | None:
    if body is None:
        return None
    if isinstance(body, str):
        return body.encode("utf-8")
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    raise _policy_error(INVALID_BODY)


def _validate_target(
    target: HTTPSRequestTarget,
    allowed_hosts: frozenset[str] = frozenset(),
) -> HTTPSRequestTarget:
    if not isinstance(target, HTTPSRequestTarget):
        raise _policy_error(INVALID_URL)
    if not isinstance(target.hostname, str) or not isinstance(target.path, str) or not isinstance(target.query, str):
        raise _policy_error(INVALID_URL)
    if not isinstance(target.explicit_port, bool) or not isinstance(target.port, int) or isinstance(target.port, bool):
        raise _policy_error(INVALID_URL)
    if not _is_valid_port(target.port):
        raise _policy_error(INVALID_PORT)
    if target.port != _DEFAULT_HTTPS_PORT and not target.explicit_port:
        raise _policy_error(INVALID_URL)
    _validate_url_length(len(_absolute_url_for_target(target)))
    hostname_ip_address = _validate_target_components(
        target.hostname,
        target.path,
        target.query,
        bracketed_hostname=":" in target.hostname,
        require_ascii_hostname=True,
    )
    if hostname_ip_address != target.ip_address:
        raise _policy_error(INVALID_HOST)
    normalized_hostname = str(hostname_ip_address) if hostname_ip_address is not None else target.hostname.lower()
    if allowed_hosts and normalized_hostname not in allowed_hosts:
        raise _policy_error(HOST_NOT_ALLOWED, hostname=normalized_hostname)
    if target.ip_address is not None:
        validate_address(ResolvedAddress.from_ip(target.ip_address, target.port))
    return target


@dataclass(frozen=True, slots=True)
class _PreparedRequest:
    """A fully validated request, ready to be sent over a connected socket."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float
    max_response_bytes: int


@dataclass(frozen=True, slots=True)
class _RequestOptions:
    """Validated options shared by every request in a redirect chain."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    timeout: float
    max_response_bytes: int
    follow_redirects: bool
    max_redirects: int
    allow_cross_origin_redirects: bool


@dataclass(frozen=True, slots=True)
class _RedirectRequest:
    """Validated request state for the next redirect hop."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None


@dataclass(slots=True)
class _RedirectState:
    """Mutable redirect-loop state for request execution."""

    method: str
    target: HTTPSRequestTarget
    headers: Mapping[str, str]
    body: bytes | None
    redirects_followed: int = 0


@dataclass(slots=True)
class _PooledConnection:
    """An idle HTTP connection bound to one validated endpoint and origin."""

    origin: tuple[str, str, int]
    address: ResolvedAddress
    connection: http.client.HTTPConnection
    last_used: float


class _ConnectionPool:
    """Manage idle HTTP connections without owning request policy."""

    def __init__(self) -> None:
        self._idle_connections: dict[tuple[str, str, int], list[_PooledConnection]] = {}

    def acquire(
        self,
        target: HTTPSRequestTarget,
        addresses: tuple[ResolvedAddress, ...] | None,
        timeout: float,
    ) -> _PooledConnection | None:
        self._expire_idle_connections()
        origin = _origin_for_target(target)
        pooled_connections = self._idle_connections.get(origin)
        if not pooled_connections:
            return None

        validated_addresses = set(addresses) if addresses is not None else None
        while pooled_connections:
            pooled_connection = pooled_connections.pop()
            if pooled_connection.connection.sock is None or (
                validated_addresses is not None and pooled_connection.address not in validated_addresses
            ):
                pooled_connection.connection.close()
                continue
            pooled_connection.last_used = time.monotonic()
            pooled_connection.connection.timeout = timeout
            if isinstance(pooled_connection.connection.sock, socket.socket):
                pooled_connection.connection.sock.settimeout(timeout)
            if not pooled_connections:
                self._idle_connections.pop(origin, None)
            return pooled_connection

        self._idle_connections.pop(origin, None)
        return None

    def release(self, pooled_connection: _PooledConnection) -> None:
        if pooled_connection.connection.sock is None:
            pooled_connection.connection.close()
            return

        pooled_connection.last_used = time.monotonic()
        self._idle_connections.setdefault(pooled_connection.origin, []).append(pooled_connection)
        self._evict_excess_connections()

    def close(self) -> None:
        idle_connections = tuple(connection for connections in self._idle_connections.values() for connection in connections)
        self._idle_connections.clear()
        for pooled_connection in idle_connections:
            pooled_connection.connection.close()

    def _expire_idle_connections(self) -> None:
        cutoff = time.monotonic() - _IDLE_CONNECTION_TIMEOUT_SECONDS
        for origin, pooled_connections in tuple(self._idle_connections.items()):
            retained_connections: list[_PooledConnection] = []
            for pooled_connection in pooled_connections:
                if pooled_connection.last_used <= cutoff or pooled_connection.connection.sock is None:
                    pooled_connection.connection.close()
                else:
                    retained_connections.append(pooled_connection)
            if retained_connections:
                self._idle_connections[origin] = retained_connections
            else:
                self._idle_connections.pop(origin, None)

    def _evict_excess_connections(self) -> None:
        idle_connections = [connection for connections in self._idle_connections.values() for connection in connections]
        excess_count = len(idle_connections) - _MAX_IDLE_CONNECTIONS
        if excess_count <= 0:
            return

        for pooled_connection in sorted(idle_connections, key=lambda connection: connection.last_used)[:excess_count]:
            connections = self._idle_connections[pooled_connection.origin]
            connections.remove(pooled_connection)
            if not connections:
                self._idle_connections.pop(pooled_connection.origin)
            pooled_connection.connection.close()


class SafeHTTPSClient:
    """Send HTTPS requests to DNS-pinned, globally routable targets."""

    def __init__(
        self,
        resolver: AddressResolver | None = None,
        connector: AddressConnector | None = None,
        ssl_context: ssl.SSLContext | None = None,
        *,
        revalidate_dns_on_reuse: bool = False,
        max_connection_attempts: int = _DEFAULT_MAX_CONNECTION_ATTEMPTS,
        allowed_hosts: Iterable[str] | None = None,
    ) -> None:
        _validate_revalidate_dns_on_reuse(revalidate_dns_on_reuse)
        _validate_max_connection_attempts(max_connection_attempts)
        self.resolver = resolver if resolver is not None else SystemAddressResolver()
        self.connector = connector if connector is not None else SocketAddressConnector()
        self.ssl_context = _default_ssl_context() if ssl_context is None else ssl_context
        self.revalidate_dns_on_reuse = revalidate_dns_on_reuse
        self.max_connection_attempts = max_connection_attempts
        self.allowed_hosts = _normalize_allowed_hosts(allowed_hosts)
        _validate_ssl_context(self.ssl_context)
        self._connection_pool = _ConnectionPool()

    def request(
        self,
        method: HTTPMethod | str,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        """Send one validated HTTPS request and fully read its response.

        A string target is parsed with :func:`parse_https_url`; an existing
        :class:`HTTPSRequestTarget` is validated again before network access.
        The response body is bounded by ``max_response_bytes``. Redirects are
        configured with ``redirect_policy`` and are disabled by default.
        When enabled, redirects are followed only for ``301``, ``302``,
        ``303``, ``307``, and ``308`` with bounded hop count and loop
        detection. Relative ``Location`` values are resolved against the
        current request URL.

        For redirect methods:

        - ``307`` and ``308`` preserve method and body.
        - ``303`` preserves ``HEAD`` and converts every other method to
          ``GET`` with no body.
        - ``301`` and ``302`` convert ``POST`` to ``GET`` with no body,
          preserve ``GET`` and ``HEAD``, and otherwise preserve method/body.

        Every followed hop performs fresh parsing and policy validation. A new
        connection performs DNS resolution, address validation, and TLS
        hostname/certificate verification. With the default
        ``revalidate_dns_on_reuse=False``, a matching idle connection is reused
        without a fresh DNS lookup. Set it to ``True`` to require current
        resolver answers before pooled reuse. Cross-origin redirects are blocked
        unless ``redirect_policy.allow_cross_origin_redirects=True``.
        When a cross-origin redirect is allowed, ``Authorization``,
        ``Proxy-Authorization``, and ``Cookie`` headers are stripped before
        the redirected request.

        Args:
            method: An HTTP method token, such as ``"GET"`` or ``"POST"``,
                or a :class:`HTTPMethod` enum value.
            target: An HTTPS URL or parsed request target.
            headers: Optional ASCII request headers. ``Host`` is managed by
                the client and cannot be supplied.
            body: Optional UTF-8 string or bytes-like request body.
            timeout: Positive socket and HTTP timeout in seconds.
            max_response_bytes: Positive upper bound for the response body.
            redirect_policy: Optional redirect policy object. When omitted,
                redirects remain disabled with default limits.

        Returns:
            The status, headers, and fully read response body.

        Raises:
            HTTPSPolicyError: If inputs, targets, or redirect policies violate
                HTTPS policy.
            HTTPSTransportError: If DNS, connection, TLS, HTTP I/O, or
                redirect exchange handling fails.
        """
        options = self._prepare_request(
            method,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )
        return self._request_with_redirects(options)

    def get(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.GET,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def post(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.POST,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def put(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.PUT,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def patch(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.PATCH,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def delete(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | bytearray | memoryview | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.DELETE,
            target,
            headers=headers,
            body=body,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def head(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.HEAD,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def options(
        self,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = _DEFAULT_MAX_RESPONSE_BYTES,
        redirect_policy: HTTPSRedirectPolicy | None = None,
    ) -> HTTPSResponse:
        return self.request(
            HTTPMethod.OPTIONS,
            target,
            headers=headers,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            redirect_policy=redirect_policy,
        )

    def _prepare_request(
        self,
        method: HTTPMethod | str,
        target: str | HTTPSRequestTarget,
        *,
        headers: Mapping[str, str] | None,
        body: bytes | bytearray | memoryview | str | None,
        timeout: float,
        max_response_bytes: int,
        redirect_policy: HTTPSRedirectPolicy | None,
    ) -> _RequestOptions:
        normalized_method = _validate_method(method)
        _validate_timeout(timeout)
        _validate_max_response_bytes(max_response_bytes)
        normalized_follow_redirects, normalized_max_redirects, normalized_allow_cross_origin_redirects = _normalize_redirect_policy(
            redirect_policy,
        )

        normalized_target = _validate_target(
            parse_https_url(target) if isinstance(target, str) else target,
            self.allowed_hosts,
        )
        return _RequestOptions(
            method=normalized_method,
            target=normalized_target,
            headers=_validate_headers(headers),
            body=_normalize_body(body),
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            follow_redirects=normalized_follow_redirects,
            max_redirects=normalized_max_redirects,
            allow_cross_origin_redirects=normalized_allow_cross_origin_redirects,
        )

    def _request_with_redirects(self, options: _RequestOptions) -> HTTPSResponse:
        state = _RedirectState(
            method=options.method,
            target=options.target,
            headers=options.headers,
            body=options.body,
        )
        visited_redirects = {_redirect_key(state.target)}

        while True:
            prepared = _PreparedRequest(
                method=state.method,
                target=state.target,
                headers=_headers_with_host(state.headers, state.target.host_header),
                body=state.body,
                timeout=options.timeout,
                max_response_bytes=options.max_response_bytes,
            )
            response = self._request_once(prepared)
            if not options.follow_redirects or response.status_code not in _REDIRECT_STATUS_CODES:
                return response

            redirect_request = self._prepare_redirect_request(
                current_method=state.method,
                current_target=state.target,
                current_headers=state.headers,
                current_body=state.body,
                response=response,
                redirects_followed=state.redirects_followed,
                max_redirects=options.max_redirects,
                visited_redirects=visited_redirects,
                allow_cross_origin_redirects=options.allow_cross_origin_redirects,
            )
            if redirect_request is None:
                return response

            state.method = redirect_request.method
            state.target = redirect_request.target
            state.headers = redirect_request.headers
            state.body = redirect_request.body
            state.redirects_followed += 1

    def _prepare_redirect_request(
        self,
        *,
        current_method: str,
        current_target: HTTPSRequestTarget,
        current_headers: Mapping[str, str],
        current_body: bytes | None,
        response: HTTPSResponse,
        redirects_followed: int,
        max_redirects: int,
        visited_redirects: set[tuple[str, str, int, str, str]],
        allow_cross_origin_redirects: bool,
    ) -> _RedirectRequest | None:
        location = _redirect_location(response.headers)
        if location is None:
            return None

        if redirects_followed >= max_redirects:
            raise HTTPSTransportError(
                REDIRECT_LIMIT_EXCEEDED,
                retryable=False,
                details={"max_redirects": max_redirects},
            )

        next_target = _validate_target(_redirect_target(current_target, location), self.allowed_hosts)
        next_headers = current_headers
        current_origin = _origin_for_target(current_target)
        next_origin = _origin_for_target(next_target)
        if current_origin != next_origin:
            if not allow_cross_origin_redirects:
                raise _policy_error(
                    CROSS_ORIGIN_REDIRECT,
                    source_origin=_origin_to_string(current_origin),
                    redirect_origin=_origin_to_string(next_origin),
                )
            next_headers = _strip_cross_origin_sensitive_headers(next_headers)

        next_redirect_key = _redirect_key(next_target)
        if next_redirect_key in visited_redirects:
            raise HTTPSTransportError(
                REDIRECT_LOOP,
                retryable=False,
                details={"reason": "redirect_target_revisited"},
            )
        visited_redirects.add(next_redirect_key)

        next_method, next_body = _redirect_method_and_body(response.status_code, current_method, current_body)
        if current_body is not None and next_body is None:
            next_headers = _strip_body_framing_headers(next_headers)
        return _RedirectRequest(next_method, next_target, next_headers, next_body)

    def close(self) -> None:
        """Close all idle connections owned by this client."""

        self._connection_pool.close()

    def __enter__(self) -> SafeHTTPSClient:
        return self

    def __exit__(self, _exc_type: object, _exc_value: object, _traceback: object) -> None:
        self.close()

    def _request_once(self, request: _PreparedRequest) -> HTTPSResponse:
        addresses: tuple[ResolvedAddress, ...] | None = None
        if self.revalidate_dns_on_reuse:
            addresses = self._resolve(request.target)
        pooled_connection = self._connection_pool.acquire(request.target, addresses, request.timeout)
        if pooled_connection is None:
            if addresses is None:
                addresses = self._resolve(request.target)
            pooled_connection = self._open_connection(request.target, addresses, request.timeout)
        return self._request_over_connection(pooled_connection, request)

    def _open_connection(
        self,
        target: HTTPSRequestTarget,
        addresses: Iterable[ResolvedAddress],
        timeout: float,
    ) -> _PooledConnection:
        address, raw_socket = self._connect(addresses, timeout)
        tls_socket = self._wrap_tls(raw_socket, target.hostname)
        connection = http.client.HTTPConnection(target.hostname, target.port, timeout=timeout)
        connection.sock = tls_socket
        return _PooledConnection(
            origin=_origin_for_target(target),
            address=address,
            connection=connection,
            last_used=time.monotonic(),
        )

    def _connect(self, addresses: Iterable[ResolvedAddress], timeout: float) -> tuple[ResolvedAddress, socket.socket]:
        last_connection_error: HTTPSTransportError | None = None
        attempted_addresses = tuple(addresses)[: self.max_connection_attempts]
        for address in attempted_addresses:
            try:
                return address, self.connector.connect(address, timeout)
            except HTTPSTransportError as error:
                if error.code not in {CONNECTION_FAILED, CONNECTION_TIMEOUT}:
                    raise
                last_connection_error = error
            except OSError as error:
                last_connection_error = _connection_error(error)

        if last_connection_error is not None:
            raise last_connection_error
        raise HTTPSTransportError(CONNECTION_FAILED)

    def _resolve(self, target: HTTPSRequestTarget) -> tuple[ResolvedAddress, ...]:
        if target.ip_address is not None:
            return (validate_address(ResolvedAddress.from_ip(target.ip_address, target.port)),)
        return _resolve_and_validate(self.resolver, target.hostname, target.port)

    def _wrap_tls(self, raw_socket: socket.socket, hostname: str) -> ssl.SSLSocket:
        try:
            return self.ssl_context.wrap_socket(raw_socket, server_hostname=hostname)
        except ssl.CertificateError as error:
            raw_socket.close()
            raise _transport_error(TLS_CERTIFICATE_FAILED, error, retryable=False) from None
        except OSError as error:
            raw_socket.close()
            raise _transport_error(TLS_FAILED, error) from None

    def _request_over_connection(self, pooled_connection: _PooledConnection, request: _PreparedRequest) -> HTTPSResponse:
        target = request.target
        connection = pooled_connection.connection
        reusable = False
        try:
            connection.request(
                request.method,
                target.request_target,
                body=request.body,
                headers=dict(request.headers),
                encode_chunked=False,
            )
            response = connection.getresponse()
            response_body = _read_limited_body(response, request.max_response_bytes)
            response_headers: tuple[tuple[str, str], ...] = tuple((name, value) for name, value in response.getheaders())
            reusable = not getattr(response, "will_close", True) and connection.sock is not None
            return HTTPSResponse(response.status, response.reason, response_headers, response_body)
        except (socket.timeout, TimeoutError) as error:
            raise _transport_error(HTTP_TIMEOUT, error) from None
        except http.client.HTTPException as error:
            raise _transport_error(HTTP_PROTOCOL_FAILED, error) from None
        except OSError as error:
            raise _transport_error(HTTP_IO_FAILED, error) from None
        finally:
            if reusable:
                self._connection_pool.release(pooled_connection)
            else:
                connection.close()


__all__ = [
    "AMBIGUOUS_ENCODING",
    "AddressConnector",
    "AddressResolver",
    "HTTPMethod",
    "HTTPSPolicyError",
    "HTTPSRedirectPolicy",
    "HTTPSResponse",
    "HTTPSSecurityError",
    "HTTPSRequestTarget",
    "HTTPSTransportError",
    "CONNECTION_FAILED",
    "CONNECTION_TIMEOUT",
    "DNS_NO_ADDRESSES",
    "DNS_RESOLUTION_FAILED",
    "FRAGMENT_NOT_ALLOWED",
    "HOST_HEADER_NOT_ALLOWED",
    "HOST_NOT_ALLOWED",
    "HTTP_IO_FAILED",
    "HTTP_PROTOCOL_FAILED",
    "HTTP_TIMEOUT",
    "INVALID_BODY",
    "INVALID_HOST",
    "INVALID_HEADER",
    "INSECURE_TLS_CONTEXT",
    "INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS",
    "INVALID_ALLOWED_HOSTS",
    "INVALID_FOLLOW_REDIRECTS",
    "INVALID_MAX_CONNECTION_ATTEMPTS",
    "INVALID_MAX_REDIRECTS",
    "INVALID_MAX_RESPONSE_BYTES",
    "INVALID_REDIRECT_POLICY",
    "INVALID_METHOD",
    "INVALID_PORT",
    "INVALID_RESOLVED_ADDRESS",
    "INVALID_REVALIDATE_DNS_ON_REUSE",
    "INVALID_TIMEOUT",
    "INVALID_URL",
    "IPV4_MAPPED_IPV6",
    "METADATA_ADDRESS",
    "MIXED_DNS_ANSWERS",
    "NO_ADDRESSES",
    "NON_ASCII_HOSTNAME",
    "PEER_ADDRESS_MISMATCH",
    "CROSS_ORIGIN_REDIRECT",
    "REDIRECT_LIMIT_EXCEEDED",
    "REDIRECT_LOCATION_INVALID",
    "REDIRECT_LOOP",
    "RESPONSE_TOO_LARGE",
    "ResolvedAddress",
    "SafeHTTPSClient",
    "SocketAddressConnector",
    "SystemAddressResolver",
    "TLS_CERTIFICATE_FAILED",
    "TLS_FAILED",
    "UNSAFE_ADDRESS",
    "UNSUPPORTED_SCHEME",
    "USERINFO_NOT_ALLOWED",
    "URL_TOO_LONG",
    "parse_https_url",
    "validate_address",
    "validate",
    "validate_target",
    "validate_resolved_addresses",
]
