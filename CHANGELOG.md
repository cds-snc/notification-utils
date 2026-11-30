# Changelog

## 54.3.0 - 2026-10-22

- Added framework-neutral HTTPS URL parsing and global-address policy enforcement.
- Added DNS-pinned HTTPS transport with fresh A/AAAA resolution, numeric-IP connections, hostname-preserving TLS, disabled redirects, and ignored proxy environment variables.
- Added structured policy and transport errors with stable identifiers and retryability fields.
- Rejected control characters in request header names and values (horizontal tab remains allowed in values).
- Bounded response bodies with a 1 MiB default that callers can change per request with `max_response_bytes`; larger responses raise the non-retryable `response_too_large` error.
- Added deterministic resolver, connector, TLS, redirect, proxy, DNS-rebinding, special-address, and secret-leakage tests.
- Added the safe HTTPS consumer contract in `docs/safe-https.md`.
- Added no new dependency; the implementation uses the standard library and the existing `certifi` dependency.