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
The WebSocket relay: an engine's socket to a provider, with the real key (egress proxy plan §6.1).

``/ws/<type>/<path>`` opens the type's socket and pumps frames both ways,
text and binary as they come; each side answers its own pings, and a close
code passes through. The credential goes where the type says:

- **On the handshake** (``header``, ``query`` or ``url`` placements, as
  realtime APIs take it): the label comes from ``x-rr-credential`` on the
  engine's handshake (the client hooks add it) or from the type's own slot
  there; the proxy checks it before it opens the upstream socket, and writes
  the connection's fields into the upstream handshake.
- **Inside a frame** (``frame`` placements, as Discord's gateway takes it in
  IDENTIFY and RESUME): the upstream socket opens to the type's fixed origin
  without a key, and the proxy replaces the label with the key only at each
  placement's JSON pointer, only in frames that match its condition, and only
  after checking that label. A label anywhere else, in any frame, is sent on
  untouched, so a node cannot get a key written into a message it sends. A
  matching frame whose value at the pointer is not a label, or is one that
  does not check out, closes the socket (1008) and is never sent on. Every
  matching frame is checked afresh, so a grant that has expired or been
  revoked stops the next IDENTIFY or RESUME on a socket that is already open.

The type's allow and deny rules are matched against the connect URL's raw
path, as a ``GET`` with the headers the upstream handshake carries: a header
rule judges the credential written into a placement header, never the value
the engine put there. The path is only ever read raw: a handshake whose raw
path does not start ``/ws/<type>/`` as the type is named (an escaped letter
in the name, which routing decodes), or holds a ``?`` or ``#``, is refused
(``bad_path``), so the rules and the provider see one path. On a type with
rules, a connect query whose decoded name or value holds a control character
is refused before any rule is tried (``bad_query``). A refusal on the
handshake rejects it (1008, which the engine sees as a 403) before the
engine's socket is accepted and before anything reaches the provider. A frame type's
handshake has no grant yet, so a deny rule naming ``$scopes`` is left out
there, and an allow rule naming it lets through any connect URL of its shape,
``$scopes`` standing for any one-segment name, beside the plain allow rules
(:func:`_handshake_type`); each grant a frame resolves checks the
connect URL again with its targets against every rule before its key is
written, and a refusal then closes the socket (1008) with that frame unsent.

Once the provider answers the handshake, nothing the socket keeps open holds
a key written into it: the connect URL and headers that httpx and httpcore
keep with the upgraded response are left without the query, the url
placement's prefix and the header placements (:func:`_connect_upstream`).
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlencode, parse_qsl, urlsplit

import anyio
import httpcore
import httpx
from fastapi import FastAPI, WebSocket
from httpx_ws import AsyncWebSocketSession, WebSocketDisconnect, WebSocketNetworkError, WebSocketUpgradeError
from wsproto.events import BytesMessage, CloseConnection, TextMessage
from wsproto.utilities import LocalProtocolError

from .credential_types import CredentialType, CredentialTypes, FieldMissing, Placement
from .destination import DestinationRefused
from .http_relay import (
    CREDENTIAL_SHAPED,
    ENGINE_HEADER,
    Refused,
    check_request,
    header_values_in,
    label_and_path,
    render_auth,
)
from .identity import EngineRef, Grant, Identity, IdentityError
from .label import BINDING_HEADER, LabelError, parse_binding, parse_label
from .rules import ANY_TARGETS, SCOPES, RuleSet

_log = logging.getLogger(__name__)

#: The close code for a frame or handshake the proxy refuses (RFC 6455 policy violation).
POLICY_VIOLATION = 1008

#: Cuts :class:`SocketCuts` remembers per kind for handshakes still under way; the oldest go first.
CUTS_KEPT = 10_000

#: Seconds a cut waits for the provider's socket to take its close frame.
CUT_CLOSE_WAIT = 5.0


class SocketCuts:
    """
    The relay's open sockets whose key went in the handshake, by engine, control and keyring row, so a cut closes them.

    A handshake placement's key is spent once the socket is open: nothing on
    the socket asks for a grant again, so a revoked engine, a released
    control or a deleted or changed keyring row would otherwise keep relaying
    on it. A frame type needs none of this: each frame resolves its grant
    afresh. Every method runs on the proxy's loop, where the relay runs.

    A handshake whose lookups began before a cut of its engine, control or
    row is refused when it registers (:meth:`track`): the grant it holds may
    be the one the cut withdrew.
    """

    def __init__(self) -> None:
        """Hold no socket and no cut yet."""
        self._epoch = 0
        self._cuts: Dict[str, Dict[str, int]] = {'engine': {}, 'control': {}, 'row': {}}
        self._open: Dict[int, Tuple[str, str, str, Callable[[], None]]] = {}
        self._ids = 0

    @property
    def epoch(self) -> int:
        """The epoch a handshake takes before its lookups, for :meth:`track`."""
        return self._epoch

    def track(
        self, engine_id: str, control_id: str, row_id: str, since: int, close: Callable[[], None]
    ) -> Optional[int]:
        """
        Register an open socket, unless its engine, control or row was cut since its lookups began.

        Args:
            engine_id: The calling engine.
            control_id: The grant's control.
            row_id: The grant's keyring row; empty for a grant from no row.
            since: :attr:`epoch` as it was before the handshake's lookups.
            close: Closes the socket (both sides); called at most once, by a cut.

        Returns:
            The registration, for :meth:`untrack`; None when a cut since refuses the socket.
        """
        if self.cut_since(engine_id, control_id, row_id, since):
            return None
        self._ids += 1
        self._open[self._ids] = (engine_id, control_id, row_id, close)
        return self._ids

    def cut_since(self, engine_id: str, control_id: str, row_id: str, since: int) -> bool:
        """
        Whether the engine, the control or the row was cut after ``since``.

        Args:
            engine_id: The calling engine.
            control_id: The grant's control.
            row_id: The grant's keyring row; empty for a grant from no row.
            since: :attr:`epoch` as it was before the handshake's lookups.

        Returns:
            True when one of them was.
        """
        keys = {'engine': engine_id, 'control': control_id, 'row': row_id}
        return any(key and self._cuts[kind].get(key, -1) > since for kind, key in keys.items())

    def untrack(self, registration: Optional[int]) -> None:
        """
        Forget a socket that has closed.

        Args:
            registration: What :meth:`track` returned; None does nothing.
        """
        if registration is not None:
            self._open.pop(registration, None)

    def close_engine(self, engine_id: str) -> None:
        """Close every socket an engine opened: its token was revoked."""
        self._cut('engine', 0, engine_id)

    def close_control(self, control_id: str) -> None:
        """Close every socket on a control's grants: the control released its engine, or its accounts changed."""
        self._cut('control', 1, control_id)

    def close_row(self, row_id: str) -> None:
        """Close every socket whose grant came from a keyring row: it was deleted, or its secret, fields, scopes or status changed."""
        self._cut('row', 2, row_id)

    def open_sockets(self) -> int:
        """The number of sockets registered, for tests and the status."""
        return len(self._open)

    def _cut(self, kind: str, index: int, key: str) -> None:
        """
        Record a cut at a new epoch and close the sockets it reaches.

        Args:
            kind: ``engine``, ``control`` or ``row``.
            index: That key's place in a registration.
            key: The engine's, control's or row's id; an empty one cuts nothing.
        """
        if not key:
            return
        self._epoch += 1
        cuts = self._cuts[kind]
        cuts.pop(key, None)
        cuts[key] = self._epoch
        while len(cuts) > CUTS_KEPT:
            del cuts[next(iter(cuts))]
        for registration, held in list(self._open.items()):
            if held[index] == key:
                del self._open[registration]
                held[3]()


def sendable_close_code(code: Optional[int]) -> int:
    """
    A close code the relay may send on, for the code one side closed with.

    RFC 6455 §7.4.1 forbids sending 1005 (no status), 1006 (abnormal closure:
    the other side vanished without a close frame) and 1015 (TLS failure) in a
    close frame: they only describe what a side saw. They become 1000 (normal)
    and 1001 (going away). An application code (3000-4999) and the defined
    protocol codes pass through.

    Args:
        code: The code the other side's close carried, or None.

    Returns:
        The code to close with.
    """
    if code is None or code == 1005:
        return 1000
    if code in (1006, 1015):
        return 1001
    if 1000 <= code <= 1003 or 1007 <= code <= 1014 or 3000 <= code <= 4999:
        return code
    return 1000


#: Handshake headers never sent upstream: the WebSocket handshake's own (the
#: upstream client writes its own), hop-by-hop ones, and credentials.
_NOT_FORWARDED = frozenset(
    {
        'host',
        'connection',
        'upgrade',
        'sec-websocket-key',
        'sec-websocket-version',
        'sec-websocket-extensions',
        'sec-websocket-protocol',
        'sec-websocket-accept',
        'content-length',
        'transfer-encoding',
        'keep-alive',
        'proxy-authorization',
    }
)


def _pointer_get(document: Any, pointer: str) -> Tuple[bool, Any]:
    """
    Read a JSON pointer (RFC 6901): ``(found, value)``.

    Args:
        document: The parsed JSON.
        pointer: The pointer, ``/a/b``.

    Returns:
        Whether the pointer resolves, and its value.
    """
    node = document
    for raw in pointer.split('/')[1:]:
        part = raw.replace('~1', '/').replace('~0', '~')
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdigit() and int(part) < len(node):
            node = node[int(part)]
        else:
            return False, None
    return True, node


def _pointer_set(document: Any, pointer: str, value: Any) -> None:
    """
    Write a JSON pointer that is known to resolve.

    Args:
        document: The parsed JSON.
        pointer: The pointer, ``/a/b``.
        value: The value to write.
    """
    parts = [p.replace('~1', '/').replace('~0', '~') for p in pointer.split('/')[1:]]
    node = document
    for part in parts[:-1]:
        node = node[int(part)] if isinstance(node, list) else node[part]
    last = parts[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def _frame_matches(placement: Placement, frame: Any) -> bool:
    """
    Whether a parsed frame is one a ``frame`` placement puts the key into.

    Args:
        placement: The type's ``frame`` placement.
        frame: The parsed frame.

    Returns:
        True when every condition of the placement holds.
    """
    for pointer, allowed in placement.when:
        found, value = _pointer_get(frame, pointer)
        if not found or value not in allowed:
            return False
    return True


def _ws_origin(origin: str) -> str:
    """The upstream origin with a WebSocket scheme (``https`` -> ``wss``, ``http`` -> ``ws``)."""
    parts = urlsplit(origin)
    scheme = {'https': 'wss', 'http': 'ws'}.get(parts.scheme.lower(), parts.scheme)
    return f'{scheme}://{parts.netloc}{parts.path}'.rstrip('/')


def install_websocket_relay(
    app: FastAPI,
    *,
    identity: Identity,
    types: CredentialTypes,
    client: httpx.AsyncClient,
    peer_of: Callable[[WebSocket], Optional[str]] = lambda ws: ws.client.host if ws.client else None,
    cuts: Optional[SocketCuts] = None,
) -> None:
    """
    Add the ``/ws/<type>/<path>`` route to the relay's app.

    Args:
        app: The relay's ASGI app (``create_http_app``).
        identity: Recognises the calling engine and resolves its labels.
        types: The credential types: where each one's credential goes and what it allows.
        client: An HTTP/1.1 upstream client (a WebSocket upgrade needs HTTP/1.1),
            shared by every socket.
        peer_of: The address a socket's connection comes from.
        cuts: Where each socket whose key went in its handshake is registered,
            so a revoked engine, a released control or a cut keyring row
            closes it; None registers nothing (a test's relay).
    """

    @app.websocket('/ws/{provider_name}/{path:path}')
    async def relay(websocket: WebSocket, provider_name: str) -> None:
        """Relay one socket to its type's upstream, the credential on the handshake or in its frames."""
        # Step 1: the type
        provider = types.get(provider_name)
        if provider is None:
            await websocket.close(code=POLICY_VIOLATION, reason='unknown provider')
            return
        # A database login (E6) has no WebSocket upstream: its driver logs in at its protocol's listener.
        # Closed before accept, like every refusal here, so the engine sees an HTTP 403 and not the reason
        if getattr(provider, 'protocol', None):
            await websocket.close(code=POLICY_VIOLATION, reason='login_type')
            return
        # A gRPC type is served by the gRPC listener only
        if provider.transport != 'http':
            await websocket.close(code=POLICY_VIOLATION, reason='unsupported_credential_type')
            return

        # Step 2: the path, taken raw as the HTTP lane takes it, and never the
        # decoded one: that would turn a %2F into a segment break, and a %3F
        # or %23 into a "?" or "#" the rules judge as path while the upstream
        # reads it as the query or a fragment. Routing decodes the path, so a
        # raw path that does not start with the type's name as written (an
        # escaped letter in it) is refused, naming no path; so is a "?" or "#"
        # in the path (the server splits the query off at the first "?", and
        # a client sends no fragment). Then the label, from the hook's header
        # or the type's slot
        raw_path = (websocket.scope.get('raw_path') or b'').decode('latin-1')
        prefix = f'/ws/{provider.name}/'
        if not raw_path.startswith(prefix):
            await websocket.close(code=POLICY_VIOLATION, reason='bad_path')
            return
        # A "#" anywhere in the target: one parser keeps it in the query, and no
        # upstream gets what follows it, so no rule judges it
        raw_query = (websocket.scope.get('query_string') or b'').decode('latin-1')
        if '#' in raw_path or '#' in raw_query:
            await websocket.close(code=POLICY_VIOLATION, reason='bad_path')
            return
        text, node_path = label_and_path(
            provider, websocket.headers.get, websocket.query_params.get, '/' + raw_path[len(prefix) :]
        )
        if '?' in node_path or '#' in node_path:
            await websocket.close(code=POLICY_VIOLATION, reason='bad_path')
            return

        # Step 3: the calling engine, with the binding part its handshake names
        # (R396: a binding, the explicit none, or absent for a socket opened
        # without the hooks), which every frame's label is checked against too: the socket
        # is opened for one request. A handshake placement also needs its label
        # and grant now, before anything reaches the provider; a frame type's
        # socket opens to its fixed origin, and each frame is checked as it comes.
        # A cut of the engine, the control or the row while these are looked up
        # refuses the handshake: the grant may be the one the cut withdrew
        since = cuts.epoch if cuts is not None else 0
        try:
            binding = parse_binding(websocket.headers.get(BINDING_HEADER))
            engine = (await identity.engine_for(websocket.headers.get(ENGINE_HEADER), peer_of(websocket))).with_binding(
                binding, provider.name
            )
            grant: Optional[Grant] = None
            if not provider.frames:
                if not text:
                    raise IdentityError(401, 'no_credential', 'The handshake carries no credential label')
                grant = await identity.grant(engine, parse_label(text), provider.name)
                if grant.provider != provider.name:
                    raise IdentityError(403, 'wrong_provider', "The account is not this provider's")
                if cuts is not None and cuts.cut_since(engine.engine_id, grant.control_id, grant.row_id, since):
                    raise IdentityError(403, 'revoked', 'The credential was withdrawn while the handshake was checked')
        except (IdentityError, LabelError) as error:
            await websocket.close(code=POLICY_VIOLATION, reason=getattr(error, 'code', 'bad_credential'))
            return

        # Step 4: the connection's fields in the type's handshake placements.
        # A refusal comes in this order: credential_incomplete or
        # unsupported_credential (the placements, here), then
        # request_not_allowed (the rules, in step 5, which judge what the
        # placements wrote)
        try:
            rendered = render_auth(provider, grant) if grant is not None else None
        except Refused as refused:
            await websocket.close(code=POLICY_VIOLATION, reason=refused.code)
            return

        # Step 5: the upstream handshake's headers: the engine's less its own
        # handshake, credentials, proxy proof and the type's slots, plus the
        # connection's credential in those slots. The type's rules match the
        # connect URL on its path and on these headers, with the subprotocols
        # as httpx-ws writes them into the handshake: a header rule judges the
        # credential written into a placement header, never the value the
        # engine put there. A frame type has no grant yet: each frame's grant
        # checks the URL again, on the same headers
        drop = _NOT_FORWARDED | CREDENTIAL_SHAPED | {p.name for p in provider.placements('header')}
        headers: List[Tuple[str, str]] = [(k, v) for k, v in websocket.headers.items() if k.lower() not in drop]
        if rendered is not None:
            headers.extend(rendered.headers)
        subprotocols = [p.strip() for p in websocket.headers.get('sec-websocket-protocol', '').split(',') if p.strip()]
        offered = [('sec-websocket-protocol', ', '.join(subprotocols))] if subprotocols else []
        sent = header_values_in(headers + offered)
        # The engine's query as the connect URL sends it, the type's own slots
        # left out (the connection's credential goes there): what the rules judge
        slots = {p.name for p in provider.placements('query')}
        engine_pairs = [(k, v) for k, v in parse_qsl(raw_query, keep_blank_values=True) if k not in slots]
        # with the connection's credential in the type's query slots, as the
        # connect URL carries it: a space written %20, as it is sent, never
        # "+", which the rules read as a plus
        query = urlencode([*engine_pairs, *(rendered.query if rendered is not None else ())], quote_via=quote)

        def check_connect(targets: Sequence[str]) -> None:
            """
            Refuse the connect URL when the type's rules do not let it through for a grant's targets.

            Args:
                targets: The grant's targets, which a rule's ``$scopes`` stands for.

            Raises:
                Refused: 403 ``request_not_allowed``.
            """
            check_request(provider, targets, 'GET', node_path, sent, query)

        # A frame type's handshake has no grant, so a deny rule naming $scopes
        # is left out, and an allow rule naming it is judged by its shape
        # beside the plain ones (R185); the frames' check is the type's whole rule set
        try:
            if grant is not None:
                check_connect(grant.targets)
            else:
                check_request(_handshake_type(provider), (), 'GET', node_path, sent, query)
        except Refused as refused:
            await websocket.close(code=POLICY_VIOLATION, reason=refused.code)
            return

        # Step 6: the connect URL: the query from the scope, never from
        # websocket.url (Starlette builds that URL from the decoded path, so a
        # %3F in the path would shift into it), the type's query slots
        # replaced, and a url placement's prefix
        pairs = list(engine_pairs)
        path_prefix = ''
        if rendered is not None:
            pairs.extend(rendered.query)
            path_prefix = rendered.path_prefix
        origin = grant.origin if grant is not None else provider.origin
        if not origin:
            await websocket.close(code=POLICY_VIOLATION, reason='no upstream origin')
            return
        url = f'{_ws_origin(origin)}{path_prefix}{node_path}' + (
            f'?{urlencode(pairs, quote_via=quote)}' if pairs else ''
        )

        # Step 7: open the provider's socket, then accept the engine's with the
        # subprotocol the provider chose. The headers go to httpx as bytes, each
        # the bytes the engine sent: the server read them as latin-1, and httpx
        # writes a str value in ASCII, failing on any byte above 0x7f. The
        # connection's credential is ASCII already (render_auth), so nothing
        # here fails to encode. What outlives the handshake holds the connect
        # URL without its query or url prefix, and no header placement
        wire = httpx.Headers([(name.encode('latin-1'), value.encode('latin-1')) for name, value in headers])
        registration: Optional[int] = None
        try:
            async with _connect_upstream(
                client,
                url,
                wire,
                subprotocols,
                shown=f'{_ws_origin(origin)}{node_path}',
                forget=[placement.name for placement in provider.placements('header')],
            ) as upstream:
                # Step 7b: a handshake key's socket is registered before it is
                # accepted, so a cut closes it from here on; one cut while the
                # provider's socket opened is refused (a 403 to the engine)
                revoked: Optional[anyio.Event] = None
                if cuts is not None and grant is not None:
                    revoked = anyio.Event()
                    registration = cuts.track(engine.engine_id, grant.control_id, grant.row_id, since, revoked.set)
                    if registration is None:
                        await websocket.close(code=POLICY_VIOLATION, reason='revoked')
                        return
                await websocket.accept(subprotocol=upstream.subprotocol)
                frame_check: Optional[Callable[[Sequence[str]], None]] = check_connect
                if not provider.frames:
                    # Step 8: a handshake placement's key is spent once the
                    # socket is open: nothing more is checked or sent with it,
                    # so this frame lets go of everything that holds it. The
                    # requests httpx and httpcore keep for the socket's life
                    # were left keyless as the handshake was answered
                    # (_connect_upstream)
                    del grant, rendered, headers, sent, query, pairs, url, wire, path_prefix
                    frame_check = check_connect = None
                await _pump(websocket, upstream, provider, engine, identity, frame_check, revoked)
        except WebSocketDisconnect as closed:
            # the provider closed: pass its code on
            await _close_quietly(websocket, sendable_close_code(closed.code), closed.reason or '')
        except DestinationRefused as refused:
            # the upstream client's destination check refused the origin, as
            # the HTTP lane's 403 destination_refused: it refuses while the
            # socket opens, so the engine's is not accepted yet and this close
            # answers its handshake 403, as every refusal before it does (on
            # an accepted socket it would be a 1008 close with this reason).
            # The sentence names the type and a host or address, never the
            # connect URL, whose query or prefix may hold the key
            _log.info('The %s socket was refused: %s', provider.name, refused)
            await _close_quietly(websocket, POLICY_VIOLATION, 'destination_refused')
        except (httpx.HTTPError, OSError) as error:
            _log.info('The %s socket could not be opened: %s', provider.name, error)
            await _close_quietly(websocket, 1011, 'upstream unreachable')
        finally:
            if cuts is not None:
                cuts.untrack(registration)


def _handshake_type(provider: CredentialType) -> CredentialType:
    """
    The type a frame type's handshake is judged as: an allow rule naming ``$scopes`` judged by its shape alone.

    A frame type's handshake has no grant, so a rule naming ``$scopes`` has
    no target to stand for and is left out. Left out of the allow list, it
    refused every connect URL of a type whose allow rules all name them
    (R185), and every URL of a mixed list that only it lets through. Before
    a grant is known such a rule can refuse only what it lets through for
    no grant at all, so at the handshake ``$scopes`` stands for any text in
    one segment (:data:`ANY_TARGETS`): ``^/open/($scopes)(/|$)`` lets any
    ``/open/<name>`` through and nothing else, and the type's plain allow
    rules, its deny rules, its path and its query are judged as ever. A deny
    rule naming ``$scopes`` stays left out: it would refuse what a grant may
    allow. Each frame's grant checks the whole rule set again, with its
    targets, before its key is written (:func:`_substitute`).

    Args:
        provider: The credential type.

    Returns:
        ``provider`` itself, unless it is a frame type whose allow list names
        ``$scopes``: then the same type with ``$scopes`` in those allow rules
        standing for any one-segment text.
    """
    rules = provider.rules
    if not provider.frames or rules.allow is None or not any(rule.url and SCOPES in rule.url for rule in rules.allow):
        return provider
    allow = tuple(
        replace(rule, url=rule.url.replace(SCOPES, ANY_TARGETS)) if rule.url and SCOPES in rule.url else rule
        for rule in rules.allow
    )
    return replace(provider, rules=RuleSet(allow, rules.deny, rules.scoped, rules.patterns))


@asynccontextmanager
async def _connect_upstream(
    client: httpx.AsyncClient,
    url: str,
    headers: httpx.Headers,
    subprotocols: Sequence[str],
    *,
    shown: str,
    forget: Sequence[str],
) -> AsyncIterator[AsyncWebSocketSession]:
    """
    Open the provider's socket as httpx-ws's ``aconnect_ws`` does, keeping no copy of the key once it is sent (R287).

    The request is the one ``aconnect_ws`` (httpx-ws 0.10) sends: a ``GET``
    on the client, streamed, with the WebSocket handshake's own headers
    written over the given ones; the session is its default
    ``AsyncWebSocketSession`` with its defaults, closed with the response.
    An answer other than 101 raises ``WebSocketUpgradeError`` with the
    response, and the client's own errors pass through, as there. What
    differs is what outlives the handshake: ``aconnect_ws`` keeps the
    connect URL and the headers in its generators' frames, and httpx and
    httpcore keep the request, URL and headers, for as long as the upgraded
    response is open, which is the socket's life. A key in a query or url
    placement lives in that URL, one in a header placement in those headers.
    Here this frame lets go of both once the request is sent, and each kept
    request is left holding ``shown`` and no header in ``forget``. httpcore's
    request is the one its ``trace`` extension names as it sends the headers.
    The context manager the caller's ``async with`` holds keeps this call's
    arguments only until it is entered: ``contextlib``'s
    ``_AsyncGeneratorContextManager.__aenter__`` deletes them first (Python
    3.10 and later), and the caller drops its own URL and headers once a
    handshake key's socket is open.

    Args:
        client: The HTTP/1.1 upstream client.
        url: The connect URL, which may hold the key.
        headers: The upstream handshake's headers, which may hold the key;
            the handshake's own are written over them, as ``aconnect_ws`` writes them.
        subprotocols: The subprotocols offered; none sends no ``sec-websocket-protocol``.
        shown: The connect URL without a key: what the kept requests are left holding.
        forget: The type's header placements, taken out of the kept requests.

    Yields:
        The provider's socket.

    Raises:
        WebSocketUpgradeError: The provider answered with anything but 101.
    """
    kept: List[httpcore.Request] = []

    async def trace(event: str, info: Dict[str, Any]) -> None:
        # httpcore hands over the request it keeps while the response is open
        held = info.get('request')
        if isinstance(held, httpcore.Request) and all(held is not seen for seen in kept):
            kept.append(held)

    # Step 1: the handshake's own headers over the given ones, as httpx-ws
    # writes them (its _get_headers), then the request, sent streamed
    handshake = {
        'connection': 'upgrade',
        'upgrade': 'websocket',
        'sec-websocket-key': base64.b64encode(secrets.token_bytes(16)).decode('utf-8'),
        'sec-websocket-version': '13',
    }
    if subprotocols:
        handshake['sec-websocket-protocol'] = ', '.join(subprotocols)
    headers.update(handshake)
    request = client.build_request('GET', url, headers=headers, extensions={'trace': trace})
    del url, headers
    response = await client.send(request, stream=True)
    del request
    try:
        # Step 2: the key is on the wire; what stays open with the socket holds none of it
        _forget_request(response, kept, shown, forget)
        kept.clear()
        if response.status_code != 101:
            raise WebSocketUpgradeError(response)
        async with AsyncWebSocketSession(response.extensions['network_stream'], response=response) as session:
            yield session
    finally:
        await response.aclose()


def _forget_request(
    response: httpx.Response, kept: Sequence[httpcore.Request], shown: str, forget: Sequence[str]
) -> None:
    """
    Leave the handshake's requests that outlive it holding a keyless URL and no header placement.

    httpx's request is the response's own; httpcore's is held by its pool
    and its connection's response stream until the response closes. Neither
    is sent again; httpcore reads only its scheme, host and port, which stay.

    Args:
        response: The handshake's response, whose ``request`` is httpx's.
        kept: httpcore's requests for it.
        shown: The connect URL without a key.
        forget: The header names to take out.
    """
    names = {name.lower() for name in forget}
    keyless = httpx.URL(shown)
    request = response.request
    request.url = keyless
    for name in names:
        if name in request.headers:
            del request.headers[name]
    for held in kept:
        held.url = httpcore.URL(scheme=held.url.scheme, host=held.url.host, port=held.url.port, target=keyless.raw_path)
        held.headers = [(name, value) for name, value in held.headers if name.decode('latin-1').lower() not in names]


async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    """Close the engine's socket, which may already be gone."""
    try:
        await websocket.close(code=code, reason=reason)
    except RuntimeError:
        pass


async def _pump(
    websocket: WebSocket,
    upstream: Any,
    provider: CredentialType,
    engine: EngineRef,
    identity: Identity,
    check_connect: Optional[Callable[[Sequence[str]], None]],
    revoked: Optional[anyio.Event] = None,
) -> None:
    """
    Frames both ways until either side closes; the other side is then closed with the same code.

    A cut (``revoked`` set by :class:`SocketCuts`) closes both: the engine's
    with 1008 ``revoked``, the provider's with 1008.

    Args:
        websocket: The engine's socket.
        upstream: The provider's socket (httpx-ws).
        provider: The credential type.
        engine: The calling engine.
        identity: Resolves labels found in frames, for every matching frame:
            no grant is kept on the socket, so the identity's cache decides
            how long one lasts and a forget there reaches an open socket.
        check_connect: Checks the socket's connect URL and the upstream
            handshake's headers against the type's rules for a frame grant's
            targets (raises ``Refused``). None for a type with no frame
            placement, which checks nothing once its socket is open.

    Raises:
        ValueError: A frame type given no check: its frames would go on unchecked.
    """
    if provider.frames and check_connect is None:
        raise ValueError('A frame type is pumped with its connect check')

    def cutting() -> bool:
        """Whether a cut is closing both sides: the pumps then leave the closing to it."""
        return revoked is not None and revoked.is_set()

    async def engine_to_upstream() -> None:
        while True:
            message = await websocket.receive()
            if message['type'] == 'websocket.disconnect':
                if not cutting():
                    await upstream.close(sendable_close_code(message.get('code')))
                return
            if message.get('bytes') is not None:
                await upstream.send_bytes(message['bytes'])
                continue
            text = message.get('text')
            if text is None:
                continue
            if provider.frames:
                # a label that does not check out closes as bad_credential; a
                # grant whose targets the connect URL's rules refuse, with the
                # refusal's own code, as the handshake's refusal closes
                reason = 'bad_credential'
                try:
                    text = await _substitute(text, provider, engine, identity, check_connect)  # type: ignore[arg-type]
                except Refused as refused:
                    text, reason = None, refused.code
                if text is None:
                    await websocket.close(code=POLICY_VIOLATION, reason=reason)
                    await upstream.close(POLICY_VIOLATION)
                    return
            await upstream.send_text(text)
            # a substituted frame holds the key: let it go now, not when the
            # engine's next frame arrives, which on an idle socket may be never
            del text

    async def upstream_to_engine() -> None:
        while True:
            try:
                event = await upstream.receive()
            except WebSocketDisconnect as closed:
                if not cutting():
                    await _close_quietly(websocket, sendable_close_code(closed.code), closed.reason or '')
                return
            if isinstance(event, TextMessage):
                await websocket.send_text(event.data)
            elif isinstance(event, BytesMessage):
                await websocket.send_bytes(bytes(event.data))
            elif isinstance(event, CloseConnection):
                if not cutting():
                    await _close_quietly(websocket, sendable_close_code(event.code), event.reason or '')
                return

    # The two pumps run in a scope of their own, so a cut can stop them before
    # it closes: a pump blocked writing to a provider that stopped reading holds
    # the socket's write lock, which the close would wait on with no bound
    pumps = anyio.CancelScope()

    async with anyio.create_task_group() as group:

        async def pumping() -> None:
            with pumps:
                async with anyio.create_task_group() as inner:

                    async def run(fn: Callable[[], Any]) -> None:
                        try:
                            await fn()
                        except (WebSocketDisconnect, RuntimeError, OSError, LocalProtocolError):
                            pass
                        except WebSocketNetworkError:
                            # the provider's connection broke without a close frame
                            # (httpx-ws raises this, not an OSError): the engine hears
                            # 1011, as it does when the provider cannot be reached at all
                            if not cutting():
                                await _close_quietly(websocket, 1011, 'upstream lost')
                        inner.cancel_scope.cancel()

                    inner.start_soon(run, engine_to_upstream)
                    inner.start_soon(run, upstream_to_engine)
            group.cancel_scope.cancel()

        group.start_soon(pumping)
        if revoked is not None:

            async def cut() -> None:
                await revoked.wait()
                # The pumps stop first, so nothing more is relayed either way;
                # then the engine hears 1008 "revoked" and the provider 1008,
                # shielded from this group's cancellation (the pumps' end
                # cancels it), the provider's close bounded: one that stopped
                # reading is left to the connection's own close
                pumps.cancel()
                with anyio.CancelScope(shield=True):
                    await _close_quietly(websocket, POLICY_VIOLATION, 'revoked')
                    with anyio.move_on_after(CUT_CLOSE_WAIT):
                        try:
                            await upstream.close(POLICY_VIOLATION)
                        except (WebSocketDisconnect, WebSocketNetworkError, RuntimeError, OSError, LocalProtocolError):
                            pass
                group.cancel_scope.cancel()

            group.start_soon(cut)


async def _substitute(
    text: str,
    provider: CredentialType,
    engine: EngineRef,
    identity: Identity,
    check_connect: Callable[[Sequence[str]], None],
) -> Optional[str]:
    """
    Put the connection's credential into the frames its type names, in place of a label that checks out.

    Args:
        text: The engine's text frame.
        provider: The credential type (``frame`` placements).
        engine: The calling engine.
        identity: Resolves the label, on every call: a cached identity answers
            a repeat from its cache, within its expiry and its forgets.
        check_connect: Checks the socket's connect URL and the upstream
            handshake's headers against the type's rules for a grant's targets.

    Returns:
        The frame to send on (unchanged when no placement's condition holds,
        or none has a string at its pointer), or None when a string there is
        not a label or is a label that does not check out.

    Raises:
        Refused: The type's rules refuse the connect URL for a grant's
            targets; the frame is never sent.
    """
    # Step 1: only a JSON frame that matches a placement's condition (a frame
    # nested past the parser's limit is not one a type names; it goes on as
    # sent, so at worst a label reaches the provider, never a key)
    try:
        frame = json.loads(text)
    except (ValueError, RecursionError):
        return text
    slots = []
    for placement in provider.frames:
        if _frame_matches(placement, frame):
            found, value = _pointer_get(frame, placement.pointer)
            if found and isinstance(value, str):
                slots.append((placement, value))
    if not slots:
        return text

    # Step 2: each value at a pointer must be a label this engine may use. The
    # pointer is the type's credential slot, so anything else there is a
    # credential the engine should not hold, refused as the handshake and the
    # HTTP lane refuse one. The grant is asked for every frame, never kept
    # here, so its expiry and a revocation reach this socket
    for placement, value in slots:
        try:
            label = parse_label(placement.value.label_in(value) or '')
            grant = await identity.grant(engine, label, provider.name)
        except (LabelError, IdentityError):
            return None
        if grant.provider != provider.name:
            return None
        # A frame type's socket is open to its fixed origin, not the grant's:
        # a key whose connection names another origin is not sent here
        if grant.origin.rstrip('/') != provider.origin.rstrip('/'):
            return None
        # The socket opened on a connect URL checked with no targets, which
        # leaves out a rule naming $scopes: checked again with this grant's
        # targets, so a deny rule that names them holds before the key is written
        check_connect(grant.targets)

        # Step 3: the credential at that pointer, nowhere else
        try:
            _pointer_set(frame, placement.pointer, placement.value.render(grant.value))
        except FieldMissing:
            return None
    return json.dumps(frame, separators=(',', ':'), ensure_ascii=False)
