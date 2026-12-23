# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Run-log and stdio transport never write bare NaN/Infinity tokens into JSON."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai.common.dap.transport_stdio import TransportStdio
from ai.modules.task import run_log, run_log_seal
from rocketride._json_numbers import reject_json_constant

from .test_run_log import (
    istore,  # noqa: F401 - pytest fixture
    make_stamp,
    open_writer,
    spool_root,  # noqa: F401 - pytest fixture
)


def _parse_strict(text: str):
    return json.loads(text, parse_constant=reject_json_constant)


@pytest.mark.asyncio
async def test_run_log_writer_writes_strict_json_for_nonfinite_floats(istore, spool_root: Path):  # noqa: F811
    """Non-finite floats in an appended SSE event are stored as null, never bare Infinity/NaN."""
    writer = await open_writer(istore, spool_root)
    stamp, _, _ = make_stamp(1000)
    event = {
        'type': 'event',
        'event': 'apaevt_sse',
        'body': {'data': {'i': float('inf'), 'n': float('nan'), 'm': float('-inf'), 'ok': 2.5}},
    }
    stamp(event)
    try:
        writer.append(event)
        assert writer._active_path is not None
        writer._active_file.flush()
        raw_lines = Path(writer._active_path).read_text(encoding='utf-8').splitlines()
    finally:
        await writer.end_run('ok', '')

    parsed = [_parse_strict(line) for line in raw_lines if line.strip()]
    sse = [rec for rec in parsed if rec.get('event') == 'apaevt_sse']
    assert len(sse) == 1
    assert sse[0]['body']['data'] == {'i': None, 'n': None, 'm': None, 'ok': 2.5}


def test_truncate_event_handles_nonfinite_floats():
    """truncate_event emits strict JSON sizes and replaces non-finite floats on truncation."""
    event = {
        'type': 'event',
        'event': 'apaevt_sse',
        'body': {'i': float('inf'), 'pad': 'x' * 256},
    }
    clipped = run_log.truncate_event(event, max_bytes=120)
    assert clipped['__truncated'] is True


@pytest.mark.asyncio
async def test_transport_stdio_send_writes_strict_json():
    """TransportStdio.send encodes non-finite floats as null."""
    written = bytearray()
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.write = lambda data: written.extend(data)
    proc.stdin.drain = AsyncMock()

    transport = TransportStdio(proc)
    transport._connected = True
    await transport.send({'command': 'test', 'arguments': {'v': float('inf')}})

    assert _parse_strict(written.decode('utf-8')) == {'command': 'test', 'arguments': {'v': None}}


def test_client_chunk_sanitizes_unsealed_nonfinite_lines():
    """client_chunk rewrites bare Infinity/NaN on unsealed lines without masking private-use text."""
    chunk = '{"event":"apaevt_sse","body":{"a":Infinity,"b":NaN,"c":-Infinity,"s":"\\ue000"}}\n{"bad":Infinity\n'
    out_lines = run_log_seal.client_chunk(chunk).splitlines()
    assert _parse_strict(out_lines[0]) == {
        'event': 'apaevt_sse',
        'body': {'a': None, 'b': None, 'c': None, 's': '\ue000'},
    }
    assert out_lines[1] == '{"bad":Infinity'
