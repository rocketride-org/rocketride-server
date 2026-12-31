"""
Unit tests for ai.modules.data.data_conn.DataConn — pure-logic methods.

DataConn handles per-pipe DAP data flow. The async I/O paths (open / write
/ close / disconnect, _monitor_pipes) require deep mock infrastructure;
this test file focuses on the pure-logic and small-state methods:

- ``_determine_lane`` — MIME-type → lane router
- ``_begin`` / ``_end`` — per-lane framing dispatchers
- ``_reset_pipe_activity`` — timestamp setter, and a write restarting it when it ends
- ``_cleanup_pipe`` — pipe lifecycle finaliser (with monitoring side effects)
- ``_write`` / ``_close`` on the text lane — UTF-8 decoding across writes
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import asyncio
import json
import threading

import pytest
from rocketlib import APERR, Ec

from ai.modules.data import data_conn
from ai.modules.data.data_conn import DataConn, DataConnPipe
from tests.thread_cpu import another_thread_reads_cpu, assert_booked_once, run_long_step


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_conn():
    """Build a DataConn instance with __init__ bypassed.

    `DataConn._target` is a lazy `@property` delegating to `self._server._target`,
    so target injection happens on the server mock — not directly on the conn.
    """
    conn = DataConn.__new__(DataConn)
    conn._server = MagicMock()
    conn._server._target = MagicMock()
    conn.debug_message = MagicMock()
    # The tables __init__ makes: the request-id index of open pipes, the bindings whose close is in flight, and
    # what runs once a request's reply has been sent
    conn._open_by_correlation = {}
    conn._closing = {}
    conn._reclaimed = {}
    return conn


def _make_pipe_with_listeners(listeners):
    """Build a fake IServiceFilterPipe whose getListeners() returns the supplied set.

    ``hasListener`` answers from the same set, the way the engine's Binder does —
    a bare MagicMock would return a truthy mock for every lane and hide exactly
    the "nobody reads this" case these tests exist to pin.
    """
    pipe = MagicMock()
    pipe.getListeners = MagicMock(return_value=set(listeners))
    pipe.hasListener = MagicMock(side_effect=lambda lane: lane in set(listeners))
    return pipe


# ---------------------------------------------------------------------------
# _determine_lane
# ---------------------------------------------------------------------------


def test_determine_lane_direct_lane_specifier_extracts_name():
    """A 'lane/<name>' MIME bypasses MIME-type detection and returns the name."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])
    assert conn._determine_lane('lane/text', pipe) == 'text'
    assert conn._determine_lane('lane/questions', pipe) == 'questions'
    assert conn._determine_lane('lane/documents', pipe) == 'documents'


def test_determine_lane_rocketlib_tag_uses_tag_lane():
    """The custom 'application/rocketlib-tag' MIME maps to the 'tag' lane."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])
    assert conn._determine_lane('application/rocketlib-tag', pipe) == 'tag'


@pytest.mark.parametrize(
    'mime, lane',
    [
        # A parameter on the type (the charset a sender declares) never becomes part of the lane's name
        ('lane/text; charset=utf-8', 'text'),
        ('lane/documents;charset="ISO-8859-1"', 'documents'),
        ('application/rocketlib-tag; charset=utf-8', 'tag'),
        ('Application/RocketLib-Tag', 'tag'),
    ],
)
def test_determine_lane_reads_the_type_without_its_parameters(mime, lane):
    """A lane or tag type that carries a charset parameter routes as the bare type does."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text'])
    assert conn._determine_lane(mime, pipe) == lane


@pytest.mark.parametrize(
    'mime, listener, lane',
    [
        ('image/png; charset=utf-8', 'image', 'image'),
        ('video/mp4; charset=utf-8', 'video', 'video'),
        ('Audio/WAV', 'audio', 'audio'),
    ],
)
def test_determine_lane_media_types_ignore_parameters_and_case(mime, listener, lane):
    """A media type routes to its lane whatever parameters it carries and however it is cased."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([listener])
    assert conn._determine_lane(mime, pipe) == lane


def test_determine_lane_question_with_questions_listener():
    """Question MIMEs go to the 'questions' lane when that listener exists."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['questions'])
    assert conn._determine_lane('application/rocketride-question+json', pipe) == 'questions'


def test_determine_lane_question_without_listener_falls_back_to_raw():
    """Without a 'questions' listener, the question MIME falls back to raw."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])
    assert conn._determine_lane('application/rocketride-question+json', pipe) == 'raw'


def test_determine_lane_json_with_json_listener():
    """'application/json' maps to the 'json' lane when that listener exists."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['json'])
    assert conn._determine_lane('application/json', pipe) == 'json'


def test_determine_lane_json_without_listener_falls_back_to_raw():
    """Without a 'json' listener, 'application/json' falls back to raw."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])
    assert conn._determine_lane('application/json', pipe) == 'raw'


def test_determine_lane_json_tolerates_charset_parameter():
    """'application/json; charset=utf-8' still maps to the 'json' lane."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['json'])
    assert conn._determine_lane('application/json; charset=utf-8', pipe) == 'json'


@pytest.mark.parametrize(
    'mime',
    [
        'application/json',
        'application/json; charset=utf-8',
        'Application/JSON',
        'application/vnd.github+json',
        'application/xml',
        'application/atom+xml',
        'application/x-ndjson',
        'application/yaml',
    ],
)
def test_determine_lane_structured_text_goes_to_text_when_only_text_is_read(mime):
    """JSON, XML and similar bodies reach a text reader instead of falling to raw."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text'])
    assert conn._determine_lane(mime, pipe) == 'text'


def test_determine_lane_json_prefers_json_lane_over_text():
    """With both readers present, JSON keeps going to the json lane."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['json', 'text'])
    assert conn._determine_lane('application/json', pipe) == 'json'


def test_determine_lane_question_without_questions_listener_does_not_become_text():
    """A question body never turns into plain text, even when text is read."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text'])
    assert conn._determine_lane('application/rocketride-question+json', pipe) == 'raw'


def test_determine_lane_structured_text_keeps_raw_when_tags_is_read():
    """A tags reader (e.g. parse) keeps getting JSON on raw, even when text is read too."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text', 'tags'])
    assert conn._determine_lane('application/json', pipe) == 'raw'


def test_determine_lane_structured_text_without_text_listener_falls_back_to_raw():
    """Without a text reader, XML still falls back to raw."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['image'])
    assert conn._determine_lane('application/xml', pipe) == 'raw'


@pytest.mark.parametrize(
    'mime, listener, expected',
    [
        ('text/plain', 'text', 'text'),
        ('text/csv', 'text', 'text'),
        ('image/png', 'image', 'image'),
        ('image/jpeg', 'image', 'image'),
        ('video/mp4', 'video', 'video'),
        ('audio/wav', 'audio', 'audio'),
    ],
)
def test_determine_lane_picks_matching_lane_when_listener_present(mime, listener, expected):
    """Each MIME family routes to its corresponding lane when the listener exists."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([listener])
    assert conn._determine_lane(mime, pipe) == expected


@pytest.mark.parametrize(
    'mime',
    [
        'text/plain',
        'image/png',
        'video/mp4',
        'audio/wav',
    ],
)
def test_determine_lane_falls_back_to_raw_without_listener(mime):
    """Without the matching listener, every typed MIME falls back to 'raw'."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])  # no listeners
    assert conn._determine_lane(mime, pipe) == 'raw'


def test_determine_lane_unknown_mime_goes_to_raw():
    """An unrecognised MIME type also falls back to 'raw'."""
    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text', 'image'])  # listeners don't matter here
    assert conn._determine_lane('application/x-unknown', pipe) == 'raw'


# ---------------------------------------------------------------------------
# _warn_on_unconsumed_lane
# ---------------------------------------------------------------------------


def test_warn_on_unconsumed_lane_stays_quiet_when_the_lane_is_read(monkeypatch):
    """A lane with a consumer produces no warning."""
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text'])
    conn._warn_on_unconsumed_lane('text/plain', 'text', pipe)

    assert warnings == []


def test_warn_on_unconsumed_lane_warns_when_nothing_reads_it(monkeypatch):
    """JSON sent to a text-only pipeline warns, naming the MIME and the read lanes."""
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['text'])
    conn._warn_on_unconsumed_lane('application/json', 'raw', pipe)

    assert len(warnings) == 1
    message = warnings[0]
    assert 'application/json' in message
    assert 'text' in message


def test_warn_on_unconsumed_lane_resolves_raw_through_the_tags_method(monkeypatch):
    """The 'raw' lane is checked against 'tags' — a tags consumer silences it.

    ``writeTagData`` dispatches on the binder's ``tags`` method, so a pipeline
    whose first node reads ``tags`` does receive raw-routed data and must not
    be warned about.
    """
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['tags'])
    conn._warn_on_unconsumed_lane('application/json', 'raw', pipe)

    assert warnings == []


def test_warn_on_unconsumed_lane_reports_no_read_lanes_as_none(monkeypatch):
    """With nothing wired downstream the message says so rather than printing an empty list."""
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners([])
    conn._warn_on_unconsumed_lane('application/json', 'raw', pipe)

    assert len(warnings) == 1
    assert 'none' in warnings[0]


def test_warn_on_unconsumed_lane_omits_lifecycle_methods_from_the_suggestion(monkeypatch):
    """open/closing/close are bound on every component and must not be offered as lanes."""
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['open', 'closing', 'close', 'text'])
    conn._warn_on_unconsumed_lane('application/json', 'raw', pipe)

    assert len(warnings) == 1
    message = warnings[0]
    assert 'reads: text.' in message
    for lifecycle in ('open', 'closing', 'close'):
        assert f'{lifecycle},' not in message


def test_warn_on_unconsumed_lane_is_symmetric_for_text_on_a_json_pipeline(monkeypatch):
    """The mismatch is not JSON-specific: text into a json-only pipeline warns too."""
    warnings = []
    monkeypatch.setattr('ai.modules.data.data_conn.warning', warnings.append)

    conn = _make_conn()
    pipe = _make_pipe_with_listeners(['json'])
    conn._warn_on_unconsumed_lane('text/plain', 'raw', pipe)

    assert len(warnings) == 1
    assert 'text/plain' in warnings[0]
    assert 'json' in warnings[0]


# ---------------------------------------------------------------------------
# _begin / _end — per-lane framing dispatch
# ---------------------------------------------------------------------------


def _make_pipe_conn(lane, mime_type='text/plain', size=None):
    """Build a DataConnPipe stand-in with the bare attributes _begin/_end use.

    ``size`` is the byte count the caller declared for this upload, which the lane's
    BEGIN now carries: the engine fills it from the object today, and when that
    injection goes, a stream with no declared size is one whose delivery the media lane
    cannot check.
    """
    pipe = MagicMock()
    return SimpleNamespace(
        pipe=pipe,
        lane=lane,
        mime_type=mime_type,
        size=size,
        text_decoder=None,
        text_parts=None,
        has_failed=False,
        cancelled=False,
    )


def _begin_payload(call):
    """The description a lane's BEGIN carried: the payload itself, parsed.

    The payload IS the description - one flat JSON object this producer chose - because
    the producer builds it and the engine is a pipe. There is no envelope to open and no
    marker to check: the lane the stream went out on is the lane, and each case below
    reads the keys it cares about.
    """
    action, mime, payload = call.args
    return action, mime, json.loads(bytes(payload).decode('utf-8'))


def test_begin_audio_calls_writeAudio_with_begin_action():
    """The audio lane writes an AVI_ACTION.BEGIN carrying the stream's own metadata."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('audio', 'audio/wav', size=9)
    conn._begin(pipe_conn)

    action, mime, payload = _begin_payload(pipe_conn.pipe.writeAudio.call_args)
    assert (action, mime) == (AVI_ACTION.BEGIN, 'audio/wav')
    # One upload as one stream: number 0, the size the caller declared, and no identity -
    # the object's name and id are the receiver's to read off its current object
    assert payload == {'origin': 'ingested', 'size': 9, 'source_mime': 'audio/wav', 'stream_index': 0}


def test_begin_video_calls_writeVideo_with_begin_action():
    """The video lane writes an AVI_ACTION.BEGIN carrying the stream's own metadata."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('video', 'video/mp4', size=11)
    conn._begin(pipe_conn)

    action, mime, payload = _begin_payload(pipe_conn.pipe.writeVideo.call_args)
    assert (action, mime) == (AVI_ACTION.BEGIN, 'video/mp4')
    assert payload == {'origin': 'ingested', 'size': 11, 'source_mime': 'video/mp4', 'stream_index': 0}


def test_begin_image_calls_writeImage_with_begin_action():
    """The image lane writes an AVI_ACTION.BEGIN carrying the stream's own metadata."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('image', 'image/png', size=7)
    conn._begin(pipe_conn)

    action, mime, payload = _begin_payload(pipe_conn.pipe.writeImage.call_args)
    assert (action, mime) == (AVI_ACTION.BEGIN, 'image/png')
    assert payload == {'origin': 'ingested', 'size': 7, 'source_mime': 'image/png', 'stream_index': 0}


def test_begin_omits_a_size_the_caller_never_declared():
    """
    An upload that declared no size sends none, rather than a guess.

    A zero would be worse than silence: the media lane compares what arrives against the
    declared size, so "0" would mark a stream that delivered its bytes as over-long,
    where an absent key simply means nothing can be checked.
    """
    conn = _make_conn()
    pipe_conn = _make_pipe_conn('image', 'image/png', size=None)
    conn._begin(pipe_conn)

    _, _, payload = _begin_payload(pipe_conn.pipe.writeImage.call_args)
    assert payload == {'origin': 'ingested', 'source_mime': 'image/png', 'stream_index': 0}


def test_begin_raw_writes_tag_object_and_stream():
    """The raw lane opens with writeTagBeginObject + writeTagBeginStream."""
    conn = _make_conn()
    pipe_conn = _make_pipe_conn('raw')
    conn._begin(pipe_conn)
    pipe_conn.pipe.writeTagBeginObject.assert_called_once_with()
    pipe_conn.pipe.writeTagBeginStream.assert_called_once_with()


def test_begin_other_lane_is_noop():
    """Lanes like 'text', 'questions', 'tag' don't need framing."""
    conn = _make_conn()
    for lane in ['text', 'questions', 'tag', 'unknown']:
        pipe_conn = _make_pipe_conn(lane)
        conn._begin(pipe_conn)
        # No framing calls were made.
        pipe_conn.pipe.writeAudio.assert_not_called()
        pipe_conn.pipe.writeVideo.assert_not_called()
        pipe_conn.pipe.writeImage.assert_not_called()
        pipe_conn.pipe.writeTagBeginObject.assert_not_called()


def test_end_audio_calls_writeAudio_with_end_action():
    """The audio lane closes with an AVI_ACTION.END."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('audio', 'audio/mp3')
    conn._end(pipe_conn)
    pipe_conn.pipe.writeAudio.assert_called_once_with(AVI_ACTION.END, 'audio/mp3')


def test_end_raw_writes_tag_end_stream_and_object():
    """The raw lane closes with writeTagEndStream + writeTagEndObject."""
    conn = _make_conn()
    pipe_conn = _make_pipe_conn('raw')
    conn._end(pipe_conn)
    pipe_conn.pipe.writeTagEndStream.assert_called_once_with()
    pipe_conn.pipe.writeTagEndObject.assert_called_once_with()


# ---------------------------------------------------------------------------
# _write_text — UTF-8 across chunks
# ---------------------------------------------------------------------------


def test_write_text_keeps_a_character_split_between_chunks():
    """A multi-byte character cut by the chunk boundary arrives whole."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
        pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False, mime_type='text/plain'
    )
    body = '{"name": "Zoë"}'.encode('utf-8')
    cut = body.index('ë'.encode('utf-8')) + 1  # inside the two-byte ë
    conn._write_text(pipe_conn, body[:cut])
    conn._write_text(pipe_conn, body[cut:])
    conn._flush_text(pipe_conn)
    pipe_conn.pipe.writeText.assert_called_once_with('{"name": "Zoë"}')


def test_a_chunked_text_body_is_written_once_when_complete():
    """Two chunks make one writeText, so a `question` node asks one question, not two halves."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
        pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False, mime_type='text/plain'
    )
    conn._write_text(pipe_conn, b'{"action": "opened", ')
    conn._write_text(pipe_conn, b'"number": 7}')
    pipe_conn.pipe.writeText.assert_not_called()
    conn._flush_text(pipe_conn)
    conn._flush_text(pipe_conn)  # idempotent: _end flushes again on other paths
    pipe_conn.pipe.writeText.assert_called_once_with('{"action": "opened", "number": 7}')


def test_a_text_body_over_the_hold_limit_streams_instead_of_growing(monkeypatch):
    """Past the limit the held text is written and later chunks go straight through, as before buffering."""
    monkeypatch.setattr(data_conn, 'TEXT_LANE_HOLD_BYTES', 4)
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
        pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False, mime_type='text/plain'
    )
    conn._write_text(pipe_conn, b'ab')
    conn._write_text(pipe_conn, b'cd')
    pipe_conn.pipe.writeText.assert_not_called()  # at the limit, still one text

    conn._write_text(pipe_conn, b'ef')
    conn._write_text(pipe_conn, b'gh')
    conn._flush_text(pipe_conn)

    assert [c.args[0] for c in pipe_conn.pipe.writeText.call_args_list] == ['abcdef', 'gh']


def test_end_text_flushes_and_rejects_a_truncated_character():
    """A body that ends inside a character is invalid UTF-8 and raises at the end."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
        pipe=MagicMock(),
        lane='text',
        mime_type='text/plain',
        text_decoder=None,
        text_parts=None,
        has_failed=False,
        cancelled=False,
    )
    conn._write_text(pipe_conn, 'ë'.encode('utf-8')[:1])
    with pytest.raises(ValueError, match='ends inside a character'):
        conn._end(pipe_conn)
    pipe_conn.pipe.writeText.assert_not_called()


def _text_pipe_on_conn(conn):
    conn_pipe = DataConnPipe(
        pipe_id=1, pipe=MagicMock(), mime_type='application/json', lane='text', is_open=True, entry=MagicMock()
    )
    conn._pipe_map = {1: conn_pipe}
    conn._reset_pipe_activity = MagicMock()
    conn._cleanup_pipe = MagicMock()
    conn.build_response = MagicMock(return_value={'success': True})
    return conn_pipe


@pytest.mark.asyncio
async def test_close_reports_a_text_body_that_ends_inside_a_character():
    """The truncated body reaches the client as an error; it is not swallowed by close's catch-all."""
    conn = _make_conn()
    conn_pipe = _text_pipe_on_conn(conn)
    conn._write_text(conn_pipe, '{"name": "Zoë"'.encode('utf-8')[:-2])

    with pytest.raises(ValueError, match='ends inside a character'):
        await conn._close({'command': 'rrext_process'}, {'pipeId': 1})

    assert conn_pipe.has_failed is True
    conn_pipe.pipe.writeText.assert_not_called()
    conn_pipe.pipe.close.assert_not_called()
    conn._cleanup_pipe.assert_called_once_with(conn_pipe)


@pytest.mark.asyncio
async def test_close_writes_the_whole_text_body_once_before_closing_the_pipe():
    conn = _make_conn()
    conn_pipe = _text_pipe_on_conn(conn)
    calls = []
    conn_pipe.pipe.writeText.side_effect = lambda text: calls.append(('writeText', text))
    conn_pipe.pipe.close.side_effect = lambda: calls.append(('close',))
    conn._write_text(conn_pipe, b'{"a": ')
    conn._write_text(conn_pipe, b'1}')

    assert await conn._close({'command': 'rrext_process'}, {'pipeId': 1}) == {'success': True}

    assert calls == [('writeText', '{"a": 1}'), ('close',)]


def test_determine_lane_text_check_ignores_mime_case():
    conn = _make_conn()
    pipe = _make_pipe_with_listeners({'text'})
    assert conn._determine_lane('Text/Plain; charset=utf-8', pipe) == 'text'


def test_end_text_without_writes_is_noop():
    """A text pipe that never wrote has no decoder and nothing to flush."""
    conn = _make_conn()
    pipe_conn = _make_pipe_conn('text')
    conn._end(pipe_conn)
    pipe_conn.pipe.writeText.assert_not_called()


# ---------------------------------------------------------------------------
# _reset_pipe_activity
# ---------------------------------------------------------------------------


def test_reset_pipe_activity_updates_last_activity_timestamp(monkeypatch):
    """_reset_pipe_activity sets the pipe's last_activity_time to current time."""
    from ai.modules.data import data_conn as data_conn_mod

    monkeypatch.setattr(data_conn_mod.time, 'time', lambda: 1234.5)

    conn = _make_conn()
    pipe_conn = SimpleNamespace(last_activity_time=0.0, pipe_id='p-1')
    conn._reset_pipe_activity(pipe_conn)
    assert pipe_conn.last_activity_time == 1234.5


@pytest.mark.asyncio
@pytest.mark.parametrize('fails', [False, True], ids=['write-succeeds', 'write-fails'])
async def test_a_write_restarts_the_idle_clock_when_it_ends(monkeypatch, fails):
    """A write that ran longer than the zombie timeout leaves the pipe freshly active, as a tool call does."""
    from ai.modules.data import data_conn as data_conn_mod

    # A clock the test moves: the write starts at 0 and the pipeline holds it
    # for twice the zombie timeout before it returns (or raises)
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._pipe_timeout = 60
    conn_pipe.lane = 'json'
    now = [0.0]
    monkeypatch.setattr(data_conn_mod.time, 'time', lambda: now[0])

    def slow_write(_json):
        """The pipeline's work on the write: the clock moves on while it runs."""
        now[0] = 2 * conn._pipe_timeout
        if fails:
            raise RuntimeError('node blew up')

    conn_pipe.pipe.writeJson.side_effect = slow_write

    # The write itself; a failing one still leaves the pipe open for its close
    if fails:
        with pytest.raises(RuntimeError, match='node blew up'):
            await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})
    else:
        await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})

    # The idle clock restarted when the write ended, not when it began, so the
    # next sweep finds the pipe idle for no time at all and leaves it for the close
    assert not conn_pipe.in_use
    assert conn_pipe.last_activity_time == 2 * conn._pipe_timeout
    assert now[0] - conn_pipe.last_activity_time <= conn._pipe_timeout


# ---------------------------------------------------------------------------
# _cleanup_pipe — pipe lifecycle finaliser
# ---------------------------------------------------------------------------


def test_cleanup_pipe_returns_pipe_to_endpoint_on_success(monkeypatch):
    """A non-failed pipe is returned to the endpoint and monitorCompleted is called."""
    from ai.modules.data import data_conn as data_conn_mod

    completed = []
    failed = []
    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: completed.append(s))
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: failed.append(s))

    conn = _make_conn()
    pipe = MagicMock()
    pipe_conn = SimpleNamespace(
        correlation_id=None,
        hold_started=None,
        trace_id=None,
        pipe=pipe,
        pipe_id='p-1',
        size=None,
        written=42,
        has_failed=False,
        entry=MagicMock(),
    )
    conn._cleanup_pipe(pipe_conn)

    assert completed == [42]  # used written size
    assert failed == []
    conn._target.putPipe.assert_called_once_with(pipe)
    assert pipe_conn.entry is None


def test_cleanup_pipe_calls_monitor_failed_on_error(monkeypatch):
    """A failed pipe routes through monitorFailed with the byte count."""
    from ai.modules.data import data_conn as data_conn_mod

    completed = []
    failed = []
    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: completed.append(s))
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: failed.append(s))

    conn = _make_conn()
    pipe = MagicMock()
    pipe_conn = SimpleNamespace(
        correlation_id=None,
        hold_started=None,
        trace_id=None,
        pipe=pipe,
        pipe_id='p-1',
        size=100,
        written=42,
        has_failed=True,
        entry=None,
    )
    conn._cleanup_pipe(pipe_conn)

    assert failed == [100]  # explicit size wins over written
    assert completed == []


def test_cleanup_pipe_swallows_target_errors(monkeypatch):
    """A target.putPipe exception is logged but not re-raised."""
    from ai.modules.data import data_conn as data_conn_mod

    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: None)
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: None)

    conn = _make_conn()
    conn._target.putPipe = MagicMock(side_effect=RuntimeError('cannot return'))
    pipe_conn = SimpleNamespace(
        hold_started=None,
        trace_id=None,
        pipe=MagicMock(),
        pipe_id='p-1',
        size=None,
        written=0,
        has_failed=False,
        entry=None,
    )

    conn._cleanup_pipe(pipe_conn)  # must not raise
    conn.debug_message.assert_called()


def test_a_pipe_cleaned_up_after_its_endpoint_is_gone_still_books_its_hold(monkeypatch):
    """The endpoint torn down before the pipe came back: no put-back is possible, but the hold is booked
    (and with it the request's held-pipe count released and its tree closed), not skipped by the missing target.
    """
    from ai.modules.data import data_conn as data_conn_mod

    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: None)
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: None)

    conn = _make_conn()
    conn._server._target = None  # the endpoint is gone (_target is a property over the server)
    holds = []
    conn._record_hold = lambda started, written, trace_id: holds.append((started, written, trace_id))
    pipe_conn = SimpleNamespace(
        hold_started=12.5,
        trace_id=7,
        pipe=MagicMock(),
        pipe_id='p-1',
        size=None,
        written=42,
        has_failed=False,
        entry=MagicMock(),
    )

    conn._cleanup_pipe(pipe_conn)  # must not raise

    assert holds == [(12.5, 42, 7)]
    conn.debug_message.assert_called()


def test_cleanup_pipe_handles_missing_pipe_object():
    """If the conn_pipe has no actual pipe, putPipe is not called and no exception bubbles."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
        hold_started=None,
        trace_id=None,
        pipe=None,
        pipe_id='p-1',
        size=None,
        written=0,
        has_failed=False,
        entry=None,
    )
    conn._cleanup_pipe(pipe_conn)
    conn._target.putPipe.assert_not_called()


# ---------------------------------------------------------------------------
# _write / _close — the text lane decodes UTF-8 across writes
# ---------------------------------------------------------------------------


def _make_text_conn(monkeypatch):
    """Build a DataConn holding one open text-lane pipe (id 1).

    Args:
        monkeypatch: pytest fixture, used to silence the monitoring hooks.

    Returns:
        The DataConn and its DataConnPipe.
    """
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConnPipe

    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: None)
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: None)

    conn = _make_conn()
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    entry = MagicMock(objectId='obj-1', objectFailed=False)
    entry.response.toDict = MagicMock(return_value={})
    # The engine pipe accepts a cancel unless a test says its close pass has begun
    pipe = MagicMock()
    pipe.cancel.return_value = True
    conn_pipe = DataConnPipe(pipe_id=1, pipe=pipe, mime_type='text/plain', lane='text', is_open=True, entry=entry)
    conn._pipe_map = {1: conn_pipe}
    return conn, conn_pipe


def _written_text(conn_pipe):
    """Join every string the pipe received through writeText.

    Args:
        conn_pipe: The DataConnPipe whose pipe mock recorded the calls.

    Returns:
        The concatenated text.
    """
    return ''.join(call.args[0] for call in conn_pipe.pipe.writeText.call_args_list)


@pytest.mark.asyncio
async def test_write_text_joins_a_character_split_across_two_writes(monkeypatch):
    """An HTTP body stream cuts at any byte; a character cut in half still arrives whole."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    data = 'Привет, мир'.encode('utf-8')

    # 'П' is two bytes; the first write ends after its first byte
    await conn._write({}, {'pipeId': 1, 'data': data[:1]})
    await conn._write({}, {'pipeId': 1, 'data': data[1:]})
    await conn._close({}, {'pipeId': 1})

    assert _written_text(conn_pipe) == 'Привет, мир'
    assert not conn_pipe.has_failed


@pytest.mark.asyncio
async def test_write_text_one_byte_at_a_time_sends_no_empty_text(monkeypatch):
    """A write that holds only part of a character sends nothing downstream."""
    conn, conn_pipe = _make_text_conn(monkeypatch)

    for byte in 'あいう'.encode('utf-8'):
        await conn._write({}, {'pipeId': 1, 'data': bytes([byte])})
    await conn._close({}, {'pipeId': 1})

    assert _written_text(conn_pipe) == 'あいう'
    assert all(call.args[0] for call in conn_pipe.pipe.writeText.call_args_list)


@pytest.mark.asyncio
async def test_write_text_still_rejects_bytes_that_are_not_utf8(monkeypatch):
    """A byte that can never start a character fails the write at once."""
    conn, conn_pipe = _make_text_conn(monkeypatch)

    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipeId': 1, 'data': b'ok \xff'})

    assert conn_pipe.has_failed


@pytest.mark.asyncio
async def test_a_frame_for_another_request_never_reaches_a_reused_slot(monkeypatch):
    """A slot reaped and reopened for another request refuses the first request's write, close and tool frames."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.correlation_id = 'req-b'

    with pytest.raises(ValueError, match='another request'):
        await conn._write({}, {'pipeId': 1, 'data': b'x', '_caller': {'correlationId': 'req-a'}})
    with pytest.raises(ValueError, match='another request'):
        await conn._close({}, {'pipeId': 1, '_caller': {'correlationId': 'req-a'}})
    with pytest.raises(ValueError, match='another request'):
        await conn._tool({}, {'pipeId': 1, 'tool': 't', '_caller': {'correlationId': 'req-a'}})
    assert conn._pipe_map == {1: conn_pipe}, "the other request's binding is untouched"

    # The request the slot was opened for, and a binding the engine opened itself, go through
    await conn._write({}, {'pipeId': 1, 'data': b'ok', '_caller': {'correlationId': 'req-b'}})
    conn_pipe.correlation_id = None
    await conn._write({}, {'pipeId': 1, 'data': b'ok', '_caller': {'correlationId': 'req-a'}})
    # A text body reaches the pipeline as one text when its pipe closes
    await conn._close({}, {'pipeId': 1, '_caller': {'correlationId': 'req-a'}})
    assert _written_text(conn_pipe) == 'okok'


@pytest.mark.asyncio
async def test_close_after_whole_text_closes_the_pipe(monkeypatch):
    """A text that ends on a character boundary closes normally."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipeId': 1, 'data': 'Привет'.encode('utf-8')})

    result = await conn._close({}, {'pipeId': 1})

    assert result['objectId'] == 'obj-1'
    conn_pipe.pipe.close.assert_called_once_with()
    assert not conn_pipe.has_failed


@pytest.mark.asyncio
async def test_close_fails_text_that_ends_inside_a_character(monkeypatch):
    """A body cut inside its last character fails the close; the pipe still goes back."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipeId': 1, 'data': 'ok П'.encode('utf-8')[:-1]})

    with pytest.raises(UnicodeDecodeError):
        await conn._close({}, {'pipeId': 1})

    assert conn_pipe.has_failed
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)


@pytest.mark.asyncio
async def test_close_after_a_failed_write_does_not_raise_a_second_error(monkeypatch):
    """A pipe whose write already failed closes without a new decode error, and answers with the write's error."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    _kept_outcome(conn_pipe.entry)
    await conn._write({}, {'pipeId': 1, 'data': 'П'.encode('utf-8')[:1]})
    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipeId': 1, 'data': b'\xff'})

    result = await conn._close({}, {'pipeId': 1})

    assert result['objectId'] == 'obj-1'
    # The refused write failed the object, so the close says so instead of answering a clean object
    assert 'error' in result, 'the close answered a clean object after a refused write'
    assert 'The write was refused' in result['error']['message']
    conn_pipe.pipe.close.assert_called_once_with()


def _kept_outcome(entry):
    """Make a binding's object keep its outcome as the engine's Entry does: a completionCode fails it."""

    def completion_code(*args):
        entry.objectFailed = True
        entry.completionError = {'message': ' '.join(str(a) for a in args if not isinstance(a, Ec))}

    entry.completionCode = MagicMock(side_effect=completion_code)
    return entry


# ---------------------------------------------------------------------------
# A write the server refuses fails the OBJECT, not only the binding
# ---------------------------------------------------------------------------


def _json_binding(entry, write_json):
    """A binding on the json lane whose engine write is ``write_json``."""
    pipe = MagicMock()
    pipe.writeJson.side_effect = write_json
    return DataConnPipe(pipe_id=1, pipe=pipe, mime_type='application/json', lane='json', is_open=True, entry=entry)


@pytest.mark.asyncio
async def test_a_refused_write_fails_the_object_with_its_own_error(monkeypatch):
    """Before, only the binding failed: a later close answered a clean object."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    _kept_outcome(conn_pipe.entry)

    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipeId': 1, 'data': b'ok \xff'})

    assert conn_pipe.has_failed
    assert conn_pipe.entry.objectFailed, 'only the binding was failed: a close would answer a clean object'
    assert 'The write was refused' in conn_pipe.entry.completionError['message']


def test_a_write_a_node_failed_keeps_the_nodes_own_error():
    """The binder failed the object with the node's error before the write raised: that error stands."""
    conn = _make_conn()
    entry = _kept_outcome(SimpleNamespace(objectFailed=False, completionError=None))

    def node_throws(value):
        # What the binder does when a node raises: the object carries the node's error, then the write raises it
        entry.completionCode('the node threw')
        raise RuntimeError('the node threw')

    binding = _json_binding(entry, node_throws)

    with pytest.raises(RuntimeError, match='the node threw'):
        conn._write_sync(binding, b'{"a": 1}')

    assert binding.has_failed
    assert entry.completionCode.call_count == 1 and entry.completionError == {'message': 'the node threw'}


def test_a_write_refused_for_a_cancelled_request_is_left_to_the_cancel():
    """The cancel fails the object itself; the write adds no failure of its own."""
    conn = _make_conn()
    entry = _kept_outcome(SimpleNamespace(objectFailed=False, completionError=None))
    binding = _json_binding(entry, RuntimeError('Pipeline request cancelled'))
    binding.cancelled = True

    with pytest.raises(RuntimeError):
        conn._write_sync(binding, b'{"a": 1}')

    assert entry.completionCode.call_count == 0


def test_a_streamed_value_the_server_refuses_fails_the_object():
    """The streamed-write path writes a held value through the same write, so it fails the object the same way."""
    conn = _make_conn()
    entry = _kept_outcome(SimpleNamespace(objectFailed=False, completionError=None))
    binding = _json_binding(entry, None)

    with pytest.raises(ValueError):
        conn._stream_write_sync(binding, [(b'{"a": ', False), (b'not json', True)])

    assert entry.objectFailed and 'The write was refused' in entry.completionError['message']
    binding.pipe.writeJson.assert_not_called()


# ---------------------------------------------------------------------------
# The engine is told to stop while requests run (R03-C11-03-b1)
# ---------------------------------------------------------------------------


def _ending(monkeypatch, *, ending=True):
    """The whole engine was told to stop, as ``isCancelled`` says, or it runs on."""
    monkeypatch.setattr('ai.modules.data.data_conn.isCancelled', lambda: ending)


def _refusal_of_a_finished_call():
    """What a node's binding raises for a step of a request its engine is ending under."""
    error = RuntimeError('doors_1: this instance belongs to a call that has finished (its pipe was put back)')
    error.code = int(Ec.Cancelled)
    return error


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['write', 'close', 'process', 'tool', 'open'])
@pytest.mark.parametrize('failure', [RuntimeError('the endpoint is ending'), _refusal_of_a_finished_call()])
async def test_what_fails_while_the_engine_ends_is_told_as_the_engines_end(monkeypatch, subcommand, failure):
    """Before: the engine's inner words, with no code (or TASK_CANCELLED for a request nobody cancelled)."""
    conn = _make_conn()
    monkeypatch.setattr(conn, f'_{subcommand}', AsyncMock(side_effect=failure))
    _ending(monkeypatch)
    with pytest.raises(Exception, match='^The engine stopped$') as told:
        await conn.on_rrext_process({'arguments': {'subcommand': subcommand, 'pipeId': 1}})
    assert getattr(told.value, 'code', None) == 'ENGINE_CUT'

    # The same failure on an engine that runs on is the request's own, as before
    _ending(monkeypatch, ending=False)
    with pytest.raises(Exception) as own:
        await conn.on_rrext_process({'arguments': {'subcommand': subcommand, 'pipeId': 1}})
    assert getattr(own.value, 'code', None) != 'ENGINE_CUT'


@pytest.mark.asyncio
async def test_a_close_whose_object_failed_while_the_engine_ends_is_told_as_the_engines_end(monkeypatch):
    """A close answered with the object's error, while the engine ends: its work did not complete."""
    conn = _make_conn()
    monkeypatch.setattr(conn, '_close', AsyncMock(return_value={'body': {'error': 'cut short'}}))
    _ending(monkeypatch)
    with pytest.raises(Exception) as told:
        await conn.on_rrext_process({'arguments': {'subcommand': 'close', 'pipeId': 1}})
    assert getattr(told.value, 'code', None) == 'ENGINE_CUT'


@pytest.mark.asyncio
async def test_a_request_that_completed_while_the_engine_ends_keeps_its_answer(monkeypatch):
    """The work was done: its result goes to the caller."""
    conn = _make_conn()
    monkeypatch.setattr(conn, '_process', AsyncMock(return_value={'body': {'answers': ['done']}}))
    _ending(monkeypatch)
    assert await conn.on_rrext_process({'arguments': {'subcommand': 'process'}}) == {'body': {'answers': ['done']}}


# ---------------------------------------------------------------------------
# A node that cannot start for a request: the server is told which (R01-C11-04-b2)
# ---------------------------------------------------------------------------

_START_TEXT = 'QA_FAIL_BEGIN marker: this node refuses to start'


def _node_that_cannot_start():
    """A node global, as the engine builds it for request ``req-1``, whose start raises."""
    from rocketlib.filters import IGlobalBase

    class Refuses(IGlobalBase):
        def beginGlobal(self):
            raise RuntimeError(_START_TEXT)

    node_global = Refuses()
    node_global._rr_binding = 'req-1'
    node_global._rr_node = 'f_1'
    return node_global


def _request_of(subcommand):
    return {
        'seq': 3,
        'command': 'rrext_process',
        'arguments': {'subcommand': subcommand, 'pipeId': 1, '_caller': {'correlationId': 'req-1'}},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('subcommand', ['process', 'open', 'write', 'close'])
async def test_a_request_a_node_could_not_start_for_names_it_to_the_server(monkeypatch, subcommand):
    """Before: the caller's error alone, and the server could not tell its publisher."""
    _ending(monkeypatch, ending=False)
    node_global = _node_that_cannot_start()

    async def starts_the_node(*_args, **_kwargs):
        node_global.beginGlobal()

    conn = _make_conn()
    conn._next_seq = MagicMock(return_value=9)
    monkeypatch.setattr(conn, f'_{subcommand}', starts_the_node)
    response = await conn.on_rrext_process(_request_of(subcommand))

    # The caller's answer is the error it was: the server takes the mark off before it goes on
    assert (response['success'], response['message']) == (False, _START_TEXT)
    assert response.get('failedStart') == {'node': 'f_1', 'text': _START_TEXT}


@pytest.mark.asyncio
async def test_a_result_whose_error_is_a_node_that_could_not_start_names_it_too(monkeypatch):
    _ending(monkeypatch, ending=False)
    node_global = _node_that_cannot_start()

    async def answers_the_failure(*_args, **_kwargs):
        try:
            node_global.beginGlobal()
        except RuntimeError as error:
            return {'body': {'error': {'message': str(error)}}}

    conn = _make_conn()
    monkeypatch.setattr(conn, '_close', answers_the_failure)
    response = await conn.on_rrext_process(_request_of('close'))
    assert response['body'] == {'error': {'message': _START_TEXT}}
    assert response.get('failedStart') == {'node': 'f_1', 'text': _START_TEXT}


@pytest.mark.asyncio
async def test_any_other_failure_goes_as_it_did(monkeypatch):
    _ending(monkeypatch, ending=False)
    conn = _make_conn()
    monkeypatch.setattr(conn, '_process', AsyncMock(side_effect=RuntimeError('the model answered 500')))
    with pytest.raises(RuntimeError, match='the model answered 500'):
        await conn.on_rrext_process(_request_of('process'))


# ---------------------------------------------------------------------------
# _open / _tool / _cleanup_pipe — the caller rides the PIPE and the hold is booked
# ---------------------------------------------------------------------------


def test_cleanup_pipe_books_the_hold_and_flushes_a_snapshot(monkeypatch):
    """PutPipe ends the hold: hold_time (ms) and bytes_in land in the metrics and a >MET* snapshot goes out."""
    import time as _time

    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConnPipe

    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: None)
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', lambda s: None)
    booked = []
    counted = []
    flushed = []
    fake_metrics = MagicMock()
    fake_metrics._add_engine_time = lambda timers: booked.append(timers)
    fake_metrics._count_engine = lambda name, value: counted.append((name, value))
    fake_metrics._take_snapshot = lambda: {'timers': {'hold_time': 1.0}, 'counters': {}, 'events': []}
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    monkeypatch.setattr(data_conn_mod, '_monitor', lambda: flushed.append(fake_metrics._take_snapshot()))

    conn = _make_conn()
    target = MagicMock()
    conn._server._target = target
    conn_pipe = DataConnPipe(pipe_id=4, pipe=MagicMock(), written=120, hold_started=_time.perf_counter() - 0.05)

    conn._cleanup_pipe(conn_pipe)

    target.putPipe.assert_called_once_with(conn_pipe.pipe)
    assert len(booked) == 1 and booked[0]['hold_time'] >= 50.0
    assert counted == [('bytes_in', 120)]
    assert flushed == [{'timers': {'hold_time': 1.0}, 'counters': {}, 'events': []}]


def test_cleanup_pipe_without_a_hold_books_nothing(monkeypatch):
    """A record that never took a pipe (an open that failed) has no hold to bill."""
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConnPipe

    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', lambda s: None)
    fake_metrics = MagicMock()
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    conn = _make_conn()
    conn._server._target = MagicMock()

    conn._cleanup_pipe(DataConnPipe(pipe_id=5, pipe=MagicMock(), written=10))

    fake_metrics._add_engine_time.assert_not_called()


@pytest.mark.asyncio
async def test_open_stamps_the_caller_on_the_pipe_at_its_trace_level(monkeypatch):
    """_caller leaves the arguments and is named TO getPipe, which stamps it; the binding binds at the caller's trace level."""
    from ai.modules.data import data_conn as data_conn_mod

    conn = _make_conn()
    pipe = MagicMock(pipeId=7, traceId=3)
    target = MagicMock()
    target.getPipe.return_value = pipe
    conn._server._target = target
    conn._require_target = lambda: target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._thread_count = 2
    conn._pipe_map = {}
    conn._open_by_correlation = {}
    conn._pipe_timeout = 60
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._determine_lane = lambda mime, p: 'raw'
    conn._warn_on_unconsumed_lane = lambda *a: None
    conn._begin = lambda conn_pipe: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    entry = MagicMock(hasSize=False)
    monkeypatch.setattr(data_conn_mod, 'getObject', lambda obj: entry)
    caller = {'userId': 'u1', 'params': {'prompt_1': {'instructions': 'dry'}}, 'traceLevel': 'full'}

    body = await conn._open(
        {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
        {'object': {'name': 'x'}, 'mimeType': 'application/octet-stream', '_caller': dict(caller)},
    )

    assert body == {'pipeId': 7, 'traceId': 3}
    # The caller rides in as getPipe's own argument: the engine stamps it on the
    # pipe as it hands it out, and there is no setter to stamp it afterwards
    target.getPipe.assert_called_once_with('full', caller=caller)
    record = conn._pipe_map[7]
    assert record.caller == caller and record.hold_started is not None
    # The Entry never carries the context (nodes copy metadata into stored documents): the declared type is all
    # that is set on it
    assert entry.mimeType == 'application/octet-stream'
    entry.fromDict.assert_not_called()


@pytest.mark.asyncio
async def test_the_opens_node_code_runs_inside_its_binding(monkeypatch):
    """R396: from the open on, the egress requests a node makes name its caller's correlationId to the proxy."""
    from ai.modules.data import data_conn as data_conn_mod

    conn = _make_conn()
    pipe = MagicMock(pipeId=7, traceId=4242)
    seen = []
    # the node's open runs here: what an egress hook would read at that moment
    pipe.open.side_effect = lambda entry: seen.append(data_conn_mod.trace_binding())
    target = MagicMock()
    began = []

    def get_pipe(level, caller=None):
        # getPipe builds the node globals the binding reaches first: their beginGlobal runs as engine work, with
        # no request current for billing, and names the request that triggered it (R396 step 2 ii)
        from rocketlib.process import _engine_work

        with _engine_work():
            began.append(data_conn_mod.trace_binding())
        return pipe

    target.getPipe.side_effect = get_pipe
    conn._server._target = target
    conn._require_target = lambda: target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._thread_count = 2
    conn._pipe_map = {}
    conn._open_by_correlation = {}
    conn._pipe_timeout = 60
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._determine_lane = lambda mime, p: 'raw'
    conn._warn_on_unconsumed_lane = lambda *a: None
    conn._begin = lambda conn_pipe: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    monkeypatch.setattr(data_conn_mod, 'getObject', lambda obj: MagicMock(hasSize=False))
    binding = 'c' * 32
    try:
        await conn._open(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            {
                'object': {'name': 'x'},
                'mimeType': 'application/octet-stream',
                'correlationId': binding,
                '_caller': {'userId': 'u1', 'correlationId': binding},
            },
        )
        assert seen == [binding]
        assert began == [binding]
        assert data_conn_mod._TRACE_BINDINGS[4242] == binding
    finally:
        data_conn_mod._TRACE_BINDINGS.pop(4242, None)


@pytest.mark.asyncio
async def test_a_borrowed_tool_pipe_carries_the_caller_and_books_its_hold(monkeypatch):
    """A standalone tool call borrows a pipe like an open: caller stamped, hold booked, traceId in the body."""
    conn = _make_conn()
    pipe = MagicMock(pipeId=2, traceId=11)
    param_out = {'answer': 42}

    def invoke(param):
        param.output = param_out

    # The borrowed pipe IS the chain head and the one tool node
    pipe.pipeType.id = 'tool_1'
    pipe.next = None
    pipe.pyInstance.invoke = invoke
    target = MagicMock()
    target.getPipe.return_value = pipe
    conn._server._target = target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._emit_tool_trace = lambda *a, **k: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    holds = []
    monkeypatch.setattr(
        conn, '_record_hold', lambda started, bytes_in, trace_id=None: holds.append((started, bytes_in, trace_id))
    )
    caller = {'userId': 'u1', 'traceLevel': 'none'}

    body = await conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {'q': 1}, '_caller': dict(caller)},
    )

    assert body == {'result': param_out, 'traceId': 11}
    # Named to getPipe, which stamps it as it hands the pipe out
    target.getPipe.assert_called_once_with('none', caller=caller)
    target.putPipe.assert_called_once_with(pipe)
    assert len(holds) == 1 and holds[0][0] is not None and holds[0][1] == 0
    assert holds[0][2] == 11, "the hold is booked into the borrowed tool's own tree"


@pytest.mark.asyncio
async def test_a_borrowed_tool_call_runs_inside_its_binding(monkeypatch):
    """R396: a standalone tool call is a binding like an open: the tool's egress requests name its correlationId."""
    from ai.modules.data import data_conn as data_conn_mod

    conn = _make_conn()
    pipe = MagicMock(pipeId=2, traceId=4343)
    seen = []

    def invoke(param):
        seen.append(data_conn_mod.trace_binding())
        param.output = {'ok': True}

    pipe.pipeType.id = 'tool_1'
    pipe.next = None
    pipe.pyInstance.invoke = invoke
    target = MagicMock()
    began = []

    def get_pipe(level, caller=None):
        # a node global the borrowed pipe builds: engine work that names the call's request (R396 step 2 ii)
        from rocketlib.process import _engine_work

        with _engine_work():
            began.append(data_conn_mod.trace_binding())
        return pipe

    target.getPipe.side_effect = get_pipe
    conn._server._target = target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._emit_tool_trace = lambda *a, **k: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    monkeypatch.setattr(conn, '_record_hold', lambda started, bytes_in, trace_id=None: None)
    binding = 'd' * 32
    try:
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1', 'correlationId': binding}},
        )
        assert seen == [binding]
        assert began == [binding]
    finally:
        data_conn_mod._TRACE_BINDINGS.pop(4343, None)


def test_engine_work_a_step_triggers_names_the_steps_binding_and_what_it_starts_too(monkeypatch):
    """
    R396 step 2 (ii): a node global's beginGlobal runs as engine work, with no request current for billing.

    It names the request step that triggered it (whose control the node global
    belongs to), and a thread it starts in a copy of its context (as
    self.process.thread does) names it too. Engine work no step triggered
    names none.
    """
    import contextvars
    import threading

    from rocketlib.process import _engine_work

    from ai.modules.data import data_conn as data_conn_mod
    from ai.web.metrics import metrics

    # the step books no CPU here: no tree's bucket is left behind in the process's metrics
    from rocketlib import process

    monkeypatch.setattr(process, '_meter', process._NoMeter())
    binding = 'e' * 32
    data_conn_mod._TRACE_BINDINGS[9101] = binding
    try:
        # a write step of the request: its node code names the request through its tree
        seen = []

        def step():
            seen.append(data_conn_mod.trace_binding())
            with _engine_work():
                # beginGlobal of a node global the write reached first
                seen.append(data_conn_mod.trace_binding())
                context = contextvars.copy_context()
                started = threading.Thread(target=lambda: seen.append(context.run(data_conn_mod.trace_binding)))
                started.start()
                started.join(5)

        data_conn_mod.DataConn._exec_request(9101, step)
        assert seen == [binding, binding, binding]
    finally:
        data_conn_mod._TRACE_BINDINGS.pop(9101, None)

    # no step: the idle sweep's endGlobal, a listener's own loop
    previous = metrics._set_current_trace(None)
    try:
        with _engine_work():
            assert data_conn_mod.trace_binding() == ''
    finally:
        metrics._set_current_trace(previous)


def test_a_thread_a_steps_engine_work_started_names_no_binding_once_the_request_ends(monkeypatch):
    """
    R396 (CodeRabbit on #3746): a thread a node global's beginGlobal starts outlives the request that triggered it.

    Failing first: its copied context kept the step's correlationId, so once
    the request ended it named the ended binding, which a shared engine's
    proxy refuses ``not_bound`` (store_qdrant's version check would warn
    NO_SERVER_VERSION). The context holds a reference the request's end
    revokes: before the end the thread names the binding (the pair), after
    it none. An open that fails before its tree is bound revokes it as its
    step ends.
    """
    import contextvars
    import threading

    from rocketlib.process import _engine_work

    from ai.modules.data import data_conn as data_conn_mod

    fake_metrics = MagicMock()
    fake_metrics._trace_timer = lambda trace_id, name: 0.0
    fake_metrics._set_current_trace = lambda trace_id: None
    fake_metrics.current_trace = lambda: None
    fake_metrics._take_snapshot = lambda: {}
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    binding = '7' * 32
    contexts = []

    def open_sync():
        # getPipe builds a node global: engine work that starts a thread in a copy of its context
        with _engine_work():
            contexts.append(contextvars.copy_context())
        # the tree is known: its binding is recorded before the step ends
        data_conn_mod._bind_trace(7707, {'correlationId': binding})

    def read(context):
        seen = []
        worker = threading.Thread(target=lambda: seen.append(context.run(data_conn_mod.trace_binding)))
        worker.start()
        worker.join(5)
        return seen

    try:
        data_conn_mod.DataConn._in_binding(binding, open_sync)
        # the request lives on after its open step: the thread still names it
        assert read(contexts[0]) == [binding]
        data_conn_mod.DataConn._record_hold(0.0, 0, 7707)
        # the request ended: the same context names none
        assert read(contexts[0]) == ['']
        assert binding not in data_conn_mod._STEP_BINDINGS

        # an open that fails before its tree is bound: the binding ends with its step
        def failed_open():
            with _engine_work():
                contexts.append(contextvars.copy_context())
            assert data_conn_mod.trace_binding() == binding

        data_conn_mod.DataConn._in_binding(binding, failed_open)
        assert read(contexts[1]) == ['']
        assert binding not in data_conn_mod._STEP_BINDINGS
    finally:
        data_conn_mod._TRACE_BINDINGS.pop(7707, None)


def test_record_hold_books_the_tree_less_its_queue_wait_and_closes_it(monkeypatch):
    """Occupancy, never contention (P29): the model server's queue wait inside the request comes off the hold;
    the hold and bytes land in the tree's bucket, which is then final.
    """
    from ai.modules.data import data_conn as data_conn_mod

    calls = []
    fake_metrics = MagicMock()
    fake_metrics._trace_timer = lambda trace_id, name: 20.0 if (trace_id, name) == (7, 'gpu_queue_wait') else 0.0
    # The thread was bound to tree 3 before: the restore must put it back
    fake_metrics._set_current_trace = lambda trace_id: (calls.append(('bind', trace_id)), 3)[1]
    fake_metrics._add_engine_time = lambda timers: calls.append(('time', timers))
    fake_metrics._count_engine = lambda name, value: calls.append(('count', name, value))
    fake_metrics._close_trace = lambda trace_id: calls.append(('close', trace_id))
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    monkeypatch.setattr(data_conn_mod, '_monitor', lambda: calls.append(('flush',)))

    # A fixed clock: the hold is exactly 100 ms, 20 ms of it the GPU queue
    monkeypatch.setattr(data_conn_mod.time, 'perf_counter', lambda: 1000.0)
    data_conn_mod.DataConn._record_hold(1000.0 - 0.1, 64, 7)
    kinds = [c[0] for c in calls]
    assert kinds == ['bind', 'time', 'count', 'bind', 'close', 'flush']
    assert calls[0] == ('bind', 7) and calls[3] == ('bind', 3), 'bound to the tree, then the previous tree restored'
    assert calls[1][1]['hold_time'] == pytest.approx(80.0)
    assert calls[2] == ('count', 'bytes_in', 64) and calls[4] == ('close', 7)


def test_record_hold_ends_the_trees_binding_with_the_tree(monkeypatch):
    """R396: once the hold is booked the tree is closed, and work outliving it names no binding to the egress proxy."""
    from ai.modules.data import data_conn as data_conn_mod

    fake_metrics = MagicMock()
    fake_metrics._trace_timer = lambda trace_id, name: 0.0
    fake_metrics._set_current_trace = lambda trace_id: None
    fake_metrics._take_snapshot = lambda: {}
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    data_conn_mod._bind_trace(7, {'correlationId': 'c' * 32})
    data_conn_mod._bind_trace(8, {'correlationId': 'd' * 32})
    try:
        data_conn_mod.DataConn._record_hold(0.0, 0, 7)
        assert 7 not in data_conn_mod._TRACE_BINDINGS
        assert data_conn_mod._TRACE_BINDINGS[8] == 'd' * 32
    finally:
        data_conn_mod._TRACE_BINDINGS.pop(7, None)
        data_conn_mod._TRACE_BINDINGS.pop(8, None)


# ---------------------------------------------------------------------------
# cancel — flags the engine pipe; the write in flight answers TASK_CANCELLED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_flags_the_pipe_and_keeps_the_binding(monkeypatch):
    """The engine accepts, the record carries it, nothing is removed: the close that follows releases the slot."""
    # The engine accepts the cancel (its close pass has not begun)
    conn, conn_pipe = _make_text_conn(monkeypatch)

    body = await conn._cancel({}, {'pipeId': 1})

    conn_pipe.pipe.cancel.assert_called_once_with()
    assert conn_pipe.cancelled, 'the record carries the flag for the tool path'
    assert body == {'pipeId': 1, 'cancelled': True}
    assert conn._pipe_map[1] is conn_pipe
    assert conn_pipe.is_open


@pytest.mark.asyncio
async def test_cancel_on_a_slot_that_is_not_open_is_refused(monkeypatch):
    """A slot nobody opened, or one open for another request, never reaches the engine."""
    conn, conn_pipe = _make_text_conn(monkeypatch)

    with pytest.raises(ValueError, match='not found'):
        await conn._cancel({}, {'pipeId': 2})

    conn_pipe.correlation_id = 'req-a'
    with pytest.raises(ValueError, match='another request'):
        await conn._cancel({}, {'pipeId': 1, '_caller': {'correlationId': 'req-b'}})
    conn_pipe.pipe.cancel.assert_not_called()


@pytest.mark.asyncio
async def test_a_write_the_binder_refused_as_cancelled_answers_with_the_cancelled_code(monkeypatch):
    """The binder's Ec.Cancelled arrives as a plain exception with an int code; the frame answers TASK_CANCELLED."""
    from rocketlib import Ec

    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'
    refused = Exception('Cancelled: Pipeline request cancelled')
    refused.code = int(Ec.Cancelled)
    conn_pipe.pipe.writeJson.side_effect = refused

    with pytest.raises(RequestCancelled) as err:
        await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})
    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert conn_pipe.has_failed
    # The binding stays for the close
    assert conn._pipe_map[1] is conn_pipe


@pytest.mark.asyncio
async def test_any_other_write_error_passes_through_unchanged(monkeypatch):
    """Only the binder's Cancelled is re-coded; a node's own error keeps its type."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'
    conn_pipe.pipe.writeJson.side_effect = RuntimeError('node blew up')

    with pytest.raises(RuntimeError, match='node blew up'):
        await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})


# ---------------------------------------------------------------------------
# A text body is written as one text when its pipe closes, so a text request's
# pipeline work runs inside the close frame: the close is what a cancel ends
# and what the request tree's metrics are booked from
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_text_request_refused_as_cancelled_answers_with_the_cancelled_code_at_its_close(monkeypatch):
    """The binder refuses the held text at the close: that frame answers TASK_CANCELLED and the slot is released."""
    from rocketlib import Ec

    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    refused = Exception('Cancelled: Pipeline request cancelled')
    refused.code = int(Ec.Cancelled)
    conn_pipe.pipe.writeText.side_effect = refused

    await conn._write({}, {'pipeId': 1, 'data': b'more'})
    conn_pipe.pipe.writeText.assert_not_called()  # held until the close

    with pytest.raises(RequestCancelled) as err:
        await conn._close({}, {'pipeId': 1})
    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert conn_pipe.has_failed
    assert 1 not in conn._pipe_map and 1 not in conn._closing
    conn._cleanup_pipe.assert_called_once_with(conn_pipe)


@pytest.mark.asyncio
async def test_a_node_error_on_a_text_body_passes_through_its_close_unchanged(monkeypatch):
    """Only the binder's Cancelled is re-coded at the close; a node's own error keeps its type."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    conn_pipe.pipe.writeText.side_effect = RuntimeError('node blew up')

    await conn._write({}, {'pipeId': 1, 'data': b'x'})
    with pytest.raises(RuntimeError, match='node blew up'):
        await conn._close({}, {'pipeId': 1})
    assert 1 not in conn._closing


@pytest.mark.asyncio
async def test_cancel_reaches_a_text_request_while_its_close_runs(monkeypatch):
    """The close took the binding out of the pipe map, and cancel still finds it: the work in flight ends as cancelled."""
    import threading

    from rocketlib import Ec

    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    conn_pipe.correlation_id = 'req-a'
    working, flagged = threading.Event(), threading.Event()

    def write_text(_text):
        # The pipeline is working on the body; the binder refuses it at the next node once cancel flagged the pipe
        working.set()
        assert flagged.wait(10), 'cancel never reached the closing binding'
        refused = Exception('Cancelled: Pipeline request cancelled')
        refused.code = int(Ec.Cancelled)
        raise refused

    conn_pipe.pipe.writeText.side_effect = write_text
    conn_pipe.pipe.cancel.side_effect = _accepts(flagged)

    await conn._write({}, {'pipeId': 1, 'data': b'summarise this'})
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1, '_caller': {'correlationId': 'req-a'}}))
    assert await asyncio.to_thread(working.wait, 10)

    # Only cancel reaches a closing binding, and only for its own request
    with pytest.raises(ValueError, match='not found'):
        await conn._write({}, {'pipeId': 1, 'data': b'late'})
    with pytest.raises(ValueError, match='another request'):
        await conn._cancel({}, {'pipeId': 1, '_caller': {'correlationId': 'req-b'}})
    body = await conn._cancel({}, {'pipeId': 1, '_caller': {'correlationId': 'req-a'}})
    assert body == {'pipeId': 1, 'cancelled': True}

    with pytest.raises(RequestCancelled):
        await closing
    assert 1 not in conn._closing
    with pytest.raises(ValueError, match='not found'):
        await conn._cancel({}, {'pipeId': 1})


def _accepts(flagged):
    """
    An engine pipe's ``cancel`` that accepts the cancel and tells the waiting test it landed.

    Args:
        flagged: The event a node's work waits on until the cancel lands.

    Returns:
        The side effect: sets the event and answers True, as the engine does
        before its close pass begins.
    """

    def cancel():
        """Accept the cancel and let the work waiting for it go on."""
        flagged.set()
        return True

    return cancel


def _count_outcomes(monkeypatch):
    """Record what the engine's monitor is told about each pipe that ends.

    Args:
        monkeypatch: pytest fixture, used to replace the monitoring hooks.

    Returns:
        The sizes reported completed and the sizes reported failed, as two lists.
    """
    # The two counters a pipe's end reaches, each recording the size it was given
    completed, failed = [], []
    monkeypatch.setattr(data_conn, 'monitorCompleted', completed.append)
    monkeypatch.setattr(data_conn, 'monitorFailed', failed.append)
    return completed, failed


def _cancelled_code():
    """The error the binder raises for a lane call on a cancelled pipe: a plain exception with Ec.Cancelled's int code."""
    from rocketlib import Ec

    refused = Exception('Cancelled: Pipeline request cancelled')
    refused.code = int(Ec.Cancelled)
    return refused


def _hold_a_slot(conn, conn_pipe):
    """Give the pipe a semaphore slot taken at its open, so a test can see the close give it back."""
    conn._pipe_sem = asyncio.Semaphore(0)
    conn_pipe.semaphore_acquired = True


@pytest.mark.asyncio
async def test_a_cancel_before_the_close_drops_the_held_text_and_answers_cancelled(monkeypatch):
    """A body cancelled while held never reaches a lane: the close only releases the pipe, answers TASK_CANCELLED and counts it failed."""
    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    # Part of a body, held by the text lane, then the caller's cancel
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    _hold_a_slot(conn, conn_pipe)
    await conn._write({}, {'pipeId': 1, 'data': b'half of the '})
    await conn._cancel({}, {'pipeId': 1})

    # The close answers with the request's own code, not with an object's result
    with pytest.raises(RequestCancelled) as err:
        await conn._close({}, {'pipeId': 1})
    assert err.value.code == CONST_TASK_CANCELLED_CODE

    # Nothing reached a lane, the held text is gone, and the pipe went back failed
    conn_pipe.pipe.writeText.assert_not_called()
    assert conn_pipe.text_parts is None and conn_pipe.text_decoder is None
    conn_pipe.pipe.close.assert_called_once_with()
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)
    assert failed == [len(b'half of the ')] and completed == []
    assert 1 not in conn._pipe_map and 1 not in conn._closing
    assert not conn._pipe_sem.locked(), 'the slot the open took is given back'


@pytest.mark.asyncio
async def test_a_close_without_a_cancel_runs_the_body_and_counts_it_completed(monkeypatch):
    """The other side of the cancel: an uncancelled text body is written once, answered with its result and counted completed."""
    # A whole body, held by the text lane, and no cancel
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    _hold_a_slot(conn, conn_pipe)
    await conn._write({}, {'pipeId': 1, 'data': b'the whole body'})

    body = await conn._close({}, {'pipeId': 1})

    # The body ran, the object answered, and the monitor heard it completed
    conn_pipe.pipe.writeText.assert_called_once_with('the whole body')
    conn_pipe.pipe.close.assert_called_once_with()
    assert body['objectId'] == 'obj-1' and 'error' not in body
    assert completed == [len(b'the whole body')] and failed == []
    assert not conn._pipe_sem.locked()


@pytest.mark.asyncio
async def test_a_cancelled_raw_pipe_closes_without_its_end_framing(monkeypatch):
    """A cancelled stream is not ended as if it were whole: no END framing, the object failed before it closes, TASK_CANCELLED."""
    from rocketlib import Ec

    from ai.modules.data.data_conn import RequestCancelled

    # A raw stream, part of it sent, then the caller's cancel; the binder
    # refuses every lane once the pipe is flagged. The order the object is
    # failed and closed in is recorded
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    conn_pipe.lane = 'raw'
    conn_pipe.pipe.writeTagEndStream.side_effect = _cancelled_code()
    conn_pipe.pipe.writeTagEndObject.side_effect = _cancelled_code()
    order = []
    conn_pipe.entry.completionCode.side_effect = lambda *args: order.append(('failed', args[0]))
    conn_pipe.pipe.close.side_effect = lambda: order.append(('close',))
    await conn._write({}, {'pipeId': 1, 'data': b'%PDF-1.7 half'})
    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': 1})

    # No END framing, and the object is failed before the nodes close it: a
    # node that commits what it holds at close stands down for a failed object
    conn_pipe.pipe.writeTagEndStream.assert_not_called()
    conn_pipe.pipe.writeTagEndObject.assert_not_called()
    assert order == [('failed', Ec.Cancelled), ('close',)]
    assert failed == [len(b'%PDF-1.7 half')] and completed == []


@pytest.mark.asyncio
async def test_a_cancelled_pipe_keeps_the_error_the_pipeline_already_recorded(monkeypatch):
    """A write the binder refused already failed the object with its own code; the close does not overwrite it."""
    from ai.modules.data.data_conn import RequestCancelled

    # The object already carries the binder's error from the refused write;
    # held here, since the pipe lets go of its object once it is released
    conn, conn_pipe = _make_text_conn(monkeypatch)
    entry = conn_pipe.entry
    entry.objectFailed = True
    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': 1})

    # The first error stands; the pipe is still released
    entry.completionCode.assert_not_called()
    conn_pipe.pipe.close.assert_called_once_with()


class _TwoPassClose:
    """
    The engine pipe's close and cancel as the engine runs them: a flush pass a cancel can still stop, then a close pass it cannot.

    ``cancel`` answers as the engine's does, ordered against the start of the
    close pass by one lock (the engine's one atomic word): accepted until the
    close pass begins, refused once it has. A cancel accepted by then fails the
    object as the close pass begins, before any close hook, and the close then
    raises the engine's Cancelled. ``flush_hook`` and ``close_hook`` stand for a
    node's work in each pass; the close pass ends with a node committing the
    object unless it failed, as a store does, recorded in ``commits``.
    """

    def __init__(self, entry, *, flush_hook=None, close_hook=None):
        """
        Start with the request neither cancelled nor closing.

        Args:
            entry: The object open on the pipe.
            flush_hook: A node's work in the flush pass, skipped for a request cancelled before it.
            close_hook: A node's work in the close pass, which always runs.
        """
        self.entry = entry
        self.flush_hook = flush_hook
        self.close_hook = close_hook
        self.commits = []
        self._lock = threading.Lock()
        self._cancelled = False
        self._closing = False

    def cancel(self):
        """Accept the cancel until the close pass begins; refuse it after, changing nothing."""
        # Decided under the lock the close pass's start takes, so every cancel lands wholly on one side
        with self._lock:
            if self._cancelled:
                return True
            if self._closing:
                return False
            self._cancelled = True
            return True

    def close(self):
        """Run the flush pass, then the close pass: the object is failed first when a cancel was accepted."""
        # The flush pass: a request cancelled before it flushes nothing
        if not self._cancelled and self.flush_hook is not None:
            self.flush_hook()

        # The close pass begins: from here a cancel is too late
        with self._lock:
            self._closing = True
            cancelled = self._cancelled

        # A cancel accepted before now fails the object before any close hook
        if cancelled and not self.entry.objectFailed:
            self.entry.completionCode(Ec.Cancelled, 'Pipeline request cancelled')

        # The close hooks always run; the last commits the object unless it failed
        if self.close_hook is not None:
            self.close_hook()
        self.commits.append(not self.entry.objectFailed)

        # The engine answers a cancelled request's close with its code
        if cancelled:
            raise _cancelled_code()


def _two_pass_close(conn_pipe, **hooks):
    """
    Put an engine with both passes behind a json pipe, its object failing when a completion code is set.

    Args:
        conn_pipe: The binding the test drives.
        **hooks: ``flush_hook`` and ``close_hook`` for ``_TwoPassClose``.

    Returns:
        The engine stand-in.
    """
    # Nothing held on the json lane: the object's fate is the engine's close
    conn_pipe.lane = 'json'
    entry = conn_pipe.entry
    entry.completionCode.side_effect = lambda *args: setattr(entry, 'objectFailed', True)

    # The pipe's cancel and close are the engine's
    engine = _TwoPassClose(entry, **hooks)
    conn_pipe.pipe.cancel.side_effect = engine.cancel
    conn_pipe.pipe.close.side_effect = engine.close
    return engine


@pytest.mark.asyncio
async def test_a_cancel_during_the_flush_pass_is_accepted_and_the_close_answers_cancelled(monkeypatch):
    """A node still finishing its output when the caller cancels: the object fails before any close hook, and the close answers TASK_CANCELLED."""
    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    # A node's flush runs until the test has tried to cancel
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    working, tried = threading.Event(), threading.Event()

    def flush_hook():
        """A node finishing its output, while the caller cancels."""
        working.set()
        assert tried.wait(10), 'the test never tried to cancel'

    engine = _two_pass_close(conn_pipe, flush_hook=flush_hook)
    await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})

    # The cancel arrives during the flush pass: the engine accepts it
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    assert await asyncio.to_thread(working.wait, 10)
    try:
        assert await conn._cancel({}, {'pipeId': 1}) == {'pipeId': 1, 'cancelled': True}
    finally:
        tried.set()

    # The object failed before the close hooks, so nothing committed it; the
    # close answers with the request's code, counted failed
    with pytest.raises(RequestCancelled) as err:
        await closing
    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert engine.commits == [False]
    assert failed == [len(b'{"k": 1}')] and completed == []
    assert 1 not in conn._closing


@pytest.mark.asyncio
async def test_a_cancel_once_the_close_pass_has_begun_is_refused_and_the_close_answers_its_result(monkeypatch):
    """Once the engine's close pass has begun the command is complete: the cancel is refused as too late, and the object completes."""
    # A node's close hook runs until the test has tried to cancel; the object
    # is held here, since the pipe lets go of it once it is released
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    entry = conn_pipe.entry
    working, tried = threading.Event(), threading.Event()

    def close_hook():
        """A node releasing what it holds, while the caller cancels."""
        working.set()
        assert tried.wait(10), 'the test never tried to cancel'

    engine = _two_pass_close(conn_pipe, close_hook=close_hook)
    await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})

    # The cancel arrives during the close pass: the engine refuses it
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    assert await asyncio.to_thread(working.wait, 10)
    try:
        with pytest.raises(ValueError, match='too late'):
            await conn._cancel({}, {'pipeId': 1})
    finally:
        tried.set()

    # Asked once, refused, nothing recorded or failed: the object committed,
    # and the close answers with its result, counted completed
    body = await closing
    conn_pipe.pipe.cancel.assert_called_once_with()
    assert not conn_pipe.cancelled
    entry.completionCode.assert_not_called()
    assert engine.commits == [True]
    assert body['objectId'] == 'obj-1' and 'error' not in body
    assert completed == [len(b'{"k": 1}')] and failed == []
    assert 1 not in conn._closing


@pytest.mark.asyncio
@pytest.mark.parametrize('cancelled_answer, logged', [(True, False), (False, True)])
async def test_a_cancelled_close_expects_the_engines_cancelled_answer_and_logs_any_other_error(
    monkeypatch, cancelled_answer, logged
):
    """The engine refuses a cancelled request's flush pass, so its close raises Cancelled: expected, not logged. A hook's own error is."""
    from ai.modules.data.data_conn import RequestCancelled

    # A cancelled request whose engine close raises the request's code, or a hook's own error
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    conn_pipe.pipe.close.side_effect = _cancelled_code() if cancelled_answer else RuntimeError('a hook blew up')
    await conn._cancel({}, {'pipeId': 1})

    # Either way the close answers cancelled; only the unexpected error is logged
    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': 1})
    messages = [str(call.args[0]) for call in conn.debug_message.call_args_list]
    assert any('Error closing the cancelled pipe' in message for message in messages) is logged


@pytest.mark.asyncio
async def test_a_cancel_while_the_last_node_takes_the_text_fails_the_object_before_it_closes(monkeypatch):
    """A cancel accepted while the text body is worked on, with no node boundary left to refuse at, still fails the object before any close hook."""
    import threading

    from rocketlib import Ec

    from ai.modules.data.data_conn import RequestCancelled

    # The text body's last node is working when the cancel lands: no node
    # boundary follows, so the binder refuses nothing and the write returns.
    # The order the text, the failure and the close happen in is recorded
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    working, flagged = threading.Event(), threading.Event()
    order = []

    def last_node(_text):
        """The last node takes the whole text; the cancel arrives while it works."""
        working.set()
        assert flagged.wait(10), 'cancel never reached the closing binding'
        order.append(('text',))

    conn_pipe.pipe.writeText.side_effect = last_node
    conn_pipe.pipe.cancel.side_effect = _accepts(flagged)
    conn_pipe.entry.completionCode.side_effect = lambda *args: order.append(('failed', args[0]))
    conn_pipe.pipe.close.side_effect = lambda: order.append(('close',))
    await conn._write({}, {'pipeId': 1, 'data': b'summarise this'})

    # The cancel is accepted while the text is being worked on
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    assert await asyncio.to_thread(working.wait, 10)
    assert await conn._cancel({}, {'pipeId': 1}) == {'pipeId': 1, 'cancelled': True}

    # The object is failed before any node's close hook runs, so none commits
    # it, and the close answers cancelled, counted failed
    with pytest.raises(RequestCancelled):
        await closing
    assert order == [('text',), ('failed', Ec.Cancelled), ('close',)]
    assert failed == [len(b'summarise this')] and completed == []


@pytest.mark.asyncio
async def test_a_cancel_accepted_while_the_text_flush_fails_still_fails_the_object_before_it_closes(monkeypatch):
    """A cancel lands after the flush checked for one, and the flush then raises an error the pipeline never recorded: the object is still failed first, and the close answers cancelled."""
    import threading

    from rocketlib import Ec

    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    # A body cut inside its last character, whose final decode waits until
    # the cancel is accepted: the cancel lands after _flush_text looked for
    # one, and the decode error is nothing the pipeline recorded
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    body = 'ok П'.encode('utf-8')[:-1]
    await conn._write({}, {'pipeId': 1, 'data': body})
    real_decoder = conn_pipe.text_decoder
    working, flagged = threading.Event(), threading.Event()

    class _DecoderThatWaitsForTheCancel:
        """The lane's decoder, its final decode held until the cancel is accepted."""

        def decode(self, data, final=False):
            """Wait for the cancel, then decode as the real decoder does (here: raise)."""
            working.set()
            assert flagged.wait(10), 'cancel never reached the closing binding'
            return real_decoder.decode(data, final=final)

    conn_pipe.text_decoder = _DecoderThatWaitsForTheCancel()
    conn_pipe.pipe.cancel.side_effect = _accepts(flagged)

    # The order the object is failed and closed in
    order = []
    conn_pipe.entry.completionCode.side_effect = lambda *args: order.append(('failed', args[0]))
    conn_pipe.pipe.close.side_effect = lambda: order.append(('close',))

    # The cancel is accepted while the flush works
    closing = asyncio.ensure_future(conn._close({}, {'pipeId': 1}))
    assert await asyncio.to_thread(working.wait, 10)
    assert await conn._cancel({}, {'pipeId': 1}) == {'pipeId': 1, 'cancelled': True}

    # The close answers as the accepted cancel did, the decode error kept as its cause
    with pytest.raises(RequestCancelled) as err:
        await closing
    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert isinstance(err.value.__cause__, UnicodeDecodeError)

    # Failed before the nodes close it, nothing reached a lane, counted failed
    assert order == [('failed', Ec.Cancelled), ('close',)]
    conn_pipe.pipe.writeText.assert_not_called()
    assert failed == [len(body)] and completed == []
    assert 1 not in conn._closing


@pytest.mark.asyncio
async def test_a_text_body_that_cannot_be_decoded_fails_the_object_before_the_pipe_goes_back(monkeypatch):
    """No cancel: the close answers the decode error, and the object putPipe closes is failed first, so no close hook commits it."""
    from rocketlib import Ec

    # A body cut inside its last character; the order the object is failed
    # and the pipe goes back (where its close hooks run) is recorded
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    order = []
    conn_pipe.entry.completionCode.side_effect = lambda *args: order.append(('failed', args[0]))
    conn._target.putPipe.side_effect = lambda pipe: order.append(('putPipe',))
    await conn._write({}, {'pipeId': 1, 'data': 'ok П'.encode('utf-8')[:-1]})

    # The caller gets the decode error itself
    with pytest.raises(UnicodeDecodeError):
        await conn._close({}, {'pipeId': 1})

    # The object was failed before putPipe closed it, and counted failed
    assert order == [('failed', Ec.Failed), ('putPipe',)]
    conn_pipe.pipe.writeText.assert_not_called()
    assert failed and completed == []


@pytest.mark.asyncio
async def test_a_text_close_that_fails_keeps_the_error_the_pipeline_recorded(monkeypatch):
    """A node's error on the text already failed the object: the close passes that error on and does not mark the object again."""
    # The binder recorded the node's error on the object before raising it;
    # held here, since the pipe lets go of its object once it is released
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.pipe.writeText.side_effect = RuntimeError('node blew up')
    entry = conn_pipe.entry
    entry.objectFailed = True
    await conn._write({}, {'pipeId': 1, 'data': b'x'})

    with pytest.raises(RuntimeError, match='node blew up'):
        await conn._close({}, {'pipeId': 1})

    # The first error stands, and the pipe still goes back
    entry.completionCode.assert_not_called()
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)


@pytest.mark.asyncio
async def test_a_write_after_a_cancel_is_refused_on_the_text_lane_too(monkeypatch):
    """A cancelled request takes no more data. A text write never reaches the binder, so the frame refuses it itself."""
    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    await conn._write({}, {'pipeId': 1, 'data': b'first'})
    await conn._cancel({}, {'pipeId': 1})

    with pytest.raises(RequestCancelled) as err:
        await conn._write({}, {'pipeId': 1, 'data': b'second'})
    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert not conn_pipe.has_failed, 'refused before dispatch: the refusal does not fail the pipe'

    # The close that follows releases the pipe and answers as the request did
    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': 1})
    conn_pipe.pipe.writeText.assert_not_called()


@pytest.mark.asyncio
async def test_a_text_body_is_written_bound_to_its_request_tree(monkeypatch):
    """The held text runs the pipeline at the close: its metrics land in the request tree's bucket (plan 8.1)."""
    from ai.modules.data import data_conn as data_conn_mod

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn._cleanup_pipe = MagicMock()
    conn_pipe.trace_id = 7
    bound = [None]
    fake_metrics = MagicMock()

    def begin_step(trace_id):
        previous, bound[0] = bound[0], trace_id
        return previous

    def end_step(previous):
        bound[0] = previous

    # A request step binds its tree and marks its thread (R389), then restores both
    fake_metrics._begin_step = begin_step
    fake_metrics._end_step = end_step
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
    # The step's CPU is booked through rocketlib's meter: none here, so no tree is left in the process's metrics
    from rocketlib import process

    monkeypatch.setattr(process, '_meter', process._NoMeter())
    seen = []
    conn_pipe.pipe.writeText.side_effect = lambda _text: seen.append(bound[0])

    await conn._write({}, {'pipeId': 1, 'data': b'count me'})
    await conn._close({}, {'pipeId': 1})

    assert seen == [7], 'the text was written while the thread was bound to tree 7'
    assert bound[0] is None, 'the previous binding is restored'


@pytest.mark.asyncio
async def test_a_cancelled_json_write_keeps_the_cancelled_code(monkeypatch):
    """The json lane converts only its parse to ValueError: the binder's Cancelled from the write keeps its code."""
    from rocketlib import Ec

    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'
    refused = Exception('Cancelled: Pipeline request cancelled')
    refused.code = int(Ec.Cancelled)
    conn_pipe.pipe.writeJson.side_effect = refused

    with pytest.raises(RequestCancelled):
        await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})
    # A parse failure is still the lane's ValueError
    conn_pipe.has_failed = False
    with pytest.raises(ValueError):
        await conn._write({}, {'pipeId': 1, 'data': b'not json'})


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [b'5', b'2.5', b'"text"', b'true', b'null'])
async def test_the_json_lane_refuses_a_top_level_value_that_is_not_an_object_or_an_array(monkeypatch, body):
    """A bare number, string, boolean or null is the lane's ValueError, like a body that does not parse.

    The engine's IJson is left real: a scalar that reached it would raise a binding TypeError that names no lane.
    """
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'

    with pytest.raises(ValueError, match='json lane takes a JSON object or an array'):
        await conn._write({}, {'pipeId': 1, 'data': body})

    # Nothing reached the pipeline, and the request is failed as a bad body is
    conn_pipe.pipe.writeJson.assert_not_called()
    assert conn_pipe.has_failed


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [b'{"orderCode": 12345678901234567890123}', b'[-9223372036854775809]'])
async def test_the_json_lane_refuses_a_whole_number_a_double_would_change(monkeypatch, body):
    """Past 64 bits IJson keeps only a double that is the number itself; another would come back as a different number."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'

    with pytest.raises(OverflowError, match='send it as a string'):
        await conn._write({}, {'pipeId': 1, 'data': body})

    conn_pipe.pipe.writeJson.assert_not_called()
    assert conn_pipe.has_failed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'body, value',
    [
        (b'{"k": 1}', {'k': 1}),
        (b'[]', []),
        (b'[["a", 1], ["a", 2]]', [['a', 1], ['a', 2]]),
        (b'[{"a": 1}, {"a": 2}]', [{'a': 1}, {'a': 2}]),
    ],
)
async def test_the_json_lane_writes_an_object_or_an_array_as_it_parsed(monkeypatch, body, value):
    """An object and an array, empty or holding pairs or objects, are handed to the engine wrapper unchanged."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'json'

    # The wrapper is recorded rather than built: what the lane hands it is the question here, and the
    # engine's own tests cover what IJson makes of an array
    wrapped = []
    monkeypatch.setattr(data_conn, 'IJson', lambda parsed: wrapped.append(parsed) or ('IJson', parsed))

    await conn._write({}, {'pipeId': 1, 'data': body})

    assert wrapped == [value]
    assert type(wrapped[0]) is type(value)
    conn_pipe.pipe.writeJson.assert_called_once_with(('IJson', value))
    assert not conn_pipe.has_failed


@pytest.mark.asyncio
async def test_close_still_closes_the_pipe_when_end_is_refused(monkeypatch):
    """After a cancel the END lane write is refused; pipe.close() must still run so the slot is released."""
    from rocketlib import Ec

    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.lane = 'audio'
    refused = Exception('Cancelled: Pipeline request cancelled')
    refused.code = int(Ec.Cancelled)
    conn_pipe.pipe.writeAudio.side_effect = refused

    body = await conn._close({}, {'pipeId': 1})

    conn_pipe.pipe.close.assert_called_once_with()
    assert conn_pipe.has_failed
    assert body['objectId'] == 'obj-1'
    assert 1 not in conn._pipe_map


@pytest.mark.asyncio
async def test_close_raises_when_pipe_close_fails_during_engine_stop(monkeypatch):
    """If the engine stops and tears down the pipe during close without failing the entry, _close must fail instead of returning a bare dict."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    monkeypatch.setattr(data_conn, 'isCancelled', lambda: True)
    conn_pipe.pipe.close.side_effect = RuntimeError('pipe: this instance belongs to a call that has finished')

    with pytest.raises(RuntimeError, match='The task stopped while closing the pipe'):
        await conn._close({}, {'pipeId': 1})

    assert conn_pipe.has_failed
    assert not conn_pipe.is_open
    assert failed == [0] and completed == []
    assert 1 not in conn._closing


@pytest.mark.asyncio
async def test_close_raises_request_cancelled_when_close_sync_raises_before_cancel_flag_visible(monkeypatch):
    """If _close_sync raises during stop before seeing conn_pipe.cancelled, _close still resolves to RequestCancelled on the event loop."""
    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    monkeypatch.setattr(data_conn, 'isCancelled', lambda: True)
    conn_pipe.pipe.close.side_effect = RuntimeError('pipe: this instance belongs to a call that has finished')

    async def _run_then_mark_cancelled(func, *args, **kwargs):
        try:
            return func(*args, **kwargs)
        except RuntimeError:
            conn_pipe.cancelled = True
            raise

    monkeypatch.setattr(data_conn.asyncio, 'to_thread', _run_then_mark_cancelled)

    with pytest.raises(RequestCancelled, match='Pipe 1: the request was cancelled') as exc_info:
        await conn._close({}, {'pipeId': 1})

    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert conn_pipe.has_failed
    assert not conn_pipe.is_open
    assert failed == [0] and completed == []
    assert 1 not in conn._closing


@pytest.mark.asyncio
async def test_a_cancelled_pipe_refuses_a_tool_dispatch_before_any_candidate_runs(monkeypatch):
    """Tool functions are invoked directly, without the binder: the dispatch reads the record's flag itself."""
    from ai.modules.data.data_conn import DataConnPipe, RequestCancelled

    conn = _make_conn()
    pipe = MagicMock(pipeId=1, traceId=11)
    pipe.pipeType.id = 'tool_1'
    pipe.next = None
    pipe.pyInstance.invoke = MagicMock(side_effect=AssertionError('a cancelled request must not run a tool'))
    conn._emit_tool_trace = lambda *a, **k: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    conn._pipe_map = {1: DataConnPipe(pipe_id=1, pipe=pipe, is_open=True, cancelled=True)}

    with pytest.raises(RequestCancelled):
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, 'pipeId': 1, '_caller': {'userId': 'u1'}},
        )
    pipe.pyInstance.invoke.assert_not_called()


# ---------------------------------------------------------------------------
# _exec_request — a request step's own CPU, booked to its tree
# ---------------------------------------------------------------------------


def _busy(seconds):
    """Burn CPU on the calling thread for about ``seconds`` of its own CPU time."""
    import time

    until = time.thread_time() + seconds
    while time.thread_time() < until:
        pass


@pytest.fixture
def fresh_metrics(monkeypatch):
    """A fresh MetricsManager in place of data_conn's singleton, and of the one rocketlib's meter books a step's CPU to."""
    from rocketlib import process

    import ai.web.metrics as web_metrics
    from ai.web.metrics.metrics import MetricsManager

    manager = MetricsManager()
    monkeypatch.setattr(data_conn, '_metrics', manager)
    monkeypatch.setattr(web_metrics, '_metrics', manager)
    monkeypatch.setattr(process, '_meter', web_metrics._MetricsProcessMeter())
    return manager


@pytest.mark.full
def test_exec_request_books_the_steps_cpu_and_not_its_waiting(fresh_metrics):
    """A step that waits books (almost) nothing; a step that computes books its CPU; the binding is restored."""
    import time

    fresh_metrics._set_current_trace(3)
    DataConn._exec_request(5, lambda: time.sleep(0.3))
    DataConn._exec_request(6, lambda: _busy(0.3))

    assert fresh_metrics.current_trace() == 3, 'the thread is bound to its previous tree again'
    fresh_metrics._set_current_trace(None)
    traces = fresh_metrics._take_snapshot()['traces']
    # A step whose thread used no CPU tick (Windows counts in 15.6 ms ticks) books nothing at all
    assert traces.get('5', {}).get('timers', {}).get('cpu_thread', 0.0) < 50.0
    assert traces['6']['timers']['cpu_thread'] >= 250.0


def test_exec_request_books_even_when_the_step_raises(fresh_metrics):
    """A step that fails still books the CPU it used."""

    def fail():
        _busy(0.1)
        raise RuntimeError('the step failed')

    with pytest.raises(RuntimeError):
        DataConn._exec_request(8, fail)
    assert fresh_metrics._take_snapshot()['traces']['8']['timers']['cpu_thread'] >= 50.0


@pytest.mark.full
def test_exec_request_leaves_out_the_engine_work_it_ran(fresh_metrics):
    """A node global built inside the step (engine work) is not the step's CPU; engine work before it neither."""
    from rocketlib import process

    with process._engine_work():  # run on this pool thread before the step, outside any
        _busy(0.2)

    def step():
        _busy(0.1)
        with process._engine_work():  # beginGlobal, as rocketlib runs it
            assert fresh_metrics.current_trace() is None
            _busy(0.3)

    DataConn._exec_request(9, step)

    cpu = fresh_metrics._take_snapshot()['traces']['9']['timers']['cpu_thread']
    assert 50.0 <= cpu < 250.0


@pytest.mark.parametrize('reader', ['another thread', 'frame edges only'])
def test_a_long_step_weighs_in_each_snapshot_not_only_after_it_ends(fresh_metrics, monkeypatch, reader):
    """Shared-engine split: a step still running carries the CPU it used so far in every snapshot.

    Before, the step booked its CPU once, at its end: every snapshot while it
    ran showed it at 0, and a report split the window as if it had done no
    work (its CPU went to the callers whose short steps had ended). A thread
    whose CPU no other thread can read still books all of it, at its end.
    """
    from ai.web.metrics.cpu import EngineCpuReader

    if reader == 'frame edges only':
        monkeypatch.setattr(data_conn._THREADS, '_clock', lambda: None)  # the worker below gets no reader
    elif not another_thread_reads_cpu():
        pytest.skip('no reader of another thread here')
    fresh_metrics._set_engine_reader(EngineCpuReader())

    def start(work):
        worker = threading.Thread(target=DataConn._exec_request, args=(12, work))
        worker.start()
        return worker.join

    def read():
        trace = fresh_metrics._take_snapshot()['traces'].get('12', {})
        return trace.get('timers', {}).get('cpu_thread', 0.0)

    running, final, own = run_long_step(start, read)
    if reader == 'another thread':
        assert running >= 250.0, 'the snapshot taken while the step ran carried what it used so far'
    else:
        assert running == 0.0, 'no snapshot reads a thread whose CPU only that thread can read'
    assert_booked_once(final, own)


def _tool_conn(events, invoke):
    """A conn whose one-node chain runs ``invoke``, recording the trace, the putPipe and the hold in ``events``."""
    conn = _make_conn()
    pipe = MagicMock(pipeId=2, traceId=21)
    pipe.pipeType.id = 'tool_1'
    pipe.next = None
    pipe.pyInstance.invoke = invoke
    target = MagicMock()
    target.getPipe.return_value = pipe
    target.putPipe.side_effect = lambda p: events.append('put')
    conn._server._target = target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._emit_tool_trace = lambda op, *a, **k: events.append(op)
    conn._record_hold = lambda started, bytes_in, trace_id=None: events.append(('hold', trace_id))
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    return conn, pipe


@pytest.mark.asyncio
async def test_a_borrowed_tool_call_books_its_cpu_to_the_borrowed_tree(fresh_metrics):
    """The call runs through _exec_request on the borrowed pipe's tree; END comes before the pipe is put back."""
    events = []

    def invoke(param):
        _busy(0.2)
        param.output = 'done'

    conn, _ = _tool_conn(events, invoke)
    body = await conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
    )

    assert body == {'result': 'done', 'traceId': 21}
    assert fresh_metrics._take_snapshot()['traces']['21']['timers']['cpu_thread'] >= 150.0
    assert events == ['BEGIN', 'ENTER', 'LEAVE', 'END', 'put', ('hold', 21)]


@pytest.mark.asyncio
async def test_a_borrowed_pipe_is_put_back_and_its_hold_booked_when_the_tool_raises(fresh_metrics):
    """A tool that fails still ends its document, returns the borrowed pipe and books its hold."""
    events = []

    def invoke(param):
        raise ValueError('the tool failed')

    conn, _ = _tool_conn(events, invoke)
    with pytest.raises(ValueError):
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
        )
    assert events == ['BEGIN', 'ENTER', 'END', 'put', ('hold', 21)]


@pytest.mark.asyncio
async def test_a_tool_call_on_an_open_pipe_books_its_cpu_to_that_request(fresh_metrics):
    """On the caller's open pipe nothing is borrowed: the call is one more step of that request."""
    events = []

    def invoke(param):
        _busy(0.2)
        param.output = 'done'

    conn, pipe = _tool_conn(events, invoke)
    conn._pipe_map = {2: DataConnPipe(pipe_id=2, pipe=pipe, is_open=True)}
    body = await conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, 'pipeId': 2, '_caller': {'userId': 'u1'}},
    )

    assert body == {'result': 'done', 'traceId': 21}
    assert fresh_metrics._take_snapshot()['traces']['21']['timers']['cpu_thread'] >= 150.0
    assert events == ['BEGIN', 'ENTER', 'LEAVE', 'END']  # nothing borrowed: no put, no hold
    conn._server._target.getPipe.assert_not_called()


# ---------------------------------------------------------------------------
# putPipe — the close hooks and endInstance it runs are the request's work
# ---------------------------------------------------------------------------


def test_a_put_back_books_its_work_to_the_request_before_the_hold(fresh_metrics, monkeypatch):
    """The idle reap and the disconnect go through _cleanup_pipe: putPipe runs as the request's step, then the hold."""
    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    events = []
    conn = _make_conn()

    def put_pipe(pipe):
        # The nodes' close hooks and endInstance, as the engine runs them
        events.append(('put', fresh_metrics.current_trace()))
        _busy(0.2)

    conn._target.putPipe.side_effect = put_pipe
    conn._record_hold = lambda started, bytes_in, trace_id=None: events.append(
        ('hold', trace_id, fresh_metrics.current_trace(), fresh_metrics._trace_timer(trace_id, 'cpu_thread'))
    )

    conn._cleanup_pipe(DataConnPipe(pipe_id=4, pipe=MagicMock(), trace_id=7, hold_started=1.0, has_failed=True))

    # Bound to the request while the pipe went back; the hold came after, unbound,
    # and found the put-back's CPU already in the tree it closes
    assert events[0] == ('put', 7)
    assert events[1][:3] == ('hold', 7, None)
    assert events[1][3] >= 150.0


@pytest.mark.asyncio
async def test_the_close_hooks_of_a_close_that_failed_are_booked_to_the_request(fresh_metrics, monkeypatch):
    """A text body cut inside a character fails the close before its hand-off; putPipe closes the object as the request's step."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    conn_pipe.trace_id = 7
    conn_pipe.hold_started = 1.0
    at_put = []
    at_hold = []

    def put_pipe(pipe):
        # The object is still open: its close pass, and every node's close hook, run here
        at_put.append(fresh_metrics._trace_timer(7, 'cpu_thread'))
        _busy(0.2)

    conn._target.putPipe.side_effect = put_pipe
    conn._record_hold = lambda started, bytes_in, trace_id=None: at_hold.append(
        fresh_metrics._trace_timer(trace_id, 'cpu_thread')
    )
    await conn._write({}, {'pipeId': 1, 'data': 'ok П'.encode('utf-8')[:-1]})

    with pytest.raises(UnicodeDecodeError):
        await conn._close({}, {'pipeId': 1})

    # The hold closes a tree that already holds what the close hooks used
    assert at_hold[0] - at_put[0] >= 150.0


@pytest.mark.asyncio
async def test_a_borrowed_pipes_put_back_is_booked_to_its_tree_before_the_hold(fresh_metrics):
    """The borrowed binding ends on every node in putPipe (endInstance): the call's work, booked to its tree before the hold."""
    events = []

    def invoke(param):
        param.output = 'done'

    conn, _ = _tool_conn(events, invoke)

    def put_pipe(pipe):
        events.append(('put', fresh_metrics.current_trace()))
        _busy(0.2)

    conn._server._target.putPipe.side_effect = put_pipe
    conn._record_hold = lambda started, bytes_in, trace_id=None: events.append(
        ('hold', trace_id, fresh_metrics._trace_timer(trace_id, 'cpu_thread'))
    )
    await conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
    )

    # END, then the put-back bound to the borrowed tree, then the hold with its CPU in
    assert events[:5] == ['BEGIN', 'ENTER', 'LEAVE', 'END', ('put', 21)]
    assert events[5][:2] == ('hold', 21)
    assert events[5][2] >= 150.0


def test_a_put_back_that_fails_still_ends_the_request(monkeypatch):
    """A node's endInstance raising inside putPipe: the hold is still booked, so the request's tree closes."""
    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    holds = []
    conn = _make_conn()
    conn._target.putPipe.side_effect = RuntimeError('endInstance failed')
    conn._record_hold = lambda started, bytes_in, trace_id=None: holds.append((started, bytes_in, trace_id))

    conn._cleanup_pipe(DataConnPipe(pipe_id=4, pipe=MagicMock(), trace_id=7, hold_started=1.0, written=12))

    # The request ended, and the put-back's error was logged, not raised
    assert holds == [(1.0, 12, 7)]
    assert any('endInstance failed' in str(call.args) for call in conn.debug_message.call_args_list)


@pytest.mark.parametrize('failed', [True, False])
def test_a_count_the_monitor_refuses_never_keeps_the_pipe_from_going_back(monkeypatch, failed):
    """Only the put-back ends the pipe's request (a transaction on it too), so it runs whatever the report did."""

    def refuse(size):
        raise TypeError('size out of range')

    monkeypatch.setattr(data_conn, 'monitorCompleted', refuse)
    monkeypatch.setattr(data_conn, 'monitorFailed', refuse)
    conn = _make_conn()
    pipe = MagicMock()

    conn._cleanup_pipe(DataConnPipe(pipe_id=4, pipe=pipe, has_failed=failed, hold_started=1.0, size=2**40))

    conn._target.putPipe.assert_called_once_with(pipe)
    assert any('size out of range' in str(call.args) for call in conn.debug_message.call_args_list)


@pytest.mark.asyncio
async def test_a_borrowed_pipe_whose_put_back_fails_still_ends_the_request(fresh_metrics):
    """A node's endInstance raising inside putPipe: the hold is still booked, then the error reaches the caller."""
    events = []

    def invoke(param):
        param.output = 'done'

    def put_pipe(pipe):
        events.append('put')
        raise RuntimeError('endInstance failed')

    conn, _ = _tool_conn(events, invoke)
    conn._server._target.putPipe.side_effect = put_pipe

    with pytest.raises(RuntimeError, match='endInstance failed'):
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
        )
    assert events == ['BEGIN', 'ENTER', 'LEAVE', 'END', 'put', ('hold', 21)]


@pytest.mark.asyncio
async def test_a_failed_open_books_its_cpu_to_the_tree_before_the_hold_closes_it(fresh_metrics, monkeypatch):
    """A node refusing the object at open: the step's CPU is in the tree when the hold closes it, not booked after."""
    conn = _make_conn()
    pipe = MagicMock(pipeId=7, traceId=3)

    def refuse(entry):
        _busy(0.2)
        raise RuntimeError('the object was refused')

    pipe.open.side_effect = refuse
    target = MagicMock()
    target.getPipe.return_value = pipe
    conn._server._target = target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._thread_count = 2
    conn._pipe_map = {}
    conn._pipe_timeout = 60
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._determine_lane = lambda mime, p: 'raw'
    conn._warn_on_unconsumed_lane = lambda *a: None
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: MagicMock(hasSize=False))
    holds = []
    conn._record_hold = lambda started, bytes_in, trace_id=None: holds.append(
        (trace_id, fresh_metrics._trace_timer(trace_id, 'cpu_thread'))
    )

    with pytest.raises(RuntimeError, match='the object was refused'):
        await conn._open(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            {'object': {'name': 'x'}, 'mimeType': 'application/octet-stream', '_caller': {'userId': 'u1'}},
        )

    # The pipe went back, and the hold that closes its tree found the open's CPU already there
    target.putPipe.assert_called_once_with(pipe)
    assert len(holds) == 1 and holds[0][0] == 3
    assert holds[0][1] >= 150.0


@pytest.mark.asyncio
async def test_an_open_cancelled_by_node_code_still_returns_the_pipe_and_books_its_hold(fresh_metrics, monkeypatch):
    """A cancellation (a BaseException, not an Exception) raised at open: the pipe still goes back and its hold
    is booked, so the request's held-pipe count comes back down (R106) instead of staying up for good.
    """
    busy, pipes = _busy_counter()
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', pipes)
    conn = _make_conn()
    pipe = MagicMock(pipeId=7, traceId=3)
    pipe.open.side_effect = asyncio.CancelledError()
    target = MagicMock()
    target.getPipe.return_value = pipe
    conn._server._target = target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._thread_count = 2
    conn._pipe_map = {}
    conn._pipe_timeout = 60
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._determine_lane = lambda mime, p: 'raw'
    conn._warn_on_unconsumed_lane = lambda *a: None
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: MagicMock(hasSize=False))
    holds = []
    conn._record_hold = lambda started, bytes_in, trace_id=None: (holds.append(trace_id), pipes.returned())

    with pytest.raises(asyncio.CancelledError):
        await conn._open(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            {'object': {'name': 'x'}, 'mimeType': 'application/octet-stream', '_caller': {'userId': 'u1'}},
        )

    target.putPipe.assert_called_once_with(pipe)
    assert holds == [3]
    busy['ms'] += 10.0
    assert pipes.unheld_busy_ms() == pytest.approx(10.0)  # released: nothing is held


def test_record_hold_closes_the_tree_even_when_its_pool_items_fail_to_go_back(fresh_metrics, monkeypatch):
    """_HELD.request_ended raising (a pool item that will not close) still leaves the request's tree closed."""
    import time

    held = MagicMock()
    held.request_ended.side_effect = RuntimeError('the pool item would not close')
    monkeypatch.setattr(data_conn, '_HELD', held)
    monkeypatch.setattr(data_conn, '_monitor', lambda: None)

    with pytest.raises(RuntimeError, match='would not close'):
        DataConn._record_hold(time.perf_counter() - 0.05, 0, 7)

    held.request_ended.assert_called_once_with(7)
    tree = fresh_metrics._take_snapshot()['traces']['7']
    assert tree['closed'] is True
    assert tree['timers']['hold_time'] >= 50.0


class _OneRequestMeter:
    """rocketlib's process meter with one request current (or none): what a pool's get charges an item to."""

    def __init__(self, request):
        self.request = request

    def current_request(self):
        return self.request

    def add_time_to(self, request, timers):
        pass

    def hold(self, request):
        pass

    def release(self, request):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize('exit', ['idle_reap', 'disconnect'])
async def test_a_pool_item_still_out_goes_back_when_its_pipe_is_reaped_or_its_connection_drops(
    fresh_metrics, monkeypatch, exit
):
    """N4: a request that never gave its pool item back: the reaper or the disconnect ends the request, and the item returns."""
    from rocketlib import process

    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    reports = []
    monkeypatch.setattr(data_conn, '_monitor', lambda: reports.append(fresh_metrics._take_snapshot()))

    # Request 7 took a pool item and never put it back
    scope = process.PoolScope(shared=False)
    with process._defining_pools():  # as the node's beginGlobal defines it
        scope.define_pool('worker', create=SimpleNamespace, max_items=1)
    monkeypatch.setattr(process, '_meter', _OneRequestMeter(7))
    item = scope.get('worker')
    monkeypatch.setattr(process, '_meter', _OneRequestMeter(None))
    with pytest.raises(TimeoutError):
        scope.get('worker', timeout=0.05)  # the pool's one item is out

    # Its pipe: open, idle past the timeout, nothing running on it
    conn = _make_conn()
    pipe = MagicMock(pipeId=1, traceId=7)
    conn._pipe_map = {
        1: DataConnPipe(pipe_id=1, pipe=pipe, is_open=True, trace_id=7, hold_started=0.0, last_activity_time=0.0)
    }
    conn._pipe_sem = asyncio.Semaphore(1)
    conn._pipe_timeout = 1
    conn._shutdown_event = asyncio.Event()
    conn._monitor_task = None
    if exit == 'idle_reap':
        monkeypatch.setattr(data_conn, 'CONST_DATA_SHUTDOWN_TIMEOUT', 0.01)
        monitor = asyncio.ensure_future(conn._monitor_pipes())
        for _ in range(500):
            if not conn._pipe_map:
                break
            await asyncio.sleep(0.01)
        conn._shutdown_event.set()
        await monitor
    else:
        await conn.disconnect()

    # The pipe went back, the request ended, and with it the item it held
    assert conn._pipe_map == {}
    conn._server._target.putPipe.assert_called_once_with(pipe)
    assert any(report['traces'].get('7', {}).get('closed') for report in reports)
    assert scope.get('worker', timeout=1) is item


def _busy_counter():
    """The engine's busy counter, moved by hand, and a record of the requests' pipes read against it."""
    from ai.web.metrics.cpu import RequestPipes

    busy = {'ms': 0.0}
    return busy, RequestPipes(busy=lambda: busy['ms'])


@pytest.mark.asyncio
async def test_a_borrowed_pipe_is_held_for_its_request_from_before_get_pipe_to_its_hold(fresh_metrics, monkeypatch):
    """R106: every ms the engine counts busy for a request's pipe, getPipe and putPipe included, falls while the request holds it."""
    monkeypatch.setattr(data_conn, '_monitor', lambda: None)
    busy, pipes = _busy_counter()
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', pipes)
    pipes.taking()
    pipes.returned()  # an earlier request left the engine holding no request pipe

    def invoke(param):
        param.output = 'done'

    def get_pipe(level, caller=None):
        busy['ms'] += 50.0  # the engine counts the pipe out as it hands it over
        return pipe

    def put_pipe(p):
        busy['ms'] += 30.0  # and until it has it back

    conn, pipe = _tool_conn([], invoke)
    conn._record_hold = DataConn._record_hold
    conn._server._target.getPipe.side_effect = get_pipe
    conn._server._target.putPipe.side_effect = put_pipe

    await conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
    )

    assert pipes.unheld_busy_ms() == 0.0
    busy['ms'] += 20.0  # after its hold the request holds nothing: busy CPU now is a pipe nobody holds
    assert pipes.unheld_busy_ms() == pytest.approx(20.0)


@pytest.mark.asyncio
async def test_a_get_pipe_that_fails_leaves_no_request_pipe_held(fresh_metrics, monkeypatch):
    busy, pipes = _busy_counter()
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', pipes)
    conn, _ = _tool_conn([], lambda param: None)
    conn._server._target.getPipe.side_effect = RuntimeError('out of credit')

    with pytest.raises(RuntimeError, match='out of credit'):
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
        )
    busy['ms'] += 10.0
    assert pipes.unheld_busy_ms() == pytest.approx(10.0)  # let go: nothing is held


class _UnreadablePipe:
    """A borrowed pipe whose traceId cannot be read (the attribute read raises)."""

    pipeId = 2
    next = None

    @property
    def traceId(self):
        raise RuntimeError('traceId not readable')


@pytest.mark.asyncio
async def test_a_borrowed_pipe_goes_back_and_its_hold_is_booked_when_reading_it_raises(fresh_metrics, monkeypatch):
    """Between getPipe and the call, reading the traceId can raise: the pipe is taken, so it still
    goes back, its hold is booked and the request's held-pipe count is released.

    The caller is no longer stamped here - it is named to getPipe and the engine
    sets it as it hands the pipe out - so a failing stamp is no longer a way in
    between the two.
    """
    busy, pipes = _busy_counter()
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', pipes)
    events = []
    conn, _ = _tool_conn(events, lambda param: None)
    pipe = _UnreadablePipe()
    conn._server._target.getPipe.return_value = pipe
    conn._server._target.getPipe.side_effect = None
    conn._record_hold = lambda started, bytes_in, trace_id=None: (events.append(('hold', trace_id)), pipes.returned())

    with pytest.raises(RuntimeError, match='not readable'):
        await conn._tool(
            {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1'}},
        )

    assert 'put' in events
    assert [e for e in events if isinstance(e, tuple) and e[0] == 'hold'] == [('hold', None)]
    busy['ms'] += 10.0
    assert pipes.unheld_busy_ms() == pytest.approx(10.0)  # released: nothing is held


# ---------------------------------------------------------------------------
# release — the server ends a global key's IGlobals on every node
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_release_ends_the_keys_iglobals_off_the_event_loop(monkeypatch):
    """The engine call gets the control and an empty key, on a worker thread; no pipe, no slot, no target is touched."""
    import threading

    calls = []
    monkeypatch.setattr(
        data_conn, 'releaseGlobals', lambda key, global_key: calls.append((key, global_key, threading.get_ident()))
    )
    conn = _make_conn()
    conn._pipe_map = {}
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)

    body = await conn.on_rrext_process(
        {'command': 'rrext_process', 'arguments': {'subcommand': 'release', 'controlId': '=control/' + 'c' * 32}}
    )

    assert body == {'controlId': '=control/' + 'c' * 32, 'released': True}
    # Two positional arguments, not one: the stub takes exactly what the
    # engine binding takes, so a change to the call's shape fails here
    assert [(key, global_key) for key, global_key, _ in calls] == [('=control/' + 'c' * 32, '')]
    assert calls[0][2] != threading.get_ident(), 'the engine call runs off the event loop'
    assert conn._pipe_map == {}
    conn._server._target.getPipe.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('sent', 'forwarded'),
    [
        ('=config/' + 'a' * 32, '=config/' + 'a' * 32),  # the server named the retired configuration
        (None, ''),  # a release that names none means every slot of the control
        ('', ''),  # and so does an empty one
        (['=config/x'], ''),  # anything that is not a string is absent, never a refusal
    ],
)
async def test_release_forwards_the_global_key_the_server_sent(monkeypatch, sent, forwarded):
    """The key the server retires rides through to the engine; a release must not fail over a key it did not need."""
    calls = []
    monkeypatch.setattr(data_conn, 'releaseGlobals', lambda key, global_key: calls.append((key, global_key)))
    conn = _make_conn()
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)

    arguments = {'subcommand': 'release', 'controlId': '=control/' + 'c' * 32}
    if sent is not None:
        arguments['globalKey'] = sent

    body = await conn.on_rrext_process({'command': 'rrext_process', 'arguments': arguments})

    # The body is the same either way: the key belongs in the log line, not
    # in an answer no caller reads
    assert body == {'controlId': '=control/' + 'c' * 32, 'released': True}
    assert calls == [('=control/' + 'c' * 32, forwarded)]


@pytest.mark.asyncio
@pytest.mark.parametrize('arguments', [{}, {'controlId': ''}, {'controlId': None}, {'controlId': ['c']}])
async def test_release_without_a_control_is_refused_and_ends_nothing(monkeypatch, arguments):
    """No control, an empty one or one that is not a string: refused before the engine is called."""
    calls = []
    monkeypatch.setattr(data_conn, 'releaseGlobals', lambda key, global_key: calls.append((key, global_key)))
    conn = _make_conn()

    with pytest.raises(ValueError, match='No controlId'):
        await conn._release({}, arguments)
    assert calls == []


def test_a_closed_pipe_books_its_hold_after_its_put_back(monkeypatch):
    """The close's cleanup: putPipe, which ends the binding's slot, first, and the billing booking after it."""
    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    events = []
    conn = _make_conn()
    conn._target.putPipe.side_effect = lambda pipe: events.append('put')
    conn._record_hold = lambda started, bytes_in, trace_id=None: events.append('hold')

    conn._cleanup_pipe(
        DataConnPipe(pipe_id=4, pipe=MagicMock(), trace_id=7, hold_started=1.0, caller={'controlId': 'c'})
    )

    assert events == ['put', 'hold']


def test_a_tool_label_outside_the_trace_set_still_traces_with_its_own_text_in_the_payload():
    """A tool named with a space or a non-ASCII letter keeps its BEGIN / END lines: the component is mapped, the name rides the payload (R299)."""
    sent = []
    pipe = SimpleNamespace(emitTrace=lambda op, component, trace: sent.append((op, component, trace)))
    conn = DataConn.__new__(DataConn)

    conn._emit_tool_trace('BEGIN', pipe, 'db_1.two words café*()', {})
    conn._emit_tool_trace('ENTER', pipe, 'db_1', {'lane': 'tool'})

    assert sent == [
        ('BEGIN', 'db_1.two_words_caf__()', {'name': 'db_1.two words café*()'}),
        ('ENTER', 'db_1', {'lane': 'tool'}),
    ]


def _traced_tool_call(trace_level, invoke):
    """
    Run one tool call through ``_tool_exec`` on a pipe bound at ``trace_level``, recording its trace lines.

    Args:
        trace_level: The binding's trace level, as the engine's ``pipe.traceLevel`` reads it.
        invoke: The node's ``invoke``; it may set ``param.output`` or raise.

    Returns:
        The ``(op, component, trace)`` lines the call emitted.
    """
    sent = []
    pipe = MagicMock(pipeId=2, traceId=21, traceLevel=trace_level)
    pipe.pipeType.id = 'tool_1'
    pipe.next = None
    pipe.pyInstance.invoke = invoke
    pipe.emitTrace = lambda op, component, trace: sent.append((op, component, trace))
    conn = DataConn.__new__(DataConn)
    call = data_conn.ToolCall(name='ask', node_id='tool_1', input={'apiKey': 'sk-secret'}, label='tool_1.ask()')
    try:
        conn._tool_exec(pipe, call, None)
    except APERR:
        pass
    return sent


def _tool_payloads(sent):
    """Every tool input and output the trace lines carry, in order."""
    found = []
    for _op, _component, trace in sent:
        data = trace.get('data') or {}
        found.extend(data[key] for key in ('input', 'output') if key in data)
    return found


@pytest.mark.parametrize('trace_level', ['metadata', 'summary'])
def test_a_tool_calls_input_and_output_stay_out_of_a_trace_below_full(trace_level):
    """Metadata and summary record which tool ran, on which node, how it ended and how long it took: never its data."""

    def invoke(param):
        param.output = {'rows': ['private']}

    sent = _traced_tool_call(trace_level, invoke)

    assert [op for op, _c, _t in sent] == ['BEGIN', 'ENTER', 'LEAVE', 'END']
    assert _tool_payloads(sent) == []
    enter, leave = sent[1][2], sent[2][2]
    assert enter['data'] == {'tool': 'ask'}
    assert leave['result'] == 'continue' and isinstance(leave['data']['durationMs'], float)


def test_a_full_trace_carries_the_tool_calls_input_and_output():
    """Full records the payloads, as the engine's own invoke trace does."""

    def invoke(param):
        param.output = {'rows': ['private']}

    sent = _traced_tool_call('full', invoke)

    assert _tool_payloads(sent) == [{'apiKey': 'sk-secret'}, {'rows': ['private']}]


def test_broadcast_tool_candidates_follow_pipeline_order_over_sorted_chain():
    """With empty node_id, tool_order sorts candidates into author pipeline order instead of engine chain order."""
    # Chain built in canonical id-sorted order: chat_1 -> aa_db -> zz_db -> extra_1
    extra = MagicMock(next=None)
    extra.pipeType.id = 'extra_1'
    zz_db = MagicMock(next=extra)
    zz_db.pipeType.id = 'zz_db'
    aa_db = MagicMock(next=zz_db)
    aa_db.pipeType.id = 'aa_db'
    chat = MagicMock(next=aa_db)
    chat.pipeType.id = 'chat_1'

    # Author pipeline placed zz_db before aa_db
    ordered = DataConn._tool_candidates(chat, '', ('chat_1', 'zz_db', 'aa_db'))
    assert [n.pipeType.id for n in ordered] == ['chat_1', 'zz_db', 'aa_db', 'extra_1']

    # Without tool_order, chain order is preserved
    default = DataConn._tool_candidates(chat, '')
    assert [n.pipeType.id for n in default] == ['chat_1', 'aa_db', 'zz_db', 'extra_1']

    # Explicit node_id still targets that node directly
    pinned = DataConn._tool_candidates(chat, 'aa_db', ('chat_1', 'zz_db', 'aa_db'))
    assert [n.pipeType.id for n in pinned] == ['aa_db']


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'caller, expected',
    [
        ({'toolOrder': ['chat_1', 'zz_db', 'aa_db']}, ('chat_1', 'zz_db', 'aa_db')),
        ({'toolOrder': ['zz_db', 123, '', 'aa_db']}, ('zz_db', 'aa_db')),
        ({'toolOrder': 'not-a-list'}, ()),
        (None, ()),
    ],
)
async def test_tool_extracts_caller_tool_order_into_tool_call(caller, expected):
    """DataConn._tool plumbs valid _caller['toolOrder'] entries onto ToolCall.tool_order for broadcast calls."""
    captured = []
    conn = DataConn.__new__(DataConn)
    conn._pipe_sem = asyncio.Semaphore(1)
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._tool_call = lambda call, conn_pipe, c: captured.append(call) or ({'ok': True}, 42)
    conn.build_response = lambda req, body=None: {'body': body}

    args = {'tool': 'db_query', 'nodeId': '', 'input': {'sql': 'select 1'}}
    if caller is not None:
        args['_caller'] = caller
    response = await conn._tool({'seq': 1}, args)

    assert response == {'body': {'result': {'ok': True}, 'traceId': 42}}
    assert len(captured) == 1 and captured[0].tool_order == expected


def test_a_failed_tool_call_below_full_says_it_failed_without_its_input():
    """The error text is metadata, as on the engine's invoke trace; the input still stays out."""

    def invoke(param):
        raise APERR(Ec.InvalidParam, 'the tool failed')

    sent = _traced_tool_call('metadata', invoke)

    leave = sent[2][2]
    assert leave['result'] == 'error' and 'the tool failed' in leave['data']['error']
    assert all('input' not in (trace.get('data') or {}) for _op, _c, trace in sent)


# =============================================================================
# ONE-FRAME REQUESTS (process): OPEN, WRITE AND CLOSE IN ONE WORKER JOB
# =============================================================================


def _make_process_conn(monkeypatch, pipe):
    """
    Build a DataConn whose target hands out ``pipe``, with the steps after the open recorded, not run.

    The open is the real one (``_open_sync``); ``_write_sync``, ``_flush_text``, ``_close_sync``,
    ``_close_cancelled``, ``_fail_unfinished`` and ``_cleanup_pipe`` append their names to ``conn.steps``.

    Args:
        monkeypatch: pytest fixture.
        pipe: The engine pipe ``getPipe`` returns.

    Returns:
        The DataConn and its target.
    """
    conn = _make_conn()
    target = MagicMock()
    target.getPipe.return_value = pipe
    conn._server._target = target
    conn._require_target = lambda: target
    conn._pipe_sem = asyncio.Semaphore(2)
    conn._thread_count = 2
    conn._pipe_map = {}
    conn._processing = set()
    conn._one_frame = {}
    conn._one_frame_lock = threading.Lock()
    conn._pipe_timeout = 60
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._determine_lane = lambda mime, p: 'text' if mime == 'text/plain' else 'raw'
    conn._warn_on_unconsumed_lane = lambda *a: None
    conn._begin = lambda conn_pipe: None
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: MagicMock(hasSize=False))
    # The real open counts the pipe out, binds its tree and holds a step binding; the put-back that undoes them is
    # stood in for here,
    # so the three tables are this test's own and nothing is left in the module's
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', MagicMock())
    monkeypatch.setattr(data_conn, '_TRACE_BINDINGS', {})
    monkeypatch.setattr(data_conn, '_STEP_BINDINGS', {})
    conn.steps = []
    conn._write_sync = lambda conn_pipe, data: conn.steps.append(('write', data))
    conn._flush_text = lambda conn_pipe: conn.steps.append(('flush',))
    conn._close_sync = lambda conn_pipe: conn.steps.append(('close',)) or {'objectId': 'obj-1'}
    conn._fail_unfinished = lambda conn_pipe, error: conn.steps.append(('fail', str(error)))
    conn._cleanup_pipe = lambda conn_pipe: conn.steps.append(('cleanup', conn_pipe.has_failed))

    def close_cancelled(conn_pipe):
        """Release a cancelled request's object, as the real one ends with the binding closed."""
        conn.steps.append(('released',))
        conn_pipe.is_open = False

    conn._close_cancelled = close_cancelled
    return conn, target


def _process_arguments(**extra):
    """The arguments of a process frame as the server forwards it."""
    return {'object': {'name': 'x'}, 'mimeType': 'application/octet-stream', 'data': b'hello', **extra}


@pytest.mark.asyncio
async def test_a_one_frame_request_opens_writes_and_closes_on_a_pipe_no_later_frame_can_name(monkeypatch):
    """The tree runs under the server's number; the pipe is in no map; the answer is the close's, with the tree."""
    pipe = MagicMock(pipeId=7, traceId=31)
    conn, target = _make_process_conn(monkeypatch, pipe)
    binding = 'd' * 32
    caller = {'userId': 'u1', 'traceLevel': 'full', 'traceId': 31, 'correlationId': binding}
    try:
        body = await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(correlationId=binding, _caller=dict(caller)),
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(31, None)

    target.getPipe.assert_called_once_with('full', caller=caller, traceId=31)
    pipe.open.assert_called_once()
    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', False)]
    assert body == {'objectId': 'obj-1', 'traceId': 31}
    assert conn._pipe_map == {} and conn._open_by_correlation == {} and conn._processing == set()
    assert conn._pipe_sem._value == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'mime_type', ['text/plain; charset=UTF-8', 'text/plain;charset="ISO-8859-1"', 'application/octet-stream']
)
async def test_the_declared_type_rides_on_the_object_before_it_is_opened(monkeypatch, mime_type):
    """
    The type the data was declared with, its charset included, is set on the object before the pipe opens it: a
    parser reading the raw bytes (parse, on the tags lane) takes it as its hint for the type and the charset.
    """
    pipe = MagicMock(pipeId=7, traceId=34)
    conn, _target = _make_process_conn(monkeypatch, pipe)
    entry = MagicMock(hasSize=False)
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: entry)
    entry.mimeType = None
    seen_at_open = []
    pipe.open.side_effect = lambda opened: seen_at_open.append(opened.mimeType)
    try:
        await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments(mimeType=mime_type)
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(34, None)

    # The type is on the object at the moment the pipe opens it
    assert seen_at_open == [mime_type]
    pipe.open.assert_called_once_with(entry)


@pytest.mark.asyncio
async def test_a_one_frame_text_body_is_written_as_one_text_before_the_close(monkeypatch):
    conn, _target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=32))
    try:
        await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments(mimeType='text/plain')
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(32, None)

    assert conn.steps == [('write', b'hello'), ('flush',), ('close',), ('cleanup', False)]


@pytest.mark.asyncio
async def test_a_caller_with_no_number_leaves_the_tree_to_the_engine(monkeypatch):
    """A frame from a server that numbers nothing: getPipe is asked as an open always asked it."""
    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=33))
    caller = {'userId': 'u1'}
    try:
        await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments(_caller=dict(caller))
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(33, None)

    target.getPipe.assert_called_once_with(None, caller=caller)


@pytest.mark.asyncio
async def test_a_one_frame_request_that_fails_before_its_close_fails_the_object_and_returns_its_pipe(monkeypatch):
    """No node's close hook commits a half-written object: it is failed, then the pipe goes back, then the error."""
    conn, _target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=34))

    def write(conn_pipe, data):
        conn.steps.append(('write', data))
        raise RuntimeError('the parser refused it')

    conn._write_sync = write
    try:
        with pytest.raises(RuntimeError, match='the parser refused it'):
            await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments())
    finally:
        data_conn._TRACE_BINDINGS.pop(34, None)

    assert conn.steps == [('write', b'hello'), ('fail', 'the parser refused it'), ('cleanup', True)]
    assert conn._processing == set() and conn._pipe_sem._value == 2


@pytest.mark.asyncio
async def test_a_one_frame_request_whose_close_fails_is_not_failed_twice(monkeypatch):
    """Once the engine's close has the object, it has decided it: only the pipe goes back."""
    conn, _target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=35))

    def close(conn_pipe):
        conn.steps.append(('close',))
        raise RuntimeError('the store is gone')

    conn._close_sync = close
    try:
        with pytest.raises(RuntimeError, match='the store is gone'):
            await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments())
    finally:
        data_conn._TRACE_BINDINGS.pop(35, None)

    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', True)]


@pytest.mark.asyncio
async def test_a_one_frame_request_whose_open_fails_takes_no_step_and_frees_its_slot(monkeypatch):
    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=36))
    target.getPipe.side_effect = RuntimeError('no credits')

    with pytest.raises(RuntimeError, match='no credits'):
        await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments())

    assert conn.steps == [] and conn._processing == set() and conn._pipe_sem._value == 2


@pytest.mark.asyncio
async def test_a_second_frame_for_a_request_still_running_is_refused_and_never_run(monkeypatch):
    """A resent frame carries its request's id: the request runs once."""
    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=37))
    binding = 'e' * 32
    running = threading.Event()
    release = threading.Event()

    def write(conn_pipe, data):
        conn.steps.append(('write', data))
        running.set()
        release.wait(10)

    conn._write_sync = write
    request = {'command': 'rrext_process', 'seq': 1, 'arguments': {}}
    try:
        first = asyncio.ensure_future(conn._process(request, _process_arguments(correlationId=binding)))
        await asyncio.to_thread(running.wait, 10)

        with pytest.raises(ValueError, match='already running'):
            await conn._process(request, _process_arguments(correlationId=binding))

        release.set()
        await first
    finally:
        release.set()
        data_conn._TRACE_BINDINGS.pop(37, None)

    assert target.getPipe.call_count == 1
    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', False)]
    # The same id is free again once its request has ended
    assert conn._processing == set()


@pytest.mark.asyncio
@pytest.mark.parametrize('missing, message', [('object', 'object info'), ('mimeType', 'mimeType'), ('data', 'data')])
async def test_a_one_frame_request_missing_a_part_is_refused_before_any_pipe_is_taken(monkeypatch, missing, message):
    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=38))
    arguments = _process_arguments()
    del arguments[missing]

    with pytest.raises(ValueError, match=message):
        await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, arguments)

    target.getPipe.assert_not_called()
    assert conn._pipe_sem._value == 2


# =============================================================================
# ONE-FRAME REQUESTS: CANCELLED BY THEIR REQUEST ID
# =============================================================================


def _cancel_frame(binding):
    """A cancel frame for a one-frame request as the server forwards it: no pipeId, the request's id in the stamp."""
    return {'subcommand': 'cancel', '_caller': {'correlationId': binding}}


@pytest.mark.asyncio
async def test_a_one_frame_request_is_cancelled_while_its_node_waits(monkeypatch):
    """
    A cancel naming the request reaches its pipe while the node waits: the request answers TASK_CANCELLED.

    The node is inside its write when the cancel lands; the engine accepts it, the binder refuses the
    write, and the object is released without its close: no END framing, no flush, the pipe back failed.
    """
    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    pipe = MagicMock(pipeId=7, traceId=40)
    flagged = threading.Event()
    pipe.cancel.side_effect = _accepts(flagged)
    conn, _target = _make_process_conn(monkeypatch, pipe)
    binding = 'a' * 32
    inside = threading.Event()

    def write(conn_pipe, data):
        # The node waits, as for a provider, until its request is cancelled; then the binder refuses the lane
        conn.steps.append(('write', data))
        inside.set()
        flagged.wait(10)
        raise _cancelled_code()

    conn._write_sync = write
    try:
        running = asyncio.ensure_future(
            conn._process(
                {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
                _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
            )
        )
        await asyncio.to_thread(inside.wait, 10)

        answer = await conn._cancel({}, _cancel_frame(binding))
        with pytest.raises(RequestCancelled) as err:
            await running
    finally:
        flagged.set()
        data_conn._TRACE_BINDINGS.pop(40, None)

    # The cancel was the engine's, on this request's pipe, and the answer is the request's own code
    assert answer == {'cancelled': True}
    pipe.cancel.assert_called_once_with()
    assert err.value.code == CONST_TASK_CANCELLED_CODE

    # Released, not finished: the engine's close never ran, nothing failed it twice, the pipe went back failed
    assert conn.steps == [('write', b'hello'), ('released',), ('cleanup', True)]
    assert conn._one_frame == {} and conn._processing == set() and conn._pipe_sem._value == 2


@pytest.mark.asyncio
async def test_a_one_frame_request_cancelled_while_it_waits_for_a_slot_never_takes_a_pipe(monkeypatch):
    """A cancel that lands before the request has a pipe is accepted, and the request never runs."""
    from ai.modules.data.data_conn import RequestCancelled

    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=41))
    binding = 'b' * 32

    # Every slot is taken: the request waits for one
    for _ in range(2):
        await conn._pipe_sem.acquire()
    running = asyncio.ensure_future(
        conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
        )
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not running.done()

    assert await conn._cancel({}, _cancel_frame(binding)) == {'cancelled': True}

    # A slot frees: the request takes it, sees the cancel and gives it back without taking a pipe
    conn._pipe_sem.release()
    with pytest.raises(RequestCancelled, match='before it ran'):
        await running
    conn._pipe_sem.release()

    target.getPipe.assert_not_called()
    assert conn.steps == []
    assert conn._one_frame == {} and conn._processing == set() and conn._pipe_sem._value == 2


@pytest.mark.asyncio
async def test_a_cancel_accepted_during_the_engines_flush_answers_cancelled(monkeypatch):
    """Once the object is in the engine's close, a cancel the engine still accepts (its flush pass) answers TASK_CANCELLED."""
    from ai.modules.data.data_conn import RequestCancelled

    pipe = MagicMock(pipeId=7, traceId=42)
    flagged = threading.Event()
    pipe.cancel.side_effect = _accepts(flagged)
    conn, _target = _make_process_conn(monkeypatch, pipe)
    binding = 'c' * 32
    closing = threading.Event()

    def close(conn_pipe):
        # The engine's close, its flush pass taking the cancel; the result it returns is not the answer
        conn.steps.append(('close',))
        closing.set()
        flagged.wait(10)
        return {'objectId': 'obj-1', 'error': 'Pipeline request cancelled'}

    conn._close_sync = close
    try:
        running = asyncio.ensure_future(
            conn._process(
                {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
                _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
            )
        )
        await asyncio.to_thread(closing.wait, 10)
        assert await conn._cancel({}, _cancel_frame(binding)) == {'cancelled': True}
        with pytest.raises(RequestCancelled):
            await running
    finally:
        flagged.set()
        data_conn._TRACE_BINDINGS.pop(42, None)

    # Handed to the engine's close, so nothing here released it again; the pipe went back failed
    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', True)]


@pytest.mark.asyncio
async def test_a_cancel_after_the_close_pass_began_is_too_late_and_the_result_stands(monkeypatch):
    """The engine refuses a cancel once its close pass has begun: the cancel is told so and the request answers its result."""
    pipe = MagicMock(pipeId=7, traceId=43)
    pipe.cancel.return_value = False
    conn, _target = _make_process_conn(monkeypatch, pipe)
    binding = 'd' * 32
    closing, release = threading.Event(), threading.Event()

    def close(conn_pipe):
        conn.steps.append(('close',))
        closing.set()
        release.wait(10)
        return {'objectId': 'obj-1'}

    conn._close_sync = close
    try:
        running = asyncio.ensure_future(
            conn._process(
                {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
                _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
            )
        )
        await asyncio.to_thread(closing.wait, 10)
        with pytest.raises(ValueError, match='too late'):
            await conn._cancel({}, _cancel_frame(binding))
        release.set()
        body = await running
    finally:
        release.set()
        data_conn._TRACE_BINDINGS.pop(43, None)

    assert body == {'objectId': 'obj-1', 'traceId': 43}
    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', False)]


@pytest.mark.asyncio
async def test_a_cancel_once_the_request_has_answered_touches_nothing_of_it(monkeypatch):
    """A one-frame request that answered is past its cancel: its result stood, and its pipe is not touched."""
    pipe = MagicMock(pipeId=7, traceId=44)
    conn, _target = _make_process_conn(monkeypatch, pipe)
    binding = 'e' * 32
    try:
        body = await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(44, None)

    # Nothing runs under the id any more: the cancel is refused, and the answer the request gave stands
    with pytest.raises(ValueError, match='names no request running here'):
        await conn._cancel({}, _cancel_frame(binding))
    pipe.cancel.assert_not_called()
    assert body == {'objectId': 'obj-1', 'traceId': 44}
    assert conn._one_frame == {}


@pytest.mark.asyncio
async def test_a_cancel_for_an_id_that_never_arrived_is_refused_and_keeps_nothing(monkeypatch):
    """The server writes a cancel only after its request's frame: an id nothing runs under is refused, never kept."""
    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=46))
    binding = '1' * 32

    with pytest.raises(ValueError, match='names no request running here'):
        await conn._cancel({}, _cancel_frame(binding))
    assert conn._one_frame == {}

    # A request under that id that comes after it runs as any other: nothing of the refused cancel was kept
    try:
        body = await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
        )
    finally:
        data_conn._TRACE_BINDINGS.pop(46, None)
    target.getPipe.assert_called_once()
    assert body == {'objectId': 'obj-1', 'traceId': 46}
    assert conn.steps == [('write', b'hello'), ('close',), ('cleanup', False)]


@pytest.mark.asyncio
async def test_a_cancel_taken_right_after_its_request_frame_finds_the_request(monkeypatch):
    """
    The request is in the table from the first step its frame is taken in: a cancel taken next always reaches it.

    The connection takes each frame in a task of its own, in arrival order. The request's task registers it before
    its first wait (for a slot, none free here), so the cancel's task, started after it, finds it and is accepted.
    """
    from ai.modules.data.data_conn import RequestCancelled

    conn, target = _make_process_conn(monkeypatch, MagicMock(pipeId=7, traceId=47))
    binding = '2' * 32
    for _ in range(2):
        await conn._pipe_sem.acquire()

    # The two frames as the transport takes them: one task each, the request's first
    running = asyncio.ensure_future(
        conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
        )
    )
    cancelling = asyncio.ensure_future(conn._cancel({}, _cancel_frame(binding)))
    assert await cancelling == {'cancelled': True}

    conn._pipe_sem.release()
    with pytest.raises(RequestCancelled, match='before it ran'):
        await running
    conn._pipe_sem.release()
    target.getPipe.assert_not_called()
    assert conn._one_frame == {} and conn._processing == set() and conn._pipe_sem._value == 2


@pytest.mark.asyncio
async def test_a_cancel_names_only_its_own_request(monkeypatch):
    """A cancel stamped with another request's id leaves the running request alone; it completes."""
    pipe = MagicMock(pipeId=7, traceId=45)
    conn, _target = _make_process_conn(monkeypatch, pipe)
    binding = 'f' * 32
    inside, release = threading.Event(), threading.Event()

    def write(conn_pipe, data):
        conn.steps.append(('write', data))
        inside.set()
        release.wait(10)

    conn._write_sync = write
    try:
        running = asyncio.ensure_future(
            conn._process(
                {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
                _process_arguments(correlationId=binding, _caller={'correlationId': binding}),
            )
        )
        await asyncio.to_thread(inside.wait, 10)
        with pytest.raises(ValueError, match='names no request running here'):
            await conn._cancel({}, _cancel_frame('0' * 32))
        release.set()
        body = await running
    finally:
        release.set()
        data_conn._TRACE_BINDINGS.pop(45, None)

    pipe.cancel.assert_not_called()
    assert body == {'objectId': 'obj-1', 'traceId': 45}


@pytest.mark.asyncio
async def test_a_cancel_naming_no_pipe_and_no_request_names_nothing():
    """A cancel frame with neither a pipeId nor the server's request id is refused."""
    conn = _make_conn()
    conn._one_frame = {}
    with pytest.raises(ValueError, match='No pipe_id specified'):
        await conn._cancel({}, {'subcommand': 'cancel'})
    with pytest.raises(ValueError, match='No pipe_id specified'):
        await conn._cancel({}, {'subcommand': 'cancel', '_caller': {}})


# =============================================================================
# THE DATA PATH'S WORKER POOL
# =============================================================================


class _PoolLoop:
    """A loop that records each default executor it is given, and shuts it down at once."""

    def __init__(self):
        self.sizes = []

    def set_default_executor(self, executor):
        self.sizes.append(executor._max_workers)
        executor.shutdown(wait=False)


def test_the_worker_pool_is_two_per_engine_thread_and_never_smaller_than_asyncios_own(monkeypatch):
    """64 engine threads get 128 workers; a task of 4 keeps the workers asyncio would have given it."""
    monkeypatch.setattr(data_conn, '_worker_pool_size', 0)
    monkeypatch.setattr(data_conn.os, 'cpu_count', lambda: 24)
    loop = _PoolLoop()

    data_conn._size_worker_pool(loop, 4)
    data_conn._size_worker_pool(loop, 64)
    # The same or a smaller count changes nothing, and neither does a count that is not one
    data_conn._size_worker_pool(loop, 64)
    data_conn._size_worker_pool(loop, 8)
    for not_a_count in (0, -1, True, None, '64'):
        data_conn._size_worker_pool(loop, not_a_count)

    assert loop.sizes == [28, 128]


def test_close_sync_surfaces_error_when_pipe_close_raises_without_object_failed():
    """A node close() that raises without setting objectFailed still marks the object failed and returns error."""
    conn = _make_conn()
    conn_pipe = _text_pipe_on_conn(conn)
    conn_pipe.entry.objectFailed = False
    _kept_outcome(conn_pipe.entry)
    conn_pipe.entry.response.toDict.return_value = {'text': ['passed']}
    conn_pipe.pipe.close.side_effect = RuntimeError('qa close failed')

    results = conn._close_sync(conn_pipe)

    assert conn_pipe.has_failed is True
    assert conn_pipe.entry.objectFailed is True
    assert results['error'] == {'message': 'qa close failed'}
    assert results['objectId'] == conn_pipe.entry.objectId


def test_close_sync_fails_object_before_close_when_end_raises():
    """When _end() raises, objectFailed is set before pipe.close() runs and a second close error does not overwrite it."""
    conn = _make_conn()
    conn_pipe = _text_pipe_on_conn(conn)
    conn_pipe.lane = 'raw'
    conn_pipe.entry.objectFailed = False
    _kept_outcome(conn_pipe.entry)
    conn_pipe.entry.response.toDict.return_value = {}
    conn_pipe.pipe.writeTagEndStream.side_effect = RuntimeError('end failed')
    seen_failed_in_close = []

    def close_raises():
        seen_failed_in_close.append(conn_pipe.entry.objectFailed)
        raise RuntimeError('close failed after end')

    conn_pipe.pipe.close.side_effect = close_raises

    results = conn._close_sync(conn_pipe)

    assert seen_failed_in_close == [True]
    assert conn_pipe.has_failed is True
    assert conn_pipe.entry.completionCode.call_count == 1
    assert results['error'] == {'message': 'end failed'}


@pytest.mark.asyncio
async def test_abort_close_never_commits_without_prior_cancel(monkeypatch):
    """A close with abort=True cancels and fails the object even if no prior cancel frame reached DataConn."""
    from ai.constants import CONST_TASK_CANCELLED_CODE
    from ai.modules.data.data_conn import RequestCancelled

    conn, conn_pipe = _make_text_conn(monkeypatch)
    completed, failed = _count_outcomes(monkeypatch)
    engine = _two_pass_close(conn_pipe)
    await conn._write({}, {'pipeId': 1, 'data': b'{"k": 1}'})

    with pytest.raises(RequestCancelled) as err:
        await conn._close({}, {'pipeId': 1, 'abort': True})

    assert err.value.code == CONST_TASK_CANCELLED_CODE
    assert engine.commits == [False]
    assert failed == [len(b'{"k": 1}')] and completed == []
    assert 1 not in conn._closing


# =============================================================================
# A frame for a pipe the idle reaper took back
# =============================================================================


@pytest.mark.asyncio
async def test_a_frame_for_a_reaped_pipe_says_the_server_took_it_back(monkeypatch):
    """A late tool, write or close is refused with PIPE_RECLAIMED, also once the slot is another request's."""
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    monkeypatch.setattr(data_conn, 'CONST_DATA_SHUTDOWN_TIMEOUT', 0.01)
    conn = _make_conn()
    conn._record_hold = lambda *a, **k: None
    idle = DataConnPipe(pipe_id=1, pipe=MagicMock(pipeId=1), is_open=True, last_activity_time=0.0)
    idle.correlation_id = 'req-a'
    conn._pipe_map = {1: idle}
    conn._open_by_correlation = {'req-a': 1}
    conn._pipe_sem = asyncio.Semaphore(1)
    conn._pipe_timeout = 1
    conn._shutdown_event = asyncio.Event()

    monitor = asyncio.ensure_future(conn._monitor_pipes())
    for _ in range(500):
        if not conn._pipe_map:
            break
        await asyncio.sleep(0.01)
    conn._shutdown_event.set()
    await monitor

    late = {'_caller': {'correlationId': 'req-a'}}
    for verb in ('Tool', 'Write', 'Close'):
        with pytest.raises(ValueError, match='not found') as refused:
            conn._binding_for(1, late, verb)
        assert refused.value.code == 'PIPE_RECLAIMED'

    # The slot goes to another request: the late frame still hears of its own pipe, never the other's
    other = DataConnPipe(pipe_id=1, pipe=MagicMock(pipeId=1), is_open=True)
    other.correlation_id = 'req-b'
    conn._pipe_map = {1: other}
    with pytest.raises(ValueError) as refused:
        conn._binding_for(1, late, 'Tool')
    assert refused.value.code == 'PIPE_RECLAIMED'
    assert conn._binding_for(1, {'_caller': {'correlationId': 'req-b'}}, 'Tool') is other

    # A pipe nobody reaped is only not open: the outcome of its work is not claimed
    with pytest.raises(ValueError, match='not found') as refused:
        conn._binding_for(9, {'_caller': {'correlationId': 'req-c'}}, 'Tool')
    assert getattr(refused.value, 'code', None) is None


@pytest.mark.asyncio
async def test_a_frame_for_a_pipe_being_taken_back_is_answered_once_it_is(monkeypatch):
    """PIPE_RECLAIMED says the pipe's transaction ended, so it waits for the put-back that ends it."""
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    monkeypatch.setattr(data_conn, 'CONST_DATA_SHUTDOWN_TIMEOUT', 0.01)
    conn = _make_conn()
    idle = DataConnPipe(pipe_id=1, pipe=MagicMock(pipeId=1), is_open=True, last_activity_time=0.0)
    idle.correlation_id = 'req-a'
    conn._pipe_map = {1: idle}
    conn._open_by_correlation = {'req-a': 1}
    conn._pipe_sem = asyncio.Semaphore(1)
    conn._pipe_timeout = 1
    conn._shutdown_event = asyncio.Event()
    cleaning, may_end = threading.Event(), threading.Event()

    def cleanup(conn_pipe):
        """The nodes' endInstance, held until the test lets it end."""
        cleaning.set()
        may_end.wait(5)

    conn._cleanup_pipe = cleanup
    monitor = asyncio.ensure_future(conn._monitor_pipes())
    try:
        assert await asyncio.to_thread(cleaning.wait, 5)
        arguments = {'subcommand': 'cancel', 'pipeId': 1, '_caller': {'correlationId': 'req-a'}}
        late = asyncio.ensure_future(conn.on_rrext_process({'arguments': arguments}))
        await asyncio.sleep(0.05)
        assert not late.done()
        may_end.set()
        with pytest.raises(ValueError) as refused:
            await asyncio.wait_for(late, 5)
        assert refused.value.code == 'PIPE_RECLAIMED'
    finally:
        may_end.set()
        conn._shutdown_event.set()
        await monitor


@pytest.mark.asyncio
async def test_failed_open_counts_failure_closes_trace_and_reports_error(monkeypatch):
    """R15-C11-01-b2: a node raising in pipe.open() counts failed, closes the opened trace, and emits monitorError."""
    pipe = MagicMock(pipeId=7, traceId=41)
    pipe.open.side_effect = ValueError('qa_startfail: widget setting missing')
    conn, target = _make_process_conn(monkeypatch, pipe)
    entry = MagicMock(hasSize=True, size=128)
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: entry)

    failed_sizes = []
    emitted_errors = []
    monkeypatch.setattr(data_conn, 'monitorFailed', failed_sizes.append)
    monkeypatch.setattr(data_conn, 'monitorError', emitted_errors.append)

    with pytest.raises(ValueError, match='widget setting missing'):
        await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(object={'name': 'q0.txt'}),
        )

    assert failed_sizes == [128]
    pipe.emitTrace.assert_called_once_with(
        'END',
        'q0.txt',
        {'result': 'error', 'error': 'qa_startfail: widget setting missing'},
    )
    assert emitted_errors == ['qa_startfail: widget setting missing']
    target.putPipe.assert_called_once_with(pipe)


@pytest.mark.asyncio
async def test_failure_before_pipe_open_counts_failure_without_stray_end_trace(monkeypatch):
    """R15-C11-01-b2: a failure before pipe.open() still counts failed and does not emit an orphan END trace."""
    pipe = MagicMock(pipeId=7, traceId=42)
    conn, target = _make_process_conn(monkeypatch, pipe)
    conn._determine_lane = MagicMock(side_effect=ValueError('unsupported mime'))

    failed_sizes = []
    emitted_errors = []
    monkeypatch.setattr(data_conn, 'monitorFailed', failed_sizes.append)
    monkeypatch.setattr(data_conn, 'monitorError', emitted_errors.append)

    with pytest.raises(ValueError, match='unsupported mime'):
        await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments())

    assert failed_sizes == [0]
    pipe.emitTrace.assert_not_called()
    assert emitted_errors == []
    target.putPipe.assert_called_once_with(pipe)


@pytest.mark.asyncio
async def test_failed_open_prefers_entry_file_name_for_end_trace(monkeypatch):
    """R15-C11-01-b2: synthetic END trace prefers entry.fileName over a generated obj['name']."""
    pipe = MagicMock(pipeId=7, traceId=43)
    pipe.open.side_effect = ValueError('open refused')
    conn, target = _make_process_conn(monkeypatch, pipe)
    entry = MagicMock(hasSize=False, fileName='report.pdf')
    monkeypatch.setattr(data_conn, 'getObject', lambda obj: entry)

    failed_sizes = []
    emitted_errors = []
    monkeypatch.setattr(data_conn, 'monitorFailed', failed_sizes.append)
    monkeypatch.setattr(data_conn, 'monitorError', emitted_errors.append)

    with pytest.raises(ValueError, match='open refused'):
        await conn._process(
            {'command': 'rrext_process', 'seq': 1, 'arguments': {}},
            _process_arguments(object={'name': 'random-uuid-name', 'url': 'file:///tmp/report.pdf'}),
        )

    assert failed_sizes == [0]
    pipe.emitTrace.assert_called_once_with(
        'END',
        'report.pdf',
        {'result': 'error', 'error': 'open refused'},
    )
    assert emitted_errors == ['open refused']
    target.putPipe.assert_called_once_with(pipe)


@pytest.mark.asyncio
async def test_failure_after_pipe_open_skips_synthetic_end_trace(monkeypatch):
    """R15-C11-01-b2: if _begin() raises after pipe.open() succeeded, putPipe closes the trace instead of a duplicate END."""
    pipe = MagicMock(pipeId=7, traceId=44)
    conn, target = _make_process_conn(monkeypatch, pipe)
    conn._begin = MagicMock(side_effect=RuntimeError('begin failed'))

    failed_sizes = []
    emitted_errors = []
    monkeypatch.setattr(data_conn, 'monitorFailed', failed_sizes.append)
    monkeypatch.setattr(data_conn, 'monitorError', emitted_errors.append)

    with pytest.raises(RuntimeError, match='begin failed'):
        await conn._process({'command': 'rrext_process', 'seq': 1, 'arguments': {}}, _process_arguments())

    assert failed_sizes == [0]
    pipe.open.assert_called_once()
    pipe.emitTrace.assert_not_called()
    assert emitted_errors == ['begin failed']
    target.putPipe.assert_called_once_with(pipe)
