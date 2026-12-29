"""Secure, policy-enforced HTTPS requests for caller-controlled destinations.

This module is intended to protect caller-controlled outbound requests from
server-side request forgery (SSRF), including DNS-rebinding SSRF. A URL check
is not sufficient if the approved hostname is later handed to an HTTP client
that resolves it again: the second lookup may point at a private, loopback,
link-local, or cloud-metadata address. This transport preserves the validated
numeric address through the connection boundary instead.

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
:class:`DNSAddressResolver` and :class:`SocketAddressConnector` can be
replaced with implementations of :class:`AddressResolver` (including
:class:`SystemAddressResolver`) and :class:`AddressConnector`.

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

The implementation is intentionally staged behind this stable import boundary:
URL policy produces a normalized target, address policy validates resolver
answers, the connector opens a numeric socket, and the client performs the
HTTPS exchange. Consumers should import the supported API from this module;
the implementation modules are private.

The guarantee applies to requests made through this module only. It is not a
replacement for network egress controls and does not protect requests made
through ``requests``, ``urllib3``, proxy infrastructure, or other HTTP
clients.
"""

from __future__ import annotations

from ._safe_https.address import validate_address, validate_resolved_addresses
from ._safe_https.client import SafeHTTPSClient
from ._safe_https.connector import SocketAddressConnector
from ._safe_https.errors import (
    AMBIGUOUS_ENCODING,
    CONNECTION_FAILED,
    CONNECTION_TIMEOUT,
    CROSS_ORIGIN_REDIRECT,
    DNS_NO_ADDRESSES,
    DNS_RESOLUTION_FAILED,
    FRAGMENT_NOT_ALLOWED,
    HOST_HEADER_NOT_ALLOWED,
    HOST_NOT_ALLOWED,
    HTTP_IO_FAILED,
    HTTP_PROTOCOL_FAILED,
    HTTP_TIMEOUT,
    INSECURE_TLS_CONTEXT,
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
    INVALID_RESOLVED_ADDRESS,
    INVALID_REVALIDATE_DNS_ON_REUSE,
    INVALID_TIMEOUT,
    INVALID_URL,
    IPV4_MAPPED_IPV6,
    METADATA_ADDRESS,
    MIXED_DNS_ANSWERS,
    NO_ADDRESSES,
    NON_ASCII_HOSTNAME,
    PEER_ADDRESS_MISMATCH,
    REDIRECT_LIMIT_EXCEEDED,
    REDIRECT_LOCATION_INVALID,
    REDIRECT_LOOP,
    RESPONSE_TOO_LARGE,
    TLS_CERTIFICATE_FAILED,
    TLS_FAILED,
    UNSAFE_ADDRESS,
    UNSUPPORTED_SCHEME,
    URL_TOO_LONG,
    USERINFO_NOT_ALLOWED,
    HTTPSPolicyError,
    HTTPSSecurityError,
    HTTPSTransportError,
)
from ._safe_https.policy import parse_https_url, validate_target
from ._safe_https.resolver import DNSAddressResolver, SystemAddressResolver, validate
from ._safe_https.types import (
    AddressConnector,
    AddressResolver,
    HTTPMethod,
    HTTPSRedirectPolicy,
    HTTPSRequestTarget,
    HTTPSResponse,
    ResolvedAddress,
)

__all__ = [
    "AMBIGUOUS_ENCODING",
    "AddressConnector",
    "AddressResolver",
    "DNSAddressResolver",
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
