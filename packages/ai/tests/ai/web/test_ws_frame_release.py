# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
_ReleasingWebSocketsProtocol clears Frame.data after handing it to the ASGI queue.

Regression test for R01-C07-01-b1: websockets' Sans-IO Protocol.parse() retains
its local ``frame`` variable while idle, so clearing ``event.data`` once the
ASGI protocol has taken ownership prevents large frames from staying pinned.
"""

import asyncio
from types import SimpleNamespace

import pytest
import uvicorn

from ai.web.server import _BaseWSProtocol, _WS_PROTOCOL


@pytest.mark.skipif(_BaseWSProtocol is None, reason='websockets-sansio protocol not installed')
async def test_releasing_ws_protocol_clears_frame_data_and_preserves_payload():
    """Single binary, single text, and fragmented binary frames deliver intact data and clear event.data."""
    config = uvicorn.Config(app=lambda scope, receive, send: None, ws=_WS_PROTOCOL)
    config.load()
    server_state = SimpleNamespace(connections=set(), tasks=set(), default_headers=[])
    proto = _WS_PROTOCOL(config=config, server_state=server_state, app_state={}, _loop=asyncio.get_running_loop())
    proto.transport = SimpleNamespace(pause_reading=lambda: None, resume_reading=lambda: None)

    # Single binary frame
    bin_event = SimpleNamespace(data=b'\x01\x02hello', fin=True)
    proto.handle_bytes(bin_event)
    assert bin_event.data == b''
    assert await proto.queue.get() == {'type': 'websocket.receive', 'bytes': b'\x01\x02hello'}

    # Single text frame
    txt_event = SimpleNamespace(data=b'{"ok":true}', fin=True)
    proto.handle_text(txt_event)
    assert txt_event.data == b''
    assert await proto.queue.get() == {'type': 'websocket.receive', 'text': '{"ok":true}'}

    # Fragmented binary frame + continuation frame
    part1 = SimpleNamespace(data=b'chunk1-', fin=False)
    part2 = SimpleNamespace(data=b'chunk2', fin=True)
    proto.handle_bytes(part1)
    assert part1.data == b''
    proto.handle_cont(part2)
    assert part2.data == b''
    assert await proto.queue.get() == {'type': 'websocket.receive', 'bytes': b'chunk1-chunk2'}


@pytest.mark.skipif(_BaseWSProtocol is None, reason='websockets-sansio protocol not installed')
async def test_releasing_ws_protocol_clears_real_websockets_parser_frame():
    """Real websockets ServerProtocol.parse() generator no longer retains payload bytes after delivery."""
    from websockets.client import ClientProtocol
    from websockets.uri import parse_uri

    config = uvicorn.Config(app=lambda scope, receive, send: None, ws=_WS_PROTOCOL)
    config.load()
    server_state = SimpleNamespace(connections=set(), tasks=set(), default_headers=[])
    proto = _WS_PROTOCOL(config=config, server_state=server_state, app_state={}, _loop=asyncio.get_running_loop())
    proto.transport = SimpleNamespace(
        pause_reading=lambda: None,
        resume_reading=lambda: None,
        write=lambda _b: None,
        close=lambda: None,
    )

    client = ClientProtocol(parse_uri('ws://localhost/'))
    req = client.connect()
    client.send_request(req)
    proto.conn.receive_data(b''.join(client.data_to_send()))
    [hs] = proto.conn.events_received()
    proto.conn.send_response(proto.conn.accept(hs))
    client.receive_data(b''.join(proto.conn.data_to_send()))
    client.events_received()
    proto.handshake_initiated = True
    proto.handshake_complete = True

    payload = b'Z' * 4096
    client.send_binary(payload)
    proto.data_received(b''.join(client.data_to_send()))

    received = await proto.queue.get()
    assert received == {'type': 'websocket.receive', 'bytes': payload}

    # Walk the Sans-IO parser generator chain: any retained Frame must have empty data
    gen = proto.conn.parser
    while gen is not None:
        frame = gen.gi_frame.f_locals.get('frame')
        if frame is not None:
            assert frame.data == b''
        gen = gen.gi_yieldfrom
