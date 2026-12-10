import ipaddress
import socket
from typing import cast

import pytest
from notifications_utils.safe_https import (
    INVALID_PORT,
    INVALID_RESOLVED_ADDRESS,
    IPV4_MAPPED_IPV6,
    METADATA_ADDRESS,
    MIXED_DNS_ANSWERS,
    NO_ADDRESSES,
    UNSAFE_ADDRESS,
    HTTPSPolicyError,
    ResolvedAddress,
    validate_address,
    validate_resolved_addresses,
)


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
    assert ResolvedAddress.from_ip("2001:4860:4860::8888", 8443, 2).sockaddr == (
        "2001:4860:4860::8888",
        8443,
        0,
        2,
    )


@pytest.mark.parametrize("family,port", [(socket.AF_UNIX, 443), (socket.AF_INET, 0)])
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
