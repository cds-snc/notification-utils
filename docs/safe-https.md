# Safe HTTPS

The safe HTTPS API in `notifications-utils` is framework-neutral and is intended for caller-controlled outbound HTTPS requests, including user-configured callbacks. The released API is available in version `54.3.0`.

## SSRF protection

This module is intended to protect caller-controlled HTTPS requests from
server-side request forgery (SSRF), including DNS-rebinding attacks.

A vulnerable pattern is:

```text
validate URL -> resolve and approve an address -> give the original hostname to another HTTP client
```

The final client call can resolve the hostname again. If the DNS answer changes
between those steps, the request may reach a private service, loopback
address, link-local service, or cloud metadata endpoint instead of the address
that was validated.

`safe_https` keeps the security decision at the connection boundary:

```text
URL policy -> DNS resolution -> complete address validation -> numeric connection -> TLS/HTTP
```

The client validates every resolver answer, connects directly to a validated
numeric address, and still verifies TLS against the original hostname for SNI
and certificate validation. Redirect targets repeat the same policy checks.

The complete-request protection applies to requests made through
`SafeHTTPSClient`, which validates and connects to the approved numeric
address. The lower-level `parse_https_url`, `validate`, `validate_target`,
`validate_address`, and `validate_resolved_addresses` functions are preflight
or building-block helpers; they do not bind a later request made through
another HTTP client to the address they inspected. A caller that validates
with `validate()` and then passes the original hostname to `requests` can
still be vulnerable to DNS rebinding.

This is not a replacement for network egress controls and does not protect
requests made through `requests`, `urllib3`, proxy infrastructure, or other
HTTP clients. The repository has other `requests`-based integrations; they are
outside this module's SSRF guarantee.

## Public API

Import the shared policy and transport directly from `notifications_utils.safe_https`:

```python
from notifications_utils.safe_https import (
    HTTPMethod,
    HTTPSRedirectPolicy,
    SafeHTTPSClient,
    parse_https_url,
    validate,
)

target = parse_https_url(endpoint_url)
preflight = validate(endpoint_url)
response = SafeHTTPSClient(
    revalidate_dns_on_reuse=False,
    max_connection_attempts=4,
).request(
    HTTPMethod.POST,
    target,
    headers={"Content-Type": "application/json"},
    body=payload,
    timeout=10.0,
)

# Redirects are opt-in and bounded.
redirected = SafeHTTPSClient().request(
    "GET",
    "https://third-party.example/start",
    redirect_policy=HTTPSRedirectPolicy(
        follow_redirects=True,
        max_redirects=5,
    ),
)

# Method-specific helpers are also available.
created = SafeHTTPSClient().post(
    target,
    headers={"Content-Type": "application/json"},
    body=payload,
)

# Redirect policy can be grouped into one object.
response = SafeHTTPSClient().get(
    "https://third-party.example/start",
    redirect_policy=HTTPSRedirectPolicy(
        follow_redirects=True,
        max_redirects=5,
        allow_cross_origin_redirects=False,
    ),
)
```

The main entry points are:

- `parse_https_url(url) -> HTTPSRequestTarget`: pure HTTPS parsing and target normalization.
- `validate(url, resolver=None, allowed_hosts=None) -> HTTPSRequestTarget`: the same preflight validation with an optional exact host allowlist.
- `validate_target(target, allowed_hosts=None) -> HTTPSRequestTarget`: policy-check an existing `HTTPSRequestTarget` object.
- `validate_address(address)` and `validate_resolved_addresses(addresses)`: pure address policy checks.
- `HTTPMethod`: optional helper enum for common request methods (`GET`, `POST`, `PUT`, `PATCH`, etc.).
- `HTTPSRedirectPolicy`: optional helper dataclass for redirect settings.
- `SafeHTTPSClient(...).request(method, target, headers, body, timeout, max_response_bytes, redirect_policy) -> HTTPSResponse`: one safe HTTPS exchange with optional bounded redirects. `method` accepts either an `HTTPMethod` value or a valid method token string.
- `SafeHTTPSClient.get/post/put/patch/delete/head/options(...)`: convenience wrappers around `request`.
- `SafeHTTPSClient.close()`: close the client's idle keep-alive connections; the client also supports context-manager cleanup.
- `HTTPSResponse`: status code, reason, response headers, and fully read, size-bounded response body.
- `AddressResolver` and `AddressConnector`: injectable resolver and numeric-socket seams for custom resolution or tests.
- `DNSAddressResolver` and `SocketAddressConnector`: default production implementations (`DNSAddressResolver` enforces bounded, uncached `A`/`AAAA` lookups with `timeout=2.0`s per attempt and `lifetime=5.0`s total wall time, without search-domain expansion).
- `SystemAddressResolver`: alternative `socket.getaddrinfo`-based `AddressResolver` retained for callers that explicitly want platform stub resolution (note that `socket.getaddrinfo` has no application-level DNS timeout).
- `HTTPSPolicyError` and `HTTPSTransportError`: structured failure types.

Internally, the implementation follows the same stages as the public API:
target policy produces a normalized target, address policy validates resolver
answers, the connector opens a numeric socket, and the client performs the
HTTPS exchange. Those stages are private implementation details; consumers
should continue importing the supported API from `notifications_utils.safe_https`.

Preflight validation example:

```python
from notifications_utils.safe_https import validate

target = validate("https://callback.example/hook")
```

The package does not depend on Flask, WTForms, Flask-Babel, request globals, application models, payload schemas, retry counts, or suspension policy.

## Policy

URLs that need safety, including callback destinations, must use HTTPS and have strict ASCII DNS labels or IPv4/IPv6 literals. The parser rejects unsupported schemes, userinfo, fragments, malformed ports, controls, backslashes, malformed percent encoding, encoded authority text, zone-scoped IPv6, invalid hosts, and non-ASCII hostnames. Unicode/IDNA hostnames are intentionally outside this API.

For hostnames, the transport performs a fresh uncached A/AAAA resolution before opening each new connection. Every answer must be globally routable. Private, loopback, link-local, deprecated site-local (`fec0::/10`), metadata, reserved, multicast, unspecified, documentation, shared, and other non-global addresses are rejected. IPv4-mapped IPv6 answers are rejected. Duplicate resolver answers are removed while preserving first-seen order. A mixture of safe and unsafe answers is rejected as `mixed_dns_answers`; the safe subset is never selected.

Numeric literals receive the same address policy and do not trigger a second hostname lookup.

`validate(url)` performs a point-in-time preflight check. It parses and
normalizes the URL, resolves hostname targets, and validates every returned
address without opening a TCP connection, performing TLS, making an HTTP
request, or following redirects. A later `SafeHTTPSClient.request` call still
performs fresh DNS resolution and address validation when it needs to open a
new connection. With `revalidate_dns_on_reuse=True`, it also performs that
validation before reusing a pooled connection.

An optional `allowed_hosts` value restricts requests to exact normalized
hostnames or IP literals. Host allowlisting is applied to every redirect target
and does not replace DNS or address validation.

Request headers are validated before any network activity. Names and values must be strings, names must be unique ignoring case, and a caller-supplied `Host` header is rejected because the transport sets it from the validated target. Header names must be HTTP tokens (letters, digits, and ``!#$%&'*+-.^_`|~``), so names containing spaces, colons, control characters, or non-ASCII characters are rejected. Values must be ASCII and must not contain control characters other than horizontal tab. Violations are reported as `invalid_header`.

## Transport Guarantees

The transport connects directly to the validated numeric address. It does not use proxy environment variables, `requests`, `urllib3`, ordinary hostname connection helpers, or a fallback path that performs a second DNS lookup.

TLS uses certificate verification and hostname checking with the existing `certifi` trust bundle, with TLS 1.2 or newer required. The normalized request hostname is retained as:

- `server_hostname` for TLS SNI and certificate validation.
- The HTTP `Host` header.
- The logical hostname passed to the HTTP exchange.

Redirects are disabled by default. A 3xx response is returned to the caller unless `redirect_policy=HTTPSRedirectPolicy(follow_redirects=True)`.

When enabled, redirects are followed only for `301`, `302`, `303`, `307`, and `308`. The redirect limit is bounded by `HTTPSRedirectPolicy.max_redirects` (default `5`). Relative and absolute `Location` values are supported. Each redirect hop repeats the same URL and host-policy checks. A new connection resolves DNS immediately before connection selection and validates every resolver answer. With the default `revalidate_dns_on_reuse=False`, a matching same-origin idle connection may be reused without a fresh DNS lookup; `True` requires current resolver answers before reuse.

Cross-origin redirects are blocked unless `HTTPSRedirectPolicy.allow_cross_origin_redirects=True`. If cross-origin redirects are allowed, `Authorization`, `Proxy-Authorization`, and `Cookie` headers are stripped before the cross-origin hop, and `Host` is always rebuilt from the validated redirect target.

Allowing redirects to arbitrary destinations can still expose application data. Only opt in when the redirect chain and remote trust boundary are acceptable for your integration.

Response bodies are bounded so that an untrusted endpoint cannot exhaust the memory of the calling process. `max_response_bytes` defaults to 1 MiB (1,048,576 bytes) and must be a positive integer; there is no unbounded mode, and callers that expect larger responses pass a larger limit. A response whose declared `Content-Length` exceeds the limit is rejected without reading its body. Otherwise at most `max_response_bytes + 1` bytes are read, which also bounds chunked responses. An oversized response raises `response_too_large` rather than returning a truncated body.

Each `SafeHTTPSClient` owns a bounded pool of idle keep-alive connections. Before
every new connection, the transport performs fresh hostname resolution and
validates every answer. By default, an idle connection is reused for its
connection lifetime without another DNS lookup. Set
`revalidate_dns_on_reuse=True` to require its address to remain in the current
validated answer set before reuse. The default 30-second setting is idle
expiry, not a maximum active connection age. Connections are discarded after
protocol, timeout, I/O, TLS, peer-address, or response-size failures, and idle
connections are expired automatically. Call `client.close()` when the client is
no longer needed, or use it as a context manager, to close all remaining idle
sockets deterministically.

The client tries at most `max_connection_attempts` validated addresses for a
new connection, defaulting to `4`. All resolver answers are validated before
this cap is applied, so an unsafe answer beyond the cap still rejects the
complete answer set. A cap can cause a request to fail when a later validated
address would have been reachable.

URLs are limited to 8192 characters before parsing. After a numeric connection
is opened, the peer address is checked against the validated destination; a
mismatch fails with `peer_address_mismatch`.

The client retains one verified TLS context, allowing normal TLS session
resumption for new sockets where the runtime and peer support it. Reused
keep-alive connections avoid both a new TCP connect and a new TLS handshake;
cross-origin redirects never share connections. The transport does not log
request URLs, headers, bearer tokens, or bodies. Structured errors contain only
safe details such as an error code, exception type, address-policy reason, DNS
answer counts, or the configured response size limit.

## Errors

Every `HTTPSSecurityError` exposes:

- `code`: stable machine-readable identifier.
- `category`: `policy` or `transport`.
- `retryable`: whether a caller may treat the failure as transient.
- `details`: an immutable mapping of safe structured fields.

`HTTPSPolicyError` failures are permanent and have `retryable == False`. Policy identifiers are:

`invalid_url`, `unsupported_scheme`, `userinfo_not_allowed`, `fragment_not_allowed`, `ambiguous_encoding`, `invalid_host`, `non_ascii_hostname`, `invalid_port`, `invalid_resolved_address`, `no_addresses`, `unsafe_address`, `metadata_address`, `ipv4_mapped_ipv6`, `mixed_dns_answers`, `invalid_method`, `invalid_header`, `host_header_not_allowed`, `invalid_body`, `invalid_timeout`, `invalid_max_response_bytes`, `invalid_follow_redirects`, `invalid_max_redirects`, `invalid_allow_cross_origin_redirects`, `invalid_redirect_policy`, `invalid_revalidate_dns_on_reuse`, `invalid_max_connection_attempts`, `invalid_allowed_hosts`, `url_too_long`, `host_not_allowed`, `cross_origin_redirect`, and `insecure_tls_context`.

`HTTPSTransportError` identifiers are `dns_resolution_failed`, `dns_no_addresses`, `connection_failed`, `connection_timeout`, `tls_certificate_failed`, `tls_failed`, `http_io_failed`, `http_timeout`, `http_protocol_failed`, `response_too_large`, `peer_address_mismatch`, `redirect_limit_exceeded`, `redirect_loop`, and `redirect_location_invalid`. DNS, connection, timeout, I/O, and handshake failures are retryable by default. Certificate verification failures, peer mismatches, oversized responses, and redirect-loop/limit failures are transport failures but are marked non-retryable. A response status code, including a 3xx or 5xx status, is not itself a transport exception.

## Testing Consumers

Tests should inject a resolver implementing `resolve(hostname, port)` and a connector implementing `connect(address, timeout)`. The connector receives a `ResolvedAddress` whose `sockaddr` is the exact numeric endpoint that passed policy. A test TLS context may record `server_hostname`; production contexts must retain certificate verification and hostname checking.

Consumers must use this transport rather than ordinary HTTP clients for caller-controlled HTTPS requests. If redirects are required, enable this module's policy-controlled redirect handling explicitly; do not use a generic client that follows redirects without repeating URL, DNS, address, and TLS validation.