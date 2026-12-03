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
The HTTP listener's request targets: its own paths only, never a forward proxy (R310).

A client handed a proxy of ``""`` may still write the request line the way it
writes one for a forward proxy, in absolute form (RFC 9112 §3.2.2):
azure-core's curl transport on Linux sends
``GET http://127.0.0.1:P/h/azure_blob/... HTTP/1.1`` over the plain-http hop
to the proxy. uvicorn's h11 parser puts that whole target in the ASGI path, so
the relay's ``/h/{type}/{path}`` route never matched and the request was a 404.

:class:`TargetGuard` sits in front of the listener's app, above the HTTP and
WebSocket relays and before any routing, and judges every target that is not
origin form (does not start with ``/``):

- an HTTP request whose target is ``http://`` at one of this listener's own
  authorities, with no userinfo, is served: its target is rewritten to origin
  form (the path and query exactly as sent, ``raw_path`` and ``query_string``
  included) and the relay routes it as if it had been sent that way;
- every other one is refused ``400 bad_target`` with the proxy's refusal header
  (``http_relay._error``) before any type lookup, label parse or DNS: another
  host, this host on another port, ``https``, userinfo, a target that does not
  parse, authority form and asterisk form (whatever the method: this listener
  serves no CONNECT, the CONNECT listener does);
- a WebSocket handshake in absolute form is refused (closed 1008 before it is
  accepted, as the WebSocket relay refuses a handshake): no WebSocket client
  sends one, so none is rewritten.

It also judges every request's Host header, origin form included: when there
is one, it must name one of the same own authorities, or the request is
refused (``400 bad_target``; a WebSocket handshake closed 1008). Every client
of this listener writes its Host from the proxy URL it was given, so only a
request meant for somewhere else carries another: a browser page aiming at
127.0.0.1 with a foreign Host, or a forward-proxy request line.

The Host rule holds whichever uvicorn parser runs. The target rule needs the
target as the client sent it, which h11 gives (the core pins it,
``ProxyCore.add_http_app``); httptools keeps only an absolute target's path
and query and drops its scheme and authority. Under httptools a foreign
absolute target is still no forward-proxy path: its Host (the target's
authority, as a client writes it) is refused here, and one sent with this
proxy's own Host reaches the relay as origin form, which sends a request to
its credential type's origin only, never to a host the target names.
"""

from __future__ import annotations

import ipaddress
import re
from typing import FrozenSet, Iterable, List, Optional, Tuple
from urllib.parse import unquote

from starlette.types import ASGIApp, Receive, Scope, Send

from .http_relay import _error
from .ws_relay import POLICY_VIOLATION

#: The stable code of every target refusal.
BAD_TARGET = 'bad_target'

#: The sentence an absolute-form, authority-form or asterisk-form target that is not this listener's own is refused with.
FOREIGN_TARGET = "The request target is not one of this proxy's own paths: the proxy is not a forward proxy"

#: The sentence a Host header that disagrees with its target's authority is refused with.
HOST_DISAGREES = "The request's Host header names another authority than its target does"

#: The sentence a Host header that is not exactly one of this listener's own authorities is refused with.
FOREIGN_HOST = "The request's Host header does not name this proxy"

#: An absolute target's scheme and the ``//`` that starts its authority (RFC 3986 §3.1).
_SCHEME = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*)://')

#: A host by name or IPv4 address: RFC 3986's reg-name (unreserved and sub-delims, so a
#: docker name such as ``rr_proxy`` parses) without its percent escapes, so no host has a
#: second spelling. What parses is still only ever compared against the explicit set.
_HOST = re.compile(r"[A-Za-z0-9\-._~!$&'()*+,;=]+")

#: A port as written: digits only.
_PORT = re.compile(r'[0-9]{1,5}')

#: The port of an http authority that names none.
_HTTP_PORT = 80

#: An authority as it is compared: (host, lowercased and without brackets; port).
Authority = Tuple[str, int]


def parse_authority(text: str) -> Optional[Authority]:
    """
    An http authority as ``(host, port)``, or None when it does not parse or carries userinfo.

    The host is lowercased and an IPv6 address loses its brackets, as written:
    ``[::1]:8080`` is ``('::1', 8080)``, while another spelling of the same
    address (``[0:0::1]``) stays that spelling and so matches no other. A
    missing port is http's 80; an empty one (``host:``) does not parse.

    Args:
        text: The authority (``host[:port]``, ``[v6][:port]``).

    Returns:
        ``(host, port)``, or None.
    """
    split = _split_authority(text)
    if split is None:
        return None
    host, port = split
    return host, _HTTP_PORT if port is None else port


def _split_authority(text: str) -> Optional[Tuple[str, Optional[int]]]:
    """
    An authority as ``(host, port or None when none is written)``; None when it does not parse (:func:`parse_authority`).

    Args:
        text: The authority.

    Returns:
        ``(host, port)``, or None.
    """
    # Step 1: userinfo is never accepted, so it never parses
    if not text or '@' in text:
        return None

    # Step 2: the host, bracketed for IPv6
    if text.startswith('['):
        end = text.find(']')
        if end < 0:
            return None
        host, rest = text[1:end], text[end + 1 :]
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
    else:
        host, colon, port = text.partition(':')
        rest = colon + port
        if not _HOST.fullmatch(host):
            return None

    # Step 3: the port, when one is written
    if not rest:
        return host.lower(), None
    if not rest.startswith(':') or not _PORT.fullmatch(rest[1:]):
        return None
    port_number = int(rest[1:])
    if not 0 < port_number < 65536:
        return None
    return host.lower(), port_number


def _hosts(scope: Scope) -> List[bytes]:
    """Every Host header value of a request, in the order sent."""
    return [value for name, value in scope.get('headers', ()) if name.lower() == b'host']


async def _refuse(scope: Scope, receive: Receive, send: Send, sentence: str) -> None:
    """
    Refuse a request here: ``400 bad_target`` with the proxy's refusal header, or a handshake closed 1008 before accept.

    Args:
        scope: The request's scope (``http`` or ``websocket``).
        receive: Its receive channel.
        send: Its send channel.
        sentence: The refusal's message (an HTTP refusal's body; a close carries the code only).
    """
    if scope['type'] == 'websocket':
        message = await receive()
        if message.get('type') == 'websocket.connect':
            await send({'type': 'websocket.close', 'code': POLICY_VIOLATION, 'reason': BAD_TARGET})
        return
    await _error(400, BAD_TARGET, sentence)(scope, receive, send)


class TargetGuard:
    """
    The listener's ASGI entry: origin-form targets pass, its own absolute-form ones are rewritten, the rest refused.

    The listener's own authorities are an EXPLICIT set of ``(host, port)``
    pairs given by :meth:`allow`, never a pattern and never "any loopback":
    under spawn, :class:`~ai.egress.service.EgressService` gives the engine
    host and ``localhost``, each at the HTTP listener's bound port. Until it
    is given, every absolute-form target and every Host header is refused.
    When docker or k8s is wired to the proxy, the authority its engines reach
    the proxy at (the forwarded name and port) must be added to that set
    explicitly, or their requests are refused.

    Host header, its host compared case-insensitively. A Host with a port
    must name it exactly; a Host with no port that names an own host agrees,
    since the port is then the socket's (the bound port), and a portless Host
    naming any other host does not:

    - on any request, origin form included, a Host header must name one of
      the own authorities; a request with none (HTTP/1.0) is not judged by it.
      More than one Host header is refused;
    - where a request has both a Host header and an absolute target, the two
      must name the same authority (the same host, and the target's port or
      none); when they disagree the request is refused (Status's rule), so no
      part of the proxy can read one authority while another was meant. The
      comparison is with the target's authority itself, not with the own
      set: a Host naming a DIFFERENT own authority (``localhost:P`` against
      a target at ``127.0.0.1:P``, or the reverse) disagrees and is refused,
      since the client wrote two different authorities.
    """

    def __init__(self, app: ASGIApp) -> None:
        """
        Args:
            app: The listener's app (the HTTP relay with the WebSocket relay installed).
        """
        self._app = app
        self._own: FrozenSet[Authority] = frozenset()

    def allow(self, authorities: Iterable[Authority]) -> None:
        """
        Set the listener's own authorities: the only ones an absolute-form target or a Host header may name.

        Called once the listener is bound, since its port is known only then
        (a configured port of 0 is the system's choice). It replaces the set
        whole, so a reader on the proxy's loop sees the old set or the new one.

        Args:
            authorities: ``(host, port)`` pairs; a host is compared lowercased,
                an IPv6 one without brackets.
        """
        self._own = frozenset((host.lower(), int(port)) for host, port in authorities)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve one connection's scope: pass it on, rewritten or as it is, or refuse it here."""
        # Step 1: only requests carry a target and a Host
        kind = scope['type']
        if kind not in ('http', 'websocket'):
            await self._app(scope, receive, send)
            return
        raw_path = scope.get('raw_path')
        if raw_path is None:
            raw_path = scope.get('path', '').encode('utf-8')

        # Step 2: origin form goes on as it is, when its Host (if any) names this proxy
        if raw_path.startswith(b'/'):
            if not self._host_agrees(scope, self._own):
                await _refuse(scope, receive, send, FOREIGN_HOST)
                return
            await self._app(scope, receive, send)
            return

        # Step 3: no WebSocket client sends another form; refused before accept, as the WebSocket relay refuses
        if kind == 'websocket':
            await _refuse(scope, receive, send, FOREIGN_TARGET)
            return

        # Step 4: an HTTP request at this listener's own authority goes on in origin form; any other is refused
        origin_form, refusal = self._origin_form(scope, raw_path.decode('latin-1'))
        if origin_form is None:
            await _refuse(scope, receive, send, refusal)
            return
        await self._app(origin_form, receive, send)

    def _origin_form(self, scope: Scope, target: str) -> Tuple[Optional[Scope], str]:
        """
        The scope with an absolute-form target at this listener's own authority rewritten to origin form.

        Args:
            scope: The request's scope.
            target: Its target before any ``?`` (h11 splits the query off
                into ``query_string``, which is kept as it is).

        Returns:
            ``(scope, '')`` for one that goes on, or ``(None, sentence)`` for one refused.
        """
        # Step 1: http, at one of the listener's own authorities, with no userinfo
        scheme = _SCHEME.match(target)
        if scheme is None or scheme.group(1).lower() != 'http':
            return None, FOREIGN_TARGET
        rest = target[scheme.end() :]
        slash = rest.find('/')
        authority_text, path = (rest, '/') if slash < 0 else (rest[:slash], rest[slash:])
        authority = parse_authority(authority_text)
        if authority is None or authority not in self._own:
            return None, FOREIGN_TARGET

        # Step 2: a Host header names the same authority, or the request is refused
        if not self._host_agrees(scope, frozenset({authority})):
            return None, HOST_DISAGREES

        # Step 3: origin form, the path's bytes as sent; path decoded as uvicorn decodes it
        rewritten = dict(scope)
        rewritten['raw_path'] = path.encode('latin-1')
        rewritten['path'] = unquote(path)
        return rewritten, ''

    @staticmethod
    def _host_agrees(scope: Scope, authorities: FrozenSet[Authority]) -> bool:
        """
        Whether a request's Host header, if it has one, names one of these authorities.

        A Host with a port must be one of the pairs exactly; a Host with none
        agrees when its host is one of theirs, the port being the socket's.

        Args:
            scope: The request's scope.
            authorities: The ``(host, port)`` pairs it may name.

        Returns:
            True with no Host header or one that agrees; False for one that
            does not, one that does not parse, or more than one.
        """
        hosts = _hosts(scope)
        if not hosts:
            return True
        if len(hosts) > 1:
            return False
        split = _split_authority(hosts[0].decode('latin-1'))
        if split is None:
            return False
        host, port = split
        if port is None:
            return any(host == own_host for own_host, _ in authorities)
        return (host, port) in authorities
