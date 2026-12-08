"""Errors and stable codes used by the safe HTTPS seams.

This module owns only the public failure vocabulary and redacted error
construction. Keeping it independent of policy, resolution, and transport
prevents lower-level seams from importing client orchestration or duplicating
error semantics.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Mapping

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


class HTTPSSecurityError(Exception):
    """Base class for all structured safe HTTPS failures.

    The stable fields let callers distinguish permanent policy refusals from
    retryable transport failures without parsing exception text.

    Attributes:
        code: Machine-readable error identifier.
        category: ``"policy"`` or ``"transport"``.
        retryable: Whether the failure may be retried safely.
        details: Immutable, redacted structured context for the failure.
    """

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

    def __str__(self) -> str:
        """Return the error code with its redacted structured context."""
        if not self.details:
            return self.code
        context = ", ".join(f"{key}={value!r}" for key, value in self.details.items())
        return f"{self.code} ({context})"


class HTTPSPolicyError(HTTPSSecurityError):
    """A permanent refusal caused by URL, host, address, or request policy.

    Policy errors always have ``category == "policy"`` and
    ``retryable is False``. The ``code`` and safe ``details`` fields identify
    which input or policy rule rejected the operation. In caller-controlled
    request flows, ``unsafe_address``, ``metadata_address``, and related
    codes identify SSRF policy refusals.
    """

    def __init__(self, code: str, *, details: Mapping[str, object] | None = None) -> None:
        super().__init__(code, category="policy", retryable=False, details=details)


class HTTPSTransportError(HTTPSSecurityError):
    """A DNS, connection, TLS, HTTP, or response transport failure.

    Transport errors have ``category == "transport"``. They are retryable by
    default except where the failure represents a confirmed certificate,
    peer-address, response-size, or redirect-policy violation.
    """

    def __init__(
        self,
        code: str,
        *,
        retryable: bool = True,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(code, category="transport", retryable=retryable, details=details)


def _policy_error(code: str, **details: object) -> HTTPSPolicyError:
    """Build a policy error with safe structured details."""
    return HTTPSPolicyError(code, details=details)


def _transport_error(
    code: str,
    error: BaseException,
    *,
    retryable: bool = True,
    details: Mapping[str, object] | None = None,
) -> HTTPSTransportError:
    """Build a redacted transport error from an underlying exception."""
    error_details: dict[str, object] = {"exception_type": type(error).__name__}
    if details:
        error_details.update(details)
    return HTTPSTransportError(code, retryable=retryable, details=error_details)
