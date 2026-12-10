"""
Unit tests for ai.modules.data.data_conn.DataConn — pure-logic methods.

DataConn handles per-pipe DAP data flow. The async I/O paths (open / write
/ close / disconnect, _monitor_pipes) require deep mock infrastructure;
this test file focuses on the pure-logic and small-state methods:

- ``_determine_lane`` — MIME-type → lane router
- ``_begin`` / ``_end`` — per-lane framing dispatchers
- ``_reset_pipe_activity`` — timestamp setter
- ``_cleanup_pipe`` — pipe lifecycle finaliser (with monitoring side effects)
- ``_write`` / ``_close`` on the text lane — UTF-8 decoding across writes
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from ai.common.sandbox import execute_sandboxed
from ai.common.tool_result import reports_failure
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


def _make_tool_conn(invoke):
    conn = _make_conn()
    pipe = MagicMock()
    pipe.pipeType.id = 'test-node'
    pipe.pyInstance.invoke.side_effect = invoke
    conn._pipe_map = {1: SimpleNamespace(pipe=pipe, pipe_id=1, is_open=True, has_failed=False)}
    conn.build_response = lambda request, body: body
    return conn


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('output', 'expected'),
    [
        ({'exit_code': 1, 'stderr': 'ValueError'}, 'error'),
        ({'timed_out': True, 'stdout': ''}, 'error'),
        ({'status_code': 503, 'status_text': 'unavailable', 'headers': {}}, 'error'),
        ({'exit_code': 0, 'stdout': 'done'}, 'continue'),
        ({'status_code': 200, 'status_text': 'OK', 'headers': {}}, 'continue'),
        ({'exit_code': 1, 'job_id': 13}, 'continue'),
    ],
)
async def test_tool_trace_records_the_returned_outcome(output, expected):
    def invoke(param):
        param.output = output

    conn = _make_tool_conn(invoke)
    conn._emit_tool_trace = MagicMock()
    result = await conn._tool({}, {'tool': 'test', 'nodeId': 'test-node', 'pipe_id': 1})

    assert result['result'] == output
    begin, enter, leave, end = conn._emit_tool_trace.call_args_list
    assert [item.args[0] for item in (begin, enter, leave, end)] == ['BEGIN', 'ENTER', 'LEAVE', 'END']
    assert leave.args[3]['result'] == expected


@pytest.mark.asyncio
async def test_raising_python_script_emits_failed_tool_leave(monkeypatch):
    def invoke(param):
        param.output = execute_sandboxed(param.input['code'])

    conn = _make_tool_conn(invoke)
    monitor = MagicMock()
    monkeypatch.setattr(data_conn, 'monitorOther', monitor)
    response = await conn._tool(
        {},
        {'tool': 'execute', 'nodeId': 'test-node', 'pipe_id': 1, 'input': {'code': "raise ValueError('tool failed')"}},
    )

    output = response['result']
    assert output['exit_code'] == 1
    assert 'ValueError: tool failed' in output['stderr']
    messages = [call.args[1].split('*', 4) for call in monitor.call_args_list]
    assert [op for op, *_ in messages] == ['BEGIN', 'ENTER', 'LEAVE', 'END']
    leave = json.loads(messages[2][4])
    assert leave['data']['output'] == output
    assert leave['result'] == 'error'


def test_deep_runner_output_reports_the_innermost_failure():
    result = {'ok': False}
    for _ in range(sys.getrecursionlimit() + 1):
        result = {'stdout': '', 'exit_code': 0, 'result': result}
    assert reports_failure(result)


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


def _make_pipe_conn(lane, mime_type='text/plain'):
    """Build a DataConnPipe stand-in with the bare attributes _begin/_end use."""
    pipe = MagicMock()
    return SimpleNamespace(
        pipe=pipe, lane=lane, mime_type=mime_type, text_decoder=None, text_parts=None, has_failed=False
    )


def test_begin_audio_calls_writeAudio_with_begin_action():
    """The audio lane writes an AVI_ACTION.BEGIN to the pipe."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('audio', 'audio/wav')
    conn._begin(pipe_conn)
    pipe_conn.pipe.writeAudio.assert_called_once_with(AVI_ACTION.BEGIN, 'audio/wav')


def test_begin_video_calls_writeVideo_with_begin_action():
    """The video lane writes an AVI_ACTION.BEGIN."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('video', 'video/mp4')
    conn._begin(pipe_conn)
    pipe_conn.pipe.writeVideo.assert_called_once_with(AVI_ACTION.BEGIN, 'video/mp4')


def test_begin_image_calls_writeImage_with_begin_action():
    """The image lane writes an AVI_ACTION.BEGIN."""
    from rocketlib import AVI_ACTION

    conn = _make_conn()
    pipe_conn = _make_pipe_conn('image', 'image/png')
    conn._begin(pipe_conn)
    pipe_conn.pipe.writeImage.assert_called_once_with(AVI_ACTION.BEGIN, 'image/png')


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
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False)
    body = '{"name": "Zoë"}'.encode('utf-8')
    cut = body.index('ë'.encode('utf-8')) + 1  # inside the two-byte ë
    conn._write_text(pipe_conn, body[:cut])
    conn._write_text(pipe_conn, body[cut:])
    conn._flush_text(pipe_conn)
    pipe_conn.pipe.writeText.assert_called_once_with('{"name": "Zoë"}')


def test_a_chunked_text_body_is_written_once_when_complete():
    """Two chunks make one writeText, so a `question` node asks one question, not two halves."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False)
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
    pipe_conn = SimpleNamespace(pipe=MagicMock(), text_decoder=None, text_parts=None, has_failed=False)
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
        pipe=MagicMock(), lane='text', mime_type='text/plain', text_decoder=None, text_parts=None, has_failed=False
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
        await conn._close({'command': 'rrext_process'}, {'pipe_id': 1})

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

    assert await conn._close({'command': 'rrext_process'}, {'pipe_id': 1}) == {'success': True}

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
        pipe=MagicMock(),
        pipe_id='p-1',
        size=None,
        written=0,
        has_failed=False,
        entry=None,
    )

    conn._cleanup_pipe(pipe_conn)  # must not raise
    conn.debug_message.assert_called()


def test_cleanup_pipe_handles_missing_pipe_object():
    """If the conn_pipe has no actual pipe, putPipe is not called and no exception bubbles."""
    conn = _make_conn()
    pipe_conn = SimpleNamespace(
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
    conn_pipe = DataConnPipe(
        pipe_id=1, pipe=MagicMock(), mime_type='text/plain', lane='text', is_open=True, entry=entry
    )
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
    await conn._write({}, {'pipe_id': 1, 'data': data[:1]})
    await conn._write({}, {'pipe_id': 1, 'data': data[1:]})
    await conn._close({}, {'pipe_id': 1})

    assert _written_text(conn_pipe) == 'Привет, мир'
    assert not conn_pipe.has_failed


@pytest.mark.asyncio
async def test_write_text_one_byte_at_a_time_sends_no_empty_text(monkeypatch):
    """A write that holds only part of a character sends nothing downstream."""
    conn, conn_pipe = _make_text_conn(monkeypatch)

    for byte in 'あいう'.encode('utf-8'):
        await conn._write({}, {'pipe_id': 1, 'data': bytes([byte])})
    await conn._close({}, {'pipe_id': 1})

    assert _written_text(conn_pipe) == 'あいう'
    assert all(call.args[0] for call in conn_pipe.pipe.writeText.call_args_list)


@pytest.mark.asyncio
async def test_write_text_still_rejects_bytes_that_are_not_utf8(monkeypatch):
    """A byte that can never start a character fails the write at once."""
    conn, conn_pipe = _make_text_conn(monkeypatch)

    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipe_id': 1, 'data': b'ok \xff'})

    assert conn_pipe.has_failed


@pytest.mark.asyncio
async def test_close_after_whole_text_closes_the_pipe(monkeypatch):
    """A text that ends on a character boundary closes normally."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipe_id': 1, 'data': 'Привет'.encode('utf-8')})

    result = await conn._close({}, {'pipe_id': 1})

    assert result['objectId'] == 'obj-1'
    conn_pipe.pipe.close.assert_called_once_with()
    assert not conn_pipe.has_failed


@pytest.mark.asyncio
async def test_close_fails_text_that_ends_inside_a_character(monkeypatch):
    """A body cut inside its last character fails the close; the pipe still goes back."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipe_id': 1, 'data': 'ok П'.encode('utf-8')[:-1]})

    with pytest.raises(UnicodeDecodeError):
        await conn._close({}, {'pipe_id': 1})

    assert conn_pipe.has_failed
    conn._target.putPipe.assert_called_once_with(conn_pipe.pipe)


@pytest.mark.asyncio
async def test_close_after_a_failed_write_does_not_raise_a_second_error(monkeypatch):
    """A pipe whose write already failed closes as before, without a new decode error."""
    conn, conn_pipe = _make_text_conn(monkeypatch)
    await conn._write({}, {'pipe_id': 1, 'data': 'П'.encode('utf-8')[:1]})
    with pytest.raises(UnicodeDecodeError):
        await conn._write({}, {'pipe_id': 1, 'data': b'\xff'})

    result = await conn._close({}, {'pipe_id': 1})

    assert result['objectId'] == 'obj-1'
    conn_pipe.pipe.close.assert_called_once_with()
