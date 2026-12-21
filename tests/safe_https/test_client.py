# ruff: noqa: F401
import dataclasses
import http.client
import io
import ipaddress
import math
import socket
import ssl
from typing import NamedTuple, cast

import dns.exception
import dns.name
import dns.rdatatype
import dns.resolver
import notifications_utils._safe_https.client as https_client
import notifications_utils._safe_https.connector as https_connector
import notifications_utils._safe_https.resolver as https_resolver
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
    DNSAddressResolver,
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
    redirect_policy,
)


def test_system_resolver_requests_uncached_a_and_aaaa_answers(monkeypatch):
    calls = []

    def fake_getaddrinfo(hostname, port, **kwargs):
        calls.append((hostname, port, kwargs))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("2001:4860:4860::8888", port, 0, 0)),
        ]

    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", fake_getaddrinfo)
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

    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", failing_getaddrinfo)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.category == "transport"
    assert error.value.retryable is True
    assert error.value.details == {
        "exception_type": "gaierror",
        "hostname": "callback.example",
        "port": 443,
    }
    assert "secret host detail" not in str(error.value)


def test_system_resolver_maps_empty_answers_to_transport_error(monkeypatch):
    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", lambda *args, **kwargs: [])

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_NO_ADDRESSES
    assert error.value.retryable is True
    assert error.value.details == {
        "hostname": "callback.example",
        "port": 443,
    }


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

    monkeypatch.setattr(https_connector.socket, "socket", RecordingSocket)
    address = ResolvedAddress.from_ip("93.184.216.34", 8443)

    connected_socket = SocketAddressConnector().connect(address, 2.5)

    assert connected_socket is created[0]
    assert created[0].args == (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    assert created[0].timeout == 2.5
    assert created[0].connected_to == ("93.184.216.34", 8443)


@pytest.mark.parametrize(
    ("address", "peer", "details"),
    [
        (
            ResolvedAddress.from_ip("93.184.216.34"),
            ("93.184.216.35", 443),
            {
                "actual_address": "93.184.216.35",
                "expected_address": "93.184.216.34",
                "actual_port": 443,
                "expected_port": 443,
            },
        ),
        (
            ResolvedAddress.from_ip("93.184.216.34", 8443),
            ("93.184.216.34", 443),
            {
                "actual_address": "93.184.216.34",
                "expected_address": "93.184.216.34",
                "actual_port": 443,
                "expected_port": 8443,
            },
        ),
    ],
)
def test_socket_connector_rejects_peer_mismatch(monkeypatch, address, peer, details):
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
            return peer

        def close(self):
            self.closed = True

    monkeypatch.setattr(https_connector.socket, "socket", RewritingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(address, 2.5)

    assert error.value.code == PEER_ADDRESS_MISMATCH
    assert error.value.retryable is False
    assert error.value.details == details
    assert created[0].closed is True


@pytest.mark.parametrize(
    "peer",
    [
        ("93.184.216.34", "443"),
        ("not-an-ip", 443),
        ("93.184.216.34", 0),
        ("93.184.216.34", True),
        (),
    ],
)
def test_socket_connector_rejects_invalid_connected_peer(monkeypatch, peer):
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
            return peer

        def close(self):
            self.closed = True

    monkeypatch.setattr(https_connector.socket, "socket", RewritingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34"), 2.5)

    assert error.value.code == HTTP_IO_FAILED
    assert error.value.retryable is False
    assert error.value.details == {"reason": "invalid_connected_peer"}
    assert created[0].closed is True


def test_socket_connector_revalidates_address_before_opening_socket(monkeypatch):
    monkeypatch.setattr(https_connector.socket, "socket", lambda *args: pytest.fail("socket must not open"))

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
    assert error.value.details == {
        "exception_type": "RuntimeError",
        "hostname": "callback.example",
        "port": 443,
    }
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
        https_client,
        "DNSAddressResolver",
        lambda: pytest.fail("DNSAddressResolver must not be used when resolver is injected"),
    )
    monkeypatch.setattr(
        https_client,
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
        https_client,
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
    monkeypatch.setattr(https_client, "_MAX_IDLE_CONNECTIONS", 1)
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
    monkeypatch.setattr(https_client, "_IDLE_CONNECTION_TIMEOUT_SECONDS", 0.0)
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


def test_connection_pool_updates_real_socket_timeout_on_reuse(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(will_close=False),
        FakeHTTPResponse(will_close=False),
    ]
    harness = make_client()
    harness.client.request("GET", "https://callback.example/first")

    pooled_connection = harness.client._connection_pool._idle_connections[("https", "callback.example", 443)][0]
    pooled_connection.connection.sock = socket.socket()

    harness.client.request("GET", "https://callback.example/second", timeout=2.5)

    assert pooled_connection.connection.sock.gettimeout() == 2.5
    harness.client.close()


def test_connection_pool_closes_connections_without_sockets():
    pool = https_client._ConnectionPool()
    connection = FakeHTTPConnection("callback.example", 443, 1.0)
    pooled_connection = https_client._PooledConnection(
        origin=("https", "callback.example", 443),
        address=ResolvedAddress.from_ip("93.184.216.34"),
        connection=cast(http.client.HTTPConnection, connection),
        last_used=0.0,
    )

    pool.release(pooled_connection)

    assert connection.closed is True


def test_safe_client_rejects_an_empty_connection_attempt_list():
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client._connect((), 1.0)

    assert error.value.code == CONNECTION_FAILED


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

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

    assert response.status_code == 200
    assert [request[1] for request in [connection.requests[0] for connection in fake_http.instances]] == ["/start", "/next"]
    assert harness.resolver.calls == [("callback.example", 443), ("callback.example", 443)]
    assert [str(call[0].address) for call in harness.connector.calls] == ["93.184.216.34", "93.184.216.35"]


def test_safe_client_redirect_policy_controls_redirect_behavior(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client((("93.184.216.34",), ("93.184.216.35",)))

    response = harness.client.get(
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

    assert response.status_code == 200
    assert [request[1] for request in [connection.requests[0] for connection in fake_http.instances]] == ["/start", "/next"]


def test_safe_client_follows_absolute_https_redirect_when_enabled(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=301, reason="Moved Permanently", headers=(("Location", "https://callback.example/next"),)),
        FakeHTTPResponse(status=200, reason="OK", body=b"done"),
    ]
    harness = make_client()

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

    assert response.status_code == 200
    assert [request[1] for request in [connection.requests[0] for connection in fake_http.instances]] == ["/start", "/next"]


def test_safe_client_convenience_post_matches_request_arguments(fake_http):
    harness = make_client()

    response = harness.client.post(
        "https://callback.example/hook",
        headers={"Content-Type": "application/json"},
        body=b"payload",
    )

    assert response.status_code == 200
    assert fake_http.instances[0].requests[0][0:4] == (
        "POST",
        "/hook",
        b"payload",
        {"Content-Type": "application/json", "Host": "callback.example"},
    )


def test_safe_client_does_not_follow_unsupported_redirect_status(fake_http):
    fake_http.response = FakeHTTPResponse(status=304, reason="Not Modified", headers=(("Location", "/next"),))
    harness = make_client()

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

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

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(follow_redirects=False),
    )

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

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

    assert response.status_code == 304
    assert response.headers == (("Location", "/next"), ("location", "/other"))
    assert len(fake_http.instances) == 1


def test_safe_client_returns_supported_redirect_without_location(fake_http):
    fake_http.response = FakeHTTPResponse(status=302, reason="Found")
    harness = make_client()

    response = harness.client.request(
        "GET",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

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
        harness.client.request(
            "GET",
            "https://callback.example/start",
            redirect_policy=redirect_policy(),
        )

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
        harness.client.request(
            "GET",
            "https://callback.example/start",
            redirect_policy=redirect_policy(),
        )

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
        redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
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
            redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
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
        redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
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
        harness.client.request(
            "GET",
            "https://callback.example/start",
            redirect_policy=redirect_policy(max_redirects=1),
        )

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
        harness.client.request(
            "GET",
            "https://callback.example/start",
            redirect_policy=redirect_policy(max_redirects=5),
        )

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
        harness.client.request(
            "GET",
            "https://callback.example/start?token=secret",
            redirect_policy=redirect_policy(max_redirects=5),
        )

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

    harness.client.request(
        "PATCH",
        "https://callback.example/start",
        body=b"payload",
        redirect_policy=redirect_policy(),
    )

    assert fake_http.instances[0].requests[0][0:3] == ("PATCH", "/start", b"payload")
    assert fake_http.instances[1].requests[0][0:3] == ("PATCH", "/next", b"payload")


def test_safe_client_converts_303_post_to_get_and_drops_body(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=303, reason="See Other", headers=(("Location", "/next"),)),
        FakeHTTPResponse(status=200, reason="OK"),
    ]
    harness = make_client()

    harness.client.request(
        "POST",
        "https://callback.example/start",
        body=b"payload",
        redirect_policy=redirect_policy(),
    )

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
        redirect_policy=redirect_policy(),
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

    harness.client.request(
        "HEAD",
        "https://callback.example/start",
        redirect_policy=redirect_policy(),
    )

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

    harness.client.request(
        method,
        "https://callback.example/start",
        body=body,
        redirect_policy=redirect_policy(),
    )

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
        redirect_policy=redirect_policy(),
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
        harness.client.request(
            "GET",
            "https://callback.example/start",
            redirect_policy=redirect_policy(),
        )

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
        redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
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
        redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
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
        redirect_policy=redirect_policy(allow_cross_origin_redirects=True),
    )

    assert fake_http.instances[0].requests[0][3]["Host"] == "callback.example"
    assert fake_http.instances[1].requests[0][3]["Host"] == "other.example:8443"


def test_safe_client_applies_response_size_limits_to_redirect_responses(fake_http):
    fake_http.response = FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),), body=b"123456")
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request(
            "GET",
            "https://callback.example/start",
            max_response_bytes=5,
            redirect_policy=redirect_policy(),
        )

    assert error.value.code == RESPONSE_TOO_LARGE
    assert len(fake_http.instances) == 1


def test_safe_client_applies_response_size_limits_to_final_redirected_response(fake_http):
    fake_http.responses = [
        FakeHTTPResponse(status=302, reason="Found", headers=(("Location", "/next"),), body=b"ok"),
        FakeHTTPResponse(status=200, reason="OK", body=b"123456"),
    ]
    harness = make_client()

    with pytest.raises(HTTPSTransportError) as error:
        harness.client.request(
            "GET",
            "https://callback.example/start",
            max_response_bytes=5,
            redirect_policy=redirect_policy(),
        )

    assert error.value.code == RESPONSE_TOO_LARGE
    assert len(fake_http.instances) == 2


def test_safe_client_returns_non_redirect_responses_unchanged_with_redirects_enabled(fake_http):
    fake_http.response = FakeHTTPResponse(status=201, reason="Created", headers=(("X-Test", "a"),), body=b"created")
    harness = make_client()

    response = harness.client.request(
        "POST",
        "https://callback.example/hook",
        body=b"payload",
        redirect_policy=redirect_policy(),
    )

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
    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", lambda *args, **kwargs: records)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.retryable is True
    assert error.value.details == {
        "exception_type": exception_type,
        "hostname": "callback.example",
        "port": 443,
    }


def test_system_resolver_maps_value_errors_from_getaddrinfo(monkeypatch):
    def failing_getaddrinfo(*args, **kwargs):
        raise ValueError("embedded null character")

    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", failing_getaddrinfo)

    with pytest.raises(HTTPSTransportError) as error:
        SystemAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details == {
        "exception_type": "ValueError",
        "hostname": "callback.example",
        "port": 443,
    }


def test_system_resolver_ignores_non_internet_address_families(monkeypatch):
    records = [
        getaddrinfo_record(socket.AF_UNIX, "/tmp/socket"),
        getaddrinfo_record(socket.AF_INET, ("93.184.216.34", 443)),
    ]
    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", lambda *args, **kwargs: records)

    addresses = SystemAddressResolver().resolve("callback.example", 443)
    assert [str(address.address) for address in addresses] == ["93.184.216.34"]

    monkeypatch.setattr(https_resolver.socket, "getaddrinfo", lambda *args, **kwargs: records[:1])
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

    monkeypatch.setattr(https_connector.socket, "socket", FailingSocket)

    with pytest.raises(HTTPSTransportError) as error:
        SocketAddressConnector().connect(ResolvedAddress.from_ip("93.184.216.34"), 1.0)

    assert error.value.code == code
    assert error.value.retryable is True
    assert error.value.details == {"exception_type": type(connect_error).__name__}
    assert created[0].closed is True


def test_socket_connector_maps_socket_creation_failure(monkeypatch):
    def failing_socket(*args):
        raise OSError("too many open files")

    monkeypatch.setattr(https_connector.socket, "socket", failing_socket)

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


def test_safe_client_defaults_to_dns_resolver_and_accepts_system_resolver():
    default_client = SafeHTTPSClient()
    fallback_client = SafeHTTPSClient(resolver=SystemAddressResolver())

    assert isinstance(default_client.resolver, DNSAddressResolver)
    assert default_client.resolver.timeout == 2.0
    assert default_client.resolver.lifetime == 5.0
    assert isinstance(fallback_client.resolver, SystemAddressResolver)


@pytest.mark.parametrize(
    "invalid_value",
    [0, -1.0, True, False, math.nan, math.inf, "2.0", None],
)
def test_dns_resolver_rejects_invalid_timeout_and_lifetime(invalid_value):
    with pytest.raises(HTTPSPolicyError) as timeout_error:
        DNSAddressResolver(timeout=cast(float, invalid_value))
    with pytest.raises(HTTPSPolicyError) as lifetime_error:
        DNSAddressResolver(lifetime=cast(float, invalid_value))

    assert timeout_error.value.code == INVALID_TIMEOUT
    assert lifetime_error.value.code == INVALID_TIMEOUT


class _FakeDNSRecord:
    def __init__(self, address: object) -> None:
        self.address = address


def test_dns_resolver_queries_uncached_root_anchored_a_and_aaaa_and_interleaves_answers(monkeypatch):
    created_resolvers: list["_FakeStubResolver"] = []

    class _FakeStubResolver:
        def __init__(self) -> None:
            self.cache: object = "unexpected"
            self.search: list[object] = ["svc.cluster.local"]
            self.use_search_by_default = True
            self.timeout = 0.0
            self.lifetime = 0.0
            self.calls: list[tuple[dns.name.Name, dns.rdatatype.RdataType, bool, float, bool]] = []
            created_resolvers.append(self)

        def resolve(self, qname, rdtype, *, raise_on_no_answer, lifetime, search):
            self.calls.append((qname, rdtype, raise_on_no_answer, lifetime, search))
            if rdtype == dns.rdatatype.A:
                return [
                    _FakeDNSRecord("93.184.216.34"),
                    _FakeDNSRecord("93.184.216.34"),
                    _FakeDNSRecord("93.184.216.35"),
                ]
            assert rdtype == dns.rdatatype.AAAA
            return [
                _FakeDNSRecord("2001:4860:4860::8888"),
                _FakeDNSRecord("2001:4860:4860::8844"),
            ]

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _FakeStubResolver)
    clock_values = iter([100.0, 100.2, 101.5])
    monkeypatch.setattr(https_resolver.time, "monotonic", lambda: next(clock_values))

    resolver = DNSAddressResolver(timeout=1.5, lifetime=4.0)
    addresses = resolver.resolve("callback.example", 8443)

    assert [str(address.address) for address in addresses] == [
        "93.184.216.34",
        "2001:4860:4860::8888",
        "93.184.216.35",
        "2001:4860:4860::8844",
    ]
    assert all(address.port == 8443 for address in addresses)
    assert len(created_resolvers) == 1
    stub = created_resolvers[0]
    assert stub.cache is None
    assert stub.search == []
    assert stub.use_search_by_default is False
    assert stub.timeout == 1.5
    assert stub.lifetime == 4.0
    expected_qname = dns.name.from_text("callback.example", dns.name.root)
    assert stub.calls == [
        (expected_qname, dns.rdatatype.A, False, pytest.approx(3.8), False),
        (expected_qname, dns.rdatatype.AAAA, False, pytest.approx(2.5), False),
    ]


def test_dns_resolver_accepts_single_stack_answers_and_rejects_empty_answers(monkeypatch):
    answers: dict[dns.rdatatype.RdataType, list[_FakeDNSRecord]] = {
        dns.rdatatype.A: [],
        dns.rdatatype.AAAA: [_FakeDNSRecord("2001:4860:4860::8888")],
    }

    class _FakeStubResolver:
        def resolve(self, qname, rdtype, **kwargs):
            return answers[rdtype]

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _FakeStubResolver)

    ipv6_only = DNSAddressResolver().resolve("callback.example", 443)
    assert [str(address.address) for address in ipv6_only] == ["2001:4860:4860::8888"]

    answers[dns.rdatatype.AAAA] = []
    with pytest.raises(HTTPSTransportError) as empty_error:
        DNSAddressResolver().resolve("callback.example", 443)

    assert empty_error.value.code == DNS_NO_ADDRESSES
    assert empty_error.value.retryable is True
    assert empty_error.value.details == {"hostname": "callback.example", "port": 443}


def test_dns_resolver_maps_no_answer_exception_to_dns_no_addresses(monkeypatch):
    class _NoAnswerResolver:
        def resolve(self, *args, **kwargs):
            raise dns.resolver.NoAnswer()

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _NoAnswerResolver)

    with pytest.raises(HTTPSTransportError) as error:
        DNSAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_NO_ADDRESSES
    assert error.value.details == {"hostname": "callback.example", "port": 443}


def test_dns_resolver_enforces_shared_lifetime_budget_before_second_query(monkeypatch):
    calls: list[dns.rdatatype.RdataType] = []

    class _SlowAResolver:
        def resolve(self, qname, rdtype, **kwargs):
            calls.append(rdtype)
            return [_FakeDNSRecord("93.184.216.34")]

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _SlowAResolver)
    clock_values = iter([10.0, 10.1, 15.0])
    monkeypatch.setattr(https_resolver.time, "monotonic", lambda: next(clock_values))

    with pytest.raises(HTTPSTransportError) as error:
        DNSAddressResolver(timeout=2.0, lifetime=5.0).resolve("callback.example", 443)

    assert calls == [dns.rdatatype.A]
    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.retryable is True
    assert error.value.details == {
        "exception_type": "LifetimeTimeout",
        "hostname": "callback.example",
        "port": 443,
    }


@pytest.mark.parametrize(
    ("second_query_error", "expected_type"),
    [
        (dns.resolver.LifetimeTimeout(), "LifetimeTimeout"),
        (dns.resolver.NoNameservers(), "NoNameservers"),
        (dns.resolver.NXDOMAIN(), "NXDOMAIN"),
        (dns.resolver.NoResolverConfiguration("secret path"), "NoResolverConfiguration"),
    ],
)
def test_dns_resolver_fails_closed_when_second_family_query_errors(monkeypatch, second_query_error, expected_type):
    class _PartialFailureResolver:
        def resolve(self, qname, rdtype, **kwargs):
            if rdtype == dns.rdatatype.A:
                return [_FakeDNSRecord("93.184.216.34")]
            raise second_query_error

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _PartialFailureResolver)

    with pytest.raises(HTTPSTransportError) as error:
        DNSAddressResolver().resolve("callback.example", 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.retryable is True
    assert error.value.details == {
        "exception_type": expected_type,
        "hostname": "callback.example",
        "port": 443,
    }
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "bad_hostname",
    ["", ".", "example..com", "callback\\example", "éxample.com", "bad\x00host"],
)
def test_dns_resolver_rejects_invalid_hostnames_as_transport_errors(bad_hostname):
    with pytest.raises(HTTPSTransportError) as error:
        DNSAddressResolver().resolve(bad_hostname, 443)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details["hostname"] == bad_hostname
    assert error.value.details["port"] == 443


@pytest.mark.parametrize(
    ("a_records", "aaaa_records", "port", "expected_type"),
    [
        ([_FakeDNSRecord(123)], [], 443, "ValueError"),
        ([_FakeDNSRecord("2001:4860:4860::8888")], [], 443, "ValueError"),
        ([], [_FakeDNSRecord("93.184.216.34")], 443, "ValueError"),
        ([_FakeDNSRecord("not-an-ip")], [], 443, "HTTPSPolicyError"),
        ([], [_FakeDNSRecord("fe80::1%eth0")], 443, "HTTPSPolicyError"),
        ([_FakeDNSRecord("93.184.216.34")], [], 0, "HTTPSPolicyError"),
    ],
)
def test_dns_resolver_maps_malformed_records_to_transport_error(
    monkeypatch,
    a_records,
    aaaa_records,
    port,
    expected_type,
):
    class _MalformedRecordResolver:
        def resolve(self, qname, rdtype, **kwargs):
            return a_records if rdtype == dns.rdatatype.A else aaaa_records

    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _MalformedRecordResolver)

    with pytest.raises(HTTPSTransportError) as error:
        DNSAddressResolver().resolve("callback.example", port)

    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.details == {
        "exception_type": expected_type,
        "hostname": "callback.example",
        "port": port,
    }


def test_dns_resolver_reuses_cached_stdlib_resolver_configuration(monkeypatch):
    init_count = 0

    class _CountingStdlibResolver:
        def __init__(self) -> None:
            nonlocal init_count
            init_count += 1
            self.cache: object = None
            self.search: list[object] = []
            self.use_search_by_default = False
            self.timeout = 0.0
            self.lifetime = 0.0

        def resolve(self, qname, rdtype, **kwargs):
            return [_FakeDNSRecord("93.184.216.34")] if rdtype == dns.rdatatype.A else []

    monkeypatch.setattr(https_resolver, "_configured_dns_resolvers", {})
    monkeypatch.setattr(https_resolver, "_STDLIB_DNS_RESOLVER_CLS", _CountingStdlibResolver)
    monkeypatch.setattr(https_resolver.dns.resolver, "Resolver", _CountingStdlibResolver)

    first = DNSAddressResolver().resolve("callback.example", 443)
    second = DNSAddressResolver().resolve("other.example", 443)

    assert init_count == 1
    assert [str(address.address) for address in first] == ["93.184.216.34"]
    assert [str(address.address) for address in second] == ["93.184.216.34"]


def test_dns_resolver_bounds_wall_time_against_unresponsive_udp_server():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent_dns_server:
        silent_dns_server.bind(("127.0.0.1", 0))
        _, port = silent_dns_server.getsockname()

        resolver = DNSAddressResolver(timeout=0.05, lifetime=0.12)
        stub = dns.resolver.Resolver(configure=False)
        stub.nameservers = ["127.0.0.1"]
        stub.nameserver_ports = {"127.0.0.1": port}
        stub.cache = None
        stub.search = []
        stub.use_search_by_default = False
        stub.timeout = resolver.timeout
        stub.lifetime = resolver.lifetime
        resolver._dns_resolver = stub

        start = https_resolver.time.monotonic()
        with pytest.raises(HTTPSTransportError) as error:
            resolver.resolve("callback.example", 443)
        elapsed = https_resolver.time.monotonic() - start

    assert elapsed < 1.0
    assert error.value.code == DNS_RESOLUTION_FAILED
    assert error.value.retryable is True
    assert error.value.details == {
        "exception_type": "LifetimeTimeout",
        "hostname": "callback.example",
        "port": 443,
    }
