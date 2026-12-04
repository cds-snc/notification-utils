"""Pure URL, target, and request-input policy for safe HTTPS.

This module answers questions that can be decided from caller-provided values
alone: URL syntax, normalized targets, headers, bodies, timeouts, allowlists,
and redirect options. It performs no DNS, socket, TLS, or HTTP I/O, keeping
policy decisions independently testable and reusable by the client seams.
"""

from __future__ import annotations

import ipaddress
import math
import re
from typing import Iterable, Mapping
from urllib.parse import urlsplit, urlunsplit

from .address import validate_address
from .errors import (
    AMBIGUOUS_ENCODING,
    FRAGMENT_NOT_ALLOWED,
    HOST_HEADER_NOT_ALLOWED,
    HOST_NOT_ALLOWED,
    INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS,
    INVALID_ALLOWED_HOSTS,
    INVALID_BODY,
    INVALID_FOLLOW_REDIRECTS,
    INVALID_HEADER,
    INVALID_HOST,
    INVALID_MAX_CONNECTION_ATTEMPTS,
    INVALID_MAX_REDIRECTS,
    INVALID_MAX_RESPONSE_BYTES,
    INVALID_METHOD,
    INVALID_PORT,
    INVALID_REDIRECT_POLICY,
    INVALID_REVALIDATE_DNS_ON_REUSE,
    INVALID_TIMEOUT,
    INVALID_URL,
    NON_ASCII_HOSTNAME,
    UNSUPPORTED_SCHEME,
    URL_TOO_LONG,
    USERINFO_NOT_ALLOWED,
    HTTPSPolicyError,
    _policy_error,
)
from .types import HTTPMethod, HTTPSRedirectPolicy, HTTPSRequestTarget, ResolvedAddress, _is_valid_port

_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HTTP_TOKEN = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_DEFAULT_HTTPS_PORT = 443
_MAX_HOSTNAME_LENGTH = 253
_MAX_URL_LENGTH = 8192
_DEFAULT_TIMEOUT_SECONDS = 10.0
_DEFAULT_MAX_RESPONSE_BYTES = 1024 * 1024
_DEFAULT_MAX_REDIRECTS = 5
_DEFAULT_MAX_CONNECTION_ATTEMPTS = 4
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_SENSITIVE_CROSS_ORIGIN_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
_BODY_FRAMING_HEADERS = frozenset({"content-length", "transfer-encoding"})


def _is_control_code(code: int) -> bool:
    """Return whether ``code`` is an HTTP control character."""
    return code < 0x20 or code == 0x7F


def _require_ascii(code: str, *components: str) -> None:
    """Reject any component containing non-ASCII characters."""
    if not all(component.isascii() for component in components):
        raise _policy_error(code)


def _is_valid_header_value(value: str) -> bool:
    """Return whether a header value meets the transport's ASCII policy."""
    return value.isascii() and not any(_is_control_code(ord(character)) and character != "\t" for character in value)


def _validate_percent_encoding(component: str) -> None:
    """Reject malformed or control-character percent escapes."""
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


def _validate_hostname(hostname: str, *, bracketed: bool) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Normalize and validate a hostname or IP literal."""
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
    """Parse an authority port and report whether it was explicit."""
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
    """Reject controls, whitespace, and backslashes before URL parsing."""
    if any(character.isspace() or _is_control_code(ord(character)) for character in url):
        raise _policy_error(AMBIGUOUS_ENCODING)
    if "\\" in url:
        raise _policy_error(AMBIGUOUS_ENCODING)


def _validate_url_length(length: int) -> None:
    """Enforce the maximum accepted URL length."""
    if length > _MAX_URL_LENGTH:
        raise _policy_error(URL_TOO_LONG, max_url_length=_MAX_URL_LENGTH, url_length=length)


def _normalize_allowed_hosts(allowed_hosts: Iterable[str] | None) -> frozenset[str]:
    """Normalize an exact hostname/IP allowlist."""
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
    """Validate request-target path, query, and percent encoding."""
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
) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Validate the URL components shared by raw and prebuilt targets."""
    _validate_url_characters(hostname + path + query)
    if require_ascii_hostname:
        _require_ascii(AMBIGUOUS_ENCODING, hostname)
    _require_ascii(AMBIGUOUS_ENCODING, path, query)
    _validate_target_path_and_query(path, query)
    return _validate_hostname(hostname, bracketed=bracketed_hostname)


def parse_https_url(url: str) -> HTTPSRequestTarget:
    """Parse and normalize an HTTPS URL for SSRF-safe request handling.

    This is the syntax and target stage of the SSRF boundary. It validates the
    scheme, authority, hostname, port, path, query, encoding, and literal
    address without resolving a hostname or opening a connection.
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


def _validate_target(
    target: HTTPSRequestTarget,
    allowed_hosts: frozenset[str] = frozenset(),
) -> HTTPSRequestTarget:
    """Revalidate a normalized target and apply optional host policy."""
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


def validate_target(
    target: HTTPSRequestTarget,
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> HTTPSRequestTarget:
    """Validate a prebuilt target without DNS or transport I/O.

    This is useful when an application retains a parsed target between an
    SSRF preflight step and request construction. It rechecks the structure,
    literal-address policy, and optional exact host allowlist.
    """

    return _validate_target(target, _normalize_allowed_hosts(allowed_hosts))


def _validate_timeout(timeout: float) -> None:
    """Require a finite positive request timeout."""
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise _policy_error(INVALID_TIMEOUT)


def _validate_max_response_bytes(max_response_bytes: int) -> None:
    """Require a positive integer response-body limit."""
    if not isinstance(max_response_bytes, int) or isinstance(max_response_bytes, bool) or max_response_bytes <= 0:
        raise _policy_error(INVALID_MAX_RESPONSE_BYTES)


def _validate_method(method: HTTPMethod | str) -> str:
    """Normalize an enum or HTTP method token to uppercase text."""
    if isinstance(method, HTTPMethod):
        return method.value
    if not isinstance(method, str) or not _HTTP_TOKEN.fullmatch(method):
        raise _policy_error(INVALID_METHOD)
    return method.upper()


def _validate_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """Validate caller headers and return a mutable normalized copy."""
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


def _normalize_body(body: bytes | bytearray | memoryview | str | None) -> bytes | None:
    """Convert supported request-body values to bytes."""
    if body is None:
        return None
    if isinstance(body, str):
        return body.encode("utf-8")
    if isinstance(body, (bytes, bytearray, memoryview)):
        return bytes(body)
    raise _policy_error(INVALID_BODY)


def _validate_follow_redirects(follow_redirects: bool) -> None:
    """Require a boolean redirect-following flag."""
    if not isinstance(follow_redirects, bool):
        raise _policy_error(INVALID_FOLLOW_REDIRECTS)


def _validate_max_redirects(max_redirects: int) -> None:
    """Require a non-negative redirect limit."""
    if not isinstance(max_redirects, int) or isinstance(max_redirects, bool) or max_redirects < 0:
        raise _policy_error(INVALID_MAX_REDIRECTS)


def _normalize_redirect_policy(
    redirect_policy: HTTPSRedirectPolicy | None,
) -> tuple[bool, int, bool]:
    """Validate and flatten redirect policy options for request execution."""
    if redirect_policy is None:
        redirect_policy = HTTPSRedirectPolicy()
    elif not isinstance(redirect_policy, HTTPSRedirectPolicy):
        raise _policy_error(INVALID_REDIRECT_POLICY)

    _validate_follow_redirects(redirect_policy.follow_redirects)
    _validate_max_redirects(redirect_policy.max_redirects)
    if not isinstance(redirect_policy.allow_cross_origin_redirects, bool):
        raise _policy_error(INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS)
    return (
        redirect_policy.follow_redirects,
        redirect_policy.max_redirects,
        redirect_policy.allow_cross_origin_redirects,
    )


def _validate_revalidate_dns_on_reuse(revalidate_dns_on_reuse: bool) -> None:
    """Require a boolean pooled-DNS revalidation flag."""
    if not isinstance(revalidate_dns_on_reuse, bool):
        raise _policy_error(INVALID_REVALIDATE_DNS_ON_REUSE)


def _validate_max_connection_attempts(max_connection_attempts: int) -> None:
    """Require at least one bounded connection attempt."""
    if not isinstance(max_connection_attempts, int) or isinstance(max_connection_attempts, bool) or max_connection_attempts < 1:
        raise _policy_error(INVALID_MAX_CONNECTION_ATTEMPTS)


def _absolute_url_for_target(target: HTTPSRequestTarget) -> str:
    """Render a normalized target as an absolute URL for redirect joining."""
    host = f"[{target.hostname}]" if isinstance(target.ip_address, ipaddress.IPv6Address) else target.hostname
    netloc = f"{host}:{target.port}" if target.explicit_port else host
    return urlunsplit((target.scheme, netloc, target.path, target.query, ""))


def _headers_with_host(headers: Mapping[str, str], host_header: str) -> dict[str, str]:
    """Copy headers and add the transport-owned Host header."""
    normalized_headers = dict(headers)
    normalized_headers["Host"] = host_header
    return normalized_headers


def _strip_cross_origin_sensitive_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Remove credentials that must not cross an origin boundary."""
    return {name: value for name, value in headers.items() if name.lower() not in _SENSITIVE_CROSS_ORIGIN_HEADERS}


def _strip_body_framing_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Remove framing headers when a redirect drops the request body."""
    return {name: value for name, value in headers.items() if name.lower() not in _BODY_FRAMING_HEADERS}


def _redirect_method_and_body(status_code: int, method: str, body: bytes | None) -> tuple[str, bytes | None]:
    """Apply the existing method/body rules for each redirect status."""
    if status_code == 303 and method != "HEAD":
        return "GET", None
    if status_code in {301, 302} and method == "POST":
        return "GET", None
    return method, body
