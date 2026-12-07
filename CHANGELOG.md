# Changelog

## 54.4.0 - 2026-12-04

- Added the `fip` email branding type. `HTMLEmailTemplate` and `EmailPreviewTemplate` accept `branding_type` and `fip_logo_height` (default `36`). When `branding_type == "fip"`, the brand logo (a generated 1800×108 PNG) is shown at `fip_logo_height` pixels high with its natural width, with no brand colour border or background, instead of the custom logo layouts.

## 54.3.0 - 2026-10-22

- Added framework-neutral HTTPS URL parsing and global-address policy enforcement.
- Added DNS-pinned HTTPS transport with fresh A/AAAA resolution, numeric-IP connections, hostname-preserving TLS, disabled redirects, and ignored proxy environment variables.
- Added structured policy and transport errors with stable identifiers and retryability fields.
- Rejected deprecated site-local IPv6 addresses (`fec0::/10`) as non-global; Python's `ipaddress` module reports them as global.
- Validated request headers strictly: names must be HTTP tokens and values must be ASCII without control characters (horizontal tab allowed). Malformed headers now fail with `invalid_header` before any network activity instead of leaking raw `ValueError`/`UnicodeEncodeError` from `http.client`.
- Bounded response bodies with a 1 MiB default that callers can change per request with `max_response_bytes`; larger responses raise the non-retryable `response_too_large` error.
- Added deterministic resolver, connector, TLS, redirect, proxy, DNS-rebinding, special-address, and secret-leakage tests.
- Added the safe HTTPS consumer contract in `docs/safe-https.md`.
- Added no new dependency; the implementation uses the standard library and the existing `certifi` dependency.