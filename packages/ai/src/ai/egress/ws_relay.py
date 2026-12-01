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

``/ws/<provider>/<path>`` opens the provider's socket and pumps frames both
ways, text and binary as they come; each side answers its own pings, and a
close code passes through. The key goes where the catalog says:

- **On the handshake** (``header`` or ``query`` placement, as realtime APIs
  take it): the label comes from ``x-rr-credential`` on the engine's handshake
  (the client hooks add it) or from the provider's own slot there; the proxy
  checks it before it opens the upstream socket, and writes the real key into
  the upstream handshake.
- **Inside a frame** (``frame`` placement, as Discord's gateway takes it in
  IDENTIFY and RESUME): the upstream socket opens without a key, and the
  proxy replaces the label with the key only at the catalog's JSON pointer,
  only in frames that match the catalog's condition, and only after checking
  that label. A label anywhere else, in any frame, is sent on untouched, so a
  node cannot get a key written into a message it sends. A matching frame
  whose value at the pointer is not a label, or is one that does not check
  out, closes the socket (1008) and is never sent on. Every matching frame is
  checked afresh, so a grant that has expired or been revoked stops the next
  IDENTIFY or RESUME on a socket that is already open.

A refusal on the handshake rejects it before the engine's socket is accepted.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, List, Optional, Tuple
from urllib.parse import urlencode, parse_qsl, urlsplit

import anyio
import httpx
from fastapi import FastAPI, WebSocket
from httpx_ws import WebSocketDisconnect, WebSocketNetworkError, aconnect_ws
from wsproto.events import BytesMessage, CloseConnection, TextMessage

from .catalog import Catalog, Provider
from .http_relay import CREDENTIAL_HEADER, CREDENTIAL_SHAPED, ENGINE_HEADER
from .identity import EngineRef, Grant, Identity, IdentityError
from .label import LabelError, parse_label

_log = logging.getLogger(__name__)

#: The close code for a frame or handshake the proxy refuses (RFC 6455 policy violation).
POLICY_VIOLATION = 1008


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


def _frame_matches(provider: Provider, frame: Any) -> bool:
    """
    Whether a parsed frame is one the catalog puts the key into.

    Args:
        provider: The provider's catalog entry (a ``frame`` placement).
        frame: The parsed frame.

    Returns:
        True when every condition of the placement holds.
    """
    for pointer, allowed in provider.placement.when:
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
    catalog: Catalog,
    client: httpx.AsyncClient,
    peer_of: Callable[[WebSocket], Optional[str]] = lambda ws: ws.client.host if ws.client else None,
) -> None:
    """
    Add the ``/ws/<provider>/<path>`` route to the relay's app.

    Args:
        app: The relay's ASGI app (``create_http_app``).
        identity: Recognises the calling engine and resolves its labels.
        catalog: Where each provider's key goes.
        client: An HTTP/1.1 upstream client (a WebSocket upgrade needs HTTP/1.1),
            shared by every socket.
        peer_of: The address a socket's connection comes from.
    """

    @app.websocket('/ws/{provider_name}/{path:path}')
    async def relay(websocket: WebSocket, provider_name: str, path: str) -> None:
        """Relay one socket to its provider, the key on the handshake or in its frame."""
        # Step 1: the provider
        provider = catalog.get(provider_name)
        if provider is None:
            await websocket.close(code=POLICY_VIOLATION, reason='unknown provider')
            return
        placement = provider.placement

        # Step 2: the calling engine. A handshake placement also needs its label
        # and grant now, before anything reaches the provider
        try:
            engine = await identity.engine_for(websocket.headers.get(ENGINE_HEADER), peer_of(websocket))
            grant: Optional[Grant] = None
            if placement.kind != 'frame':
                text = websocket.headers.get(CREDENTIAL_HEADER) or (
                    websocket.query_params.get(placement.name)
                    if placement.kind == 'query'
                    else websocket.headers.get(placement.name, '')[len(placement.prefix) :]
                )
                if not text:
                    raise IdentityError(401, 'no_credential', 'The handshake carries no credential label')
                grant = await identity.grant(engine, parse_label(text), provider.name)
                if grant.provider != provider.name:
                    raise IdentityError(403, 'wrong_provider', "The account is not this provider's")
        except (IdentityError, LabelError) as error:
            await websocket.close(code=POLICY_VIOLATION, reason=getattr(error, 'code', 'bad_credential'))
            return

        # Step 3: the upstream handshake: the engine's headers less its own
        # handshake, credentials and proxy proof; the key in its slot
        drop = _NOT_FORWARDED | CREDENTIAL_SHAPED | {placement.name.lower()}
        headers: List[Tuple[str, str]] = [(k, v) for k, v in websocket.headers.items() if k.lower() not in drop]
        # the query from the scope, never from websocket.url: Starlette builds that
        # URL from the decoded path, so a %3F in the path would shift into it
        query = (websocket.scope.get('query_string') or b'').decode('latin-1')
        pairs = [(k, v) for k, v in parse_qsl(query, keep_blank_values=True)]
        if grant is not None and placement.kind == 'header':
            headers.append((placement.name, f'{placement.prefix}{grant.secret}'))
        if placement.kind == 'query':
            pairs = [(k, v) for k, v in pairs if k != placement.name]
            if grant is not None:
                pairs.append((placement.name, grant.secret))
        origin = grant.origin if grant is not None else provider.origin
        if not origin:
            await websocket.close(code=POLICY_VIOLATION, reason='no upstream origin')
            return
        # The path is taken raw, as the HTTP lane takes it: the decoded one would
        # turn a %2F into a segment break and a %3F into the start of the query
        raw_path = (websocket.scope.get('raw_path') or b'').decode('latin-1')
        prefix = f'/ws/{provider.name}/'
        upstream_path = raw_path[len(prefix) :] if raw_path.startswith(prefix) else path
        url = f'{_ws_origin(origin)}/{upstream_path}' + (f'?{urlencode(pairs)}' if pairs else '')
        subprotocols = [p.strip() for p in websocket.headers.get('sec-websocket-protocol', '').split(',') if p.strip()]

        # Step 4: open the provider's socket, then accept the engine's with the
        # subprotocol the provider chose
        try:
            async with aconnect_ws(
                url, client, headers=httpx.Headers(headers), subprotocols=subprotocols or None
            ) as upstream:
                await websocket.accept(subprotocol=upstream.subprotocol)
                await _pump(websocket, upstream, provider, engine, identity)
        except WebSocketDisconnect as closed:
            # the provider closed: pass its code on
            await _close_quietly(websocket, sendable_close_code(closed.code), closed.reason or '')
        except (httpx.HTTPError, OSError) as error:
            _log.info('The %s socket could not be opened: %s', provider.name, error)
            await _close_quietly(websocket, 1011, 'upstream unreachable')


async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    """Close the engine's socket, which may already be gone."""
    try:
        await websocket.close(code=code, reason=reason)
    except RuntimeError:
        pass


async def _pump(websocket: WebSocket, upstream: Any, provider: Provider, engine: EngineRef, identity: Identity) -> None:
    """
    Frames both ways until either side closes; the other side is then closed with the same code.

    Args:
        websocket: The engine's socket.
        upstream: The provider's socket (httpx-ws).
        provider: The provider's catalog entry.
        engine: The calling engine.
        identity: Resolves labels found in frames, for every matching frame:
            no grant is kept on the socket, so the identity's cache decides
            how long one lasts and a forget there reaches an open socket.
    """

    async def engine_to_upstream() -> None:
        while True:
            message = await websocket.receive()
            if message['type'] == 'websocket.disconnect':
                await upstream.close(sendable_close_code(message.get('code')))
                return
            if message.get('bytes') is not None:
                await upstream.send_bytes(message['bytes'])
                continue
            text = message.get('text')
            if text is None:
                continue
            if provider.placement.kind == 'frame':
                text = await _substitute(text, provider, engine, identity)
                if text is None:
                    await websocket.close(code=POLICY_VIOLATION, reason='bad_credential')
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
                await _close_quietly(websocket, sendable_close_code(closed.code), closed.reason or '')
                return
            if isinstance(event, TextMessage):
                await websocket.send_text(event.data)
            elif isinstance(event, BytesMessage):
                await websocket.send_bytes(bytes(event.data))
            elif isinstance(event, CloseConnection):
                await _close_quietly(websocket, sendable_close_code(event.code), event.reason or '')
                return

    async with anyio.create_task_group() as group:

        async def run(fn: Callable[[], Any]) -> None:
            try:
                await fn()
            except (WebSocketDisconnect, RuntimeError, OSError):
                pass
            except WebSocketNetworkError:
                # the provider's connection broke without a close frame (httpx-ws
                # raises this, not an OSError): the engine hears 1011, as it does
                # when the provider cannot be reached at all
                await _close_quietly(websocket, 1011, 'upstream lost')
            group.cancel_scope.cancel()

        group.start_soon(run, engine_to_upstream)
        group.start_soon(run, upstream_to_engine)


async def _substitute(text: str, provider: Provider, engine: EngineRef, identity: Identity) -> Optional[str]:
    """
    Put the real key into a frame the catalog names, in place of a label that checks out.

    Args:
        text: The engine's text frame.
        provider: The provider's catalog entry (a ``frame`` placement).
        engine: The calling engine.
        identity: Resolves the label, on every call: a cached identity answers
            a repeat from its cache, within its expiry and its forgets.

    Returns:
        The frame to send on (unchanged when it is not a matching frame, or has
        no string at the pointer), or None when the string there is not a label
        or is a label that does not check out.
    """
    # Step 1: only a JSON frame that matches the catalog's condition
    # (a frame nested past the parser's limit is not one the catalog names; it
    # goes on as sent, so at worst a label reaches the provider, never a key)
    try:
        frame = json.loads(text)
    except (ValueError, RecursionError):
        return text
    if not _frame_matches(provider, frame):
        return text
    found, value = _pointer_get(frame, provider.placement.name)
    if not found or not isinstance(value, str):
        return text

    # Step 2: the value at the pointer must be a label this engine may use. The
    # pointer is the provider's credential slot, so anything else there is a
    # credential the engine should not hold, refused as the handshake and the
    # HTTP lane refuse one. The grant is asked for every frame, never kept
    # here, so its expiry and a revocation reach this socket
    try:
        label = parse_label(value)
    except LabelError:
        return None
    try:
        grant = await identity.grant(engine, label, provider.name)
    except IdentityError:
        return None
    if grant.provider != provider.name:
        return None
    # A frame provider's socket is open to the catalog's origin, not the
    # grant's: a key whose account names another origin is not sent here
    if grant.origin.rstrip('/') != provider.origin.rstrip('/'):
        return None

    # Step 3: the key at that pointer, nowhere else
    _pointer_set(frame, provider.placement.name, grant.secret)
    return json.dumps(frame, separators=(',', ':'), ensure_ascii=False)
