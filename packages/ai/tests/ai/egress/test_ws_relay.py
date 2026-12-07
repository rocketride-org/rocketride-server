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
End-to-end tests of the WebSocket relay over real sockets: a realtime-style API
that takes its key on the handshake, and a Discord-style gateway that takes it
inside IDENTIFY.
"""

from __future__ import annotations

import json
import socket
import threading
from unittest import mock

import httpcore
import httptools  # noqa: F401  (uvicorn's second parser, which `parsed` serves the relay under: missing, the run fails)
import httpx
import pytest
from fastapi import FastAPI, WebSocket
from httpx_ws import WebSocketDisconnect, WebSocketUpgradeError, connect_ws
from websockets.sync.client import connect as ws_connect
from websockets.sync.server import serve as ws_serve

from ai.connections.upstream import create_upstream_client
from ai.egress import core as core_module
from ai.egress import ws_relay
from ai.egress.core import ProxyCore
from ai.egress.http_relay import create_http_app
from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.ws_relay import CUTS_KEPT, SocketCuts, install_websocket_relay, sendable_close_code

from .types_fixture import bearer, kind, login, types_of

HEX = '0123456789abcdef0123456789abcdef'
OTHER = 'fedcba9876543210fedcba9876543210'
REVOCABLE = '00112233445566778899aabbccddeeff'
LABEL = str(Label(HEX, 'work'))
TOKEN = 'engine-token-1'
# Bindings (requests' correlationIds, R396): this control's own, and another holder's, which the identity refuses
BINDING = 'a' * 32
FOREIGN_BINDING = 'b' * 32
# The connection's two secret fields, told apart so a test sees which one a placement wrote
APIKEY = 'sk-REAL'  # gitleaks:allow (a fixture: the key a handshake type writes into its bearer header)
BOT_TOKEN = 'bot-REAL'  # gitleaks:allow (a fixture: the token a frame type writes into IDENTIFY and RESUME)
# The probe account's key: no other test's key holds it, so a search for it finds only this connection's
PROBE_KEY = 'probe-REAL-5c1e9a'  # gitleaks:allow (a fixture: the key the R287 test looks for while the socket is open)


def _upstream(state):
    app = FastAPI()

    @app.websocket('/v1/realtime')
    async def realtime(ws: WebSocket):
        # every socket that reaches it, so a test can show one never did
        state['reached'].append(ws.scope['raw_path'])
        offered = ws.scope.get('subprotocols') or []
        await ws.accept(subprotocol=offered[0] if offered else None)
        await ws.send_text(json.dumps({'headers': dict(ws.headers), 'query': ws.url.query}))
        while True:
            message = await ws.receive()
            if message['type'] == 'websocket.disconnect':
                # recorded per connection (?tag=…), so a late close from another test cannot stand in
                tag = ws.query_params.get('tag')
                if tag in state['closes']:
                    state['closes'][tag]['code'] = message.get('code')
                    state['closes'][tag]['event'].set()
                return
            if message.get('text') is not None:
                if message['text'] == 'close-4004':
                    await ws.close(code=4004)
                    return
                await ws.send_text('echo:' + message['text'])
            elif message.get('bytes') is not None:
                await ws.send_bytes(b'echo:' + message['bytes'])

    @app.websocket('/raw/{rest:path}')
    async def raw(ws: WebSocket, rest: str):
        await ws.accept()
        # from the scope: Starlette builds ws.url from the decoded path
        seen = {'raw_path': ws.scope['raw_path'].decode(), 'query': ws.scope['query_string'].decode()}
        await ws.send_text(json.dumps(seen))
        await ws.close()

    # /blocked and /open: the scoped gateway's connect URLs, one its deny rule names
    @app.websocket('/gateway')
    @app.websocket('/blocked/{rest:path}')
    @app.websocket('/open/{rest:path}')
    async def gateway(ws: WebSocket):
        await ws.accept()
        while True:
            message = await ws.receive()
            if message['type'] == 'websocket.disconnect':
                return
            state['frames'].append(message.get('text'))
            await ws.send_text('ack')

    return app


def _serve(core, name, app, parser):
    """
    Serve an app on the core's loop as the proxy does, its HTTP read by one named uvicorn parser.

    The proxy runs uvicorn with ``http='h11'`` (R310). What a raw "#" in a
    request target becomes is the parser's choice, so a test names the parser
    it runs under, httptools included should the pin ever go.
    """
    config = core_module._ServerLoggingConfig
    built = []

    def build(app, **kw):
        """The core's uvicorn config, with the parser named in place of the core's own."""
        built.append(config(app, **{**kw, 'http': parser}))
        return built[-1]

    with mock.patch.object(core_module, '_ServerLoggingConfig', build):
        listener = core.add_http_app(name, app, '127.0.0.1')
    # the parser that runs, not only the one asked for (uvicorn.protocols.http.<parser>_impl)
    assert built[0].http_protocol_class.__module__.endswith(f'.{parser}_impl')
    return listener


def _vanish(ws):
    # a provider whose connection drops after the first frame, with no close frame
    ws.recv()
    ws.socket.shutdown(socket.SHUT_RDWR)


@pytest.fixture(scope='module')
def stack():
    core = ProxyCore(workers=2, name='egress-ws-test')
    core.start()
    state = {'frames': [], 'closes': {}, 'granted': {HEX, REVOCABLE}, 'reached': [], 'bindings': [], 'hooked': []}
    upstream = core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    origin = f'http://127.0.0.1:{upstream.port}'
    vanishing = ws_serve(_vanish, '127.0.0.1', 0)
    threading.Thread(target=vanishing.serve_forever, daemon=True).start()

    class Identity:
        async def engine_for(self, token, peer):
            if token != TOKEN:
                raise IdentityError(401, 'unknown_engine', 'no')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            if label.control not in state['granted'] or label.account not in ('work', 'elsewhere', 'keyless', 'probe'):
                raise IdentityError(403, 'not_granted', 'no')
            # 'elsewhere' is an account that names its own origin, 'keyless' one
            # that holds no secret (a local server's), 'probe' one whose key no
            # other account holds; every grant holds the target docs, which the
            # scoped gateways' rules name
            where = 'https://elsewhere.example' if label.account == 'elsewhere' else origin
            secrets = {} if label.account == 'keyless' else {'apikey': APIKEY, 'token': BOT_TOKEN}
            if label.account == 'probe':
                secrets = {'apikey': PROBE_KEY}
            return Grant(label.control_id, label.account, provider, where, secrets, targets=('docs',))

        async def admits(self, engine, label):
            # The cache asks it before every grant (R396): it records the
            # binding each handshake or frame named, and refuses another holder's
            state['bindings'].append(engine.binding)
            state['hooked'].append(engine.hooked)
            if engine.binding == FOREIGN_BINDING:
                raise IdentityError(403, 'not_bound', 'not this control')

    def frame(*ops):
        return {'type': 'frame', 'pointer': '/d/token', 'when': {'/op': list(ops)}, 'value': '$token'}

    types = types_of(
        realtime=bearer(),
        # a database login (E6): reached through its protocol's listener, never a WebSocket path
        postgres=login('postgres'),
        # the same API, its connect URL held to one path
        locked=bearer(allow=[{'url': '^/v1/realtime$', 'method': 'GET'}]),
        # the same API, its connect URL refused: what a decoded path would slip past
        realtime_denied=bearer(deny=[{'url': '^/v1/realtime$'}]),
        # header rules on the bearer slot, whose engine value the relay replaces with the key
        sent_key_allowed=bearer(allow=[{'url': '^/', 'header': {'authorization': f'^Bearer {APIKEY}$'}}]),
        placeholder_allowed=bearer(allow=[{'url': '^/', 'header': {'authorization': '^Bearer placeholder$'}}]),
        placeholder_denied=bearer(deny=[{'header': {'authorization': '^Bearer placeholder$'}}]),
        sent_key_denied=bearer(deny=[{'header': {'authorization': f'^Bearer {APIKEY}$'}}]),
        # the key in a query slot, and the same type whose rules refuse that very slot
        query_key=kind([{'type': 'query', 'name': 'key', 'value': '$apikey'}]),
        # the key in the connect URL's path (a url placement's prefix)
        url_key=kind([{'type': 'url', 'value': '/open/k$apikey'}]),
        query_key_denied=kind([{'type': 'query', 'name': 'key', 'value': '$apikey'}], deny=[{'queryNames': '^key$'}]),
        # a key that may be left out: of the bearer header, and of a query slot (a keyless local server)
        optional_header=kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey', 'optional': True}]
        ),
        optional_query=kind([{'type': 'query', 'name': 'key', 'value': '$apikey', 'optional': True}]),
        # rules on a query value holding a space, which the connect URL writes %20 as the rules read it
        query_space_allowed=bearer(allow=[{'url': '^/', 'query': {'q': '^two words$'}}]),
        query_space_denied=bearer(deny=[{'query': {'q': '^two words$'}}]),
        gw=kind([frame(2, 6)], origin, ('token',)),
        # a gateway whose deny rule names the grant's targets: its handshake has
        # no grant, so the rule can only hold once a frame's grant is known
        scopedgw=kind(
            [frame(2, 6)],
            origin,
            ('token',),
            scoped=True,
            allow=[{'url': '^/'}],
            deny=[{'url': '^/blocked/($scopes)(/|$)'}],
        ),
        # a gateway whose allow rules all name the grant's targets (R185), and
        # a deny rule that names none: its handshake has no grant, so the allow
        # list is left to each frame's check, which holds it with the targets
        scopedallowgw=kind(
            [frame(2, 6)],
            origin,
            ('token',),
            scoped=True,
            allow=[{'url': '^/open/($scopes)(/|$)'}],
            deny=[{'url': '^/blocked/'}],
        ),
        # a gateway whose allow list mixes a plain rule and one naming the
        # grant's targets: its handshake still holds the plain rule, beside
        # the scoped rule's shape
        mixedallowgw=kind(
            [frame(2, 6)],
            origin,
            ('token',),
            scoped=True,
            allow=[{'url': '^/gateway$'}, {'url': '^/open/($scopes)(/|$)'}],
        ),
        vanishing=kind([frame(2)], f'http://127.0.0.1:{vanishing.socket.getsockname()[1]}', ('token',)),
    )

    async def make_clients():
        return (
            create_upstream_client(http2=False),
            create_upstream_client(http2=False),
            create_upstream_client(http2=False, public_only=True),
        )

    # the WebSocket relay asks through a cache, so a forget can be seen reaching an open socket
    cached = CachedIdentity(Identity())
    http_client, ws_client, public_client = core.call(make_clients(), 5)
    app = create_http_app(identity=Identity(), types=types, client=http_client)
    install_websocket_relay(app, identity=cached, types=types, client=ws_client)
    # h11 named, so the stack does not change with what is installed; the
    # tests of a raw request target run under each parser (``parsed``)
    proxy = _serve(core, 'http', app, 'h11')
    # the same relay over a client that checks every destination, as the
    # cloud's proxy runs: the stand-in provider's ws://127.0.0.1 is refused
    public_app = FastAPI()
    install_websocket_relay(public_app, identity=cached, types=types, client=public_client)
    public = _serve(core, 'public', public_app, 'h11')
    try:
        yield {
            'app': app,
            'proxy': f'http://127.0.0.1:{proxy.port}',
            'public': f'http://127.0.0.1:{public.port}',
            'state': state,
            'core': core,
            'identity': cached,
            'origin': origin,
        }
    finally:
        core.call(http_client.aclose(), 5)
        core.call(ws_client.aclose(), 5)
        core.call(public_client.aclose(), 5)
        vanishing.shutdown()
        core.stop()


@pytest.fixture(scope='module', params=['h11', 'httptools'])
def parsed(request, stack):
    """The relay served under one uvicorn parser: ``{'parser', 'proxy'}``."""
    listener = _serve(stack['core'], f'http-{request.param}', stack['app'], request.param)
    return {'parser': request.param, 'proxy': f'http://127.0.0.1:{listener.port}'}


def _hooks(label=LABEL, token=TOKEN):
    headers = {'x-rr-engine': token}
    if label is not None:
        headers['x-rr-credential'] = label
    return headers


def _raw_handshake(proxy, target):
    """
    A WebSocket handshake whose request line is written by hand, and the status it is answered with.

    A client strips a URL's fragment, so a raw "#" in the target takes a
    request line of its own. The socket is closed once the status is read.
    """
    host, port = proxy.removeprefix('http://').split(':')
    hooks = ''.join(f'{name}: {value}\r\n' for name, value in _hooks().items())
    request = (
        f'GET {target} HTTP/1.1\r\n'
        f'Host: {host}:{port}\r\n'
        'Upgrade: websocket\r\nConnection: Upgrade\r\n'
        # RFC 6455's own sample nonce, not a secret
        'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n'  # gitleaks:allow
        f'{hooks}\r\n'
    )
    with socket.create_connection((host, int(port)), timeout=10) as raw:
        raw.sendall(request.encode('ascii'))
        status = raw.recv(4096).split(b'\r\n', 1)[0]
    return int(status.split(b' ')[1])


def test_a_handshake_key_is_written_into_the_upstream_handshake(stack):
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/realtime/v1/realtime?model=gpt-realtime',
            client,
            headers={**_hooks(), 'authorization': 'Bearer placeholder'},
            subprotocols=['realtime'],
        ) as ws:
            seen = json.loads(ws.receive_text())
            assert ws.subprotocol == 'realtime'
            ws.send_text('hello')
            assert ws.receive_text() == 'echo:hello'
            ws.send_bytes(b'\x00\x01')
            assert ws.receive_bytes() == b'echo:\x00\x01'
    assert seen['headers']['authorization'] == f'Bearer {APIKEY}'
    assert 'x-rr-credential' not in seen['headers'] and 'x-rr-engine' not in seen['headers']
    assert seen['query'] == 'model=gpt-realtime'


def _holds(value, secret, depth=0):
    """Whether a frame local holds the secret: as text, bytes, a grant, headers or a request, a level or two down."""
    if depth > 3:
        return False
    if isinstance(value, str):
        return secret in value
    if isinstance(value, (bytes, bytearray)):
        return secret.encode() in value
    if isinstance(value, Grant):
        return any(secret in v for v in value.secrets.values())
    if isinstance(value, httpx.Headers):
        return any(secret.encode() in v for _, v in value.raw)
    if isinstance(value, httpx.Request):
        return _holds(value.headers, secret, depth + 1) or _holds(str(value.url), secret, depth + 1)
    if isinstance(value, httpx.URL):
        return secret in str(value)
    if isinstance(value, httpcore.URL):
        return secret.encode() in value.target
    if isinstance(value, httpcore.Request):
        return _holds(value.url, secret, depth + 1) or any(secret.encode() in v for _, v in value.headers)
    if isinstance(value, httpx.Response):
        try:
            return _holds(value.request, secret, depth + 1)
        except RuntimeError:
            return False
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_holds(v, secret, depth + 1) for v in value)
    if isinstance(value, dict):
        return any(_holds(v, secret, depth + 1) for v in value.values())
    if hasattr(value, 'response') and isinstance(getattr(value, 'response', None), httpx.Response):
        return _holds(value.response, secret, depth + 1)
    return False


def _suspended_frames(*modules):
    """The frames of every suspended coroutine, async generator and generator whose code is in one of the modules."""
    import gc
    import types

    found = []
    for obj in gc.get_objects():
        if isinstance(obj, types.CoroutineType):
            frame = obj.cr_frame
        elif isinstance(obj, types.AsyncGeneratorType):
            frame = obj.ag_frame
        elif isinstance(obj, types.GeneratorType):
            frame = obj.gi_frame
        else:
            continue
        if frame is not None and any(m in frame.f_code.co_filename for m in modules):
            found.append(frame)
    return found


def _upstream_openers():
    """
    Every live context manager ``_connect_upstream`` returned, entered or not.

    ``contextlib`` builds one per call around the generator, keeping the
    call's arguments (the connect URL and the headers, which may hold the key)
    until it is entered; it is what the relay's ``async with`` holds for the
    socket's life, so what it still holds then outlives the handshake.
    """
    import contextlib
    import gc

    # The type first (what @asynccontextmanager returns): reading `.gen` off
    # every live object would ask pytest's MarkGenerator for a `gen` marker,
    # which --strict-markers refuses
    opener = contextlib._AsyncGeneratorContextManager
    code = ws_relay._connect_upstream.__wrapped__.__code__
    return [obj for obj in gc.get_objects() if type(obj) is opener and obj.gen.ag_code is code]


def test_an_open_socket_holds_no_handshake_key(stack):
    # R98 item 31: once the provider's socket is open, the relay's frames and
    # httpx-ws's no longer hold the key written into the handshake. The
    # identity's cache keeps its grant, by design, for its own expiry
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/realtime/v1/realtime?model=gpt-realtime',
            client,
            headers={**_hooks(), 'authorization': 'Bearer placeholder'},
        ) as ws:
            json.loads(ws.receive_text())
            ws.send_text('hello')
            assert ws.receive_text() == 'echo:hello'
            # the relay's and httpx-ws's suspended frames, while the socket is open
            frames = _suspended_frames('ws_relay.py', 'httpx_ws')
            assert any(f.f_code.co_name == 'relay' for f in frames)
            holding = [f.f_code.co_name for f in frames if any(_holds(v, APIKEY) for v in f.f_locals.values())]
            assert holding == []


def test_an_open_socket_lets_go_of_a_url_placements_prefix(stack):
    # CodeRabbit on #3661: a url placement's path prefix holds the key
    # (/open/k<key>), so the relay's frame drops it with the rest of the
    # handshake; and the provider's socket, the relay's `upstream`, keeps a
    # handshake response whose request no longer holds it (R287)
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/url_key/x', client, headers=_hooks()) as ws:
            ws.send_text('hello')
            assert ws.receive_text() == 'ack'
            frames = [f for f in _suspended_frames('ws_relay.py') if f.f_code.co_name == 'relay']
            assert frames
            holding = [name for f in frames for name, v in f.f_locals.items() if _holds(v, APIKEY)]
            assert holding == []


# R287: a key in the handshake's query, its url prefix or a header, while the socket is open.
# Every case reaches the /open/... stand-in, which answers each frame with 'ack'. Not
# /v1/realtime: its first frame echoes the handshake's headers and query (for the tests that
# show what reached the provider), so httpx-ws's receive task would hold the key as the last
# frame the provider sent (its `data` and `payload`), which is no copy the socket kept
@pytest.mark.parametrize(
    'provider, path',
    [('realtime', '/open/x'), ('query_key', '/open/x'), ('url_key', '/x')],
    ids=['header', 'query', 'url'],
)
def test_an_open_socket_keeps_no_request_or_url_holding_its_handshake_key(stack, provider, path):
    # httpx and httpcore keep the handshake's request (its URL and its headers)
    # while the upgraded response is open, which is the socket's life; httpx-ws
    # kept the connect URL in its own frames as well. None may hold the key:
    # nor any Headers object (the relay's `wire` was the one httpx-ws kept), nor
    # the context manager the relay's `async with` holds, whose call arguments
    # (the URL string and `wire`) contextlib keeps until it is entered
    import gc

    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/{provider}{path}', client, headers=_hooks(label=str(Label(HEX, 'probe')))
        ) as ws:
            ws.send_text('hello')
            assert ws.receive_text() == 'ack'
            gc.collect()
            kept = [
                type(obj).__name__
                for obj in gc.get_objects()
                if isinstance(obj, (httpx.Request, httpcore.Request, httpx.URL, httpcore.URL, httpx.Headers))
                and _holds(obj, PROBE_KEY)
            ]
            openers = _upstream_openers()
            assert openers
            opened = [name for opener in openers for name, v in vars(opener).items() if _holds(v, PROBE_KEY)]
            frames = _suspended_frames('ws_relay.py', 'httpx', 'httpcore')
            assert any(f.f_code.co_name == 'relay' for f in frames)
            held = [f.f_code.co_name for f in frames if any(_holds(v, PROBE_KEY) for v in f.f_locals.values())]
            assert (kept, opened, held) == ([], [], [])


def test_the_opener_scan_sees_a_key_in_the_call_arguments_it_keeps():
    # the scan above is only as good as its reach: an opener not yet entered
    # keeps its call's URL and headers, and the scan finds the key in both
    url = f'ws://p/x?key={APIKEY}'
    headers = httpx.Headers({'authorization': f'Bearer {APIKEY}'})
    # never entered, so its generator never runs (and is never awaited, so nothing warns)
    opener = ws_relay._connect_upstream(None, url, headers, (), shown='ws://p/x', forget=['authorization'])
    assert any(found is opener for found in _upstream_openers())
    assert [name for name, v in vars(opener).items() if _holds(v, APIKEY)] == ['args']
    del opener.args
    assert not _holds(vars(opener), APIKEY)
    # its keyword arguments are read as well
    opener.kwds['shown'] = url
    assert _holds(vars(opener), APIKEY)


def test_the_frame_check_proves_it_sees_a_key_it_is_shown():
    # the checks above are only as good as _holds: it finds the key in each place it looks
    request = httpx.Request('GET', 'http://p/x', headers={'authorization': f'Bearer {APIKEY}'})
    assert _holds(request, APIKEY)
    assert _holds(httpx.Headers({'authorization': f'Bearer {APIKEY}'}), APIKEY)
    assert _holds(Grant('=control/' + HEX, 'work', 'realtime', 'http://o', {'apikey': APIKEY}), APIKEY)
    assert _holds([('authorization', f'Bearer {APIKEY}')], APIKEY)
    assert not _holds(httpx.Headers({'authorization': 'Bearer placeholder'}), APIKEY)
    # in a URL's query or path, and in httpcore's request (its target and its headers)
    assert _holds(httpx.Request('GET', f'wss://p/x?key={APIKEY}'), APIKEY)
    assert _holds(httpx.URL(f'wss://p/open/k{APIKEY}/x'), APIKEY)
    assert _holds(httpcore.URL(scheme=b'wss', host=b'p', port=None, target=f'/x?key={APIKEY}'), APIKEY)
    assert _holds(httpcore.Request('GET', f'wss://p/open/k{APIKEY}/x'), APIKEY)
    assert _holds(
        httpcore.Request('GET', 'wss://p/x', headers=[(b'Authorization', f'Bearer {APIKEY}'.encode())]), APIKEY
    )
    assert not _holds(httpcore.Request('GET', 'wss://p/x', headers=[(b'Authorization', b'Bearer placeholder')]), APIKEY)


def test_an_escaped_path_reaches_the_provider_as_the_engine_sent_it(parsed):
    # decoded, the %2F would become a segment break and the %3F the start of the query
    with httpx.Client() as client:
        with connect_ws(f'{parsed["proxy"]}/ws/realtime/raw/a%2Fb%3Fc?x=1', client, headers=_hooks()) as ws:
            seen = json.loads(ws.receive_text())
    assert seen == {'raw_path': '/raw/a%2Fb%3Fc', 'query': 'x=1'}


def test_a_header_byte_above_0x7f_reaches_the_provider_as_the_engine_sent_it(stack):
    # the server reads a header's bytes as latin-1, and httpx writes a str value
    # in ASCII: handed over as text, this handshake failed with a 500
    headers = httpx.Headers([*_hooks().items(), (b'x-note', b'caf\xe9')])
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/realtime/v1/realtime', client, headers=headers) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['headers']['x-note'] == 'caf\xe9'
    assert seen['headers']['authorization'] == f'Bearer {APIKEY}'


def test_a_provider_that_vanishes_is_closed_to_the_engine_with_1011(stack):
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/vanishing/socket', client, headers=_hooks(label=None)) as ws:
            ws.send_text('hello')
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 1011


def test_the_engines_close_code_reaches_the_provider(stack):
    # websockets' client completes the closing handshake before it drops the
    # connection, so the proxy reads the engine's own code every time
    close = stack['state']['closes']['engine-close'] = {'event': threading.Event(), 'code': None}
    url = stack['proxy'].replace('http://', 'ws://') + '/ws/realtime/v1/realtime?tag=engine-close'
    with ws_connect(url, additional_headers=_hooks()) as ws:
        ws.recv(timeout=10)
        ws.close(code=4001)
    assert close['event'].wait(10)
    assert close['code'] == 4001


def test_an_engine_that_vanishes_is_closed_upstream_with_a_code_that_may_be_sent(stack):
    close = stack['state']['closes']['vanish'] = {'event': threading.Event(), 'code': None}
    url = stack['proxy'].replace('http://', 'ws://') + '/ws/realtime/v1/realtime?tag=vanish'
    ws = ws_connect(url, additional_headers=_hooks())
    ws.recv(timeout=10)
    # No close frame: the engine's TCP connection simply ends, as a killed process's does. A
    # shutdown first, because on Linux close() alone sends no FIN while the client's own reader
    # thread is still blocked in recv() on the socket (the descriptor stays referenced until that
    # call returns), so the proxy would never see the engine go; Windows' closesocket aborts the
    # blocked call, which is why the test passed there (R378). The kernel ends a dead process's
    # sockets with a FIN or RST, so the relay sees a real vanished engine either way
    ws.socket.shutdown(socket.SHUT_RDWR)
    ws.socket.close()
    assert close['event'].wait(10)
    # uvicorn reports the drop as 1006 (sent on as 1001) or, when it noticed the
    # drop between two receives, as 1005 (sent on as 1000; uvicorn 0.55 does).
    # Either way the provider gets a code that may be sent, never 1005 or 1006
    assert close['code'] in (1000, 1001)


@pytest.mark.parametrize(
    'code, expected',
    [(None, 1000), (1005, 1000), (1006, 1001), (1015, 1001), (1000, 1000), (1008, 1008), (4001, 4001), (2000, 1000)],
)
def test_reserved_close_codes_are_never_sent_on(code, expected):
    assert sendable_close_code(code) == expected


def test_the_providers_close_code_reaches_the_engine(stack):
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/realtime/v1/realtime', client, headers=_hooks()) as ws:
            ws.receive_text()
            ws.send_text('close-4004')
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 4004


def test_the_handshakes_binding_reaches_the_identity_and_never_the_provider(stack):
    # R396: the handshake's x-rr-binding is what the label is checked against
    stack['state']['bindings'].clear()
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/realtime/v1/realtime', client, headers={**_hooks(), 'x-rr-binding': BINDING}
        ) as ws:
            seen = json.loads(ws.receive_text())
    assert 'x-rr-binding' not in seen['headers']
    assert stack['state']['bindings'] == [BINDING]


@pytest.mark.parametrize(
    ('sent', 'binding', 'hooked'),
    [
        pytest.param({'x-rr-binding': BINDING}, BINDING, True, id='bound'),
        pytest.param({'x-rr-binding': '-'}, '', True, id='explicit-none'),
        pytest.param({}, '', False, id='no-part'),
    ],
)
def test_the_handshake_maps_each_binding_part_to_its_state(stack, sent, binding, hooked):
    # R396: a binding, the explicit none and no part (a socket opened with static headers) reach the identity apart
    stack['state']['bindings'].clear()
    stack['state']['hooked'].clear()
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/realtime/v1/realtime', client, headers={**_hooks(), **sent}) as ws:
            seen = json.loads(ws.receive_text())
    assert 'x-rr-binding' not in seen['headers']
    assert (stack['state']['bindings'], stack['state']['hooked']) == ([binding], [hooked])


def test_every_frame_label_is_checked_again_with_the_handshakes_state(stack):
    # a frame type is stricter than a handshake type: each frame asks for its grant, so each is checked
    frames = stack['state']['frames']
    frames.clear()
    stack['state']['bindings'].clear()
    stack['state']['hooked'].clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/gw/gateway', client, headers={**_hooks(label=None), 'x-rr-binding': '-'}
        ) as ws:
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
    # one check per frame (none at the handshake: a frame type opens with no grant), each in the handshake's state
    assert stack['state']['bindings'] == ['', ''] and stack['state']['hooked'] == [True, True]


def test_a_handshake_inside_another_holders_binding_is_refused_before_the_provider(stack):
    reached = list(stack['state']['reached'])
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(
                f'{stack["proxy"]}/ws/realtime/v1/realtime',
                client,
                headers={**_hooks(), 'x-rr-binding': FOREIGN_BINDING},
            ) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403
    assert stack['state']['reached'] == reached


def test_a_frame_label_is_checked_inside_the_handshakes_binding(stack):
    # a frame type's socket opens with no grant; each frame's label is
    # checked against the binding its handshake named
    frames = stack['state']['frames']
    frames.clear()
    stack['state']['bindings'].clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/gw/gateway', client, headers={**_hooks(label=None), 'x-rr-binding': FOREIGN_BINDING}
        ) as ws:
            ws.send_text(identify)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 1008
    assert frames == []
    assert stack['state']['bindings'] == [FOREIGN_BINDING]


@pytest.mark.parametrize(
    'headers', [_hooks(token='stolen'), _hooks(label=None), _hooks(label=str(Label(OTHER, 'work')))]
)
def test_a_handshake_that_does_not_check_out_is_refused_before_the_provider(stack, headers):
    # httpx-ws raises WebSocketUpgradeError from the connect itself when the
    # answer is not a 101, so a socket that opened and then closed fails here
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/realtime/v1/realtime', client, headers=headers) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


# Starlette routes on the decoded path, so an escaped letter in the type's name
# still finds the type; read decoded, a %3F or %23 would be a literal "?" or
# "#" the rules judge as path while the upstream reads a query or a fragment,
# and /v1/realtime would slip past realtime_denied's deny rule
@pytest.mark.parametrize(
    'path',
    ['/ws/%72ealtime/v1/realtime', '/ws/%72ealtime_denied/v1/realtime%3Fx', '/ws/%72ealtime_denied/v1/realtime%23x'],
)
def test_an_escaped_type_name_is_refused_before_the_provider(stack, parsed, path):
    reached = list(stack['state']['reached'])
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{parsed["proxy"]}{path}', client, headers=_hooks()) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403
    assert stack['state']['reached'] == reached


# A raw "#" on a handshake reaches the relay under either parser: h11 keeps it
# in the target, and uvicorn's httptools protocol hands the upgrade on with
# the raw URL, which the WebSocket protocol reads again, "#" and all (only an
# HTTP request under httptools loses its fragment). So the path check refuses
# it as bad_path, before the rules: after a path they allow (locked's one
# path, and realtime, which has no rules, so a refusal there can come only
# from the path check) and after one they deny alike
@pytest.mark.parametrize('provider', ['locked', 'realtime', 'realtime_denied'])
def test_a_raw_hash_in_the_target_is_refused_before_the_rules_and_the_provider(stack, parsed, provider):
    reached = list(stack['state']['reached'])
    assert _raw_handshake(parsed['proxy'], f'/ws/{provider}/v1/realtime#x') == 403
    assert stack['state']['reached'] == reached


def test_the_same_target_without_the_hash_opens_to_exactly_that_path(stack, parsed):
    # the control: the refusal above is the "#", not the path or the parser
    reached = list(stack['state']['reached'])
    assert _raw_handshake(parsed['proxy'], '/ws/locked/v1/realtime') == 101
    assert stack['state']['reached'][len(reached) :] == [b'/v1/realtime']


# a handshake type, and a frame type whose socket opens before any grant
@pytest.mark.parametrize('path, label', [('/ws/realtime/v1/realtime', LABEL), ('/ws/gw/gateway', None)])
def test_a_refused_destination_refuses_the_handshake_before_the_provider(stack, path, label):
    close = stack['state']['closes']['refused'] = {'event': threading.Event(), 'code': None}
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["public"]}{path}?tag=refused', client, headers=_hooks(label=label)) as ws:
                ws.receive_text()
    # a controlled refusal (a 403, as the HTTP lane's destination_refused), never an error
    assert refused.value.response.status_code == 403
    # the provider never saw a socket
    assert not close['event'].wait(0.5)


def test_a_connect_url_the_type_allows_opens(stack):
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/locked/v1/realtime', client, headers=_hooks()) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['headers']['authorization'] == f'Bearer {APIKEY}'


@pytest.mark.parametrize('query', ['q=a%0Ab', 'q=a%0D', 'q%00=1', 'q=%7F'])
def test_a_connect_query_holding_a_control_character_is_refused_on_a_ruled_type_only(stack, query):
    # locked's rule names no query: the refusal is the control character's, before any rule
    reached = list(stack['state']['reached'])
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/locked/v1/realtime?{query}', client, headers=_hooks()) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403
    assert stack['state']['reached'] == reached
    # an unruled type's connect query goes on as the engine sent it
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/realtime/v1/realtime?{query}', client, headers=_hooks()) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['query'] == query
    # and locked opens on the same query once it is clean
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/locked/v1/realtime?q=ab', client, headers=_hooks()) as ws:
            assert json.loads(ws.receive_text())['query'] == 'q=ab'


@pytest.mark.parametrize('path', ['/raw/x', '/v1/realtime/more', '/v1/realtime%2F', '/v1//realtime'])
def test_a_connect_url_the_type_does_not_allow_is_refused_before_the_provider(stack, path):
    # the upgrade is answered 403 before any socket is accepted: httpx-ws raises
    # WebSocketUpgradeError from the connect itself, never a disconnect from inside
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/locked{path}', client, headers=_hooks()) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


# the engine sends "Bearer placeholder" in the bearer slot; the rules see "Bearer <key>"
@pytest.mark.parametrize('provider', ['sent_key_allowed', 'placeholder_denied'])
def test_a_header_rule_judges_the_key_sent_so_the_handshake_opens(stack, provider):
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/{provider}/v1/realtime',
            client,
            headers={**_hooks(), 'authorization': 'Bearer placeholder'},
        ) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['headers']['authorization'] == f'Bearer {APIKEY}'


@pytest.mark.parametrize('provider', ['placeholder_allowed', 'sent_key_denied'])
def test_a_header_rule_judges_the_key_sent_so_the_handshake_is_refused(stack, provider):
    # an allow rule the engine's own value would meet, or a deny rule only the key meets
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(
                f'{stack["proxy"]}/ws/{provider}/v1/realtime',
                client,
                headers={**_hooks(), 'authorization': 'Bearer placeholder'},
            ) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


def test_a_frame_key_goes_only_into_the_frames_and_pointer_the_type_names(stack):
    frames = stack['state']['frames']
    frames.clear()
    identify = {'op': 2, 'd': {'token': LABEL, 'properties': {'note': LABEL}}}
    heartbeat = {'op': 1, 'd': {'token': LABEL}}
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/gw/gateway', client, headers=_hooks(label=None)) as ws:
            ws.send_text(json.dumps(identify))
            assert ws.receive_text() == 'ack'
            ws.send_text(json.dumps(heartbeat))
            assert ws.receive_text() == 'ack'
            ws.send_text('not json')
            assert ws.receive_text() == 'ack'
    sent_identify, sent_heartbeat, sent_text = (json.loads(frames[0]), json.loads(frames[1]), frames[2])
    # the type's $token: the connection's token, never its apikey
    assert sent_identify['d']['token'] == BOT_TOKEN
    # the same label elsewhere in the same frame, and in a frame the type does not name, stays a label
    assert sent_identify['d']['properties']['note'] == LABEL
    assert sent_heartbeat['d']['token'] == LABEL
    assert sent_text == 'not json'


def test_a_frame_nested_past_the_parsers_limit_goes_on_as_sent(stack):
    frames = stack['state']['frames']
    frames.clear()
    deep = '[' * 5000 + ']' * 5000
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/gw/gateway', client, headers=_hooks(label=None)) as ws:
            ws.send_text(deep)
            assert ws.receive_text() == 'ack'
    assert frames == [deep]


# a label that is not granted, a raw token where only a label may stand (the
# pointer is the credential's slot, so the engine's own key is never sent on
# there), and an account whose key belongs to an origin this socket is not open to
@pytest.mark.parametrize('token', [str(Label(OTHER, 'work')), 'a-raw-bot-token', str(Label(HEX, 'elsewhere'))])
def test_a_frame_label_that_does_not_check_out_closes_the_socket_unsent(stack, token):
    frames = stack['state']['frames']
    frames.clear()
    bad = {'op': 2, 'd': {'token': token}}
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/gw/gateway', client, headers=_hooks(label=None)) as ws:
            ws.send_text(json.dumps(bad))
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 1008
    assert frames == []


def test_a_revoked_grant_stops_the_next_identify_on_an_open_socket(stack):
    frames = stack['state']['frames']
    frames.clear()
    label = Label(REVOCABLE, 'work')
    identify = json.dumps({'op': 2, 'd': {'token': str(label)}})
    resume = json.dumps({'op': 6, 'd': {'token': str(label), 'seq': 1}})

    async def revoke():
        # on the proxy's loop, as the server would: the store now refuses, and the cache is told
        stack['state']['granted'].discard(REVOCABLE)
        stack['identity'].forget_control(label.control_id)

    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/gw/gateway', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
            ws.send_text(resume)
            assert ws.receive_text() == 'ack'
            stack['core'].call(revoke(), 5)
            ws.send_text(identify)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert closed.value.code == 1008
    # both frames before the revocation (IDENTIFY, RESUME) carried the token; the one after it was never sent
    assert [json.loads(frame)['d']['token'] for frame in frames] == [BOT_TOKEN, BOT_TOKEN]


def test_a_frame_grant_whose_targets_a_deny_rule_names_closes_the_socket_unsent(stack):
    # the handshake has no grant, so the deny rule naming $scopes is left out
    # and the socket opens at /blocked/docs; IDENTIFY's grant holds docs, which
    # the rule then names, so the key is never written and the socket closes
    frames = stack['state']['frames']
    frames.clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/scopedgw/blocked/docs', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert (closed.value.code, closed.value.reason) == (1008, 'request_not_allowed')
    assert frames == []


def test_a_database_login_type_is_refused_at_the_handshake(stack):
    # Closed before it is accepted, which reaches the client as a refused
    # upgrade (HTTP 403, no close reason); the HTTP relay's test pins the
    # login_type code and its place first
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/postgres/anything', client, headers=_hooks()) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


# a path outside the deny rule, and one inside its prefix naming a target the grant does not hold
@pytest.mark.parametrize('path', ['/open/docs', '/blocked/other'])
def test_a_frame_grant_whose_targets_no_deny_rule_names_gets_its_key(stack, path):
    frames = stack['state']['frames']
    frames.clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/scopedgw{path}', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
    assert [json.loads(frame)['d']['token'] for frame in frames] == [BOT_TOKEN]


def test_a_frame_type_whose_allow_rules_all_name_scopes_opens_and_its_frames_hold_them(stack):
    # R185: the handshake has no grant, so an allow rule naming $scopes has no
    # target to stand for; left out, it refused every connect URL. Now the
    # socket opens, and IDENTIFY's grant (which holds docs) is judged by it
    frames = stack['state']['frames']
    frames.clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/scopedallowgw/open/docs', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
    assert [json.loads(frame)['d']['token'] for frame in frames] == [BOT_TOKEN]
    # a connect URL the rule allows for no target the grant holds opens too, with
    # no key on it; IDENTIFY's grant then fails the rule, so the key is never written
    frames.clear()
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/scopedallowgw/open/other', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
    assert (closed.value.code, closed.value.reason) == (1008, 'request_not_allowed')
    assert frames == []


# what needs no grant is still judged on that type's handshake: a deny rule naming no
# target, and a connect query holding a control character
@pytest.mark.parametrize('target', ['/blocked/docs', '/open/docs?q=a%0Ab'])
def test_a_frame_type_with_scoped_allow_rules_still_refuses_at_the_handshake_what_needs_no_grant(stack, target):
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/scopedallowgw{target}', client, headers=_hooks(label=None)) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


# Status's review of PR 4 (R-g): an allow list mixing a plain rule and a $scopes rule let any
# connect URL through its handshake, the plain rule unenforced. A URL neither the plain rule
# nor the scoped rule's shape allows is refused before the provider. Each is a path the
# stand-in accepts a socket on, so a handshake that let it through would open
@pytest.mark.parametrize('target', ['/blocked/x', '/v1/realtime'])
def test_a_frame_type_whose_allow_list_mixes_plain_and_scoped_rules_refuses_at_the_handshake_what_neither_allows(
    stack, target
):
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{stack["proxy"]}/ws/mixedallowgw{target}', client, headers=_hooks(label=None)) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403


# the control: what the plain rule allows, and what the scoped rule allows for some grant, open
@pytest.mark.parametrize('target', ['/gateway', '/open/docs'])
def test_a_frame_type_whose_allow_list_mixes_plain_and_scoped_rules_opens_what_either_allows(stack, target):
    frames = stack['state']['frames']
    frames.clear()
    identify = json.dumps({'op': 2, 'd': {'token': LABEL}})
    with httpx.Client() as client:
        with connect_ws(f'{stack["proxy"]}/ws/mixedallowgw{target}', client, headers=_hooks(label=None)) as ws:
            ws.send_text(identify)
            assert ws.receive_text() == 'ack'
    assert [json.loads(frame)['d']['token'] for frame in frames] == [BOT_TOKEN]


def test_the_rules_judge_the_connect_query_with_the_credentials_own_slot(stack):
    # The query sent carries the key in its slot: a rule refusing that slot refuses the connect, as on HTTP
    reached = list(stack['state']['reached'])
    assert _raw_handshake(stack['proxy'], '/ws/query_key_denied/v1/realtime') == 403
    assert stack['state']['reached'] == reached
    # the control: the same type without the rule opens
    assert _raw_handshake(stack['proxy'], '/ws/query_key/v1/realtime') == 101


def test_a_query_value_with_a_space_is_judged_and_sent_in_one_spelling(stack):
    # The engine's %20 is read as a space and written %20 again, never "+", which a rule reads as a plus: an
    # allow rule on the space lets the connect through, with the space sent as the engine sent it...
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/query_space_allowed/v1/realtime?q=two%20words',
            client,
            headers={**_hooks(), 'authorization': 'Bearer placeholder'},
        ) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['query'] == 'q=two%20words'
    # ...and a deny rule on it refuses the connect before the provider is reached
    reached = list(stack['state']['reached'])
    assert _raw_handshake(stack['proxy'], '/ws/query_space_denied/v1/realtime?q=two%20words') == 403
    assert stack['state']['reached'] == reached


# ==== An optional placement: a keyless connection =========================================

KEYLESS = str(Label(HEX, 'keyless'))


def test_a_keyless_connection_drops_the_engines_own_header_and_writes_none(stack):
    # The node's SDK sends a stand-in key: dropped from the handshake as the slot's, and nothing written in its place
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/optional_header/v1/realtime?model=local',
            client,
            headers={**_hooks(label=KEYLESS), 'authorization': 'Bearer placeholder'},
        ) as ws:
            seen = json.loads(ws.receive_text())
    assert 'authorization' not in seen['headers']
    assert 'placeholder' not in json.dumps(seen)
    assert seen['query'] == 'model=local'


def test_a_keyless_connection_drops_the_engines_own_query_slot_and_writes_none(stack):
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/optional_query/v1/realtime?key=placeholder&model=local',
            client,
            headers=_hooks(label=KEYLESS),
        ) as ws:
            seen = json.loads(ws.receive_text())
    assert seen['query'] == 'model=local'
    assert 'placeholder' not in json.dumps(seen)


def test_an_optional_placement_with_a_key_writes_it_into_the_handshake(stack):
    with httpx.Client() as client:
        with connect_ws(
            f'{stack["proxy"]}/ws/optional_header/v1/realtime',
            client,
            headers={**_hooks(), 'authorization': 'Bearer placeholder'},
        ) as ws:
            header = json.loads(ws.receive_text())
        with connect_ws(
            f'{stack["proxy"]}/ws/optional_query/v1/realtime?key=placeholder&model=local', client, headers=_hooks()
        ) as ws:
            query = json.loads(ws.receive_text())
    assert header['headers']['authorization'] == f'Bearer {APIKEY}'
    assert query['query'] == f'model=local&key={APIKEY}'


# ==== A cut closes a handshake key's socket (R328) ====================================================

TOKEN_B = 'engine-token-2'

#: Each control's keyring row
ROWS = {HEX: 'row-A', OTHER: 'row-B'}


@pytest.fixture
def cut(stack):
    """A relay registering its sockets in a SocketCuts: ``{'proxy', 'cuts', 'gate', 'on_loop'}``; ``gate`` holds grants while clear."""
    import asyncio

    core = stack['core']
    origin = stack['origin']
    gate = threading.Event()
    gate.set()
    # set once a grant lookup has begun, so a test cuts only after the handshake took its epoch
    asking = threading.Event()

    class Identity:
        async def engine_for(self, token, peer):
            engines = {TOKEN: 'e1', TOKEN_B: 'e2'}
            if token not in engines:
                raise IdentityError(401, 'unknown_engine', 'no')
            return EngineRef(engines[token])

        async def grant(self, engine, label, provider):
            asking.set()
            while not gate.is_set():
                await asyncio.sleep(0.01)
            if label.control not in ROWS:
                raise IdentityError(403, 'not_granted', 'no')
            return Grant(
                label.control_id,
                label.account,
                provider,
                origin,
                {'apikey': APIKEY},
                targets=(),
                row_id=ROWS[label.control],
            )

    async def make_client():
        return create_upstream_client(http2=False)

    client = core.call(make_client(), 5)
    cuts = SocketCuts()
    app = FastAPI()
    install_websocket_relay(app, identity=Identity(), types=types_of(realtime=bearer()), client=client, cuts=cuts)
    proxy = _serve(core, f'cut-{id(cuts)}', app, 'h11')

    def on_loop(fn, *args):
        done = threading.Event()
        core.call_soon(lambda: (fn(*args), done.set()))
        assert done.wait(10)

    try:
        yield {
            'proxy': f'http://127.0.0.1:{proxy.port}',
            'cuts': cuts,
            'gate': gate,
            'asking': asking,
            'on_loop': on_loop,
        }
    finally:
        gate.set()
        core.call(client.aclose(), 5)


@pytest.mark.parametrize(
    ('kind', 'key'), [('row', 'row-A'), ('control', Label(HEX, 'work').control_id), ('engine', 'e1')]
)
def test_a_cut_closes_its_handshake_key_sockets_on_both_sides_and_leaves_another(stack, cut, kind, key):
    closes = stack['state']['closes']
    mine = closes[f'cut-{kind}-mine'] = {'event': threading.Event(), 'code': None}
    url = f'{cut["proxy"]}/ws/realtime/v1/realtime?tag='
    with httpx.Client() as client:
        with (
            connect_ws(url + f'cut-{kind}-mine', client, headers=_hooks()) as ws,
            connect_ws(
                url + f'cut-{kind}-theirs', client, headers=_hooks(label=str(Label(OTHER, 'work')), token=TOKEN_B)
            ) as theirs,
        ):
            ws.receive_text()
            theirs.receive_text()
            assert cut['cuts'].open_sockets() == 2

            cut['on_loop'](getattr(cut['cuts'], f'close_{kind}'), key)
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()
            assert (closed.value.code, closed.value.reason) == (1008, 'revoked')
            assert mine['event'].wait(10) and mine['code'] == 1008

            # another engine's socket, on another control and row, relays on
            theirs.send_text('still')
            assert theirs.receive_text() == 'echo:still'
            assert cut['cuts'].open_sockets() == 1


def test_a_cut_while_the_handshake_is_checked_refuses_it_before_the_provider(stack, cut):
    import concurrent.futures

    reached = len(stack['state']['reached'])
    cut['gate'].clear()

    def open_socket():
        with httpx.Client() as client:
            with connect_ws(f'{cut["proxy"]}/ws/realtime/v1/realtime', client, headers=_hooks()):
                pass

    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        opening = pool.submit(open_socket)
        assert cut['asking'].wait(10) and not opening.done()
        cut['on_loop'](cut['cuts'].close_row, 'row-A')
        cut['gate'].set()
        with pytest.raises(WebSocketUpgradeError) as refused:
            opening.result(timeout=20)
    assert refused.value.response.status_code == 403
    assert len(stack['state']['reached']) == reached
    assert cut['cuts'].open_sockets() == 0

    # a handshake begun after the cut opens
    with httpx.Client() as client:
        with connect_ws(f'{cut["proxy"]}/ws/realtime/v1/realtime', client, headers=_hooks()) as ws:
            ws.receive_text()


def test_a_cut_while_the_providers_socket_opens_refuses_the_handshake(stack, cut, monkeypatch):
    # the cut lands after the grant checked out, while the provider's socket opens
    from contextlib import asynccontextmanager

    from ai.egress import ws_relay

    real = ws_relay._connect_upstream

    @asynccontextmanager
    async def opening(*args, **kwargs):
        async with real(*args, **kwargs) as upstream:
            cut['cuts'].close_row('row-A')  # on the proxy's loop, where the relay runs
            yield upstream

    monkeypatch.setattr(ws_relay, '_connect_upstream', opening)
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'{cut["proxy"]}/ws/realtime/v1/realtime', client, headers=_hooks()):
                pass
    assert refused.value.response.status_code == 403
    assert cut['cuts'].open_sockets() == 0


def test_a_cut_while_the_engine_streams_frames_closes_it_as_revoked(stack, cut):
    with httpx.Client() as client:
        with connect_ws(f'{cut["proxy"]}/ws/realtime/v1/realtime', client, headers=_hooks()) as ws:
            ws.receive_text()
            stop = threading.Event()

            def stream():
                try:
                    while not stop.is_set():
                        ws.send_text('frame')
                except Exception:  # noqa: BLE001 - the socket closed under it
                    pass

            sender = threading.Thread(target=stream, daemon=True)
            sender.start()
            cut['on_loop'](cut['cuts'].close_engine, 'e1')
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    ws.receive_text()
            stop.set()
            sender.join(5)
    assert (closed.value.code, closed.value.reason) == (1008, 'revoked')
    assert cut['cuts'].open_sockets() == 0


def test_the_cuts_remembered_are_bounded_and_an_empty_key_cuts_nothing():
    cuts = SocketCuts()
    closed = []
    cuts.track('e1', '=control/c', 'row-A', cuts.epoch, lambda: closed.append('A'))
    cuts.close_row('')
    cuts.close_engine('')
    assert closed == [] and cuts.open_sockets() == 1
    for n in range(CUTS_KEPT + 5):
        cuts.close_row(f'row-{n}')
    assert len(cuts._cuts['row']) == CUTS_KEPT
    assert 'row-0' not in cuts._cuts['row']
    # a socket closed by itself leaves; untracking it twice, or None, does nothing
    registration = cuts.track('e2', '=control/d', '', cuts.epoch, lambda: closed.append('B'))
    cuts.untrack(registration)
    cuts.untrack(registration)
    cuts.untrack(None)
    assert cuts.open_sockets() == 1
