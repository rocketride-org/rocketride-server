# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Unit tests for ai.egress.destination: where open egress may connect.

No test touches the network: names resolve through a stand-in resolver that
answers in ``socket.getaddrinfo``'s shape.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest

from ai.egress.destination import (
    REFUSAL_REASONS,
    DestinationRefused,
    NameUnresolved,
    check_address,
    check_proxy_name,
    host_name,
    resolve_destination,
)


def _answers(*addresses):
    """A resolver that answers with these addresses, in getaddrinfo's shape."""

    def resolve(host, port, **_kwargs):
        out = []
        for address in addresses:
            if ':' in address:
                out.append((socket.AF_INET6, socket.SOCK_STREAM, 6, '', (address, port, 0, 0)))
            else:
                out.append((socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)))
        return out

    return resolve


def _fails(host, port, **_kwargs):
    raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')


@pytest.mark.parametrize(
    'address',
    [
        '0.0.0.0',
        '127.0.0.1',
        '127.8.8.8',
        '10.0.0.1',
        '172.16.5.4',
        '192.168.1.1',
        '169.254.169.254',  # the cloud metadata address
        '100.64.0.1',  # carrier-grade NAT
        '192.0.2.10',  # documentation
        '198.18.0.1',  # benchmarking
        '224.0.0.1',
        '239.255.255.250',
        '240.0.0.1',
        '255.255.255.255',
        '::',
        '::1',
        'fe80::1',
        'fc00::1',
        'fd12:3456::1',
        'ff02::1',
        '2001:db8::1',  # documentation
        '::ffff:10.0.0.1',  # IPv4-mapped private
        '::ffff:127.0.0.1',
        '64:ff9b::a9fe:a9fe',  # NAT64 of 169.254.169.254
        '64:ff9b::0a00:0001',  # NAT64 of 10.0.0.1
        '2002:0a00:0001::1',  # 6to4 of 10.0.0.1
    ],
)
def test_addresses_that_are_not_public_are_refused(address):
    with pytest.raises(DestinationRefused):
        check_address(address)


@pytest.mark.parametrize(
    'address, reason',
    [
        ('fec0::1', 'site-local'),  # is_global is True for it on Python 3.10
        ('feff::1', 'site-local'),
        ('4000::1', 'reserved'),  # outside 2000::/3, unallocated; is_global is True too
        ('e000::1', 'reserved'),
        ('::7f00:1', 'reserved'),  # IPv4-compatible ::127.0.0.1, deprecated
    ],
)
def test_ipv6_site_local_and_reserved_addresses_are_refused(address, reason):
    with pytest.raises(DestinationRefused, match=reason):
        check_address(address)
    with pytest.raises(DestinationRefused, match=reason):
        resolve_destination('odd.example', 443, resolver=_answers(address))


@pytest.mark.parametrize(
    'address',
    [
        '93.184.215.14',
        '1.1.1.1',
        '2606:4700:4700::1111',
        '2a00:1450:4001:81a::200e',
        '64:ff9b::0101:0101',  # NAT64 of 1.1.1.1: in reserved ::/8, judged by the IPv4 address it carries
        '::ffff:1.1.1.1',  # IPv4-mapped, the same
    ],
)
def test_public_addresses_pass(address):
    assert check_address(address) == ipaddress.ip_address(address)


def test_the_cluster_ranges_the_caller_names_are_refused():
    with pytest.raises(DestinationRefused, match='cluster'):
        check_address('34.118.224.5', extra_refused=['34.118.224.0/20'])
    assert check_address('34.118.240.5', extra_refused=['34.118.224.0/20'])


def test_a_name_is_not_a_literal_address():
    with pytest.raises(DestinationRefused):
        check_address('example.com')


def test_a_name_resolving_to_public_addresses_returns_them_without_repeats():
    resolver = _answers('93.184.215.14', '93.184.215.14', '2606:2800:21f:cb07:6820:80da:af6b:8b2c')
    got = resolve_destination('example.com', 443, resolver=resolver)
    assert got == [
        ipaddress.ip_address('93.184.215.14'),
        ipaddress.ip_address('2606:2800:21f:cb07:6820:80da:af6b:8b2c'),
    ]


def test_a_name_resolving_to_a_private_address_is_refused():
    with pytest.raises(DestinationRefused, match='internal.example'):
        resolve_destination('internal.example', 80, resolver=_answers('10.1.2.3'))


def test_a_name_with_any_refused_answer_is_refused_as_a_whole():
    # mixed answers are what a rebinding attack looks like
    with pytest.raises(DestinationRefused):
        resolve_destination('rebind.example', 80, resolver=_answers('93.184.215.14', '127.0.0.1'))


def test_localhost_is_refused_by_what_it_resolves_to():
    with pytest.raises(DestinationRefused):
        resolve_destination('localhost', 80, resolver=_answers('127.0.0.1', '::1'))


def test_a_name_that_does_not_resolve_is_refused():
    with pytest.raises(DestinationRefused, match='does not resolve'):
        resolve_destination('nowhere.invalid', 80, resolver=_fails)


def test_a_name_with_no_answer_is_refused():
    with pytest.raises(DestinationRefused, match='no address'):
        resolve_destination('empty.example', 80, resolver=_answers())


def test_a_literal_address_is_checked_without_resolving():
    def never(*_a, **_k):
        raise AssertionError('a literal address must not be resolved')

    assert resolve_destination('1.1.1.1', 443, resolver=never) == [ipaddress.ip_address('1.1.1.1')]
    assert resolve_destination('[2606:4700:4700::1111]', 443, resolver=never) == [
        ipaddress.ip_address('2606:4700:4700::1111')
    ]
    with pytest.raises(DestinationRefused):
        resolve_destination('[::1]', 443, resolver=never)


def test_a_scoped_link_local_answer_is_refused():
    with pytest.raises(DestinationRefused):
        resolve_destination('printer.local', 80, resolver=_answers('fe80::1%eth0'))


@pytest.mark.parametrize('address', ['127.0.0.1', '::1', '10.0.0.1', '172.16.5.4', '192.168.1.1', 'fd12:3456::1'])
def test_where_private_addresses_are_allowed_loopback_and_the_private_ranges_pass(address):
    found = resolve_destination('lan.example', 80, resolver=_answers(address), allow_private=True)
    assert found == [ipaddress.ip_address(address)]


@pytest.mark.parametrize(
    'address',
    [
        '169.254.169.254',  # the cloud metadata address: link-local
        'fd00:ec2::254',  # AWS's IPv6 metadata address, a unique local one
        'fe80::1',
        '100.100.100.200',  # carrier-grade NAT, where Alibaba's metadata sits
        '0.0.0.0',
        '224.0.0.1',
        '192.0.0.192',  # IETF protocol assignments, where Oracle's metadata sits
        '::ffff:10.0.0.1',  # a private address carried in IPv6 is not let through as one
    ],
)
def test_where_private_addresses_are_allowed_metadata_and_link_local_still_are_not(address):
    with pytest.raises(DestinationRefused) as refused:
        resolve_destination('inward.example', 80, resolver=_answers(address), allow_private=True)
    # Refused whatever the setting: the refusal names no setting
    assert 'allow_private' not in str(refused.value)


@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.1', 'fd12:3456::1'])
def test_a_private_address_refused_by_the_setting_names_the_setting(address):
    # R344: a self-hosted server on a private address, refused where the
    # server does not allow private addresses: the refusal says which setting
    for host, resolver in (('lan.example', _answers(address)), (address, _never)):
        with pytest.raises(DestinationRefused) as refused:
            resolve_destination(host, 80, resolver=resolver)
        assert '"egress.allow_private" setting' in str(refused.value)


@pytest.mark.parametrize('address', ['169.254.169.254', 'fe80::1', '8.8.8.8'])
def test_an_address_no_setting_would_let_through_names_no_setting(address):
    with pytest.raises(DestinationRefused) as refused:
        resolve_destination('inward.example', 80, resolver=_answers(address), extra_refused=['8.8.8.0/24'])
    assert 'allow_private' not in str(refused.value)


def _never(*_a, **_k):
    """A resolver a literal address must not reach."""
    raise AssertionError('a literal address must not be resolved')


@pytest.mark.parametrize(
    'host',
    [
        'fd00:ec2::254',  # AWS's IPv6 metadata address, unscoped
        'fd00:ec2::254%1',  # the same address with a zone ID
        '[fd00:ec2::254%eth0]',
        'fe80::1%eth0',  # link-local, scoped
    ],
)
def test_a_metadata_or_link_local_literal_is_refused_with_or_without_a_zone_id(host):
    with pytest.raises(DestinationRefused):
        resolve_destination(host, 80, resolver=_never, allow_private=True)
    with pytest.raises(DestinationRefused):
        resolve_destination(host, 80, resolver=_never)
    with pytest.raises(DestinationRefused):
        check_address(host.strip('[]'))


@pytest.mark.parametrize(
    'refuse, reason',
    [
        (lambda: check_address('not-an-ip'), 'not_an_address'),
        (lambda: check_address('127.0.0.1'), 'loopback_address'),
        (lambda: check_address('10.1.2.3'), 'not_public_address'),
        (lambda: check_address('0.0.0.0'), 'unspecified_address'),
        (lambda: check_address('224.0.0.1'), 'multicast_address'),
        (lambda: check_address('fe80::1'), 'link_local_address'),
        (lambda: check_address('10.9.0.1', extra_refused=['10.9.0.0/16']), 'cluster_address'),
        (lambda: resolve_destination('10.1.2.3', 80, resolver=_never), 'not_public_address'),
        (lambda: resolve_destination('internal.example', 80, resolver=_answers('10.1.2.3')), 'not_public_address'),
        (lambda: resolve_destination('gone.example', 80, resolver=_fails), 'does_not_resolve'),
        (lambda: resolve_destination('empty.example', 80, resolver=_answers()), 'resolves_to_no_address'),
        (lambda: host_name('a..b.example'), 'not_a_host_name'),
        (lambda: check_proxy_name('metadata.google.internal', 443, resolver=_fails), 'metadata_name'),
        (lambda: check_proxy_name('db.local', 443, resolver=_fails), 'never_public_name'),
    ],
)
def test_every_refusal_carries_a_stable_code_and_a_class_with_no_value_in_it(refuse, reason):
    # R493: the node is told the class and branches on the code; the host and the address stay in the log
    with pytest.raises(DestinationRefused) as refused:
        refuse()
    assert refused.value.reason == reason and reason in REFUSAL_REASONS
    for value in (
        'not-an-ip',
        '127.0.0.1',
        '10.1.2.3',
        '0.0.0.0',
        '224.0.0.1',
        'fe80',
        '10.9.0.1',
        'example',
        'db.local',
    ):
        assert value not in refused.value.kind


def test_an_unresolved_name_is_its_own_class_of_refusal():
    with pytest.raises(NameUnresolved) as refused:
        resolve_destination('gone.example', 80, resolver=_fails)
    assert refused.value.kind == 'its host name does not resolve'


def test_a_scoped_metadata_literal_is_refused_as_a_metadata_address():
    # the zone ID must not turn it into an ordinary unique local address
    with pytest.raises(DestinationRefused, match='metadata'):
        resolve_destination('fd00:ec2::254%1', 80, resolver=_never, allow_private=True)


@pytest.mark.parametrize('host', ['fd12:3456::1', 'fd12:3456::1%1', '[fd12:3456::1%eth0]'])
def test_where_private_addresses_are_allowed_a_unique_local_literal_passes_with_or_without_a_zone_id(host):
    found = resolve_destination(host, 80, resolver=_never, allow_private=True)
    assert [ipaddress.IPv6Address(int(address)) for address in found] == [ipaddress.ip_address('fd12:3456::1')]
    with pytest.raises(DestinationRefused):
        resolve_destination(host, 80, resolver=_never)


def test_where_private_addresses_are_allowed_the_cluster_ranges_are_still_refused():
    with pytest.raises(DestinationRefused, match='cluster'):
        resolve_destination(
            'pod.example', 80, resolver=_answers('10.1.2.3'), extra_refused=['10.0.0.0/8'], allow_private=True
        )


@pytest.mark.parametrize(
    ('literal', 'refused'),
    [
        # the IPv4-mapped and NAT64 forms of a refused loopback range: before,
        # the private setting let them through as loopback before the carried
        # address was compared with the range (the review of R98 commit B)
        ('::ffff:127.0.0.1', '127.0.0.0/8'),
        ('64:ff9b::7f00:1', '127.0.0.0/8'),
        ('::ffff:10.9.0.5', '10.9.0.0/16'),
        ('64:ff9b::a09:5', '10.9.0.0/16'),
    ],
)
def test_an_ipv6_form_carrying_a_refused_ipv4_address_is_refused_as_a_cluster_address(literal, refused):
    with pytest.raises(DestinationRefused, match='cluster'):
        resolve_destination(literal, 80, resolver=_never, extra_refused=[refused], allow_private=True)


def test_the_mapped_loopback_the_private_setting_lets_through_is_still_refused_when_its_range_is():
    # what the private setting alone does with it: loopback, let through
    assert resolve_destination('::ffff:127.0.0.1', 80, resolver=_never, allow_private=True)
    with pytest.raises(DestinationRefused, match='cluster'):
        resolve_destination('::ffff:127.0.0.1', 80, resolver=_never, extra_refused=['127.0.0.0/8'], allow_private=True)


# ==== A name only the operator's proxy resolves (RR_EGRESS_PROXY_RESOLVES) ===============


@pytest.mark.parametrize(
    'host',
    ['metadata.google.internal', 'METADATA.goog.', 'metadata', 'instance-data', 'instance-data.ec2.internal'],
)
def test_a_metadata_services_name_is_refused_by_name_even_where_private_is_allowed(host):
    for allow_private in (False, True):
        with pytest.raises(DestinationRefused, match='a cloud metadata service'):
            check_proxy_name(host, 443, resolver=_fails, allow_private=allow_private)


@pytest.mark.parametrize(
    'host', ['localhost', 'db.internal', 'printer.local', 'x.localhost', 'nas.home.arpa', 'api.default.svc']
)
def test_a_name_that_is_never_public_is_refused_where_private_is_not_allowed(host):
    with pytest.raises(DestinationRefused, match='a name that is never public'):
        check_proxy_name(host, 443, resolver=_fails)
    # On a server that allows its own network, only the proxy decides it
    assert check_proxy_name(host, 443, resolver=_fails, allow_private=True)[1] is None


def test_a_name_resolving_here_is_checked_as_any_destination_and_its_addresses_returned():
    with pytest.raises(DestinationRefused, match='169.254.169.254'):
        check_proxy_name('innocent.example.com', 443, resolver=_answers('169.254.169.254'))
    with pytest.raises(DestinationRefused):
        check_proxy_name('pods.example.com', 443, resolver=_answers('10.42.0.7'), extra_refused=['10.42.0.0/16'])
    assert check_proxy_name('api.example.com', 443, resolver=_answers('93.184.216.34'))[1] == [
        ipaddress.ip_address('93.184.216.34')
    ]


def test_a_name_only_the_proxy_resolves_is_left_to_the_proxy():
    assert check_proxy_name('api.example.com', 443, resolver=_fails) == ('api.example.com', None)


# ==== One form of a name, judged and sent (Egres's audit of item 7) ======================


@pytest.mark.parametrize(
    'host, form',
    [
        ('API.Example.COM.', 'api.example.com'),
        ('meta\xaddata.goog', 'metadata.goog'),  # a soft hyphen, which IDNA drops
        ('\uff4d\uff45\uff54\uff41\uff44\uff41\uff54\uff41.goog', 'metadata.goog'),  # fullwidth letters
        ('b\u00fccher.example', 'xn--bcher-kva.example'),
        ('[2001:db8::1]', '2001:db8::1'),
        ('10.0.0.1', '10.0.0.1'),
    ],
    ids=['case and dot', 'soft hyphen', 'fullwidth', 'unicode', 'bracketed v6', 'v4'],
)
def test_a_host_has_one_form_the_one_idna_sends(host, form):
    assert host_name(host) == form


def test_a_name_idna_cannot_encode_is_refused():
    with pytest.raises(DestinationRefused, match='is not a host name'):
        host_name('a..b.example')


@pytest.mark.parametrize(
    'host',
    [
        'meta\xaddata.goog',
        'instance\xad-data',
        '\uff4d\uff45\uff54\uff41\uff44\uff41\uff54\uff41.google.internal',
        'METADATA.GOOG.',
    ],
    ids=['soft hyphen', 'soft hyphen 2', 'fullwidth', 'case and dot'],
)
def test_a_metadata_name_spelled_another_way_is_refused_as_the_name_idna_makes_of_it(host):
    with pytest.raises(DestinationRefused, match='a cloud metadata service'):
        check_proxy_name(host, 443, resolver=_fails)


def test_the_name_returned_is_the_one_checked_and_resolved():
    seen = []

    def resolve(host, port, **_kwargs):
        seen.append(host)
        return _answers('93.184.216.34')(host, port)

    name, addresses = check_proxy_name('API.b\u00fccher.example.', 443, resolver=resolve)
    assert name == 'api.xn--bcher-kva.example' and seen == [name] and addresses
