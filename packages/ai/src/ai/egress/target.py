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

The judgment needs the target as the client sent it, which is why the core
pins uvicorn's parser to h11 (``ProxyCore.add_http_app``): httptools keeps
only the path and query of an absolute target and drops its scheme and
authority, so a guard above it could not tell this proxy's authority from
anyone else's.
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

#: An absolute target's scheme and the ``//`` that starts its authority (RFC 3986 §3.1).
_SCHEME = re.compile(r'([A-Za-z][A-Za-z0-9+.-]*)://')

#: A host by name or IPv4 address: anything else (a percent escape, a sub-delim) does not parse.
_HOST = re.compile(r'[A-Za-z0-9.-]+')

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
        return host.lower(), _HTTP_PORT
    if not rest.startswith(':') or not _PORT.fullmatch(rest[1:]):
        return None
    port_number = int(rest[1:])
    if not 0 < port_number < 65536:
        return None
    return host.lower(), port_number


class TargetGuard:
    """
    The listener's ASGI entry: origin-form targets pass, its own absolute-form ones are rewritten, the rest refused.

    The listener's own authorities are an EXPLICIT set of ``(host, port)``
    pairs given by :meth:`allow`, never a pattern and never "any loopback":
    under spawn, :class:`~ai.egress.service.EgressService` gives the engine
    host and ``localhost``, each at the HTTP listener's bound port. Until it
    is given, every absolute-form target is refused. When docker or k8s is
    wired to the proxy, the authority its engines reach the proxy at (the
    forwarded name and port) must be added to that set explicitly, or their
    absolute-form requests are refused.

    Host header: where a request has both a Host header and an absolute
    target, the two must name the same authority (host compared
    case-insensitively, a missing port being 80); when they disagree the
    request is refused (Status's rule), so no part of the proxy can read one
    authority while another was meant. Two Host headers disagree by definition.
    An origin-form request's Host header is not judged here.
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
        Set the listener's own authorities: the only ones an absolute-form target may name.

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
        # Step 1: only requests carry a target; an origin-form one is untouched
        kind = scope['type']
        if kind not in ('http', 'websocket'):
            await self._app(scope, receive, send)
            return
        raw_path = scope.get('raw_path')
        if raw_path is None:
            raw_path = scope.get('path', '').encode('utf-8')
        if raw_path.startswith(b'/'):
            await self._app(scope, receive, send)
            return

        # Step 2: no WebSocket client sends another form; refused before accept, as the WebSocket relay refuses
        if kind == 'websocket':
            message = await receive()
            if message.get('type') == 'websocket.connect':
                await send({'type': 'websocket.close', 'code': POLICY_VIOLATION, 'reason': BAD_TARGET})
            return

        # Step 3: an HTTP request at this listener's own authority goes on in origin form; any other is refused
        origin_form, refusal = self._origin_form(scope, raw_path.decode('latin-1'))
        if origin_form is None:
            await _error(400, BAD_TARGET, refusal)(scope, receive, send)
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
        hosts: List[bytes] = [value for name, value in scope.get('headers', ()) if name.lower() == b'host']
        if hosts and (len(hosts) > 1 or parse_authority(hosts[0].decode('latin-1')) != authority):
            return None, HOST_DISAGREES

        # Step 3: origin form, the path's bytes as sent; path decoded as uvicorn decodes it
        rewritten = dict(scope)
        rewritten['raw_path'] = path.encode('latin-1')
        rewritten['path'] = unquote(path)
        return rewritten, ''
