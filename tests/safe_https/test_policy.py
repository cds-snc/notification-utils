# ruff: noqa: F401
import dataclasses
import http.client
import io
import ipaddress
import socket
import ssl
from typing import NamedTuple, cast

import notifications_utils.safe_https as safe_https
import pytest
from notifications_utils.safe_https import (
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
    INVALID_REDIRECT_POLICY,
    INVALID_METHOD,
    INVALID_PORT,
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
    HTTPMethod,
    HTTPSPolicyError,
    HTTPSRequestTarget,
    HTTPSRedirectPolicy,
    HTTPSTransportError,
    ResolvedAddress,
    SafeHTTPSClient,
    SocketAddressConnector,
    SystemAddressResolver,
    parse_https_url,
    validate,
    validate_target,
    validate_address,
    validate_resolved_addresses,
)

from tests.safe_https.support import (
    ALL_HEADER_NAME_CHARACTERS,
    ALL_HEADER_VALUE_CHARACTERS,
    MAX_LENGTH_HOSTNAME,
    ClientHarness,
    FakeConnector,
    FakeHTTPConnection,
    FakeHTTPResponse,
    FakeResolver,
    FakeTLSContext,
    ScriptedConnector,
    getaddrinfo_record,
    make_client,
    make_real_response,
    make_wire_client,
)


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("http://example.com/hook", UNSUPPORTED_SCHEME),
        ("ftp://example.com/hook", UNSUPPORTED_SCHEME),
        ("https://user:password@example.com/hook", USERINFO_NOT_ALLOWED),
        ("https://example.com/hook#fragment", FRAGMENT_NOT_ALLOWED),
        ("https://example.com:0/hook", INVALID_PORT),
        ("https://example.com:65536/hook", INVALID_PORT),
        ("https://example.com:unknown/hook", INVALID_PORT),
        ("https://example.com/%", AMBIGUOUS_ENCODING),
        ("https://example.com/%ZZ", AMBIGUOUS_ENCODING),
        ("https://example.com/%0a", AMBIGUOUS_ENCODING),
        ("https://example.com%2eexample/hook", AMBIGUOUS_ENCODING),
        ("https://example.com\\hook", AMBIGUOUS_ENCODING),
        ("https://example.com/call back", AMBIGUOUS_ENCODING),
        ("https://example.com.", INVALID_HOST),
        ("https://example..com", INVALID_HOST),
        ("https://example_com", INVALID_HOST),
        ("https://éxample.com", NON_ASCII_HOSTNAME),
        ("https://[2001:db8::1", INVALID_URL),
    ],
)
def test_parse_https_url_rejects_unsafe_syntax(url, code):
    with pytest.raises(HTTPSPolicyError) as error:
        parse_https_url(url)

    assert error.value.code == code
    assert error.value.category == "policy"
    assert error.value.retryable is False


def test_parse_https_url_normalizes_hostname_and_request_target():
    target = parse_https_url("https://Example.COM:8443/hook?event=delivered")

    assert target.hostname == "example.com"
    assert target.port == 8443
    assert target.path == "/hook"
    assert target.query == "event=delivered"
    assert target.request_target == "/hook?event=delivered"
    assert target.host_header == "example.com:8443"
    assert target.explicit_port is True


def test_parse_https_url_rejects_overlong_urls():
    with pytest.raises(HTTPSPolicyError) as error:
        parse_https_url("https://example.com/" + "a" * 8192)

    assert error.value.code == URL_TOO_LONG
    assert error.value.details == {"max_url_length": 8192, "url_length": 8212}


def test_safe_client_enforces_an_exact_host_allowlist(fake_http):
    harness = make_client(allowed_hosts={"callback.example"})

    harness.client.request("GET", "https://callback.example/hook")
    assert harness.resolver.calls == [("callback.example", 443)]

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", "https://other.example/hook")

    assert error.value.code == HOST_NOT_ALLOWED
    assert error.value.details == {"hostname": "other.example"}
    assert harness.resolver.calls == [("callback.example", 443)]


def test_safe_client_rejects_invalid_host_allowlist():
    with pytest.raises(HTTPSPolicyError) as error:
        SafeHTTPSClient(allowed_hosts={"*.example"})

    assert error.value.code == INVALID_ALLOWED_HOSTS


def test_safe_client_rejects_an_explicitly_empty_host_allowlist():
    with pytest.raises(HTTPSPolicyError) as error:
        SafeHTTPSClient(allowed_hosts=[])

    assert error.value.code == INVALID_ALLOWED_HOSTS


def test_safe_client_rejects_invalid_reuse_and_attempt_configuration():
    with pytest.raises(HTTPSPolicyError) as reuse_error:
        SafeHTTPSClient(revalidate_dns_on_reuse=cast(bool, 1))
    with pytest.raises(HTTPSPolicyError) as attempts_error:
        SafeHTTPSClient(max_connection_attempts=0)

    assert reuse_error.value.code == INVALID_REVALIDATE_DNS_ON_REUSE
    assert attempts_error.value.code == INVALID_MAX_CONNECTION_ATTEMPTS


def test_parse_https_url_normalizes_public_ipv6_literal():
    target = parse_https_url("https://[2001:4860:4860::8888]/hook")

    assert target.ip_address == ipaddress.ip_address("2001:4860:4860::8888")
    assert target.host_header == "[2001:4860:4860::8888]"


def test_validate_hostname_returns_normalized_target_without_opening_connection(monkeypatch):
    resolver = FakeResolver([("93.184.216.34",)])
    monkeypatch.setattr(
        safe_https.http.client,
        "HTTPConnection",
        lambda *args, **kwargs: pytest.fail("HTTP connection must not be created by validate"),
    )
    monkeypatch.setattr(
        safe_https.SocketAddressConnector,
        "connect",
        lambda *args, **kwargs: pytest.fail("connector must not be used by validate"),
    )
    monkeypatch.setattr(
        safe_https,
        "_default_ssl_context",
        lambda: pytest.fail("TLS context must not be created by validate"),
    )

    target = validate("https://Example.COM:8443/hook", resolver=resolver)

    assert target.hostname == "example.com"
    assert target.port == 8443
    assert target.path == "/hook"
    assert target.query == ""
    assert resolver.calls == [("example.com", 8443)]


def test_validate_uses_injected_resolver_without_constructing_system_resolver(monkeypatch):
    resolver = FakeResolver([("93.184.216.34",)])
    monkeypatch.setattr(
        safe_https,
        "SystemAddressResolver",
        lambda: pytest.fail("SystemAddressResolver must not be used when resolver is injected"),
    )

    target = validate("https://example.com/hook", resolver=resolver)

    assert target.hostname == "example.com"
    assert resolver.calls == [("example.com", 443)]


def test_validate_uses_falsey_injected_resolver(monkeypatch):
    class FalseyResolver(FakeResolver):
        def __bool__(self):
            return False

    resolver = FalseyResolver([("93.184.216.34",)])
    monkeypatch.setattr(
        safe_https,
        "SystemAddressResolver",
        lambda: pytest.fail("SystemAddressResolver must not be used when resolver is injected"),
    )

    target = validate("https://example.com/hook", resolver=resolver)

    assert target.hostname == "example.com"
    assert resolver.calls == [("example.com", 443)]


def test_validate_uses_system_resolver_when_no_resolver_is_injected(monkeypatch):
    calls: list[tuple[str] | tuple[str, int]] = []

    class RecordingResolver:
        def __init__(self):
            calls.append(("init",))

        def resolve(self, hostname, port):
            calls.append((hostname, port))
            return (ResolvedAddress.from_ip("93.184.216.34", port),)

    monkeypatch.setattr(safe_https, "SystemAddressResolver", RecordingResolver)

    target = validate("https://Example.COM:8443/hook")

    assert target.hostname == "example.com"
    assert target.port == 8443
    assert calls == [("init",), ("example.com", 8443)]


def test_validate_target_applies_target_policy_without_resolution():
    target = parse_https_url("https://callback.example/hook")

    validated = validate_target(target, allowed_hosts={"callback.example"})

    assert validated is target


def test_validate_target_rejects_non_target_objects():
    with pytest.raises(HTTPSPolicyError) as error:
        validate_target(cast(HTTPSRequestTarget, object()))

    assert error.value.code == INVALID_URL


def test_validate_target_rejects_disallowed_hosts():
    target = parse_https_url("https://callback.example/hook")

    with pytest.raises(HTTPSPolicyError) as error:
        validate_target(target, allowed_hosts={"other.example"})

    assert error.value.code == HOST_NOT_ALLOWED
    assert error.value.details == {"hostname": "callback.example"}


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("http://example.com/hook", UNSUPPORTED_SCHEME),
        ("https://", INVALID_URL),
        ("https://example.com:unknown/hook", INVALID_PORT),
        ("https://user@example.com/hook", USERINFO_NOT_ALLOWED),
        ("https://example.com/hook#fragment", FRAGMENT_NOT_ALLOWED),
        ("https://example.com/%ZZ", AMBIGUOUS_ENCODING),
        ("https://example..com/hook", INVALID_HOST),
    ],
)
def test_validate_rejects_invalid_urls_before_resolution(url, code):
    resolver = FakeResolver([("93.184.216.34",)])

    with pytest.raises(HTTPSPolicyError) as error:
        validate(url, resolver=resolver)

    assert error.value.code == code
    assert resolver.calls == []


def test_validate_accepts_public_ip_literals_without_resolution():
    resolver = FakeResolver([("93.184.216.34",)])

    target = validate("https://8.8.8.8:8443/hook", resolver=resolver)

    assert target.hostname == "8.8.8.8"
    assert target.port == 8443
    assert target.path == "/hook"
    assert target.ip_address == ipaddress.ip_address("8.8.8.8")
    assert resolver.calls == []


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("https://10.0.0.1/hook", UNSAFE_ADDRESS),
        ("https://127.0.0.1/hook", UNSAFE_ADDRESS),
        ("https://169.254.169.254/hook", METADATA_ADDRESS),
        ("https://[::1]/hook", UNSAFE_ADDRESS),
        ("https://[::ffff:8.8.8.8]/hook", IPV4_MAPPED_IPV6),
    ],
)
def test_validate_rejects_unsafe_ip_literals_without_resolution(url, code):
    resolver = FakeResolver([("93.184.216.34",)])

    with pytest.raises(HTTPSPolicyError) as error:
        validate(url, resolver=resolver)

    assert error.value.code == code
    assert resolver.calls == []


def test_validate_accepts_hostname_with_multiple_safe_dns_answers():
    resolver = FakeResolver([("93.184.216.34", "2001:4860:4860::8888")])

    target = validate("https://callback.example/hook", resolver=resolver)

    assert target.hostname == "callback.example"
    assert target.port == 443
    assert target.path == "/hook"
    assert resolver.calls == [("callback.example", 443)]


@pytest.mark.parametrize(
    ("resolved_ip", "code"),
    [
        ("10.0.0.1", UNSAFE_ADDRESS),
        ("169.254.169.254", METADATA_ADDRESS),
        ("127.0.0.1", UNSAFE_ADDRESS),
        ("169.254.1.1", UNSAFE_ADDRESS),
        ("192.0.2.1", UNSAFE_ADDRESS),
        ("::ffff:8.8.8.8", IPV4_MAPPED_IPV6),
    ],
)
def test_validate_rejects_unsafe_dns_answers(resolved_ip, code):
    resolver = FakeResolver([(resolved_ip,)])

    with pytest.raises(HTTPSPolicyError) as error:
        validate("https://callback.example/hook", resolver=resolver)

    assert error.value.code == code


def test_validate_rejects_scoped_ipv6_dns_answers():
    class ScopedResolver:
        def resolve(self, hostname, port):
            return (ResolvedAddress.from_ip("2001:4860:4860::8888", port, scope_id=2),)

    with pytest.raises(HTTPSPolicyError) as error:
        validate("https://callback.example/hook", resolver=ScopedResolver())

    assert error.value.code == UNSAFE_ADDRESS
    assert error.value.details == {"address": "2001:4860:4860::8888", "reason": "scoped_address"}


def test_validate_rejects_mixed_safe_and_unsafe_dns_answers():
    resolver = FakeResolver([("93.184.216.34", "10.0.0.1")])

    with pytest.raises(HTTPSPolicyError) as error:
        validate("https://callback.example/hook", resolver=resolver)

    assert error.value.code == MIXED_DNS_ANSWERS
    assert error.value.details == {"answer_count": 2, "unsafe_answer_count": 1}


def test_validate_rejects_empty_dns_answers():
    resolver = FakeResolver([()])

    with pytest.raises(HTTPSTransportError) as error:
        validate("https://callback.example/hook", resolver=resolver)

    assert error.value.code == DNS_NO_ADDRESSES


def test_validate_rejects_malformed_dns_answer_records():
    class MalformedResolver:
        def resolve(self, hostname, port):
            return cast(tuple[ResolvedAddress, ...], ("93.184.216.34",))

    with pytest.raises(HTTPSPolicyError) as error:
        validate("https://callback.example/hook", resolver=MalformedResolver())

    assert error.value.code == INVALID_RESOLVED_ADDRESS


def test_validate_propagates_resolver_security_errors_unchanged():
    failure = HTTPSTransportError(DNS_NO_ADDRESSES, retryable=False)

    with pytest.raises(HTTPSTransportError) as error:
        validate("https://callback.example/hook", resolver=FakeResolver([("93.184.216.34",)], error=failure))

    assert error.value is failure


def test_validate_propagates_resolver_policy_errors_unchanged():
    failure = HTTPSPolicyError(INVALID_RESOLVED_ADDRESS)

    with pytest.raises(HTTPSPolicyError) as error:
        validate("https://callback.example/hook", resolver=FakeResolver([("93.184.216.34",)], error=failure))

    assert error.value is failure


def test_validate_maps_unexpected_resolver_errors_to_dns_resolution_failed():
    resolver = FakeResolver([("93.184.216.34",)], error=RuntimeError("secret dns details"))

    with pytest.raises(HTTPSTransportError) as error:
        validate("https://callback.example/hook", resolver=resolver)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details == {"exception_type": "RuntimeError"}
    assert "secret" not in repr(error.value.details)
    assert error.value.__cause__ is None


def test_validate_preflight_does_not_replace_request_time_dns_validation(fake_http):
    resolver = FakeResolver([("93.184.216.34",), ("93.184.216.35",)])
    target = validate("https://callback.example/hook", resolver=resolver)
    harness = make_client(resolver=resolver)

    harness.client.request("GET", target)

    assert resolver.calls == [("callback.example", 443), ("callback.example", 443)]
    assert [str(call[0].address) for call in harness.connector.calls] == ["93.184.216.35"]


@pytest.mark.parametrize(
    ("address", "code"),
    [
        ("0.0.0.0", UNSAFE_ADDRESS),
        ("10.0.0.1", UNSAFE_ADDRESS),
        ("100.64.0.1", UNSAFE_ADDRESS),
        ("127.0.0.1", UNSAFE_ADDRESS),
        ("169.254.1.1", UNSAFE_ADDRESS),
        ("169.254.169.254", METADATA_ADDRESS),
        ("192.0.2.1", UNSAFE_ADDRESS),
        ("192.0.0.9", UNSAFE_ADDRESS),
        ("192.88.99.1", UNSAFE_ADDRESS),
        ("192.168.1.1", UNSAFE_ADDRESS),
        ("198.18.0.1", UNSAFE_ADDRESS),
        ("198.51.100.1", UNSAFE_ADDRESS),
        ("203.0.113.1", UNSAFE_ADDRESS),
        ("224.0.0.1", UNSAFE_ADDRESS),
        ("255.255.255.255", UNSAFE_ADDRESS),
        ("::", UNSAFE_ADDRESS),
        ("::1", UNSAFE_ADDRESS),
        ("fc00::1", UNSAFE_ADDRESS),
        ("fe80::1", UNSAFE_ADDRESS),
        ("fec0::", UNSAFE_ADDRESS),
        ("fec0::1", UNSAFE_ADDRESS),
        ("feff:ffff:ffff:ffff:ffff:ffff:ffff:ffff", UNSAFE_ADDRESS),
        ("2001:1::1", UNSAFE_ADDRESS),
        ("2001:20::1", UNSAFE_ADDRESS),
        ("2001:db8::1", UNSAFE_ADDRESS),
        ("3fff::1", UNSAFE_ADDRESS),
        ("ff02::1", UNSAFE_ADDRESS),
        ("::ffff:8.8.8.8", IPV4_MAPPED_IPV6),
        ("100.100.100.200", METADATA_ADDRESS),
    ],
)
def test_validate_address_rejects_special_and_non_global_addresses(address, code):
    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(ResolvedAddress.from_ip(address))

    assert error.value.code == code


@pytest.mark.parametrize("address", ["8.8.8.8", "93.184.216.34", "2001:4860:4860::8888"])
def test_validate_address_accepts_global_addresses(address):
    resolved = ResolvedAddress.from_ip(address)

    assert validate_address(resolved) == resolved


def test_validate_address_rejects_every_ipv6_block_outside_global_unicast():
    global_unicast = ipaddress.IPv6Network("2000::/3")
    accepted = []
    for block in range(1 << 10):
        network = ipaddress.IPv6Network((block << 118, 10))
        if network.subnet_of(global_unicast):
            continue
        for address in (network.network_address, network.network_address + 1, network.broadcast_address):
            try:
                validate_address(ResolvedAddress.from_ip(address))
            except HTTPSPolicyError:
                continue
            accepted.append(str(address))

    assert accepted == []


def test_validate_address_rejects_malformed_resolver_record():
    malformed = ResolvedAddress(family=socket.AF_INET6, address=ipaddress.ip_address("8.8.8.8"), port=443)

    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(malformed)

    assert error.value.code == INVALID_RESOLVED_ADDRESS


@pytest.mark.parametrize("port", [True, "443", None, 0, 65536])
def test_validate_address_rejects_malformed_direct_port(port):
    malformed = ResolvedAddress(family=socket.AF_INET, address=ipaddress.ip_address("8.8.8.8"), port=port)

    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(malformed)

    assert error.value.code == INVALID_RESOLVED_ADDRESS


def test_validate_resolved_addresses_rejects_mixed_public_and_private_answers():
    answers = (ResolvedAddress.from_ip("93.184.216.34"), ResolvedAddress.from_ip("10.0.0.1"))

    with pytest.raises(HTTPSPolicyError) as error:
        validate_resolved_addresses(answers)

    assert error.value.code == MIXED_DNS_ANSWERS
    assert error.value.details == {"answer_count": 2, "unsafe_answer_count": 1}


def test_validate_resolved_addresses_rejects_all_unsafe_answers():
    with pytest.raises(HTTPSPolicyError) as error:
        validate_resolved_addresses((ResolvedAddress.from_ip("10.0.0.1"),))

    assert error.value.code == UNSAFE_ADDRESS


@pytest.mark.parametrize(
    ("address", "details"),
    [
        ("10.0.0.1", {"address": "10.0.0.1", "reason": "special_use"}),
        ("::1", {"address": "::1", "reason": "special_use"}),
        ("fec0::1", {"address": "fec0::1", "reason": "special_use"}),
        ("2001::1", {"address": "2001::1", "reason": "private"}),
        ("4000::1", {"address": "4000::1", "reason": "reserved"}),
        ("169.254.169.254", {"address": "169.254.169.254"}),
        ("fd00:ec2::254", {"address": "fd00:ec2::254"}),
        ("192.0.0.192", {"address": "192.0.0.192"}),
        ("::ffff:8.8.8.8", {"address": "::ffff:8.8.8.8"}),
    ],
)
def test_validate_address_reports_only_safe_structured_details(address, details):
    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(ResolvedAddress.from_ip(address))

    assert error.value.details == details


@pytest.mark.parametrize(
    ("family", "address", "port", "reason"),
    [
        (socket.AF_UNIX, "8.8.8.8", 443, "unsupported_family"),
        (socket.AF_INET, "2001:4860:4860::8888", 443, "family_mismatch"),
        (socket.AF_INET6, "8.8.8.8", 443, "family_mismatch"),
        (socket.AF_INET, "8.8.8.8", 0, "invalid_port"),
    ],
)
def test_validate_address_reports_malformed_record_reason(family, address, port, reason):
    malformed = ResolvedAddress(family=family, address=ipaddress.ip_address(address), port=port)

    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(malformed)

    assert error.value.code == INVALID_RESOLVED_ADDRESS
    assert error.value.details == {"reason": reason}


def test_validate_address_rejects_scoped_ipv6_record():
    scoped = ResolvedAddress(family=socket.AF_INET6, address=ipaddress.ip_address("2001:4860:4860::8888"), port=443, scope_id=3)

    with pytest.raises(HTTPSPolicyError) as error:
        validate_address(scoped)

    assert error.value.code == UNSAFE_ADDRESS
    assert error.value.details == {"address": "2001:4860:4860::8888", "reason": "scoped_address"}


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"address": "fe80::1%eth0"}, INVALID_RESOLVED_ADDRESS),
        ({"address": "not-an-ip"}, INVALID_RESOLVED_ADDRESS),
        ({"address": ipaddress.ip_address("fe80::1%1")}, INVALID_RESOLVED_ADDRESS),
        ({"address": "2001:4860:4860::8888", "scope_id": -1}, INVALID_RESOLVED_ADDRESS),
        ({"address": "2001:4860:4860::8888", "scope_id": True}, INVALID_RESOLVED_ADDRESS),
        ({"address": "8.8.8.8", "port": 70000}, INVALID_PORT),
    ],
)
def test_resolved_address_from_ip_rejects_malformed_input(arguments, code):
    with pytest.raises(HTTPSPolicyError) as error:
        ResolvedAddress.from_ip(**arguments)

    assert error.value.code == code


def test_resolved_address_sockaddr_is_family_specific():
    assert ResolvedAddress.from_ip("93.184.216.34", 8443).sockaddr == ("93.184.216.34", 8443)
    assert ResolvedAddress.from_ip("2001:4860:4860::8888", 8443, 2).sockaddr == ("2001:4860:4860::8888", 8443, 0, 2)


@pytest.mark.parametrize(("family", "port"), [(socket.AF_UNIX, 443), (socket.AF_INET, 0)])
def test_resolved_address_sockaddr_rejects_malformed_record(family, port):
    malformed = ResolvedAddress(family=family, address=ipaddress.ip_address("8.8.8.8"), port=port)

    with pytest.raises(HTTPSPolicyError) as error:
        malformed.sockaddr

    assert error.value.code == INVALID_RESOLVED_ADDRESS


def test_validate_resolved_addresses_rejects_empty_answers():
    with pytest.raises(HTTPSPolicyError) as error:
        validate_resolved_addresses(())

    assert error.value.code == NO_ADDRESSES


def test_validate_resolved_addresses_rejects_non_address_answers():
    with pytest.raises(HTTPSPolicyError) as error:
        validate_resolved_addresses(cast(tuple[ResolvedAddress, ...], ("8.8.8.8",)))

    assert error.value.code == INVALID_RESOLVED_ADDRESS


@pytest.mark.parametrize(
    ("url", "code"),
    [
        ("", INVALID_URL),
        (None, INVALID_URL),
        ("https://", INVALID_URL),
        ("https:///hook", INVALID_URL),
        ("https://[2001:4860:4860::8888]x/", INVALID_URL),
        ("https://[2001:4860:4860::8888]:/", INVALID_PORT),
        ("https://example.com:/hook", INVALID_PORT),
        ("https://example.com:\u0661\u0662\u0663/hook", INVALID_PORT),
        ("https://a:b:c/", INVALID_HOST),
        ("https://1.2.3/", INVALID_HOST),
        ("https://8.8.8.8.8/", INVALID_HOST),
        ("https://999.999.999.999/", INVALID_HOST),
        (f"https://{'a' * 64}.example/", INVALID_HOST),
        (f"https://{MAX_LENGTH_HOSTNAME}a/", INVALID_HOST),
        ("https://127.0.0.1/", UNSAFE_ADDRESS),
        ("https://[::1]/", UNSAFE_ADDRESS),
        ("https://example.com/\u00fc", AMBIGUOUS_ENCODING),
        ("https://example.com/a?\u00e9=1", AMBIGUOUS_ENCODING),
        ("https://example.com/a?b=%zz", AMBIGUOUS_ENCODING),
        ("https://example.com/%7f", AMBIGUOUS_ENCODING),
        ("https://ex%41mple.com/", AMBIGUOUS_ENCODING),
        ("https://[fe80::1%25eth0]/", AMBIGUOUS_ENCODING),
        ("https://exa\tmple.com/", AMBIGUOUS_ENCODING),
        ("https://example.com/a\x7fb", AMBIGUOUS_ENCODING),
    ],
)
def test_parse_https_url_rejects_additional_unsafe_inputs(url, code):
    with pytest.raises(HTTPSPolicyError) as error:
        parse_https_url(cast(str, url))

    assert error.value.code == code
    assert error.value.category == "policy"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://Example.com", ("example.com", 443, "/", "", False)),
        ("https://example.com?x=1", ("example.com", 443, "/", "x=1", False)),
        ("https://example.com:1/a", ("example.com", 1, "/a", "", True)),
        ("https://example.com:65535/a", ("example.com", 65535, "/a", "", True)),
        ("https://example.com/%41", ("example.com", 443, "/%41", "", False)),
        ("https://8.8.8.8/hook", ("8.8.8.8", 443, "/hook", "", False)),
        ("https://[2001:4860:4860::8888]:8443/hook", ("2001:4860:4860::8888", 8443, "/hook", "", True)),
        (f"https://{MAX_LENGTH_HOSTNAME}/", (MAX_LENGTH_HOSTNAME, 443, "/", "", False)),
    ],
)
def test_parse_https_url_accepts_and_normalizes_valid_urls(url, expected):
    target = parse_https_url(url)

    assert (target.hostname, target.port, target.path, target.query, target.explicit_port) == expected


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"hostname": 123}, INVALID_URL),
        ({"hostname": "\u00e9xample.com"}, AMBIGUOUS_ENCODING),
        ({"hostname": "exa\x01mple.com"}, AMBIGUOUS_ENCODING),
        ({"hostname": "exa_mple.com"}, INVALID_HOST),
        ({"hostname": "8.8.8.8"}, INVALID_HOST),
        ({"hostname": "2001:4860:4860::8888"}, INVALID_HOST),
        ({"ip_address": ipaddress.ip_address("8.8.8.8")}, INVALID_HOST),
        ({"hostname": "10.0.0.1", "ip_address": ipaddress.ip_address("10.0.0.1")}, UNSAFE_ADDRESS),
        ({"port": True}, INVALID_URL),
        ({"port": 0}, INVALID_PORT),
        ({"port": 65536}, INVALID_PORT),
        ({"port": 8443, "explicit_port": False}, INVALID_URL),
        ({"explicit_port": 1}, INVALID_URL),
        ({"path": "hook"}, INVALID_URL),
        ({"path": "/a?b"}, INVALID_URL),
        ({"path": "/a#b"}, INVALID_URL),
        ({"query": "a#b"}, INVALID_URL),
        ({"path": "/%zz"}, AMBIGUOUS_ENCODING),
        ({"query": "%0a"}, AMBIGUOUS_ENCODING),
        ({"path": "/\u00e9"}, AMBIGUOUS_ENCODING),
    ],
)
def test_safe_client_revalidates_prebuilt_request_targets(fake_http, changes, code):
    target = dataclasses.replace(parse_https_url("https://callback.example/hook"), **changes)
    harness = make_client()

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", target)

    assert error.value.code == code
    assert harness.resolver.calls == []
    assert harness.connector.calls == []


def test_safe_client_rejects_non_target_objects(fake_http):
    harness = make_client()

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", cast(str, 12345))

    assert error.value.code == INVALID_URL
    assert harness.resolver.calls == []
    assert harness.connector.calls == []


@pytest.mark.parametrize(
    ("url", "sockaddr", "host_header"),
    [
        ("https://8.8.8.8/hook", ("8.8.8.8", 443), "8.8.8.8"),
        (
            "https://[2001:4860:4860::8888]:8443/hook",
            ("2001:4860:4860::8888", 8443, 0, 0),
            "[2001:4860:4860::8888]:8443",
        ),
    ],
)
def test_safe_client_connects_to_ip_literals_without_dns(fake_http, url, sockaddr, host_header):
    harness = make_client()
    target = parse_https_url(url)

    harness.client.request("GET", target)

    assert harness.resolver.calls == []
    assert harness.connector.calls[0][0].sockaddr == sockaddr
    assert harness.tls_context.calls == [(harness.connector.sockets[0], target.hostname)]
    assert fake_http.instances[0].requests[0][3]["Host"] == host_header


@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        ({"method": ""}, INVALID_METHOD),
        ({"method": "POST\n"}, INVALID_METHOD),
        ({"method": 5}, INVALID_METHOD),
        ({"body": 123}, INVALID_BODY),
        ({"headers": [("X-Test", "1")]}, INVALID_HEADER),
        ({"headers": {"X-Test": "1", "x-test": "2"}}, INVALID_HEADER),
        ({"headers": {"": "1"}}, INVALID_HEADER),
        ({"headers": {"X-Test": 1}}, INVALID_HEADER),
        ({"headers": {"X-Test": "bad\nvalue"}}, INVALID_HEADER),
        ({"headers": {"X-Test": "bad\rvalue"}}, INVALID_HEADER),
        ({"headers": {"X-Test": "bad\x00value"}}, INVALID_HEADER),
        ({"headers": {"X-Test": "bad\x1fvalue"}}, INVALID_HEADER),
        ({"headers": {"X-Test": "bad\x7fvalue"}}, INVALID_HEADER),
        ({"headers": {"X-Test\r": "1"}}, INVALID_HEADER),
        ({"headers": {"X-Test\n": "1"}}, INVALID_HEADER),
        ({"headers": {"X-Test\x00": "1"}}, INVALID_HEADER),
        ({"headers": {"X-\tTest": "1"}}, INVALID_HEADER),
        ({"headers": {"X-Test\x7f": "1"}}, INVALID_HEADER),
        ({"headers": {"Host": "10.0.0.1"}}, HOST_HEADER_NOT_ALLOWED),
        ({"headers": {"host": "10.0.0.1"}}, HOST_HEADER_NOT_ALLOWED),
        ({"timeout": 0}, INVALID_TIMEOUT),
        ({"timeout": True}, INVALID_TIMEOUT),
        ({"timeout": float("nan")}, INVALID_TIMEOUT),
        ({"timeout": float("inf")}, INVALID_TIMEOUT),
        ({"timeout": -1}, INVALID_TIMEOUT),
        ({"timeout": "5"}, INVALID_TIMEOUT),
        ({"timeout": None}, INVALID_TIMEOUT),
        ({"max_response_bytes": 0}, INVALID_MAX_RESPONSE_BYTES),
        ({"max_response_bytes": -1}, INVALID_MAX_RESPONSE_BYTES),
        ({"max_response_bytes": True}, INVALID_MAX_RESPONSE_BYTES),
        ({"max_response_bytes": 1.5}, INVALID_MAX_RESPONSE_BYTES),
        ({"max_response_bytes": "5"}, INVALID_MAX_RESPONSE_BYTES),
        ({"max_response_bytes": None}, INVALID_MAX_RESPONSE_BYTES),
        ({"redirect_policy": object()}, INVALID_REDIRECT_POLICY),
    ],
)
def test_safe_client_rejects_invalid_request_arguments_before_network(fake_http, arguments, code):
    harness = make_client()
    request_arguments = {"method": "POST", "target": "https://callback.example/hook", **arguments}

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request(**request_arguments)

    assert error.value.code == code
    assert harness.resolver.calls == []
    assert harness.connector.calls == []


@pytest.mark.parametrize(
    ("policy", "code"),
    [
        (HTTPSRedirectPolicy(follow_redirects=cast(bool, 1)), INVALID_FOLLOW_REDIRECTS),
        (HTTPSRedirectPolicy(max_redirects=cast(int, -1)), INVALID_MAX_REDIRECTS),
        (
            HTTPSRedirectPolicy(allow_cross_origin_redirects=cast(bool, "true")),
            INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS,
        ),
    ],
)
def test_safe_client_rejects_invalid_redirect_policy_values_before_network(fake_http, policy, code):
    harness = make_client()

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("POST", "https://callback.example/hook", redirect_policy=policy)

    assert error.value.code == code
    assert harness.resolver.calls == []
    assert harness.connector.calls == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (None, None),
        ("pay\u00e9", "pay\u00e9".encode("utf-8")),
        (b"abc", b"abc"),
        (bytearray(b"abc"), b"abc"),
        (memoryview(b"abc"), b"abc"),
    ],
)
def test_safe_client_normalizes_body_to_bytes(fake_http, body, expected):
    harness = make_client()

    harness.client.request("POST", "https://callback.example/hook", body=body)

    assert fake_http.instances[0].requests[0][2] == expected


def test_safe_client_accepts_http_method_enum(fake_http):
    harness = make_client()

    harness.client.request(HTTPMethod.POST, "https://callback.example/hook")

    assert fake_http.instances[0].requests[0][0] == "POST"


def test_safe_client_allows_horizontal_tab_in_header_values(fake_http):
    harness = make_client()

    harness.client.request("POST", "https://callback.example/hook", headers={"X-Test": "a\tb"})

    assert fake_http.instances[0].requests[0][3]["X-Test"] == "a\tb"
