import http.client
import io
import socket
import ssl
from typing import NamedTuple, cast

import notifications_utils._safe_https.client as https_client
import pytest
from notifications_utils.safe_https import HTTPSRedirectPolicy, ResolvedAddress, SafeHTTPSClient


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
    monkeypatch.setattr(https_client.http.client, "HTTPConnection", FakeHTTPConnection)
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


def redirect_policy(
    *,
    follow_redirects: bool = True,
    max_redirects: int = 5,
    allow_cross_origin_redirects: bool = False,
) -> HTTPSRedirectPolicy:
    return HTTPSRedirectPolicy(
        follow_redirects=follow_redirects,
        max_redirects=max_redirects,
        allow_cross_origin_redirects=allow_cross_origin_redirects,
    )


ALL_HEADER_NAME_CHARACTERS = "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
ALL_HEADER_VALUE_CHARACTERS = "".join(chr(code) for code in range(0x21, 0x7F)) + " \t" + "end"
MAX_LENGTH_HOSTNAME = ".".join(["a" * 63] * 3 + ["a" * 61])


def make_real_response(raw):
    stream = io.BytesIO(raw)

    class RawSocket:
        def makefile(self, mode):
            return stream

    response = http.client.HTTPResponse(cast(socket.socket, RawSocket()))
    response.begin()
    return response, stream
