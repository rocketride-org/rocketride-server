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
from rocketlib import Ec

from ai.modules.data import data_conn
from ai.modules.data.data_conn import DataConn, DataConnPipe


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
    conn._after_reply = {}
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


#: The type marker each lane's descriptor carries (ai.common.avi.descriptor.STREAM_TYPES).
_LANE_TYPE = {'audio/wav': 'AudioStream', 'video/mp4': 'VideoStream', 'image/png': 'ImageStream'}


def _begin_payload(call):
    """The stream metadata a lane's BEGIN carried, from inside the descriptor sent.

    The payload is the whole descriptor - ``{type, metadata}`` - because the producer
    builds it; the engine used to wrap a producer's bare fields in one of its own and
    is now a pipe. The ``type`` marker is checked here, against the lane's mime, so
    each case below can read the metadata alone.
    """
    action, mime, payload = call.args
    sent = json.loads(bytes(payload).decode('utf-8'))
    assert sent['type'] == _LANE_TYPE[mime], f'{mime} carries no descriptor of its lane'
    return action, mime, sent['metadata']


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
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False)
    body = '{"name": "Zoë"}'.encode('utf-8')
    cut = body.index('ë'.encode('utf-8')) + 1  # inside the two-byte ë
    conn._write_text(pipe_conn, body[:cut])
    conn._write_text(pipe_conn, body[cut:])
    conn._flush_text(pipe_conn)
    pipe_conn.pipe.writeText.assert_called_once_with('{"name": "Zoë"}')


def test_a_chunked_text_body_is_written_once_when_complete():
    """Two chunks make one writeText, so a `question` node asks one question, not two halves."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False)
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
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False, cancelled=False)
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
    """A pipe whose write already failed closes as before, without a new decode error."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipeId': 1, 'data': 'П'.encode('utf-8')[:1]})
    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipeId': 1, 'data': b'\xff'})

    result = await conn._close({}, {'pipeId': 1})

    assert result['objectId'] == 'obj-1'
    conn_pipe.pipe.close.assert_called_once_with()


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
    # The Entry never carries the context (nodes copy metadata into stored documents)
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
    monkeypatch.setattr(data_conn_mod.DataConn, '_book_step_cpu', staticmethod(lambda started: None))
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
    fake_metrics._take_excluded_thread_cpu.return_value = 0.0  # no engine work ran in the step
    monkeypatch.setattr(data_conn_mod, '_metrics', fake_metrics)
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
    """A fresh MetricsManager in place of data_conn's singleton."""
    from ai.web.metrics.metrics import MetricsManager

    manager = MetricsManager()
    monkeypatch.setattr(data_conn, '_metrics', manager)
    return manager


def test_exec_request_books_the_steps_cpu_and_not_its_waiting(fresh_metrics):
    """A step that waits books (almost) nothing; a step that computes books its CPU; the binding is restored."""
    import time

    fresh_metrics._set_current_trace(3)
    DataConn._exec_request(5, lambda: time.sleep(0.3))
    DataConn._exec_request(6, lambda: _busy(0.3))

    assert fresh_metrics.current_trace() == 3, 'the thread is bound to its previous tree again'
    fresh_metrics._set_current_trace(None)
    traces = fresh_metrics._take_snapshot()['traces']
    assert traces['5']['timers']['cpu_thread'] < 50.0
    assert traces['6']['timers']['cpu_thread'] >= 250.0


def test_exec_request_books_even_when_the_step_raises(fresh_metrics):
    """A step that fails still books the CPU it used."""

    def fail():
        _busy(0.1)
        raise RuntimeError('the step failed')

    with pytest.raises(RuntimeError):
        DataConn._exec_request(8, fail)
    assert fresh_metrics._take_snapshot()['traces']['8']['timers']['cpu_thread'] >= 50.0


def test_exec_request_leaves_out_the_engine_work_it_ran(fresh_metrics, monkeypatch):
    """A node global built inside the step (engine work) is not the step's CPU; leftovers of an earlier step neither."""
    from rocketlib import process
    from ai.web.metrics import _MetricsProcessMeter

    monkeypatch.setattr(process, '_meter', _MetricsProcessMeter())
    monkeypatch.setattr('ai.web.metrics._metrics', fresh_metrics)
    fresh_metrics._exclude_thread_cpu(5000.0)  # left on this pool thread by work outside any step

    def step():
        _busy(0.1)
        with process._engine_work():  # beginGlobal, as rocketlib runs it
            assert fresh_metrics.current_trace() is None
            _busy(0.3)

    DataConn._exec_request(9, step)

    cpu = fresh_metrics._take_snapshot()['traces']['9']['timers']['cpu_thread']
    assert 50.0 <= cpu < 250.0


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
    """The idle reap and the disconnect go through _cleanup_pipe: putPipe runs on the request's stopwatch, then the hold."""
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
    """A text body cut inside a character fails the close before its hand-off; putPipe closes the object on the request's stopwatch."""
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

    def take_excluded(self):
        # The pool's maker runs metered (rocketlib.process._metered), which takes this first
        return 0.0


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


# ---------------------------------------------------------------------------
# release marks — the end of a release's teardown, marked in the engine's own output
# ---------------------------------------------------------------------------

_MARKED = '=control/' + 'c' * 32
_RELEASE_ID = 'ab' * 16
_MARK_LINE = f'rr-release-mark {_RELEASE_ID}\n'.encode('ascii')


class _HeldStream:
    """A stream with a buffer above its descriptor: its text reaches the descriptor only when flushed."""

    def __init__(self, fd, events, held=''):
        self.fd, self.events, self.held = fd, events, held

    def flush(self):
        if self.held:
            data_conn.os.write(self.fd, self.held.encode('utf-8'))
            self.held = ''


def _descriptors(monkeypatch, held_stdout=''):
    """
    Record, in order, the engine call, every descriptor write and the C runtime flush; no real descriptor is written.

    Only data_conn's own names are replaced (its ``os``, ``sys``, ``ctypes``), with a fresh pipe count per control.
    """
    events = []

    def write(fd, data):
        events.append(('write', fd, bytes(data)))
        return len(data)

    stdout = _HeldStream(1, events, held_stdout)
    monkeypatch.setattr(data_conn, '_CONTROL_PIPES', data_conn._ControlPipes())
    monkeypatch.setattr(data_conn, 'os', SimpleNamespace(write=write))
    monkeypatch.setattr(
        data_conn,
        'sys',
        SimpleNamespace(
            stdout=stdout, stderr=_HeldStream(2, events), __stdout__=None, __stderr__=None, platform='linux'
        ),
    )
    monkeypatch.setattr(data_conn, '_flush_c_stdio', lambda: events.append(('fflush', None)) or True)
    monkeypatch.setattr(data_conn, 'releaseGlobals', lambda key, global_key: events.append(('release', key)))
    return events, stdout


class _CFunction:
    """A C function as ctypes hands it out: callable, with settable argument and result types."""

    def __init__(self, fn):
        self.fn, self.argtypes, self.restype = fn, None, None

    def __call__(self, *args):
        return self.fn(*args)


@pytest.mark.parametrize(
    ('platform', 'expected'),
    [('linux', [0x10, 0x20]), ('darwin', [0x30, 0x40]), ('win32', [0x11, 0x22])],
)
def test_the_c_runtime_flush_names_stdout_and_stderr_and_never_every_stream(monkeypatch, platform, expected):
    """fflush(NULL) would take every open stream's lock, stdin's too: only the two output streams are flushed."""
    flushed = []
    symbols = {'stdout': 0x10, 'stderr': 0x20, '__stdoutp': 0x30, '__stderrp': 0x40}
    lib = SimpleNamespace(
        fflush=_CFunction(flushed.append), **{'__acrt_iob_func': _CFunction(lambda fd: {1: 0x11, 2: 0x22}[fd])}
    )
    monkeypatch.setattr(data_conn, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(
        data_conn,
        'ctypes',
        SimpleNamespace(
            CDLL=lambda name: lib,
            c_uint=int,
            c_void_p=SimpleNamespace(in_dll=lambda library, name: SimpleNamespace(value=symbols[name])),
        ),
    )

    data_conn._flush_c_stdio()

    assert flushed == expected
    assert None not in flushed


async def _release_marked(token):
    """Send a release of ``_MARKED`` carrying ``token`` (None: no token at all), and return its answer."""
    conn = _make_conn()
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    arguments = {'subcommand': 'release', 'controlId': _MARKED}
    if token is not None:
        arguments['releaseMark'] = token
    return await conn.on_rrext_process({'command': 'rrext_process', 'arguments': arguments})


@pytest.mark.asyncio
async def test_a_release_with_a_token_marks_both_streams_after_what_is_held_above_them_before_it_answers(monkeypatch):
    """No pipe of the control is out: the mark goes on fd 1 and fd 2 at once, after the flushes, before the answer."""
    events, _ = _descriptors(monkeypatch)

    body = await _release_marked(_RELEASE_ID)

    assert body == {'controlId': _MARKED, 'released': True}
    assert events == [('release', _MARKED), ('fflush', None), ('write', 1, _MARK_LINE), ('write', 2, _MARK_LINE)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'token',
    [
        None,  # a server that sends none (an older one, a scoped release)
        '',
        _RELEASE_ID.upper(),
        _RELEASE_ID[:-1],
        _RELEASE_ID + '0',
        _RELEASE_ID + '\n',  # no second line rides a token
        'g' * 32,
        [_RELEASE_ID],
    ],
)
async def test_a_release_with_no_token_or_a_malformed_one_writes_nothing(monkeypatch, token):
    """The engine writes a mark only for 32 lowercase hex digits; anything else is a release as before, unmarked."""
    events, _ = _descriptors(monkeypatch)

    body = await _release_marked(token)

    assert body == {'controlId': _MARKED, 'released': True}
    assert events == [('release', _MARKED)]


@pytest.mark.asyncio
async def test_a_mark_waits_for_the_controls_last_pipe_and_follows_the_teardown_text_still_buffered_then(monkeypatch):
    """
    A slot a binding holds ends at the binding's putPipe, and its endGlobal may print the key then, into a buffer
    above the descriptor: the mark waits for the control's last pipe and goes after that text on fd 1. Another
    control's pipe holds nothing back.
    """
    events, stdout = _descriptors(monkeypatch)
    pipes = data_conn._CONTROL_PIPES
    caller = {'controlId': _MARKED, 'userId': 'u1'}
    pipes.taking(caller)
    pipes.taking(caller)
    pipes.taking({'controlId': '=control/' + 'd' * 32})

    await _release_marked(_RELEASE_ID)
    assert events == [('release', _MARKED)], 'two of its pipes are out: no mark yet'

    pipes.returned(caller)
    assert events == [('release', _MARKED)], 'one of its pipes is still out'

    # The last binding's putPipe ran the slot's endGlobal, which left its line in the stream's buffer
    stdout.held = 'endGlobal closed session placeholder-KEY\n'
    pipes.returned(caller)

    assert events[1:] == [
        ('write', 1, b'endGlobal closed session placeholder-KEY\n'),
        ('fflush', None),
        ('write', 1, _MARK_LINE),
        ('write', 2, _MARK_LINE),
    ]
    pipes.returned(caller)  # a return with nothing out writes nothing more
    assert len(events) == 5


@pytest.mark.asyncio
async def test_a_pipe_the_engine_kept_back_holds_the_mark_until_it_reports_the_give_back(monkeypatch):
    """
    A putPipe that keeps the pipe back leaves the control un-clear, and the engine's report releases the mark.

    This is what the switch waited for. A put that cannot finish the binding's teardown returns before the
    deferred endInstance - and the slot's endGlobal with it - has run, and that end can print the control's
    values. Counting the pipe back there would write the mark while its text was still to come.
    """
    events, stdout = _descriptors(monkeypatch)
    pipes = data_conn._CONTROL_PIPES
    caller = {'controlId': _MARKED, 'userId': 'u1'}
    pipes.taking(caller)

    # The put answered "not free": the pipe is no longer out, but it is kept back
    pipes.returned(caller, pipe_id=7, freed=False)
    await _release_marked(_RELEASE_ID)
    assert events == [('release', _MARKED)], 'the engine still has the pipe: no mark'

    # The deferred end runs and prints into the buffer above the descriptor, and only
    # then does the engine report the give-back
    stdout.held = 'endGlobal closed session placeholder-KEY\n'
    pipes._pipe_freed(7, 3)

    assert events[1:] == [
        ('write', 1, b'endGlobal closed session placeholder-KEY\n'),
        ('fflush', None),
        ('write', 1, _MARK_LINE),
        ('write', 2, _MARK_LINE),
    ], 'the mark follows the teardown text it promises is out'


@pytest.mark.asyncio
async def test_a_mark_asked_for_while_a_pipe_is_kept_back_waits_for_the_report(monkeypatch):
    """The other order: the pipe is kept back, then the release arrives, then the report."""
    events, _ = _descriptors(monkeypatch)
    pipes = data_conn._CONTROL_PIPES
    caller = {'controlId': _MARKED}
    pipes.taking(caller)
    pipes.returned(caller, pipe_id=11, freed=False)

    # mark() itself must see the kept-back pipe, not only returned()
    pipes.mark(_MARKED, _RELEASE_ID)
    assert events == [], 'a mark asked for with a pipe kept back is not written'

    pipes._pipe_freed(11, 1)
    # The writes, not the flush's place among them: the ordering of the flush against
    # the teardown's own text is what the case above pins
    assert [e for e in events if e[0] == 'write'] == [
        ('write', 1, _MARK_LINE),
        ('write', 2, _MARK_LINE),
    ]


@pytest.mark.asyncio
async def test_a_report_for_a_pipe_no_control_waits_on_writes_nothing(monkeypatch):
    """A pipe kept back for a request with no control, or one already accounted for: nothing to do."""
    events, _ = _descriptors(monkeypatch)
    pipes = data_conn._CONTROL_PIPES
    caller = {'controlId': _MARKED}
    pipes.taking(caller)
    pipes.returned(caller, pipe_id=5, freed=False)
    await _release_marked(_RELEASE_ID)

    # Another pipe entirely
    pipes._pipe_freed(6, 1)
    assert events == [('release', _MARKED)], 'a report for another pipe clears nothing'

    # The right one, reported twice: the second finds nothing left to clear
    pipes._pipe_freed(5, 1)
    written = len(events)
    pipes._pipe_freed(5, 1)
    assert len(events) == written, 'a repeated report writes the mark once'


@pytest.mark.asyncio
async def test_a_control_with_one_pipe_out_and_one_kept_back_waits_for_both(monkeypatch):
    """Clear means no pipe out AND none kept back; either one alone holds the mark."""
    events, _ = _descriptors(monkeypatch)
    pipes = data_conn._CONTROL_PIPES
    caller = {'controlId': _MARKED}
    pipes.taking(caller)
    pipes.taking(caller)

    pipes.returned(caller, pipe_id=21, freed=False)
    await _release_marked(_RELEASE_ID)
    assert events == [('release', _MARKED)], 'one out, one kept back'

    # The kept-back one is reported first: a pipe is still out
    pipes._pipe_freed(21, 1)
    assert events == [('release', _MARKED)], 'the other pipe is still out'

    pipes.returned(caller)
    assert [e for e in events if e[0] == 'write'] == [
        ('write', 1, _MARK_LINE),
        ('write', 2, _MARK_LINE),
    ]


def test_the_report_is_installed_once_per_endpoint_and_an_engine_without_it_keeps_masking():
    """
    ``watch`` installs the report once, and an engine that has none leaves a kept-back pipe uncleared.

    An engine without the report is the pre-B73 behaviour and the safe direction: the control's values keep
    masking that engine's later output, which costs masking, where a mark written too early costs a credential
    in the text.
    """
    from ai.modules.data.data_conn import _ControlPipes

    class _Endpoint:
        def __init__(self):
            self.installed = []

        def onPipeFreed(self, fn):  # noqa: N802 (engine method name)
            self.installed.append(fn)

    pipes = _ControlPipes()
    target = _Endpoint()
    pipes.watch(target)
    pipes.watch(target)
    assert len(target.installed) == 1, 'installed once per endpoint'

    class _OlderEngine:
        """No report at all: the attribute is missing, as an older build has it."""

    older = _ControlPipes()
    older.watch(_OlderEngine())  # must not raise
    caller = {'controlId': _MARKED}
    older.taking(caller)
    older.returned(caller, pipe_id=1, freed=False)
    older.mark(_MARKED, _RELEASE_ID)
    assert older._waiting.get(_MARKED) == [_RELEASE_ID], 'the mark waits for a report that never comes'


class _StuckStream(_HeldStream):
    """A stream whose flush fails and keeps its text: the text reaches the descriptor only at a later flush."""

    def flush(self):
        if self.held:
            raise OSError('the buffer could not be written out')


@pytest.mark.asyncio
async def test_no_mark_is_written_while_a_python_streams_teardown_text_is_still_held(monkeypatch):
    """
    A flush that fails keeps the control's teardown text above the descriptor, where a later flush (another
    control's release, the exit) writes it out: a mark now would tell the server that text was all out, and it
    would stop masking it. No mark: the server keeps masking the control until the engine's output ends.
    """
    events, _ = _descriptors(monkeypatch)
    data_conn.sys.stdout = _StuckStream(1, events, 'endGlobal closed session placeholder-KEY\n')

    body = await _release_marked(_RELEASE_ID)

    assert body == {'controlId': _MARKED, 'released': True}
    assert not [event for event in events if event[0] == 'write' and event[2] == _MARK_LINE]


@pytest.mark.asyncio
async def test_no_mark_is_written_while_the_c_runtimes_buffer_may_still_hold_text(monkeypatch):
    events, _ = _descriptors(monkeypatch)
    monkeypatch.setattr(data_conn, '_flush_c_stdio', lambda: events.append(('fflush', None)) and False)

    await _release_marked(_RELEASE_ID)

    assert events == [('release', _MARKED), ('fflush', None)]


@pytest.mark.asyncio
async def test_a_closed_stream_holds_nothing_and_withholds_no_mark(monkeypatch):
    events, _ = _descriptors(monkeypatch)
    closed = _StuckStream(1, events, 'never written')
    closed.closed = True
    data_conn.sys.stdout = closed

    await _release_marked(_RELEASE_ID)

    assert events[-2:] == [('write', 1, _MARK_LINE), ('write', 2, _MARK_LINE)]


@pytest.mark.parametrize(
    ('answer', 'drained'),
    [(0, True), (-1, False)],
)
def test_the_c_runtime_flush_says_whether_its_buffers_went_out(monkeypatch, answer, drained):
    lib = SimpleNamespace(fflush=_CFunction(lambda stream: answer))
    monkeypatch.setattr(data_conn, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(
        data_conn,
        'ctypes',
        SimpleNamespace(
            CDLL=lambda name: lib,
            c_uint=int,
            c_void_p=SimpleNamespace(in_dll=lambda library, name: SimpleNamespace(value=0x10)),
        ),
    )
    assert data_conn._flush_c_stdio() is drained


def test_a_c_runtime_this_cannot_reach_counts_as_not_drained(monkeypatch):
    def unreachable(name):
        raise OSError('no such library')

    monkeypatch.setattr(data_conn, 'sys', SimpleNamespace(platform='linux'))
    monkeypatch.setattr(data_conn, 'ctypes', SimpleNamespace(CDLL=unreachable))
    assert data_conn._flush_c_stdio() is False


def _waiting_conn():
    """A connection whose slots are all taken: an open or a borrowed call waits at the semaphore."""
    conn = _make_conn()
    conn._pipe_sem = asyncio.Semaphore(0)
    conn._thread_count = 1
    conn._pipe_map = {}
    conn._after_reply = {}
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn.build_response = MagicMock(side_effect=lambda request, body=None: body)
    return conn


async def _until_waiting(task):
    """Let ``task`` run up to the semaphore it waits at."""
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done()


@pytest.mark.asyncio
async def test_an_open_waiting_for_a_slot_holds_back_its_controls_release_mark(monkeypatch):
    """
    An open accepted for the control and waiting for a pipe slot counts for it: a full release that arrives
    meanwhile writes no mark, since the open would bind with the caller's configuration after it. Its mark goes
    once the open ends without taking a pipe.
    """
    events, _ = _descriptors(monkeypatch)
    conn = _waiting_conn()
    caller = {'controlId': _MARKED, 'userId': 'u1'}
    opening = asyncio.ensure_future(
        conn._open(
            {'command': 'rrext_process', 'seq': 3, 'arguments': {}},
            {'object': {'name': 'x'}, 'mimeType': 'application/octet-stream', '_caller': caller},
        )
    )
    await _until_waiting(opening)

    await _release_marked(_RELEASE_ID)
    assert events == [('release', _MARKED)], 'an open waits for a slot: no mark yet'

    opening.cancel()
    with pytest.raises(asyncio.CancelledError):
        await opening
    assert events[-2:] == [('write', 1, _MARK_LINE), ('write', 2, _MARK_LINE)]


@pytest.mark.asyncio
async def test_a_borrowed_tool_call_waiting_for_a_slot_holds_back_the_mark_until_it_ends(monkeypatch):
    """The same for a tool call that borrows a pipe: counted from its admission; a cancelled wait gives it back."""
    events, _ = _descriptors(monkeypatch)
    conn = _waiting_conn()
    caller = {'controlId': _MARKED, 'userId': 'u1'}
    calling = asyncio.ensure_future(
        conn._tool(
            {'command': 'rrext_process', 'seq': 4, 'arguments': {}},
            {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': caller},
        )
    )
    await _until_waiting(calling)

    await _release_marked(_RELEASE_ID)
    assert events == [('release', _MARKED)], 'a borrowed call waits for a slot: no mark yet'

    calling.cancel()
    with pytest.raises(asyncio.CancelledError):
        await calling
    assert events[-2:] == [('write', 1, _MARK_LINE), ('write', 2, _MARK_LINE)]
    assert conn._after_reply == {}


@pytest.mark.asyncio
async def test_a_failed_borrowed_tool_calls_mark_waits_for_its_error_reply_to_be_sent(monkeypatch):
    """
    A borrowed call that fails: its pipe is back, but the control's mark waits until the reply carrying the
    error's text has been sent, so that text reaches the server while the control's values still mask it.
    """
    events, _ = _descriptors(monkeypatch)
    conn = _make_conn()
    conn._pipe_sem = asyncio.Semaphore(1)
    conn._thread_count = 1
    conn._after_reply = {}
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)
    conn._emit_tool_trace = lambda *a, **k: None
    monkeypatch.setattr(conn, '_record_hold', lambda started, bytes_in, trace_id=None: None)
    sent = []
    conn._transport = SimpleNamespace(send=AsyncMock(side_effect=lambda message: sent.append(message)))

    pipe = MagicMock(pipeId=2, traceId=77)
    pipe.pipeType.id = 'tool_1'
    pipe.next = None

    def invoke(param):
        # The control's release arrives while the call is out; then the call fails
        data_conn._CONTROL_PIPES.mark(_MARKED, _RELEASE_ID)
        raise RuntimeError('the provider refused key placeholder-KEY')

    pipe.pyInstance.invoke = invoke
    conn._server._target.getPipe.return_value = pipe
    caller = {'controlId': _MARKED, 'userId': 'u1'}
    request = {'command': 'rrext_process', 'seq': 9, 'arguments': {}}

    with pytest.raises(RuntimeError):
        await conn._tool(request, {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': caller})
    assert not [event for event in events if event[0] == 'write' and event[2] == _MARK_LINE], 'no reply yet: no mark'

    # The reply goes, then the mark
    await conn.send({'type': 'response', 'request_seq': 9, 'success': False, 'message': 'failed'})
    assert sent and events[-2:] == [('write', 1, _MARK_LINE), ('write', 2, _MARK_LINE)]
    assert conn._after_reply == {}
    data_conn._TRACE_BINDINGS.pop(77, None)


def test_a_control_hold_counts_once_and_gives_back_once():
    from ai.modules.data.data_conn import _ControlHold, _ControlPipes

    pipes = _ControlPipes()
    original = data_conn._CONTROL_PIPES
    data_conn._CONTROL_PIPES = pipes
    try:
        hold = _ControlHold({'controlId': _MARKED})
        assert pipes._out == {_MARKED: 1}
        hold.give_back()
        hold.give_back()
        assert pipes._out == {}
    finally:
        data_conn._CONTROL_PIPES = original


def test_a_closed_pipe_counts_back_after_its_put_back_and_its_hold(monkeypatch):
    """The close's cleanup: putPipe (which ends the binding's slot) first, then billing, then the control's count."""
    monkeypatch.setattr(data_conn, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn, 'monitorFailed', lambda size: None)
    events = []
    monkeypatch.setattr(
        data_conn,
        '_CONTROL_PIPES',
        # `returned` takes the pipe's id and whether the put freed it (B73), so the
        # stand-in takes them too: a double that does not match refuses the call
        SimpleNamespace(
            returned=lambda caller, pipe_id=None, freed=True: events.append(('returned', caller['controlId'])),
            watch=lambda target: None,
        ),
    )
    conn = _make_conn()
    conn._target.putPipe.side_effect = lambda pipe: events.append('put')
    conn._record_hold = lambda started, bytes_in, trace_id=None: events.append('hold')

    conn._cleanup_pipe(
        DataConnPipe(pipe_id=4, pipe=MagicMock(), trace_id=7, hold_started=1.0, caller={'controlId': _MARKED})
    )

    assert events == ['put', 'hold', ('returned', _MARKED)]


@pytest.mark.asyncio
@pytest.mark.parametrize('get_fails', [False, True])
async def test_a_borrowed_pipe_is_counted_for_its_control_until_its_reply_is_sent(
    fresh_metrics, monkeypatch, get_fails
):
    """A standalone tool call counts for its caller's control from its admission until its reply has been sent."""
    events = []
    monkeypatch.setattr(
        data_conn,
        '_CONTROL_PIPES',
        SimpleNamespace(
            taking=lambda caller: events.append(('taking', caller['controlId'])),
            returned=lambda caller, pipe_id=None, freed=True: events.append(('returned', caller['controlId'])),
            watch=lambda target: None,
        ),
    )
    conn, _ = _tool_conn(events, lambda param: setattr(param, 'output', 'done'))
    conn._transport = SimpleNamespace(send=AsyncMock(side_effect=lambda message: events.append('reply')))
    if get_fails:
        conn._server._target.getPipe.side_effect = RuntimeError('no pipe')

    call = conn._tool(
        {'command': 'rrext_process', 'seq': 2, 'arguments': {}},
        {'tool': 'ask', 'nodeId': 'tool_1', 'input': {}, '_caller': {'userId': 'u1', 'controlId': _MARKED}},
    )
    if get_fails:
        with pytest.raises(RuntimeError, match='no pipe'):
            await call
    else:
        await call
        assert events[-2:] == ['put', ('hold', 21)], 'the pipe is back, the count is not yet'
    assert events[0] == ('taking', _MARKED)
    assert ('returned', _MARKED) not in events

    # The reply goes, then the count
    await conn.send({'type': 'response', 'request_seq': 2, 'success': not get_fails})
    assert events[-2:] == ['reply', ('returned', _MARKED)]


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
