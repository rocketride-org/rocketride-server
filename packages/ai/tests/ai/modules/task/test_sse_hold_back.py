# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Streamed node-to-UI messages hold back only a tail that could still start a held value, so a value is masked whole.

A model streams a key a few characters per message; every piece is shorter than the shortest masked form, so masking
each alone would never match. Each text holds back the longest tail that starts one of its owner's held values; the
next piece decides. Ordinary streaming goes out at once, a control holding nothing pays nothing, and what a tree still
holds back when it ends goes out then, ``***`` when it could be a value's start.
"""

from __future__ import annotations

import uuid

import pytest

from ai.modules.task import credential_scrub
from ai.modules.task.task_engine import TaskEngine

SECRET = 'sk-placeholder-0123456789abcdef'  # gitleaks:allow (a fixture)


@pytest.fixture
def engine(monkeypatch):
    """A bare engine whose events belong to one control holding SECRET; forwarding is captured."""
    control = 'control-' + uuid.uuid4().hex
    credential_scrub.register_values(control, [SECRET])
    eng = TaskEngine.__new__(TaskEngine)
    eng._event_masking_keys = lambda body: [control]
    sent: list = []

    async def forward(event_type, message, numbered=None):
        sent.append(message)

    eng._forward_task_event = forward
    eng.debug_message = lambda text: None
    eng.sent = sent
    yield eng
    credential_scrub.release_control(control)


def _piece(text: str, trace: int = 7) -> dict:
    return {'event': 'apaevt_sse', 'body': {'traceId': trace, 'type': 'token', 'data': {'text': text}}}


def _stream(engine, pieces):
    out = [engine._hold_back_sse(_piece(piece))['body']['data']['text'] for piece in pieces]
    return out


def test_a_key_spelled_over_many_pieces_never_shows_in_any_piece_and_reaches_the_masking_whole(engine):
    pieces = ['the key is '] + [SECRET[index : index + 3] for index in range(0, len(SECRET), 3)] + [' done']
    out = _stream(engine, pieces)
    joined = ''.join(out)
    # The whole value went out in one piece, where the masking finds it
    assert SECRET in out[-1] or any(SECRET in piece for piece in out)
    assert joined == 'the key is ' + SECRET + ' done'
    for piece in out:
        assert credential_scrub._mask_with(piece, [SECRET]).count(SECRET[:6]) == 0


def test_ordinary_streaming_goes_out_at_once(engine):
    pieces = ['Hello', ', ', 'world', '. ', 'No secrets here.']
    assert _stream(engine, pieces) == pieces


def test_a_control_holding_nothing_pays_nothing():
    eng = TaskEngine.__new__(TaskEngine)
    eng._event_masking_keys = lambda body: ['control-holding-nothing']
    message = _piece('sk-place')
    assert eng._hold_back_sse(message) is message


@pytest.mark.asyncio
async def test_a_tail_still_held_when_the_tree_ends_goes_out_masked(engine):
    out = _stream(engine, ['note: ', SECRET[:10]])
    assert out == ['note: ', '']
    await engine._flush_sse_tails(7)
    [last] = engine.sent
    assert last['body']['data'] == {'text': '***'} and last['body']['type'] == 'token'
    assert engine._sse_tails() == {}


@pytest.mark.asyncio
async def test_a_short_tail_still_held_when_the_tree_ends_goes_out_as_it_is(engine):
    out = _stream(engine, ['ends with sk'])
    assert out == ['ends with ']
    await engine._flush_sse_tails(7)
    assert engine.sent[0]['body']['data'] == {'text': 'sk'}


def test_another_trees_stream_is_its_own(engine):
    engine._hold_back_sse(_piece('sk-place', trace=1))
    assert engine._hold_back_sse(_piece('holder', trace=2))['body']['data']['text'] == 'holder'
