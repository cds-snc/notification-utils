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
    HTTPSPolicyError,
    HTTPSTransportError,
    ResolvedAddress,
    SafeHTTPSClient,
    SocketAddressConnector,
    SystemAddressResolver,
    parse_https_url,
    validate,
    validate_address,
    validate_resolved_addresses,
)


class FakeResolver:
    def __init__(self, answer_sets, error=None):
        self.answer_sets = [tuple(answer_set) for answer_set in answer_sets]
        self.error = error
        self.calls = []
        self.call_index = 0

    def resolve(self, hostname, port):
        self.calls.append((hostname, port))
        if self.error is not None:
            raise self.error
        answer_ips = self.answer_sets[min(self.call_index, len(self.answer_sets) - 1)]
        self.call_index += 1
        return tuple(ResolvedAddress.from_ip(answer_ip, port) for answer_ip in answer_ips)


class FakeSocket:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class FakeConnector:
    def __init__(self, error=None):
        self.error = error
        self.calls = []
        self.sockets = []

    def connect(self, address, timeout):
        self.calls.append((address, timeout))
        if self.error is not None:
            raise self.error
        connected_socket = FakeSocket()
        self.sockets.append(connected_socket)
        return connected_socket


class ScriptedConnector:
    """Fail or succeed per connection attempt; ``None`` in ``outcomes`` means success."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []
        self.sockets = []

    def connect(self, address, timeout):
        self.calls.append((address, timeout))
        outcome = self.outcomes[len(self.calls) - 1]
        if outcome is not None:
            raise outcome
        connected_socket = FakeSocket()
        self.sockets.append(connected_socket)
        return connected_socket


def getaddrinfo_record(family, sockaddr):
    return (family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)


class FakeTLSContext:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def wrap_socket(self, raw_socket, server_hostname):
        self.calls.append((raw_socket, server_hostname))
        if self.error is not None:
            raise self.error
        return raw_socket


class FakeHTTPResponse:
    def __init__(self, status=200, reason="OK", headers=(), body=b"", length=None, will_close=True):
        self.status = status
        self.reason = reason
        self.headers = tuple(headers)
        self.body = body
        self.length = length
        self.will_close = will_close
        self.read_sizes = []

    def read(self, amt=None):
        self.read_sizes.append(amt)
        return self.body if amt is None else self.body[:amt]

    def getheaders(self):
        return self.headers


class FakeHTTPConnection:
    instances: list["FakeHTTPConnection"] = []
    response = FakeHTTPResponse()
    responses: list[FakeHTTPResponse] | None = None
    request_error = None

    def __init__(self, host, port, timeout):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sock = None
        self.closed = False
        self.requests = []
        self.__class__.instances.append(self)

    def request(self, method, target, body, headers, encode_chunked):
        self.requests.append((method, target, body, headers, encode_chunked))
        if self.__class__.request_error is not None:
            raise self.__class__.request_error

    def getresponse(self):
        if self.__class__.responses is not None:
            if not self.__class__.responses:
                raise AssertionError("no fake HTTP response configured")
            return self.__class__.responses.pop(0)
        return self.__class__.response

    def close(self):
        self.closed = True
        if self.sock is not None:
            self.sock.close()


@pytest.fixture
def fake_http(monkeypatch):
    FakeHTTPConnection.instances = []
    FakeHTTPConnection.response = FakeHTTPResponse()
    FakeHTTPConnection.responses = None
    FakeHTTPConnection.request_error = None
    monkeypatch.setattr(safe_https.http.client, "HTTPConnection", FakeHTTPConnection)
    return FakeHTTPConnection


class ClientHarness(NamedTuple):
    client: SafeHTTPSClient
    resolver: FakeResolver
    connector: FakeConnector | ScriptedConnector
    tls_context: FakeTLSContext


def make_client(answer_sets=(("93.184.216.34",),), connector=None, tls_context=None, resolver=None, **client_kwargs):
    resolver = resolver or FakeResolver(answer_sets)
    connector = connector or FakeConnector()
    tls_context = tls_context or FakeTLSContext()
    client = SafeHTTPSClient(
        resolver=resolver,
        connector=connector,
        ssl_context=cast(ssl.SSLContext, tls_context),
        **client_kwargs,
    )
    return ClientHarness(client, resolver, connector, tls_context)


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


def test_system_resolver_requests_uncached_a_and_aaaa_answers(monkeypatch):
    calls = []

    def fake_getaddrinfo(hostname, port, **kwargs):
        calls.append((hostname, port, kwargs))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2001:4860:4860::8888", port, 0, 0)),
        ]

    monkeypatch.setattr(safe_https.socket, "getaddrinfo", fake_getaddrinfo)
    addresses = SystemAddressResolver().resolve("callback.example", 8443)

    assert [str(address.address) for address in addresses] == ["93.184.216.34", "2001:4860:4860::8888"]
    assert calls == [
        (
            "callback.example",
            8443,
            {"family": socket.AF_UNSPEC, "type": socket.SOCK_STREAM, "proto": socket.IPPROTO_TCP},
        )
    ]


def test_system_resolver_maps_dns_failures_to_transport_error(monkeypatch):
    def failing_getaddrinfo(*args, **kwargs):
        raise socket.gaierror("secret host detail")

    monkeypatch.setattr(safe_https.socket, "getaddrinfo", failing_getaddrinfo)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.category == "transport"
    assert error.value.retryable is True
    assert error.value.details == {"exception_type": "gaierror"}
    assert "secret host detail" not in str(error.value)


def test_system_resolver_maps_empty_answers_to_transport_error(monkeypatch):
    monkeypatch.setattr(safe_https.socket, "getaddrinfo", lambda *args, **kwargs: [])

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_NO_ADDRESSES
    assert error.value.retryable is True


def test_socket_connector_connects_to_numeric_validated_sockaddr(monkeypatch):
    created = []

    class RecordingSocket:
        def __init__(self, *args):
            self.args = args
            self.timeout = None
            self.connected_to = None
            self.closed = False
            created.append(self)

        def settimeout(self, timeout):
            self.timeout = timeout

        def connect(self, sockaddr):
            self.connected_to = sockaddr

        def getpeername(self):
            return self.connected_to

        def close(self):
            self.closed = True

    monkeypatch.setattr(safe_https.socket, "socket", RecordingSocket)
    address = ResolvedAddress.from_ip("93.184.216.34", 8443)

    connected_socket = SocketAddressConnector().connect(address, 2.5)

    assert connected_socket is created[0]
    assert created[0].args == (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    assert created[0].timeout == 2.5
    assert created[0].connected_to == ("93.184.216.34", 8443)


def test_socket_connector_rejects_a_peer_address_mismatch(monkeypatch):
    created = []

    class RewritingSocket:
        def __init__(self, *args):
            self.closed = False
            created.append(self)

        def settimeout(self, timeout):
            pass

        def connect(self, sockaddr):
            pass

        def getpeername(self):
            return ("93.184.216.35", 443)

        def close(self):
            self.closed = True

    monkeypatch.setattr(safe_https.socket, "socket", RewritingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34"), 2.5)

    assert error.value.code == PEER_ADDRESS_MISMATCH
    assert error.value.retryable is False
    assert error.value.details == {
        "actual_address": "93.184.216.35",
        "expected_address": "93.184.216.34",
        "actual_port": 443,
        "expected_port": 443,
    }
    assert created[0].closed is True


def test_socket_connector_rejects_a_peer_port_mismatch(monkeypatch):
    created = []

    class RewritingSocket:
        def __init__(self, *args):
            self.closed = False
            created.append(self)

        def settimeout(self, timeout):
            pass

        def connect(self, sockaddr):
            pass

        def getpeername(self):
            return ("93.184.216.34", 443)

        def close(self):
            self.closed = True

    monkeypatch.setattr(safe_https.socket, "socket", RewritingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34", 8443), 2.5)

    assert error.value.code == PEER_ADDRESS_MISMATCH
    assert error.value.details == {
        "actual_address": "93.184.216.34",
        "expected_address": "93.184.216.34",
        "actual_port": 443,
        "expected_port": 8443,
    }
    assert created[0].closed is True


def test_socket_connector_revalidates_address_before_opening_socket(monkeypatch):
    monkeypatch.setattr(safe_https.socket, "socket", lambda *args: pytest.fail("socket must not open"))

    with pytest.raises(HTTPSPolicyError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("10.0.0.1"), 2.5)

    assert error.value.code == UNSAFE_ADDRESS


def test_safe_client_rejects_unverified_ssl_context():
    insecure_context = ssl._create_unverified_context()

    with pytest.raises(HTTPSPolicyError) as error:
        SafeHTTPSClient(ssl_context=insecure_context)

    assert error.value.code == INSECURE_TLS_CONTEXT


def test_safe_client_rejects_ssl_context_below_tls_1_2():
    insecure_context = ssl.create_default_context()
    insecure_context.minimum_version = ssl.TLSVersion.TLSv1_1

    with pytest.raises(HTTPSPolicyError) as error:
        SafeHTTPSClient(ssl_context=insecure_context)

    assert error.value.code == INSECURE_TLS_CONTEXT


def test_safe_client_rejects_mixed_dns_before_connector(fake_http):
    harness = make_client((("93.184.216.34", "10.0.0.1"),))

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == MIXED_DNS_ANSWERS
    assert harness.resolver.calls == [("callback.example", 443)]
    assert harness.connector.calls == []
    assert fake_http.instances == []


@pytest.mark.parametrize("loopback_address", ["127.0.0.1", "::1"])
def test_safe_client_rejects_localhost_loopback_answer_before_connector(fake_http, loopback_address):
    harness = make_client(((loopback_address,),))

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("POST", "https://localhost/hook", body=b"payload")

    assert error.value.code == UNSAFE_ADDRESS
    assert harness.resolver.calls == [("localhost", 443)]
    assert harness.connector.calls == []
    assert fake_http.instances == []


def test_safe_client_reuses_pooled_connection_without_dns_revalidation_by_default(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    harness = make_client(
        (("93.184.216.34",), ("10.0.0.1",)),
    )

    harness.client.request("POST", "https://callback.example/hook", body=b"first")
    response = harness.client.request("POST", "https://callback.example/hook", body=b"second")

    assert response.status_code == 200
    assert len(harness.resolver.calls) == 1
    assert len(harness.connector.calls) == 1


def test_safe_client_revalidates_dns_on_pooled_reuse_when_enabled(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    harness = make_client(
        (("93.184.216.34",), ("10.0.0.1",)),
        revalidate_dns_on_reuse=True,
    )

    harness.client.request("POST", "https://callback.example/hook", body=b"first")
    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"second")

    assert error.value.code == UNSAFE_ADDRESS
    assert len(harness.resolver.calls) == 2
    assert len(harness.connector.calls) == 1


def test_safe_client_maps_dns_failure_without_leaking_error_text(fake_http):
    harness = make_client(resolver=FakeResolver([("93.184.216.34",)], error=RuntimeError("Bearer secret body")))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"secret body")

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details == {"exception_type": "RuntimeError"}
    assert "Bearer" not in str(error.value)
    assert "secret" not in repr(error.value.details)
    assert error.value.__cause__ is None
    assert harness.connector.calls == []


def test_safe_client_uses_falsey_injected_resolver(fake_http, monkeypatch):
    class FalseyResolver(FakeResolver):
        def __bool__(self):
            return False

    resolver = FalseyResolver([("93.184.216.34",)])
    connector = FakeConnector()
    tls_context = FakeTLSContext()
    monkeypatch.setattr(
        safe_https,
        "SystemAddressResolver",
        lambda: pytest.fail("SystemAddressResolver must not be used when resolver is injected"),
    )
    client = SafeHTTPSClient(
        resolver=resolver,
        connector=connector,
        ssl_context=cast(ssl.SSLContext, tls_context),
    )

    client.request("GET", "https://callback.example/hook")

    assert resolver.calls == [("callback.example", 443)]
    assert [str(call[0].address) for call in connector.calls] == ["93.184.216.34"]


def test_safe_client_uses_falsey_injected_connector(fake_http, monkeypatch):
    class FalseyConnector(FakeConnector):
        def __bool__(self):
            return False

    connector = FalseyConnector()
    resolver = FakeResolver([("93.184.216.34",)])
    tls_context = FakeTLSContext()
    monkeypatch.setattr(
        safe_https,
        "SocketAddressConnector",
        lambda: pytest.fail("SocketAddressConnector must not be constructed when connector is injected"),
    )
    client = SafeHTTPSClient(
        resolver=resolver,
        connector=connector,
        ssl_context=cast(ssl.SSLContext, tls_context),
    )

    client.request("GET", "https://callback.example/hook")

    assert resolver.calls == [("callback.example", 443)]
    assert [str(call[0].address) for call in connector.calls] == ["93.184.216.34"]


def test_safe_client_connects_to_validated_ip_and_preserves_tls_sni_and_host(fake_http):
    harness = make_client()
    connector = harness.connector

    response = harness.client.request(
        "post",
        "https://Callback.Example:8443/hook?event=delivered",
        headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
        body="payload",
        timeout=3.5,
    )

    assert response.status_code == 200
    assert harness.resolver.calls == [("callback.example", 8443)]
    assert str(connector.calls[0][0].address) == "93.184.216.34"
    assert connector.calls[0][0].sockaddr == ("93.184.216.34", 8443)
    assert connector.calls[0][1] == 3.5
    assert harness.tls_context.calls == [(connector.sockets[0], "callback.example")]
    connection = fake_http.instances[0]
    assert connection.host == "callback.example"
    assert connection.port == 8443
    assert connection.timeout == 3.5
    assert connection.sock is connector.sockets[0]
    assert connection.requests == [
        (
            "POST",
            "/hook?event=delivered",
            b"payload",
            {
                "Authorization": "Bearer secret",
                "Content-Type": "application/json",
                "Host": "callback.example:8443",
            },
            False,
        )
    ]


def test_safe_client_reuses_a_keep_alive_connection(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False, body=b"first"),
        FakeHTTPResponse(will_close=False, body=b"second"),
    ]
    harness = make_client()

    first_response = harness.client.request("GET", "https://callback.example/first")
    second_response = harness.client.request("GET", "https://callback.example/second")

    assert first_response.body == b"first"
    assert second_response.body == b"second"
    assert len(harness.connector.sockets) == 1
    assert len(fake_http.instances) == 1
    assert [request[1] for request in fake_http.instances[0].requests] == ["/first", "/second"]
    assert len(harness.tls_context.calls) == 1

    harness.client.close()

    assert harness.connector.sockets[0].closed is True


def test_safe_client_discards_pooled_connection_when_endpoint_changes(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    harness = make_client(
        (("93.184.216.34",), ("93.184.216.35",)),
        revalidate_dns_on_reuse=True,
    )

    harness.client.request("GET", "https://callback.example/first")
    harness.client.request("GET", "https://callback.example/second")

    assert len(harness.connector.sockets) == 2
    assert harness.connector.sockets[0].closed is True
    assert harness.connector.sockets[1].closed is False

    harness.client.close()


def test_safe_client_discards_pooled_connection_after_http_failure(fake_http):
    fake_http.responses = [FakeHTTPResponse(will_close=False)]
    harness = make_client()

    harness.client.request("GET", "https://callback.example/first")
    fake_http.request_error = OSError("connection reset")

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/second")

    assert error.value.code == HTTP_IO_FAILED
    assert harness.connector.sockets[0].closed is True
    assert fake_http.instances[0].closed is True


def test_safe_client_evicts_oldest_idle_connection_when_pool_is_full(fake_http, monkeypatch):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    monkeypatch.setattr(safe_https, "_MAX_IDLE_CONNECTIONS", 1)
    harness = make_client()

    harness.client.request("GET", "https://callback.example/first")
    harness.client.request("GET", "https://other.example/second")

    assert len(harness.connector.sockets) == 2
    assert harness.connector.sockets[0].closed is True
    assert harness.connector.sockets[1].closed is False

    harness.client.close()


def test_safe_client_expires_idle_connections_before_reuse(fake_http, monkeypatch):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    monkeypatch.setattr(safe_https, "_IDLE_CONNECTION_TIMEOUT_SECONDS", 0.0)
    harness = make_client()

    harness.client.request("GET", "https://callback.example/first")
    harness.client.request("GET", "https://callback.example/second")

    assert len(harness.connector.sockets) == 2
    assert harness.connector.sockets[0].closed is True
    assert harness.connector.sockets[1].closed is False

    harness.client.close()


def test_safe_client_context_manager_closes_idle_connections(fake_http):
    fake_http.response = FakeHTTPResponse(will_close=False)
    harness = make_client()

    with harness.client:
        harness.client.request("GET", "https://callback.example/hook")

    assert harness.connector.sockets[0].closed is True


def test_safe_client_returns_redirect_without_following_it(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=307,
        reason="Temporary Redirect",
        headers=(("Location", "https://other.example/hook"),),
    )
    harness = make_client()

    response = harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert response.status_code == 307
    assert response.headers == (("Location", "https://other.example/hook"),)
    assert len(fake_http.instances) == 1
    assert len(fake_http.instances[0].requests) == 1


def test_safe_client_follows_relative_redirect_when_enabled(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert response.status_code == 200
    assert [request[1] for request in [connection.requests[0] for connection in fake_http.instances]] == ["/start", "/next"]
    assert harness.resolver.calls == [("callback.example", 443), ("callback.example", 443)]
    assert [str(call[0].address) for call in harness.connector.calls] == ["93.184.216.34", "93.184.216.35"]


def test_safe_client_follows_absolute_https_redirect_when_enabled(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=301, reason="Moved Permanently", headers=(("Location", "https://callback.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert response.status_code == 200
    assert [request[1] for request in [connection.requests[0] for connection in fake_http.instances]] == ["/start", "/next"]


def test_safe_client_does_not_follow_unsupported_redirect_status(fake_http):
    fake_http.response = FakeHTTPResponse(status=304, reason="Not Modified", headers=(("Location", "/next"),))
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert response.status_code == 304
    assert len(fake_http.instances) == 1


def test_safe_client_ignores_conflicting_location_headers_for_non_redirect_response(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=200,
        reason="OK",
        headers=(("Location", "/next"), ("location", "/other")),
        body=b"done",
    )
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start")

    assert response.status_code == 200
    assert response.body == b"done"
    assert len(fake_http.instances) == 1


def test_safe_client_ignores_conflicting_location_headers_when_redirects_disabled(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=302,
        reason="Found",
        headers=(("Location", "/next"), ("location", "/other")),
    )
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers == (("Location", "/next"), ("location", "/other"))
    assert len(fake_http.instances) == 1


def test_safe_client_ignores_conflicting_location_headers_for_unsupported_redirect_status(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=304,
        reason="Not Modified",
        headers=(("Location", "/next"), ("location", "/other")),
    )
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert response.status_code == 304
    assert response.headers == (("Location", "/next"), ("location", "/other"))
    assert len(fake_http.instances) == 1


def test_safe_client_returns_supported_redirect_without_location(fake_http):
    fake_http.response = FakeHTTPResponse(status=302, reason="Found")
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert response.status_code == 302
    assert len(fake_http.instances) == 1


def test_safe_client_rejects_conflicting_redirect_locations(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=302,
        reason="Found",
        headers=(("Location", "/next"), ("location", "/other")),
    )
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert error.value.code == REDIRECT_LOCATION_INVALID
    assert error.value.category == "transport"
    assert error.value.retryable is False
    assert error.value.details == {"reason": "conflicting_location_headers"}


@pytest.mark.parametrize(
    ("location", "code"),
    [
        ("http://other.example/next", UNSUPPORTED_SCHEME),
        ("https://other.example/next#fragment", FRAGMENT_NOT_ALLOWED),
        ("https://user@other.example/next", USERINFO_NOT_ALLOWED),
        ("/next%ZZ", AMBIGUOUS_ENCODING),
        ("https://127.0.0.1/next", UNSAFE_ADDRESS),
    ],
)
def test_safe_client_rejects_unsafe_redirect_targets(fake_http, location, code):
    fake_http.response = FakeHTTPResponse(status=302, reason="Found", headers=(("Location", location),))
    harness = make_client()

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert error.value.code == code
    assert len(fake_http.instances) == 1


def test_safe_client_revalidates_dns_and_address_policy_for_redirect_targets(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        allow_cross_origin_redirects=True,
    )

    assert response.status_code == 200
    assert harness.resolver.calls == [("callback.example", 443), ("other.example", 443)]
    assert [str(call[0].address) for call in harness.connector.calls] == ["93.184.216.34", "93.184.216.35"]


def test_safe_client_rejects_mixed_dns_answers_for_redirect_targets(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example/next"),)),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35", "10.0.0.1")))

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request(
            "GET",
            "https://callback.example/start",
            follow_redirects=True,
            allow_cross_origin_redirects=True,
        )

    assert error.value.code == MIXED_DNS_ANSWERS
    assert harness.resolver.calls == [("callback.example", 443), ("other.example", 443)]
    assert len(harness.connector.calls) == 1


def test_safe_client_uses_redirect_hostname_for_tls_sni(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        allow_cross_origin_redirects=True,
    )

    assert harness.tls_context.calls == [
        (harness.connector.sockets[0], "callback.example"),
        (harness.connector.sockets[1], "other.example"),
    ]


def test_safe_client_enforces_redirect_limit(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/a"),)),
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/b"),)),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True, max_redirects=1)

    assert error.value.code == REDIRECT_LIMIT_EXCEEDED
    assert error.value.category == "transport"
    assert error.value.retryable is False
    assert error.value.details == {"max_redirects": 1}
    assert len(fake_http.instances) == 2


def test_safe_client_detects_redirect_loops(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/a"),)),
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/start"),)),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True, max_redirects=5)

    assert error.value.code == REDIRECT_LOOP
    assert error.value.category == "transport"
    assert error.value.retryable is False
    assert error.value.details == {"reason": "redirect_target_revisited"}
    assert len(fake_http.instances) == 2


def test_safe_client_redirect_loop_details_do_not_leak_query_tokens(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/a?token=secret"),)),
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/start?token=secret"),)),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start?token=secret", follow_redirects=True, max_redirects=5)

    assert error.value.code == REDIRECT_LOOP
    assert error.value.details == {"reason": "redirect_target_revisited"}
    assert "secret" not in repr(error.value.details)


@pytest.mark.parametrize("status_code", [307, 308])
def test_safe_client_preserves_method_and_body_on_preserving_redirects(fake_http, status_code):
    fake_http.responses = [
        FakeHTTPResponse(status=status_code, reason="Redirect", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request("PATCH", "https://callback.example/start", body=b"payload", follow_redirects=True)

    assert fake_http.instances[0].requests[0][0:3] == ("PATCH", "/start", b"payload")
    assert fake_http.instances[1].requests[0][0:3] == ("PATCH", "/next", b"payload")


def test_safe_client_converts_303_post_to_get_and_drops_body(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=303, reason="See Other", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request("POST", "https://callback.example/start", body=b"payload", follow_redirects=True)

    assert fake_http.instances[1].requests[0][0:3] == ("GET", "/next", None)


@pytest.mark.parametrize("status_code", [302, 303])
def test_safe_client_strips_body_framing_headers_when_redirect_drops_body(fake_http, status_code):
    fake_http.responses = [
        FakeHTTPResponse(status=status_code, reason="Redirect", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request(
        "POST",
        "https://callback.example/start",
        headers={
            "Content-Length": "7",
            "Transfer-Encoding": "chunked",
            "Content-Type": "application/octet-stream",
        },
        body=b"payload",
        follow_redirects=True,
    )

    redirected_headers = fake_http.instances[1].requests[0][3]
    assert fake_http.instances[1].requests[0][0:3] == ("GET", "/next", None)
    assert "Content-Length" not in redirected_headers
    assert "Transfer-Encoding" not in redirected_headers
    assert redirected_headers["Content-Type"] == "application/octet-stream"


def test_safe_client_preserves_head_for_303(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=303, reason="See Other", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request("HEAD", "https://callback.example/start", follow_redirects=True)

    assert fake_http.instances[1].requests[0][0] == "HEAD"


@pytest.mark.parametrize(
    ("status_code", "method", "body", "expected_method", "expected_body"),
    [
        (301, "POST", b"payload", "GET", None),
        (302, "POST", b"payload", "GET", None),
        (301, "GET", None, "GET", None),
        (302, "HEAD", None, "HEAD", None),
        (301, "PATCH", b"payload", "PATCH", b"payload"),
    ],
)
def test_safe_client_applies_documented_301_302_method_rules(
    fake_http,
    status_code,
    method,
    body,
    expected_method,
    expected_body,
):
    fake_http.responses = [
        FakeHTTPResponse(status=status_code, reason="Redirect", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request(method, "https://callback.example/start", body=body, follow_redirects=True)

    assert fake_http.instances[1].requests[0][0:3] == (expected_method, "/next", expected_body)


def test_safe_client_preserves_headers_on_same_origin_redirect(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        headers={
            "Authorization": "Bearer token",
            "Proxy-Authorization": "Proxy secret",
            "Cookie": "a=b",
            "X-Test": "value",
        },
    )

    assert fake_http.instances[1].requests[0][3]["Authorization"] == "Bearer token"
    assert fake_http.instances[1].requests[0][3]["Proxy-Authorization"] == "Proxy secret"
    assert fake_http.instances[1].requests[0][3]["Cookie"] == "a=b"
    assert fake_http.instances[1].requests[0][3]["X-Test"] == "value"


def test_safe_client_rejects_cross_origin_redirects_by_default(fake_http):
    fake_http.response = FakeHTTPResponse(
        status=302,
        reason="Found",
        headers=(("Location", "https://other.example/next"),),
    )
    harness = make_client()

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True)

    assert error.value.code == CROSS_ORIGIN_REDIRECT
    assert error.value.category == "policy"
    assert error.value.retryable is False
    assert len(fake_http.instances) == 1


def test_safe_client_can_follow_cross_origin_redirects_when_enabled(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        allow_cross_origin_redirects=True,
    )

    assert response.status_code == 200
    assert len(fake_http.instances) == 2


def test_safe_client_strips_sensitive_headers_on_cross_origin_redirect(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        allow_cross_origin_redirects=True,
        headers={
            "Authorization": "Bearer token",
            "Proxy-Authorization": "Proxy secret",
            "Cookie": "a=b",
            "X-Test": "value",
        },
    )

    second_headers = fake_http.instances[1].requests[0][3]
    assert "Authorization" not in second_headers
    assert "Proxy-Authorization" not in second_headers
    assert "Cookie" not in second_headers
    assert second_headers["X-Test"] == "value"


def test_safe_client_rebuilds_host_header_for_redirect_target(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "https://other.example:8443/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    harness.client.request(
        "GET",
        "https://callback.example/start",
        follow_redirects=True,
        allow_cross_origin_redirects=True,
    )

    assert fake_http.instances[0].requests[0][3]["Host"] == "callback.example"
    assert fake_http.instances[1].requests[0][3]["Host"] == "other.example:8443"


def test_safe_client_applies_response_size_limits_to_redirect_responses(fake_http):
    fake_http.response = FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),), body=b"123456")
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True, max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert len(fake_http.instances) == 1


def test_safe_client_applies_response_size_limits_to_final_redirected_response(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),), body=b"ok"),
        FakeHTTPResponse(status=200, reason="OK", body=b"123456"),
    ]
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/start", follow_redirects=True, max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert len(fake_http.instances) == 2


def test_safe_client_returns_non_redirect_responses_unchanged_with_redirects_enabled(fake_http):
    fake_http.response = FakeHTTPResponse(status=201, reason="Created", headers=(("X-Test", "a"),), body=b"created")
    harness = make_client()

    response = harness.client.request("POST", "https://callback.example/hook", body=b"payload", follow_redirects=True)

    assert response.status_code == 201
    assert response.reason == "Created"
    assert response.headers == (("X-Test", "a"),)
    assert response.body == b"created"


def test_safe_client_ignores_proxy_environment(monkeypatch, fake_http):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "")
    harness = make_client()

    harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert len(harness.connector.calls) == 1
    assert str(harness.connector.calls[0][0].address) == "93.184.216.34"


@pytest.mark.parametrize(
    ("tls_error", "code", "retryable"),
    [
        (ssl.CertificateError("certificate mismatch"), TLS_CERTIFICATE_FAILED, False),
        (ssl.SSLError("handshake failed"), TLS_FAILED, True),
    ],
)
def test_safe_client_maps_tls_failures(fake_http, tls_error, code, retryable):
    harness = make_client(tls_context=FakeTLSContext(error=tls_error))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == code
    assert error.value.retryable is retryable
    assert harness.connector.sockets[0].closed is True


def test_safe_client_maps_connection_timeout_and_does_not_use_http(fake_http):
    harness = make_client(connector=FakeConnector(error=socket.timeout("timed out")))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == CONNECTION_TIMEOUT
    assert error.value.retryable is True
    assert fake_http.instances == []


def test_safe_client_maps_connection_failure_after_all_validated_addresses(fake_http):
    harness = make_client(
        (("93.184.216.34", "2001:4860:4860::8888"),),
        connector=FakeConnector(error=OSError("connection refused")),
    )

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == CONNECTION_FAILED
    assert len(harness.connector.calls) == 2
    assert fake_http.instances == []


@pytest.mark.parametrize(
    ("request_error", "code"),
    [
        (socket.timeout("read timed out"), HTTP_TIMEOUT),
        (http.client.BadStatusLine("invalid status"), HTTP_PROTOCOL_FAILED),
        (OSError("connection reset"), HTTP_IO_FAILED),
    ],
)
def test_safe_client_maps_http_failures_without_secret_leakage(fake_http, request_error, code):
    fake_http.request_error = request_error
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request(
            "POST",
            "https://callback.example/hook?token=secret",
            headers={"Authorization": "Bearer secret"},
            body=b"secret body",
        )

    assert error.value.code == code
    assert "secret" not in str(error.value)
    assert fake_http.instances[0].closed is True


MAX_LENGTH_HOSTNAME = ".".join(["a" * 63] * 3 + ["a" * 61])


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
        ({"follow_redirects": 1}, INVALID_FOLLOW_REDIRECTS),
        ({"follow_redirects": "true"}, INVALID_FOLLOW_REDIRECTS),
        ({"allow_cross_origin_redirects": 1}, INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS),
        ({"allow_cross_origin_redirects": "true"}, INVALID_ALLOW_CROSS_ORIGIN_REDIRECTS),
        ({"max_redirects": -1}, INVALID_MAX_REDIRECTS),
        ({"max_redirects": True}, INVALID_MAX_REDIRECTS),
        ({"max_redirects": 1.5}, INVALID_MAX_REDIRECTS),
        ({"max_redirects": "5"}, INVALID_MAX_REDIRECTS),
        ({"max_redirects": None}, INVALID_MAX_REDIRECTS),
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


def test_safe_client_allows_horizontal_tab_in_header_values(fake_http):
    harness = make_client()

    harness.client.request("POST", "https://callback.example/hook", headers={"X-Test": "a\tb"})

    assert fake_http.instances[0].requests[0][3]["X-Test"] == "a\tb"


class WireSocket:
    """Records the bytes written by the real http.client and answers with an empty 200 response."""

    def __init__(self):
        self.sent = b""
        self.closed = False

    def sendall(self, data):
        self.sent += bytes(data)

    def makefile(self, mode):
        return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

    def close(self):
        self.closed = True


class WireConnector:
    def __init__(self):
        self.sockets = []

    def connect(self, address, timeout):
        self.sockets.append(WireSocket())
        return self.sockets[-1]


def make_wire_client():
    connector = WireConnector()
    client = SafeHTTPSClient(
        resolver=FakeResolver([("93.184.216.34",)]),
        connector=connector,
        ssl_context=cast(ssl.SSLContext, FakeTLSContext()),
    )
    return client, connector


ALL_HEADER_NAME_CHARACTERS = "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ALL_HEADER_VALUE_CHARACTERS = "".join(chr(code) for code in range(0x21, 0x7F)) + " \t" + "end"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("X-Test", "value"),
        ("X-Test", ""),
        ("X-Test", "a\tb"),
        ("X-Test", "a b"),
        (ALL_HEADER_NAME_CHARACTERS, "value"),
        ("X-Test", ALL_HEADER_VALUE_CHARACTERS),
        ("Authorization", "Bearer abc.def-ghi_jkl"),
    ],
)
def test_safe_client_serializes_accepted_headers_unchanged_on_the_wire(name, value):
    client, connector = make_wire_client()

    response = client.request("GET", "https://callback.example/hook", headers={name: value})

    assert response.status_code == 200
    assert f"\r\n{name}: {value}\r\n".encode("ascii") in connector.sockets[0].sent
    client.close()
    assert connector.sockets[0].closed is True


def test_safe_client_reuses_real_http_connection_for_keep_alive_response():
    client, connector = make_wire_client()

    first_response = client.request("GET", "https://callback.example/first")
    second_response = client.request("GET", "https://callback.example/second")

    assert first_response.status_code == 200
    assert second_response.status_code == 200
    assert len(connector.sockets) == 1
    assert connector.sockets[0].sent.count(b"GET") == 2

    client.close()

    assert connector.sockets[0].closed is True


@pytest.mark.parametrize(
    "name",
    [
        "X-\u00e9",
        "\u4e2d",
        "X-A: injected",
        "X-A:",
        ":X-A",
        "X Test",
        " X-Test",
        "X-Test ",
        "X/Test",
        "X(Test)",
        "X,Test",
        "X;Test",
        "X=Test",
        "X@Test",
        "X[Test]",
        "X{Test}",
        "X<Test>",
        "X?Test",
        'X"Test"',
        "X\\Test",
    ],
)
def test_safe_client_rejects_header_names_that_are_not_http_tokens(name):
    client, connector = make_wire_client()

    with pytest.raises(HTTPSPolicyError) as error:
        client.request("GET", "https://callback.example/hook", headers={name: "value"})

    assert error.value.code == INVALID_HEADER
    assert connector.sockets == []


@pytest.mark.parametrize("value", ["\u4e2d", "caf\u00e9", "\u00ff", "bad\x80value", "bad\x9fvalue", "emoji \U0001f600"])
def test_safe_client_rejects_non_ascii_header_values_before_network(value):
    client, connector = make_wire_client()

    with pytest.raises(HTTPSPolicyError) as error:
        client.request("GET", "https://callback.example/hook", headers={"X-Test": value})

    assert error.value.code == INVALID_HEADER
    assert connector.sockets == []


def make_real_response(raw):
    stream = io.BytesIO(raw)

    class RawSocket:
        def makefile(self, mode):
            return stream

    response = http.client.HTTPResponse(cast(socket.socket, RawSocket()))
    response.begin()
    return response, stream


def test_safe_client_returns_response_body_at_the_limit(fake_http):
    fake_http.response = FakeHTTPResponse(body=b"12345")
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert response.body == b"12345"
    assert fake_http.response.read_sizes == [6]


def test_safe_client_rejects_response_body_over_the_limit_after_a_bounded_read(fake_http):
    fake_http.response = FakeHTTPResponse(body=b"123456")
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert error.value.category == "transport"
    assert error.value.retryable is False
    assert error.value.details == {"max_response_bytes": 5}
    assert fake_http.response.read_sizes == [6]
    assert fake_http.instances[0].closed is True


def test_safe_client_rejects_oversized_content_length_without_reading_the_body(fake_http):
    fake_http.response = FakeHTTPResponse(body=b"123", length=6)
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert fake_http.response.read_sizes == []
    assert fake_http.instances[0].closed is True


def test_safe_client_limits_response_bodies_to_one_mebibyte_by_default(fake_http):
    fake_http.response = FakeHTTPResponse(body=b"x" * (1024 * 1024))
    harness = make_client()

    assert len(harness.client.request("GET", "https://callback.example/hook").body) == 1024 * 1024

    fake_http.response = FakeHTTPResponse(body=b"x" * (1024 * 1024 + 1))
    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook")

    assert error.value.code == RESPONSE_TOO_LARGE
    assert error.value.details == {"max_response_bytes": 1024 * 1024}


def test_safe_client_stops_reading_an_oversized_chunked_response_early(fake_http):
    raw = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3e8\r\n" + b"a" * 1000 + b"\r\n0\r\n\r\n"
    fake_http.response, stream = make_real_response(raw)
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert stream.tell() < 100


def test_safe_client_rejects_oversized_real_content_length_before_reading_the_body(fake_http):
    head = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n"
    fake_http.response, stream = make_real_response(head + b"a" * 1000)
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert error.value.code == RESPONSE_TOO_LARGE
    assert stream.tell() == len(head)


def test_safe_client_returns_real_response_body_within_the_limit(fake_http):
    fake_http.response, _stream = make_real_response(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nabc")
    harness = make_client()

    response = harness.client.request("GET", "https://callback.example/hook", max_response_bytes=5)

    assert response.body == b"abc"


@pytest.mark.parametrize("check_mode", [ssl.CERT_REQUIRED, ssl.CERT_OPTIONAL])
def test_safe_client_rejects_ssl_context_without_hostname_checking(check_mode):
    insecure_context = ssl.create_default_context()
    insecure_context.check_hostname = False
    insecure_context.verify_mode = check_mode

    with pytest.raises(HTTPSPolicyError) as error:
        SafeHTTPSClient(ssl_context=insecure_context)

    assert error.value.code == INSECURE_TLS_CONTEXT


def test_safe_client_default_ssl_context_is_hardened():
    client = SafeHTTPSClient(resolver=FakeResolver([("93.184.216.34",)]), connector=FakeConnector())

    assert client.ssl_context.minimum_version == ssl.TLSVersion.TLSv1_2
    assert client.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert client.ssl_context.check_hostname is True


def test_safe_client_rejects_empty_resolver_answers(fake_http):
    harness = make_client(((),))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook")

    assert error.value.code == DNS_NO_ADDRESSES
    assert error.value.retryable is True
    assert harness.connector.calls == []


def test_safe_client_propagates_resolver_security_errors_unchanged(fake_http):
    failure = HTTPSTransportError(DNS_NO_ADDRESSES, retryable=False)
    harness = make_client(resolver=FakeResolver([("93.184.216.34",)], error=failure))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook")

    assert error.value is failure


@pytest.mark.parametrize(
    ("records", "exception_type"),
    [
        ([getaddrinfo_record(socket.AF_INET, "93.184.216.34")], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET, ("93.184.216.34",))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET, (1234, 443))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET, ("93.184.216.34", "x"))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET, ("93.184.216.34", None))], "TypeError"),
        ([getaddrinfo_record(socket.AF_INET, ("not-an-ip", 443))], "HTTPSPolicyError"),
        ([getaddrinfo_record(socket.AF_INET, ("93.184.216.34", 0))], "HTTPSPolicyError"),
        ([getaddrinfo_record(socket.AF_INET6, ("2001:4860:4860::8888", 443, 0))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET6, (5, 443, 0, 0))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET6, ("2001:4860:4860::8888", 443, 0, "x"))], "ValueError"),
        ([getaddrinfo_record(socket.AF_INET6, ("fe80::1%eth0", 443, 0, 2))], "HTTPSPolicyError"),
    ],
)
def test_system_resolver_maps_malformed_records_to_transport_error(monkeypatch, records, exception_type):
    monkeypatch.setattr(safe_https.socket, "getaddrinfo", lambda *args, **kwargs: records)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.retryable is True
    assert error.value.details == {"exception_type": exception_type}


def test_system_resolver_maps_value_errors_from_getaddrinfo(monkeypatch):
    def failing_getaddrinfo(*args, **kwargs):
        raise ValueError("embedded null character")

    monkeypatch.setattr(safe_https.socket, "getaddrinfo", failing_getaddrinfo)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details == {"exception_type": "ValueError"}


def test_system_resolver_ignores_non_internet_address_families(monkeypatch):
    records = [
        getaddrinfo_record(socket.AF_UNIX, "/tmp/socket"),
        getaddrinfo_record(socket.AF_INET, ("93.184.216.34", 443)),
    ]
    monkeypatch.setattr(safe_https.socket, "getaddrinfo", lambda *args, **kwargs: records)

    addresses = SystemAddressResolver().resolve("callback.example", 443)
    assert [str(address.address) for address in addresses] == ["93.184.216.34"]

    monkeypatch.setattr(safe_https.socket, "getaddrinfo", lambda *args, **kwargs: records[:1])
    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_NO_ADDRESSES


@pytest.mark.parametrize(
    ("connect_error", "code"),
    [
        (socket.timeout("timed out"), CONNECTION_TIMEOUT),
        (TimeoutError("timed out"), CONNECTION_TIMEOUT),
        (ConnectionRefusedError("refused"), CONNECTION_FAILED),
        (OSError("unreachable"), CONNECTION_FAILED),
    ],
)
def test_socket_connector_maps_connect_failures_and_closes_socket(monkeypatch, connect_error, code):
    created = []

    class FailingSocket:
        def __init__(self, *args):
            self.closed = False
            created.append(self)

        def settimeout(self, timeout):
            pass

        def connect(self, sockaddr):
            raise connect_error

        def close(self):
            self.closed = True

    monkeypatch.setattr(safe_https.socket, "socket", FailingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34"), 1.0)

    assert error.value.code == code
    assert error.value.retryable is True
    assert error.value.details == {"exception_type": type(connect_error).__name__}
    assert created[0].closed is True


def test_socket_connector_maps_socket_creation_failure(monkeypatch):
    def failing_socket(*args):
        raise OSError("too many open files")

    monkeypatch.setattr(safe_https.socket, "socket", failing_socket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34"), 1.0)

    assert error.value.code == CONNECTION_FAILED
    assert error.value.details == {"exception_type": "OSError"}


@pytest.mark.parametrize(
    "first_error",
    [
        HTTPSTransportError(CONNECTION_FAILED),
        HTTPSTransportError(CONNECTION_TIMEOUT),
        socket.timeout("timed out"),
        OSError("connection refused"),
    ],
)
def test_safe_client_tries_next_address_after_connection_failure(fake_http, first_error):
    harness = make_client(
        (("93.184.216.34", "2001:4860:4860::8888"),),
        connector=ScriptedConnector([first_error, None]),
    )

    response = harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert response.status_code == 200
    assert [call[0].sockaddr[0] for call in harness.connector.calls] == ["93.184.216.34", "2001:4860:4860::8888"]
    assert harness.tls_context.calls == [(harness.connector.sockets[0], "callback.example")]


def test_safe_client_caps_connection_attempts_after_validating_all_answers(fake_http):
    addresses = ("93.184.216.34", "93.184.216.35", "93.184.216.36", "93.184.216.37", "93.184.216.38")
    harness = make_client(
        (addresses,),
        connector=ScriptedConnector([OSError("refused"), OSError("refused"), OSError("refused"), OSError("refused"), None]),
        max_connection_attempts=4,
    )

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("GET", "https://callback.example/hook")

    assert error.value.code == CONNECTION_FAILED
    assert len(harness.connector.calls) == 4
    assert [str(call[0].address) for call in harness.connector.calls] == list(addresses[:4])


def test_safe_client_rejects_an_unsafe_answer_even_when_beyond_attempt_cap(fake_http):
    addresses = ("93.184.216.34", "93.184.216.35", "93.184.216.36", "93.184.216.37", "10.0.0.1")
    harness = make_client((addresses,), max_connection_attempts=4)

    with pytest.raises(HTTPSPolicyError) as error:
        harness.client.request("GET", "https://callback.example/hook")

    assert error.value.code == MIXED_DNS_ANSWERS
    assert harness.connector.calls == []


def test_safe_client_does_not_try_next_address_after_other_connector_errors(fake_http):
    harness = make_client(
        (("93.184.216.34", "2001:4860:4860::8888"),),
        connector=ScriptedConnector([HTTPSTransportError(TLS_FAILED), None]),
    )

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == TLS_FAILED
    assert len(harness.connector.calls) == 1
    assert fake_http.instances == []


@pytest.mark.parametrize(
    ("errors", "code"),
    [
        ([socket.timeout("timed out"), OSError("refused")], CONNECTION_FAILED),
        ([OSError("refused"), socket.timeout("timed out")], CONNECTION_TIMEOUT),
    ],
)
def test_safe_client_reports_the_last_connection_error(fake_http, errors, code):
    harness = make_client(
        (("93.184.216.34", "2001:4860:4860::8888"),),
        connector=ScriptedConnector(errors),
    )

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == code
    assert len(harness.connector.calls) == 2


@pytest.mark.parametrize("tls_error", [TimeoutError("handshake timed out"), OSError("connection reset")])
def test_safe_client_maps_non_ssl_handshake_errors_to_retryable_tls_failure(fake_http, tls_error):
    harness = make_client(tls_context=FakeTLSContext(error=tls_error))

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request("POST", "https://callback.example/hook", body=b"payload")

    assert error.value.code == TLS_FAILED
    assert error.value.retryable is True
    assert error.value.details == {"exception_type": type(tls_error).__name__}
    assert harness.connector.sockets[0].closed is True


def test_security_error_details_are_immutable():
    with pytest.raises(HTTPSPolicyError) as error:
        parse_https_url("http://example.com")

    with pytest.raises(TypeError):
        cast(dict[str, object], error.value.details)["leak"] = "value"
