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
The Azure Storage Shared Key signer: a Blob request signed with the storage account's key (plan §6.1).

``azure-shared-key`` signs a request as the Blob service's Shared Key scheme
takes it for service versions 2015-02-21 and later (Microsoft's "Authorize
with Shared Key"): an HMAC-SHA256, under the base64-decoded account key, of a
string built from the request, sent as ``Authorization: SharedKey
<account>:<base64 signature>``. The string to sign is, each part on its own
line (:func:`string_to_sign`):

- the method;
- the values of Content-Encoding, Content-Language, Content-Length (empty
  when it is 0), Content-MD5, Content-Type, Date (empty: ``x-ms-date`` stands
  for it), If-Modified-Since, If-Match, If-None-Match, If-Unmodified-Since and
  Range, each empty when the request has none;
- the canonicalized headers: each ``x-ms-`` header as ``name:value``, its
  name lower case and its value trimmed, in the order the service sorts them
  (:func:`header_order`);
- the canonicalized resource: ``/<account><path>``, the path encoded exactly
  as it is sent, then ``\\nname:value`` per query parameter, names lower case
  and sorted, names and values decoded, the values of a name given more than
  once sorted and joined with commas.

The engine's Azure SDK runs with no credential (an anonymous client pointed
at the proxy), so its request carries no signature; whatever
``Authorization``, ``x-ms-date`` or ``Date`` it sends is dropped
(:attr:`AzureSharedKey.drops`), and the signer writes ``x-ms-date`` (now) and
the signature. The engine must send ``x-ms-version``, as every Azure SDK
does: the string the service checks depends on it. Shared Key signs neither
the host nor the body, so the signer reads neither: the host is the
connection's endpoint, and a body streams through unread.

The string is built from the bytes that go upstream: each header value as
sent (the relay sends its latin-1 bytes), the path as encoded on the wire,
and each query parameter percent-decoded as UTF-8, as the service decodes it.
Against the storage emulator (Azurite), whose URLs carry the account as the
path's first segment (``http://127.0.0.1:10000/devstoreaccount1/...``), the
resource names the account twice (``/devstoreaccount1/devstoreaccount1/...``):
the path is the request's, account and all, as the Azure SDKs sign it and the
emulator checks it.

Nothing here logs: the key, the string to sign and the signature never leave
:meth:`AzureSharedKey.sign` but in the header it returns.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import re
import time
from email.utils import formatdate
from typing import Callable, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

import httpx

from . import Signer, SigningError

__all__ = ['SIGNED_HEADERS', 'SIGNER', 'MIN_VERSION', 'AzureSharedKey', 'header_order', 'string_to_sign']

#: The standard headers whose values the string to sign holds, lower case, in its order.
SIGNED_HEADERS: Tuple[str, ...] = (
    'content-encoding',
    'content-language',
    'content-length',
    'content-md5',
    'content-type',
    'date',
    'if-modified-since',
    'if-match',
    'if-none-match',
    'if-unmodified-since',
    'range',
)

#: The earliest service version whose string to sign this signer writes: from
#: it on, a Content-Length of 0 is signed as an empty line.
MIN_VERSION = '2015-02-21'

#: A service version, as ``x-ms-version`` names one.
_VERSION = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')

#: The first service version that signs an ``x-ms-*`` header with an empty
#: value; before it, such a header is left out of the string to sign.
EMPTY_SIGNED_FROM = '2016-05-31'

#: A canonical header value's linear whitespace (spaces, tabs, line breaks)
#: outside its quoted strings, and each quoted string, taken whole. Inside
#: one, a backslash takes the character after it (an HTTP quoted-pair), so an
#: escaped quote does not end the string.
_UNQUOTED_SPACE = re.compile(r'("(?:[^"\\]|\\.)*")|[ \t\r\n]+', re.DOTALL)

#: A storage account's name: 3 to 24 lower-case letters and digits. It is
#: written into the Authorization header, so nothing else may pass.
_ACCOUNT = re.compile(r'[a-z0-9]{3,24}')

#: The characters a lower-case header name holds, in the order the service
#: ranks them on its first pass; ``-`` and ``'`` are passed over on it.
_PRIMARY: Dict[str, int] = {
    char: rank for rank, char in enumerate('!#$%&*.^_`|~+0123456789abcdefghijklmnopqrstuvwxyz', start=1)
}

#: A name's end, as its second pass ranks it: after any other character, before ``'`` and ``-``.
_END = 1

#: ``'`` and ``-`` as the second pass ranks them; every other character ranks 0, first.
_SECONDARY: Dict[str, int] = {"'": 2, '-': 3}


def header_order(name: str) -> Tuple[Tuple[int, ...], Tuple[int, ...]]:
    """
    A lower-case header name's sort key among the canonicalized headers: the order the Blob service sorts them in.

    The service does not sort by code point, and a signature over another
    order fails. Its order, which the Azure SDKs copy, ranks punctuation
    before digits and digits before letters, and passes over ``-`` and ``'``
    at first: ``x-ms-meta-a_b`` comes before ``x-ms-meta-a1``, and
    ``x-ms-meta-ab`` before ``x-ms-meta-a-c``. Two names that tie on that
    pass are told apart where they first differ in a ``-`` or ``'``: a name
    with another character there comes first, then one that ends there, then
    ``'``, then ``-``. The tests hold this order to azure-storage-blob's copy
    of it (``_storage_header_sort``) for every header-name character.

    Args:
        name: The header's name, lower case.

    Returns:
        Its sort key: the first pass's ranks, then the second's.
    """
    first = tuple(_PRIMARY[char] for char in name if char in _PRIMARY)
    second = tuple(_SECONDARY.get(char, 0) for char in name) + (_END,)
    return first, second


def _canonicalized_resource(url: httpx.URL, account: str, target: Optional[bytes] = None) -> str:
    """
    The string to sign's last part: the account, the path as sent, and the query decoded.

    Args:
        url: The URL as it is sent.
        account: The storage account's name.
        target: The request line's target as it goes on the wire; None: the URL's.

    Returns:
        ``/<account><path>`` and a ``\\nname:value`` line per query parameter.
    """
    # Step 1: the path as encoded on the wire (httpx sends only ASCII), "/" when it has none
    sent = url.raw_path if target is None else target
    path = sent.split(b'?', 1)[0].decode('ascii') or '/'
    resource = f'/{account}{path}'

    # Step 2: the query's parameters, each name lower case and decoded, its values decoded
    values: Dict[str, List[str]] = {}
    for part in sent.partition(b'?')[2].decode('ascii').split('&'):
        if not part:
            continue
        name, _, value = part.partition('=')
        values.setdefault(unquote(name).lower(), []).append(unquote(value))

    # Step 3: by name, a name given more than once with its values sorted and joined by commas
    for name in sorted(values):
        resource += f'\n{name}:{",".join(sorted(values[name]))}'
    return resource


def _emulator_host(host: str) -> bool:
    """
    Whether an emulator may be what answers at a host: ``localhost``, an IP literal, or a single label (a docker service).

    Args:
        host: The origin's host, as ``urlsplit`` reads it.

    Returns:
        True for those; False for any dotted name, where the real service or a
        custom domain mapped to it may answer.
    """
    # A fully qualified name's trailing dot names the same host
    host = host.lower().rstrip('.')
    if not host:
        return False
    if host == 'localhost' or '.' not in host:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _canonical_value(value: str) -> str:
    """
    An ``x-ms-*`` header's value as the string to sign holds it: each run of linear whitespace one space, outside quoted strings.

    Args:
        value: The value as sent, trimmed.

    Returns:
        The canonical value; the value forwarded is left as it is.
    """
    return _UNQUOTED_SPACE.sub(lambda found: found.group(1) or ' ', value)


def string_to_sign(
    method: str,
    url: httpx.URL,
    headers: Sequence[Tuple[str, str]],
    account: str,
    version: str = EMPTY_SIGNED_FROM,
    target: Optional[bytes] = None,
) -> bytes:
    """
    What Shared Key signs for one request, as the Blob service rebuilds it from the request it receives.

    Args:
        method: The request's method.
        url: The URL exactly as it is sent.
        headers: The headers as they are sent, ``x-ms-date`` among them.
        account: The storage account's name.
        version: The request's ``x-ms-version``: before :data:`EMPTY_SIGNED_FROM`
            an ``x-ms-*`` header with an empty value is left out.
        target: The request line's target as it goes on the wire; None: the URL's.

    Returns:
        The string to sign, as bytes: the header lines in the bytes they are
        sent in (latin-1), the resource in UTF-8.

    Raises:
        SigningError: A signed header sent more than once (the scheme signs
            one value per name), or a header value no header can carry.
    """
    # Step 1: the headers the scheme reads, by lower-case name, each sent once, values trimmed
    signed: Dict[str, str] = {}
    for name, value in headers:
        key = name.lower()
        if key not in SIGNED_HEADERS and not key.startswith('x-ms-'):
            continue
        if key in signed:
            raise SigningError(f'the request sends {key} more than once, and Shared Key signs one value per header')
        signed[key] = value.strip(' \t')

    # Step 2: the method, then the standard headers' values, a Content-Length of 0 empty
    lines = [method.upper()]
    for key in SIGNED_HEADERS:
        value = signed.get(key, '')
        lines.append('' if key == 'content-length' and value == '0' else value)

    # Step 3: the canonicalized headers, in the service's order, each value's
    # whitespace runs one space; an empty one left out before EMPTY_SIGNED_FROM
    for key in sorted((key for key in signed if key.startswith('x-ms-')), key=header_order):
        if not signed[key] and version < EMPTY_SIGNED_FROM:
            continue
        lines.append(f'{key}:{_canonical_value(signed[key])}')

    # Step 4: the header lines in the bytes they are sent in, then the resource
    try:
        head = ('\n'.join(lines) + '\n').encode('latin-1')
    except UnicodeEncodeError:
        raise SigningError('a signed header holds a character no header can carry') from None
    return head + _canonicalized_resource(url, account, target).encode('utf-8')


def _account_key(text: str) -> bytes:
    """
    The account key's bytes: the connection holds it base64-encoded, as Azure issues it.

    Args:
        text: The connection's ``accountKey``.

    Returns:
        The decoded key.

    Raises:
        SigningError: The value is empty or not base64. The message never holds it.
    """
    try:
        key = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        key = b''
    if not key:
        raise SigningError("the connection's accountKey is not a base64 storage account key")
    return key


class AzureSharedKey(Signer):
    """
    Signs a Blob service request with the storage account's key (Shared Key, service versions 2015-02-21 on).

    Attributes:
        name: ``azure-shared-key``.
        required: ``account``, the storage account's name, and
            ``accountKey``, its key in base64.
        drops: The engine's ``Authorization`` and its dates: the signer
            writes ``x-ms-date`` and the signature anew, and the Date line is
            left empty.
    """

    name = 'azure-shared-key'
    required: FrozenSet[str] = frozenset({'account', 'accountKey'})
    optional: FrozenSet[str] = frozenset()
    drops: FrozenSet[str] = frozenset({'authorization', 'x-ms-date', 'date'})

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        """
        A signer whose ``x-ms-date`` is the clock's time.

        Args:
            clock: Now, in seconds since the epoch: ``time.time``, or a fixed
                time in a test.
        """
        self._clock = clock

    def check_origin(self, origin: str, values: Mapping[str, str]) -> None:
        """
        Refuse an origin with a path, but for the account's own name where an emulator runs: Azurite's form.

        A container's name is the first segment of the path the rules judge;
        an origin with a path of its own (``/other-container``) would put it in
        front upstream. The one path taken is ``/<account>``, which an
        emulator puts before every container and signs as part of the
        resource, as the real service puts the account in the host. It is
        taken only on an emulator's host (``localhost``, an IP literal, or a
        single label such as a docker service's ``azurite``): on Azure's
        domains, and on a custom domain mapped to an account, the account is
        in the host and ``/<account>`` is a container of that name, and no
        list could name every such domain, so it fails closed.

        Args:
            origin: The grant's origin, as the request is sent to it.
            values: ``account`` and ``accountKey``, rendered.

        Raises:
            SigningError: An origin with any other path, or with any path on a host no emulator runs on.
        """
        parts = urlsplit(origin)
        path = parts.path.rstrip('/')
        if path and (not _emulator_host(parts.hostname or '') or path != '/' + values.get('account', '')):
            raise SigningError(
                "the connection's endpoint holds a path: name the Blob service's root, with no container or path"
            )

    def sign(
        self,
        method: str,
        url: httpx.URL,
        headers: List[Tuple[str, str]],
        values: Mapping[str, str],
        *,
        target: Optional[bytes] = None,
    ) -> List[Tuple[str, str]]:
        """
        The headers to send: these, less the engine's signature and dates, with ``x-ms-date`` and the signature.

        Args:
            method: The request's method.
            url: The upstream URL exactly as it is sent.
            headers: The headers going upstream, Content-Length final;
                ``x-ms-version`` among them.
            values: ``account`` and ``accountKey``, rendered from the connection.
            target: The request line's target as it goes on the wire (the
                relay sends it verbatim: httpx would resolve a dot segment and
                escape characters again); None: the URL's own path and query.

        Returns:
            The header list to send: the engine's (less :attr:`drops`), then
            ``x-ms-date`` and ``authorization``.

        Raises:
            SigningError: No ``x-ms-version``, or one before 2015-02-21; a
                signed header sent twice; an account that is no storage
                account's name, or a key that is not base64.
        """
        # Step 1: the account and its key, as the connection holds them
        account = values.get('account', '')
        if not _ACCOUNT.fullmatch(account):
            raise SigningError(
                "the connection's account is not a storage account name (3 to 24 lower-case letters and digits)"
            )
        key = _account_key(values.get('accountKey', ''))

        # Step 2: the engine's headers, less its signature and dates; the
        # service version they are for decides the string the service checks
        kept = [(name, value) for name, value in headers if name.lower() not in self.drops]
        versions = [value.strip(' \t') for name, value in kept if name.lower() == 'x-ms-version']
        if not versions:
            raise SigningError('the request carries no x-ms-version, which the Shared Key scheme depends on')
        if not _VERSION.fullmatch(versions[0]) or versions[0] < MIN_VERSION:
            raise SigningError(f'x-ms-version names no service version from {MIN_VERSION} on, which this signer signs')

        # Step 3: the request's date, now
        kept.append(('x-ms-date', formatdate(self._clock(), usegmt=True)))

        # Step 4: the signature over the request as it is sent
        digest = hmac.new(key, string_to_sign(method, url, kept, account, versions[0], target), hashlib.sha256).digest()
        kept.append(('authorization', f'SharedKey {account}:{base64.b64encode(digest).decode("ascii")}'))
        return kept


#: The signer, for ``signers.register`` to add.
SIGNER = AzureSharedKey()
