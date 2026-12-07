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
Where open egress may connect (egress proxy plan §6.4).

The proxy resolves a destination's name itself and connects to an address it
resolved, so a name cannot be re-pointed between the check and the connection
(DNS rebinding). Only globally routable addresses pass: loopback, private,
link-local (the cloud metadata address 169.254.169.254 among them), carrier-
grade NAT, multicast, IPv6 site-local, reserved and unspecified addresses are
always refused, as are the cluster's own ranges the caller passes in. An IPv6
address that carries an IPv4 address (mapped, NAT64, 6to4, Teredo) is judged
by both.

A name with any refused answer is refused as a whole: a public name never
resolves to a private address, and mixed answers are what a rebinding attack
looks like.

Where private addresses are allowed (``allow_private``: a workspace whose
doors let its connections reach its own network), loopback and the private
ranges pass (10/8, 172.16/12, 192.168/16, fc00::/7). Link-local addresses,
the cloud metadata addresses, multicast, unspecified, reserved and the
cluster's own ranges are refused all the same.

An IPv6 zone ID (``fe80::1%eth0``, ``fd00:ec2::254%1``) plays no part in the
decision: every check compares the address without it, so the scoped and
unscoped forms of an address are refused or let through alike.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Callable, Iterable, List, Optional, Sequence, Tuple, Union

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]
IPNetwork = Union[ipaddress.IPv4Network, ipaddress.IPv6Network]

#: ``socket.getaddrinfo``'s shape, injectable for tests.
Resolver = Callable[..., Sequence[Tuple]]

_NAT64 = ipaddress.ip_network('64:ff9b::/96')

#: The ranges that count as private where private addresses are allowed:
#: RFC 1918 and IPv6 unique local addresses. Loopback passes too.
_PRIVATE = tuple(ipaddress.ip_network(net) for net in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', 'fc00::/7'))

#: Cloud metadata services at an address no range above catches, refused
#: always: AWS's IPv6 one is a unique local address, and Oracle's sits in
#: 192.0.0.0/24, which Python before 3.12.4 counts as global.
_METADATA = frozenset({ipaddress.ip_address('fd00:ec2::254'), ipaddress.ip_address('192.0.0.192')})

#: The names cloud metadata services answer at, refused by name where no address
#: is checked (a name the operator's proxy resolves: :func:`check_proxy_name`).
METADATA_NAMES = frozenset(
    {'metadata', 'metadata.google.internal', 'metadata.goog', 'instance-data', 'instance-data.ec2.internal'}
)

#: Names under these are never public (RFC 6761 and 6762, RFC 8375, ICANN's
#: .internal, a cluster's own service names): refused by name, where private is
#: not allowed, when no address is checked.
_PRIVATE_SUFFIXES = ('.internal', '.local', '.localhost', '.home.arpa', '.svc')


class DestinationRefused(Exception):
    """
    A destination the proxy will not connect to, with a sentence for the user.

    The sentence (``str(error)``) names the host or address, for the server's
    own log. :attr:`kind` is the same refusal with no value in it (no host,
    no address, no port): the class of failure a person fixing the connection
    acts on, and all a node is told (R493): a resolved address is the
    server's DNS answer, and a connection's host is the connection's, not the
    node's.

    :attr:`reason` is the same class as a stable code a node can branch on
    (:data:`REFUSAL_REASONS`), so no node matches the words.

    Attributes:
        kind: The refusal's class, with no value in it.
        reason: The class as a stable code.
    """

    def __init__(self, message: str, kind: str = 'the destination is refused', reason: str = 'refused') -> None:
        """Keep the sentence, its value-free class and the class's code."""
        super().__init__(message)
        self.kind = kind
        self.reason = reason


class NameUnresolved(DestinationRefused):
    """
    A destination whose name does not resolve (or resolves to no address): no rule refused it.

    A caller with other hosts to try (a database login's host list, as libpq
    reads one) skips such a host; every other caller refuses it as any
    :class:`DestinationRefused`.
    """


def _unscoped(address: IPAddress) -> IPAddress:
    """
    The address without an IPv6 zone ID, the form every policy check compares.

    Python counts the zone in equality and hashing, so ``fd00:ec2::254%1`` is
    not in a set that holds ``fd00:ec2::254``; with private addresses allowed,
    the scoped form would miss the metadata check and pass as unique local.

    Args:
        address: The address, scoped or not.

    Returns:
        The same address with no zone ID (an IPv4 address, or an IPv6 one
        without a zone, as it is).
    """
    if isinstance(address, ipaddress.IPv6Address) and address.scope_id is not None:
        return ipaddress.IPv6Address(int(address))
    return address


def _embedded_ipv4(address: ipaddress.IPv6Address) -> List[ipaddress.IPv4Address]:
    """
    The IPv4 addresses an IPv6 address carries, judged on their own as well.

    Args:
        address: The IPv6 address.

    Returns:
        The carried IPv4 addresses: mapped, NAT64, 6to4 and Teredo's server and client.
    """
    # Step 1: the forms the ipaddress module recognises
    carried: List[ipaddress.IPv4Address] = []
    if address.ipv4_mapped is not None:
        carried.append(address.ipv4_mapped)
    if address.sixtofour is not None:
        carried.append(address.sixtofour)
    if address.teredo is not None:
        carried.extend(address.teredo)

    # Step 2: NAT64's well-known prefix holds the IPv4 address in its last 32 bits
    if address in _NAT64:
        carried.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return carried


def is_private(address: IPAddress) -> bool:
    """
    Whether an address is one a private-network setting lets through: loopback or a private range.

    Args:
        address: The address (a zone ID is ignored).

    Returns:
        True for loopback, 10/8, 172.16/12, 192.168/16 and fc00::/7.
    """
    address = _unscoped(address)
    return address.is_loopback or any(address.version == net.version and address in net for net in _PRIVATE)


def _refusal(address: IPAddress, extra: Sequence[IPNetwork], allow_private: bool = False) -> Optional[str]:
    """
    Why one address is refused, or None when it may be reached.

    Args:
        address: The address (a zone ID is ignored).
        extra: The cluster's own ranges, refused as well.
        allow_private: Let loopback and the private ranges through.

    Returns:
        A short reason, or None.
    """
    # Step 1: the caller's own ranges (the cluster's pod and service ranges),
    # and the metadata services, private setting or not. Every check below
    # compares the address without its zone ID, so a scoped literal cannot
    # miss the metadata set
    # An IPv6 address carrying an IPv4 address (::ffff:127.0.0.1, a NAT64
    # form) is judged by the carried address here too: step 2 lets loopback
    # through under the private setting before step 5 would look inside
    address = _unscoped(address)
    carried = _embedded_ipv4(address) if isinstance(address, ipaddress.IPv6Address) else []
    for candidate in (address, *carried):
        for network in extra:
            if candidate.version == network.version and candidate in network:
                return 'a cluster address'
        if candidate in _METADATA:
            return 'a metadata address'

    # Step 2: the named classes, for a reason the user can read
    if address.is_unspecified:
        return 'an unspecified address'
    if address.is_loopback and not allow_private:
        return 'a loopback address'
    if address.is_link_local:
        return 'a link-local address'
    if address.is_multicast:
        return 'a multicast address'

    # Step 3: everything else that is not globally routable: private ranges
    # (unless allowed), carrier-grade NAT, documentation and benchmarking
    # ranges, reserved space
    if not address.is_global:
        if allow_private and is_private(address):
            return None
        return 'not a public address'

    if isinstance(address, ipaddress.IPv6Address):
        # Step 4: is_global leaves IPv6 site-local (fec0::/10) and the space
        # outside 2000::/3 that IANA has not allocated (4000::1, ::7f00:1) in.
        # The mapped and NAT64 forms sit in that reserved space too; they carry
        # an IPv4 address and are judged by it below
        carried_v4 = _embedded_ipv4(address)
        if address.is_site_local:
            return 'a site-local address'
        if address.is_reserved and not carried_v4:
            return 'a reserved address'

        # Step 5: an IPv6 address that carries an IPv4 address answers for both
        for carried in carried_v4:
            reason = _refusal(carried, extra, allow_private)
            if reason is not None:
                return reason
    return None


#: Each address class :func:`_refusal` names, as the stable code a refusal carries (:attr:`DestinationRefused.reason`).
_REASON_CODES = {
    'a cluster address': 'cluster_address',
    'a metadata address': 'metadata_address',
    'an unspecified address': 'unspecified_address',
    'a loopback address': 'loopback_address',
    'a link-local address': 'link_local_address',
    'a multicast address': 'multicast_address',
    'not a public address': 'not_public_address',
    'a site-local address': 'site_local_address',
    'a reserved address': 'reserved_address',
}

#: Every code a destination refusal carries (R493): what a node may branch on, never on the refusal's words.
#: The address classes, then: not_an_address and not_a_host_name (the destination's text is neither);
#: does_not_resolve and resolves_to_no_address; metadata_name and never_public_name (refused by name);
#: plain_http_public (a key to a public address without TLS) and plain_http (a key without TLS); not_tcp; and
#: refused, which no check raises (a refusal built without a class).
REFUSAL_REASONS = frozenset(
    {
        *_REASON_CODES.values(),
        'not_an_address',
        'not_a_host_name',
        'does_not_resolve',
        'resolves_to_no_address',
        'metadata_name',
        'never_public_name',
        'plain_http_public',
        'plain_http',
        'not_tcp',
        'refused',
    }
)

#: What a refusal of a private address adds when the server's setting would let it through.
PRIVATE_HINT = (
    ": a connection reaches a private or loopback address only where the RocketRide server's "
    '"egress.allow_private" setting allows it (on by default on a server of your own, off on the hosted one)'
)


def _private_hint(address: IPAddress, extra: Sequence[IPNetwork], allow_private: bool) -> str:
    """
    The hint naming the server's setting, for an address refused only because private addresses are not allowed.

    A link-local, metadata or cluster address is refused whatever the
    setting, so its refusal names no setting.

    Args:
        address: The refused address.
        extra: The cluster's own ranges.
        allow_private: The setting the refusal was made under.

    Returns:
        :data:`PRIVATE_HINT`, or ``''``.
    """
    if allow_private or _refusal(address, extra, allow_private=True) is not None:
        return ''
    return PRIVATE_HINT


def _networks(extra: Iterable[Union[str, IPNetwork]]) -> List[IPNetwork]:
    """
    The caller's extra refused ranges, parsed once.

    Args:
        extra: CIDR strings or networks.

    Returns:
        The networks.
    """
    return [ipaddress.ip_network(net, strict=False) if isinstance(net, str) else net for net in extra]


def check_address(address: str, extra_refused: Iterable[Union[str, IPNetwork]] = ()) -> IPAddress:
    """
    Check one literal address.

    Args:
        address: The address, IPv4 or IPv6, without brackets.
        extra_refused: The cluster's own ranges, refused as well.

    Returns:
        The parsed address, when it may be reached.

    Raises:
        DestinationRefused: The address is not a public one, or is in a refused range.
    """
    # Step 1: a literal address only; a name goes through resolve_destination
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        raise DestinationRefused(
            f'{address!r} is not an IP address', 'its address is not an IP address', 'not_an_address'
        ) from None

    # Step 2: refused with the reason, or returned
    reason = _refusal(parsed, _networks(extra_refused))
    if reason is not None:
        raise DestinationRefused(
            f'Open egress does not reach {parsed} ({reason})', f'its address is {reason}', _REASON_CODES[reason]
        )
    return parsed


def resolve_destination(
    host: str,
    port: int,
    *,
    extra_refused: Iterable[Union[str, IPNetwork]] = (),
    resolver: Resolver = socket.getaddrinfo,
    allow_private: bool = False,
) -> List[IPAddress]:
    """
    Resolve a destination and check every address it resolves to.

    Args:
        host: A name or a literal address (an IPv6 literal may keep its brackets).
        port: The port, passed to the resolver.
        extra_refused: The cluster's own ranges, refused as well.
        resolver: ``socket.getaddrinfo`` or a stand-in.
        allow_private: Let loopback and the private ranges through (never
            link-local or a metadata address).

    Returns:
        The addresses to connect to, in the resolver's order, without repeats.
        The proxy connects to one of these, never to the name again.

    Raises:
        DestinationRefused: Any address the name resolves to is refused;
            :class:`NameUnresolved` (one) when the name does not resolve or
            resolves to no address.
    """
    # Step 1: a literal address is checked as it is
    name = host[1:-1] if host.startswith('[') and host.endswith(']') else host
    networks = _networks(extra_refused)
    try:
        literal = ipaddress.ip_address(name)
    except ValueError:
        literal = None
    if literal is not None:
        reason = _refusal(literal, networks, allow_private)
        if reason is not None:
            hint = _private_hint(literal, networks, allow_private)
            raise DestinationRefused(
                f'Open egress does not reach {literal} ({reason}){hint}',
                f'its address is {reason}{hint}',
                _REASON_CODES[reason],
            )
        return [literal]

    # Step 2: resolve the name, once
    try:
        answers = resolver(name, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise NameUnresolved(
            f'{name!r} does not resolve: {error}', 'its host name does not resolve', 'does_not_resolve'
        ) from None

    # Step 3: every answer must pass, or the whole name is refused
    addresses: List[IPAddress] = []
    for answer in answers:
        sockaddr = answer[4]
        parsed = ipaddress.ip_address(str(sockaddr[0]).split('%', 1)[0])
        reason = _refusal(parsed, networks, allow_private)
        if reason is not None:
            hint = _private_hint(parsed, networks, allow_private)
            raise DestinationRefused(
                f'Open egress does not reach {name} ({parsed} is {reason}){hint}',
                f'its host name resolves to {reason}{hint}',
                _REASON_CODES[reason],
            )
        if parsed not in addresses:
            addresses.append(parsed)
    if not addresses:
        raise NameUnresolved(
            f'{name!r} resolves to no address', 'its host name resolves to no address', 'resolves_to_no_address'
        )
    return addresses


def host_name(host: str) -> str:
    """
    The one form a host is judged in and sent as: an address as it is, a name IDNA-encoded, lower case, no trailing dot.

    IDNA's nameprep rewrites a name (a soft hyphen dropped, a fullwidth letter
    made ASCII): ``meta\\xaddata.goog`` IS ``metadata.goog`` on the wire. A check
    of the raw text and a send of the encoded one would judge one name and
    reach another (Egres's audit of review item 7), so a name is encoded
    here, once, and that form is both checked and sent.

    Args:
        host: A name or an address (an IPv6 one may keep its brackets).

    Returns:
        The form.

    Raises:
        DestinationRefused: A name IDNA cannot encode.
    """
    bare = host[1:-1] if host.startswith('[') and host.endswith(']') else host
    try:
        return str(ipaddress.ip_address(bare))
    except ValueError:
        pass
    try:
        encoded = bare.rstrip('.').encode('idna').decode('ascii')
    except UnicodeError:
        raise DestinationRefused(
            f'{host!r} is not a host name', 'its host is not a valid host name', 'not_a_host_name'
        ) from None
    return encoded.lower()


def check_proxy_name(
    host: str,
    port: int,
    *,
    extra_refused: Iterable[Union[str, IPNetwork]] = (),
    resolver: Resolver = socket.getaddrinfo,
    allow_private: bool = False,
) -> Tuple[str, Optional[List[IPAddress]]]:
    """
    The check for a name the operator's proxy resolves (``RR_EGRESS_PROXY_RESOLVES``), its CONNECT sent by name.

    What this server can tell, it still refuses: a metadata service's name
    (:data:`METADATA_NAMES`) always; where private is not allowed, a name
    that is never public (``localhost``, :data:`_PRIVATE_SUFFIXES`); and a
    name that does resolve here, to any address :func:`resolve_destination`
    refuses. A name only the proxy resolves is NOT checked: where it goes is
    the proxy's to decide, which is what the operator's opt-in says.

    Args:
        host: The provider's host, a name.
        port: Its port.
        extra_refused: The cluster's own ranges, refused as well.
        resolver: ``socket.getaddrinfo`` or a stand-in.
        allow_private: Let loopback and the private ranges through.

    Returns:
        ``(name, addresses)``: the name in the one form it is judged in
        (:func:`host_name`), which is what the CONNECT must name, never the
        raw text; the checked addresses when it resolves here (so NO_PROXY's
        address entries can be applied), None when only the proxy resolves it.

    Raises:
        DestinationRefused: A name IDNA cannot encode, one refused by name, or
            one resolving here to a refused address.
    """
    name = host_name(host)
    if name in METADATA_NAMES:
        raise DestinationRefused(
            f'Open egress does not reach {name} (a cloud metadata service)',
            'its host is a cloud metadata service',
            'metadata_name',
        )
    if not allow_private and (name == 'localhost' or name.endswith(_PRIVATE_SUFFIXES)):
        raise DestinationRefused(
            f'Open egress does not reach {name} (a name that is never public)',
            'its host name is never public',
            'never_public_name',
        )
    try:
        return name, resolve_destination(
            name, port, extra_refused=extra_refused, resolver=resolver, allow_private=allow_private
        )
    except NameUnresolved:
        return name, None
