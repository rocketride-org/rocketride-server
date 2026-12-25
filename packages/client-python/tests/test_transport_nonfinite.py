# MIT License
#
# Copyright (c) 2026 Aparavi Software AG

"""Strict JSON serialization for outbound WebSocket frames containing non-finite floats."""

import json
import math
from decimal import Decimal
from typing import Any, List
from unittest.mock import MagicMock

import pytest

from rocketride._json_numbers import dumps_json, reject_json_constant
from rocketride.core.transport_websocket import TransportWebSocket


def _parse_strict(text: str) -> Any:
    return json.loads(text, parse_constant=reject_json_constant)


def test_dumps_json_replaces_nonfinite_floats_and_preserves_caller():
    """NaN, Infinity and -Infinity serialize as null without mutating the input."""
    shared = {'x': float('inf')}
    payload = {
        'nan': float('nan'),
        'inf': float('inf'),
        'ninf': float('-inf'),
        'ok': 1.5,
        'flag': True,
        'seq': (1, float('nan'), [float('-inf')]),
        'a': shared,
        'b': shared,
    }
    assert _parse_strict(dumps_json(payload)) == {
        'nan': None,
        'inf': None,
        'ninf': None,
        'ok': 1.5,
        'flag': True,
        'seq': [1, None, [None]],
        'a': {'x': None},
        'b': {'x': None},
    }
    assert _parse_strict(dumps_json({float('inf'): 'p', float('-inf'): 'n', float('nan'): 'x'})) == {
        'Infinity': 'p',
        '-Infinity': 'n',
        'NaN': 'x',
    }
    assert math.isnan(payload['nan']) and math.isinf(payload['inf'])


def test_dumps_json_still_rejects_cycles():
    """Circular references raise ValueError even when paired with a non-finite float."""
    cyclic: List[Any] = [float('nan')]
    cyclic.append(cyclic)
    with pytest.raises(ValueError, match='Circular reference'):
        dumps_json(cyclic)


def test_dumps_json_wraps_default_callback():
    """A default callback returning a non-finite float or container serializes as null."""
    assert _parse_strict(dumps_json(Decimal('NaN'), default=float)) is None
    assert _parse_strict(dumps_json(object(), default=lambda _: {'v': float('inf')})) == {'v': None}


@pytest.mark.asyncio
async def test_transport_websocket_client_send_writes_strict_json():
    """Client text and binary frames replace non-finite floats with null."""
    sent: List[Any] = []
    sock = MagicMock()

    async def _send(data: Any) -> None:
        sent.append(data)

    sock.send = _send
    transport = TransportWebSocket(uri='ws://127.0.0.1:9/task/service')
    transport._websocket = sock
    transport._connected = True

    await transport.send({'type': 'response', 'body': {'i': float('inf'), 'n': float('nan')}})
    assert _parse_strict(sent[-1]) == {'type': 'response', 'body': {'i': None, 'n': None}}

    await transport.send(
        {'type': 'request', 'arguments': {'meta': float('-inf'), 'data': {'v': float('inf')}}},
    )
    header, body = sent[-1].split(b'\n', 1)
    assert _parse_strict(header.decode('utf-8')) == {'type': 'request', 'arguments': {'meta': None}}
    assert _parse_strict(body.decode('utf-8')) == {'v': None}


@pytest.mark.asyncio
async def test_transport_websocket_fastapi_send_writes_strict_json(monkeypatch: pytest.MonkeyPatch):
    """Server-side FastAPI WebSocket frames use send_text with strict JSON instead of send_json."""
    from rocketride.core import transport_websocket as tw

    sent_text: List[str] = []

    class _FakeFastAPIWebSocket:
        """Stands in for FastAPI's WebSocket: send() reads the socket's kind from its class, as for a real one."""

        async def send_text(self, data: str) -> None:
            sent_text.append(data)

    monkeypatch.setattr(tw, 'fastapi', True)
    monkeypatch.setattr(tw, 'WebSocket', _FakeFastAPIWebSocket)
    transport = TransportWebSocket()
    transport._websocket = _FakeFastAPIWebSocket()
    transport._connected = True

    await transport.send({'type': 'event', 'event': 'apaevt_sse', 'body': {'i': float('inf'), 'n': float('nan')}})
    assert len(sent_text) == 1
    assert _parse_strict(sent_text[0]) == {
        'type': 'event',
        'event': 'apaevt_sse',
        'body': {'i': None, 'n': None},
    }
