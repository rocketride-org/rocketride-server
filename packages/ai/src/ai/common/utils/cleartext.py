# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
One rule for every node: a key or password goes over plain http:// only to this machine.

A node that sends a credential to an address a person configured (an API key, a token, a password, a basic-auth
pair) checks that address with :func:`refuse_key_in_clear` before anything is sent. An ``http://`` or ``ws://``
address is allowed only when its host is this machine: ``localhost``, or a loopback address (``127.0.0.0/8``,
``::1``, and an IPv4 loopback written as an IPv6 address). Nothing sent there leaves the host, which is how a local
server is run in development. Anywhere else the credential would be readable in transit, and the node refuses in
words before it sends anything.

``https://`` and ``wss://`` are always allowed here (their certificate checks are the client's business), and so is
any address when the node has no credential to send. A scheme that is neither plain nor TLS HTTP is not judged here.

:func:`key_in_clear` is the one place the decision is made: every node, and :func:`refuse_key_in_clear`, asks it,
so a change to which addresses may take a credential over plain http is made there alone.
:func:`is_credential_header` says which of a request's configured headers carry a credential, for a node that
sends headers a person configures.
:func:`refuse_url_userinfo` refuses an address that carries a login before its host (``https://user:pass@host``):
the login belongs in its own field, where it is masked, not in a URL a node prints.

No engine imports: safe to load standalone in node unit tests.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Iterable
from urllib.parse import urlsplit

#: The schemes that carry a request unencrypted
CLEAR_SCHEMES = frozenset({'http', 'ws'})

#: Header names that carry a credential whatever their value says
CREDENTIAL_HEADERS = frozenset({'authorization', 'proxy-authorization', 'cookie'})

#: A header one of whose words (its name split on - and _, in any case) is one of these carries a credential
#: (X-API-Key, X-RapidAPI-Key, X-Auth-Token, X-Password, X-ApiKey). Whole words, not text inside one: X-Author and
#: X-Keyword carry none
CREDENTIAL_HEADER_WORDS = frozenset(
    {
        'key',
        'token',
        'secret',
        'password',
        'passwd',
        'pwd',
        'auth',
        'authorization',
        'authentication',
        'credential',
        'credentials',
        'session',
        'apikey',
    }
)

#: Headers named with one of those words whose value is a request's or a handshake's own, never a credential:
#: an idempotency key (the IETF Idempotency-Key draft, and its X- form) and the WebSocket handshake nonce
NOT_CREDENTIAL_HEADERS = frozenset({'idempotency-key', 'x-idempotency-key', 'sec-websocket-key'})


class CleartextCredentialError(ValueError):
    """A credential would be sent over plain http:// (or ws://) to a host that is not this machine."""


def is_loopback_host(host: str) -> bool:
    """
    Whether a host names this machine: ``localhost`` or a loopback address.

    Args:
        host: A URL's host as ``urlsplit`` reads it (no brackets), in any case, with or without one trailing dot.

    Nothing is looked up: the answer is read from the text alone. A name other than ``localhost`` is never resolved
    to see whether it is this machine (a lookup can be answered by anyone on the path, and the answer can change
    between the check and the request), so such a name is not this machine.

    Returns:
        True for ``localhost``, ``127.0.0.0/8``, ``::1`` and an IPv4 loopback address written as IPv6
        (``::ffff:127.0.0.1``); False for every other name or address, a name that resolves here included.
    """
    name = (host or '').strip().lower()
    if name.endswith('.'):
        name = name[:-1]
    if name == 'localhost':
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, 'ipv4_mapped', None)
    return bool(address.is_loopback or (mapped is not None and mapped.is_loopback))


def key_in_clear(url: str) -> bool:
    """
    Whether a credential sent to this URL would cross a network unencrypted: plain http:// to another machine.

    Args:
        url: The address the credential would be sent to.

    Returns:
        True for an ``http://`` or ``ws://`` URL whose host is not this machine (or that has no host), and for one
        whose authority holds a backslash, whatever host it seems to name; False for any other scheme and for a
        loopback host.
    """
    try:
        parts = urlsplit(str(url or '').strip())
        host = parts.hostname or ''
    except ValueError:
        # Not a URL the client could send to either; the client's own check refuses it
        return False
    # urlsplit and the clients disagree on a backslash: in http://example.com\@localhost/ urlsplit reads the host
    # as localhost, while urllib3 (and a browser's URL rules) end the authority at the backslash and send to
    # example.com. The host cannot be read the way every client reads it, so it is never taken for this machine
    if parts.scheme.lower() in CLEAR_SCHEMES and '\\' in parts.netloc:
        return True
    return login_in_clear(encrypted=parts.scheme.lower() not in CLEAR_SCHEMES, hosts=[host])


def login_in_clear(*, encrypted: bool, hosts: Iterable[str]) -> bool:
    """
    The one decision: whether a credential sent to *hosts* would cross a network unencrypted.

    Every check of the rule comes here, a URL's (:func:`key_in_clear`) and a protocol's own (a database's connection
    string, which says itself whether it uses TLS), so a change to which hosts may take a credential in the clear is
    made in this one place.

    Args:
        encrypted: Whether the connection is encrypted (or, for a scheme this rule does not judge, not in the clear).
        hosts: The hosts the credential would be sent to, as written; a Unix socket path counts as this machine.

    Returns:
        True when the connection is not encrypted and any host is not this machine, or no host is named.
    """
    if encrypted:
        return False
    named = [str(host or '') for host in hosts]
    return not named or not all(_is_this_machine(host) for host in named)


def _is_this_machine(host: str) -> bool:
    """A loopback host, or a Unix socket path (an absolute path to a ``.sock`` file, which no host name can be)."""
    path = host.strip()
    return is_loopback_host(path) or (path.startswith('/') and path.lower().endswith('.sock'))


def is_credential_header(name: str) -> bool:
    """
    Whether a request header, by its name, carries a credential.

    Args:
        name: The header's name, in any case.

    Returns:
        True for ``Authorization``, ``Proxy-Authorization`` and ``Cookie``, and for a name one of whose words (split
        on ``-`` and ``_``) is in ``CREDENTIAL_HEADER_WORDS`` (``X-API-Key``, ``X-Auth-Token``, ``X-Password``),
        unless it is one of ``NOT_CREDENTIAL_HEADERS`` (``Idempotency-Key``, ``Sec-WebSocket-Key``); False for every
        other name (``X-Tenant``, ``Accept``, ``X-Author``, ``X-Keyword``). The value is never read.
    """
    lowered = str(name or '').strip().lower()
    if lowered in CREDENTIAL_HEADERS:
        return True
    if lowered in NOT_CREDENTIAL_HEADERS:
        return False
    return any(word in CREDENTIAL_HEADER_WORDS for word in re.split(r'[-_]', lowered))


def refuse_key_in_clear(url: str, *, sender: str, secret: str = 'its key', field: str = 'URL') -> None:
    """
    Refuse, in words, a credential that would be sent over plain http:// to a host that is not this machine.

    Call it where the node knows it has a credential to send, before the client is built or the request is made;
    with no credential there is nothing to refuse.

    Args:
        url: The address the credential would be sent to.
        sender: Who would send it, as the sentence starts: ``'This Qdrant connection'``, ``'The Masky node'``.
        secret: What would be sent: ``'its API key'``, ``'its password'``.
        field: The setting that holds the address, as the person sees it: ``'URL'``, ``'base URL'``, ``'host'``.

    Raises:
        CleartextCredentialError: The URL is http:// (or ws://) to another machine. The sentence names the
            setting and its scheme (ws:// and wss:// for a WebSocket URL, http:// and https:// otherwise), never
            the URL or the credential.
    """
    if key_in_clear(url):
        # key_in_clear answers True only for a clear scheme, which urlsplit has already read without raising
        websocket = urlsplit(str(url or '').strip()).scheme.lower() == 'ws'
        plain, secure = ('ws://', 'wss://') if websocket else ('http://', 'https://')
        raise CleartextCredentialError(
            f'{sender} would send {secret} in clear text: its {field} is {plain}, not {secure}, to a server that is '
            f'not this machine. Use {secure}, or a server on this machine (localhost, 127.0.0.1 or ::1).'
        )


#: What a URL parser drops anywhere in an address before it reads it (the WHATWG URL rules, and urlsplit): a tab
#: or a line break
_DROPPED_FROM_URL = str.maketrans('', '', '\t\r\n')

#: A URL's scheme and its colon
_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')


def refuse_url_userinfo(url: str, *, sender: str, field: str = 'URL') -> None:
    """
    Refuse, in words, a URL that carries a user name or password before its host (``https://user:pass@host``).

    An HTTP client sends such userinfo as a login (requests as Basic auth), and every place a node prints its URL (a
    log line, an error, a link it returns) prints the credential with it: a secret is masked where its whole value
    appears, never inside a URL. A credential belongs in its own field. Call it at start on each address the node
    will use, whether a connection or the node's own settings gave it, before the address is printed or sent to.

    Args:
        url: The address as configured, read as a URL parser reads it: a tab or a line break anywhere is
            dropped, and after the scheme any run of slashes or backslashes (``https:/``, ``https:``,
            ``https:\\``, as a parser takes for ``https://``) leads to the authority, which ends at the first
            ``/ ? #``. One written without a scheme (``user:pass@host:7687``) is read the same way from its start.
        sender: Whose setting it is, as the sentence starts: ``'This n8n connection'``, ``'The n8n node'``.
        field: The setting that holds the address, as the person sees it: ``'URL'``, ``'base URL'``.

    Raises:
        ValueError: The URL's authority holds an ``@``. The sentence names the setting and the node, never the URL,
            the user name or the password.
    """
    text = str(url or '').translate(_DROPPED_FROM_URL).strip()
    scheme = _SCHEME.match(text)
    rest = text[scheme.end() :] if scheme else text
    # The slashes (or backslashes) after the scheme, however many, lead to the authority; a backslash inside it is
    # read as part of it, since clients disagree on where it ends there, so an @ before the first / ? # refuses
    authority = re.split(r'[/?#]', rest.lstrip('/\\'), maxsplit=1)[0]
    if '@' in authority:
        raise ValueError(
            f"{sender}'s {field} holds a user name or password before its host; put the credential in its own field, "
            'not in the URL'
        )
