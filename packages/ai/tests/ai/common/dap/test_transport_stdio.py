"""
Unit tests for ai.common.dap.transport_stdio.TransportStdio._process_message.

_process_message is the protocol parser that turns each line from a task
engine's stdio stream into a structured DAP event. Tests instantiate a real
TransportStdio (no subprocess) and replace its dispatch callbacks
(``_transport_receive``, ``_transport_disconnected``, ``_debug_message``)
with mocks, then drive the parser with one fixture string per message type.

Each test asserts the **dispatched event payload**, not the internal regex.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json

import pytest

from ai.common.dap import transport_stdio
from ai.common.dap.transport_stdio import TransportStdio


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Stub(TransportStdio):
    """
    TransportStdio with a no-op base init so tests can drive _process_message
    in isolation. Collects every dispatched message into ``self.events`` and
    every disconnect call into ``self.disconnects``.
    """

    def __init__(self):
        """Set up empty event log + disconnect log without invoking the parent init."""
        # NOTE: skip TransportBase.__init__ entirely; nothing below it is used
        # by _process_message.
        self.events: list = []
        self.disconnects: list = []
        self._process = None
        self._exit_judging = None

    async def _transport_receive(self, message):
        """Capture a dispatched event for assertion."""
        self.events.append(message)

    async def _transport_disconnected(self, reason='', has_error=False):
        """Capture a disconnect call for assertion."""
        self.disconnects.append({'reason': reason, 'has_error': has_error})

    def _debug_message(self, *args, **kwargs):
        """No-op; tests do not assert on debug output."""


class _Process:
    """The slice of an asyncio Process an exit line reads: its return code and wait()."""

    def __init__(self, returncode=None):
        """A process that has exited with ``returncode``, or is still running when it is None."""
        self.returncode = returncode
        self.waited = 0

    async def wait(self):
        """Return at once when the process has exited; otherwise never (the bound ends the wait)."""
        self.waited += 1
        if self.returncode is None:
            await asyncio.Event().wait()
        return self.returncode


async def _drive(message, *, channel='stdout', process=None):
    """
    Construct a stub, run ``_process_message`` against ``message``, and return
    the (events, disconnects) tuple captured during the call.

    Args:
        message: protocol line to parse.
        channel: 'stdout' or 'stderr' — currently unused by the parser but
            forwarded to keep tests honest if the signature ever changes.
        process: the stub's process (a ``_Process``), read by an exit line.

    Returns:
        tuple[list[dict], list[dict]]: dispatched events and disconnect calls.
    """
    stub = _Stub()
    stub._process = process
    await TransportStdio._process_message(stub, channel, message)
    # An exit line is judged on a task of its own (the reader goes on): its outcome is in once that task is done
    if stub._exit_judging is not None:
        await stub._exit_judging
    return stub.events, stub.disconnects


def _single_event(events):
    """Assert exactly one event was dispatched and return its dict."""
    assert len(events) == 1, f'expected exactly one event, got {events!r}'
    return events[0]


# ---------------------------------------------------------------------------
# Sentinels
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_none_message_is_silently_dropped():
    """End-of-stream (message=None) is a no-op: no event, no disconnect."""
    events, disconnects = await _drive(None)
    assert events == []
    assert disconnects == []


# ---------------------------------------------------------------------------
# >OBJ — object processing status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_obj_message_decodes_hex_size_and_name():
    """A well-formed OBJ line yields apaevt_status_object with hex-decoded size."""
    events, _ = await _drive('>OBJ*FF*my-object')
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_object'
    assert event['body'] == {'object': 'my-object', 'size': 0xFF}


@pytest.mark.asyncio
async def test_obj_message_with_non_hex_size_is_malformed():
    """A non-hex size triggers the malformed-OBJ output event."""
    events, _ = await _drive('>OBJ*not-hex*name')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Malformed OBJ message' in event['body']['output']


@pytest.mark.asyncio
async def test_obj_message_too_few_fields_is_incomplete():
    """Fewer than three '*'-separated fields yields an incomplete-OBJ output."""
    events, _ = await _drive('>OBJ*FF')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Incomplete OBJ message' in event['body']['output']


# ---------------------------------------------------------------------------
# >CNT — statistical counters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cnt_message_decodes_all_hex_counters():
    """A well-formed CNT line decodes every counter as a hex integer.

    Dict-equality assertion pins the **exact** shape of the body. Any new
    counter added to the source without updating this expected dict makes
    the test fail, forcing the developer to update both sides at once.
    """
    # >CNT*total_size*total_count*completed_size*completed_count*failed_size*
    # failed_count*words_size*words_count*rate_size*rate_count
    raw = '>CNT*A*B*C*D*E*F*1*2*3*4'
    events, _ = await _drive(raw)
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_counts'
    assert event['body'] == {
        'totalSize': 0xA,
        'totalCount': 0xB,
        'completedSize': 0xC,
        'completedCount': 0xD,
        'failedSize': 0xE,
        'failedCount': 0xF,
        'wordsSize': 0x1,
        'wordsCount': 0x2,
        'rateSize': 0x3,
        'rateCount': 0x4,
    }


@pytest.mark.asyncio
async def test_cnt_message_too_short_is_incomplete():
    """Fewer than eleven fields yields an incomplete-CNT output event."""
    events, _ = await _drive('>CNT*A*B*C')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Incomplete CNT message' in event['body']['output']


@pytest.mark.asyncio
async def test_cnt_message_non_hex_field_is_malformed():
    """A non-hex field anywhere in the CNT line triggers the malformed path."""
    raw = '>CNT*A*B*C*D*E*F*1*2*not-hex*4'
    events, _ = await _drive(raw)
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Malformed CNT message' in event['body']['output']


# ---------------------------------------------------------------------------
# >ERR — error message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_err_message_extracts_text_after_star():
    """ERR yields apaevt_status_error with the text after '*'."""
    events, _ = await _drive('>ERR*disk full')
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_error'
    assert event['body'] == {'message': 'disk full'}


@pytest.mark.asyncio
async def test_err_message_with_empty_text_emits_empty_message():
    """'>ERR*' (matches the prefix but has no payload) yields message=''."""
    events, _ = await _drive('>ERR*')
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_error'
    assert event['body'] == {'message': ''}


# ---------------------------------------------------------------------------
# >WRN — warning message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_wrn_message_extracts_text_after_star():
    """WRN yields apaevt_status_warning with the message text."""
    events, _ = await _drive('>WRN*disk almost full')
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_warning'
    assert event['body'] == {'message': 'disk almost full'}


# ---------------------------------------------------------------------------
# >DL — download / pip install info (JSON)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dl_message_dispatches_status_download():
    """A valid DL line emits apaevt_status_download with name/status/error keys."""
    payload = {'name': 'pkg', 'status': 'installing', 'error': []}
    events, _ = await _drive('>DL*' + json.dumps(payload))
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_download'
    assert event['body'] == {'info': payload}


@pytest.mark.asyncio
async def test_dl_message_bad_json_is_malformed():
    """Invalid JSON after the '*' is reported as a malformed-DL output event."""
    events, _ = await _drive('>DL*{not-valid}')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Malformed DL message' in event['body']['output']


# ---------------------------------------------------------------------------
# >USR — user-facing prompt JSON
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_usr_message_parses_json_payload():
    """USR yields apaevt_status_user with the parsed JSON value."""
    notes = [{'msg': 'enter value'}]
    events, _ = await _drive('>USR*' + json.dumps(notes))
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_user'
    assert event['body'] == {'notes': notes}


@pytest.mark.asyncio
async def test_usr_message_empty_payload_defaults_to_empty_list():
    """When the payload is missing entirely, the notes default to an empty list."""
    events, _ = await _drive('>USR*')
    event = _single_event(events)
    assert event['event'] == 'output'  # bad-JSON path: empty body triggers parser error
    assert 'Malformed USR message' in event['body']['output']


@pytest.mark.asyncio
async def test_usr_message_parses_stamped_object_with_trace_id():
    """Stamped USR object preserves traceId and notes in apaevt_status_user (R14-C01-18-b2)."""
    notes = [{'nodeId': 'probe_1', 'note': 'A-only'}]
    events, _ = await _drive('>USR*' + json.dumps({'traceId': 7, 'notes': notes}))
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_user'
    assert event['body'] == {'notes': notes, 'traceId': 7}


@pytest.mark.asyncio
async def test_usr_message_rejects_object_with_non_list_notes():
    """Stamped USR object with missing or non-list notes is reported as malformed."""
    for bad in ({'traceId': 7, 'notes': 'bad'}, {'traceId': 7}):
        events, _ = await _drive('>USR*' + json.dumps(bad))
        event = _single_event(events)
        assert event['event'] == 'output'
        assert 'Malformed USR message' in event['body']['output']


# ---------------------------------------------------------------------------
# >MET — metrics JSON
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['DL', 'USR', 'MET', 'INF'])
async def test_a_json_line_nested_too_deeply_is_reported_as_malformed(kind):
    """json.loads raises RecursionError, not ValueError, past its depth limit: the line is malformed all the same."""
    depth = 10_000
    try:
        events, _ = await _drive(f'>{kind}*' + '[' * depth + ']' * depth)
    except RecursionError:
        events = None
    assert events is not None, f'a deeply nested {kind} line escaped the parser'
    event = _single_event(events)
    assert event['event'] == 'output'
    assert f'Malformed {kind} message' in event['body']['output']


@pytest.mark.asyncio
async def test_met_message_parses_json_metrics():
    """MET yields apaevt_status_metrics with the parsed JSON."""
    metrics = {'cpu': 12.5, 'memory_mb': 128}
    events, _ = await _drive('>MET*' + json.dumps(metrics))
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_metrics'
    assert event['body'] == {'metrics': metrics}


# ---------------------------------------------------------------------------
# >INF — info JSON
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_inf_message_parses_json_info():
    """INF yields apaevt_status_info with the parsed JSON."""
    info = {'version': '1.0', 'build': 'abc'}
    events, _ = await _drive('>INF*' + json.dumps(info))
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_info'
    assert event['body'] == {'info': info}


# ---------------------------------------------------------------------------
# >SVC — service status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('flag, expected', [('1', True), ('0', False)])
@pytest.mark.asyncio
async def test_svc_message_decodes_boolean_flag(flag, expected):
    """SVC*1 means service up; SVC*0 means service down."""
    events, _ = await _drive('>SVC*' + flag)
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_state'
    assert event['body'] == {'service': expected}


@pytest.mark.asyncio
async def test_svc_message_non_numeric_is_malformed():
    """Non-int values in SVC produce a malformed-SVC output event."""
    events, _ = await _drive('>SVC*maybe')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Malformed SVC message' in event['body']['output']


# ---------------------------------------------------------------------------
# >JOB — job status text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_job_message_dispatches_status_message():
    """JOB yields apaevt_status_message with the text after '*'."""
    events, _ = await _drive('>JOB*running 50%')
    event = _single_event(events)
    assert event['event'] == 'apaevt_status_message'
    assert event['body'] == {'message': 'running 50%'}


# ---------------------------------------------------------------------------
# >DBG — debug command trace
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dbg_message_parses_all_fields():
    """A well-formed DBG line decodes op + ids + JSON trace.

    Dict-equality pins the body shape: a new key added on the source side
    without updating this expected dict will make the test fail. No
    totalPipes: the engine does not report its pipe count to a holder.
    """
    trace = {'frame': 1}
    raw = '>DBG*ENTER*A*prompt_1*1F*' + json.dumps(trace)
    events, _ = await _drive(raw)
    event = _single_event(events)
    assert event['event'] == 'apaevt_trace'
    assert event['body'] == {
        'op': 'enter',  # lowercased by the parser
        'pipeId': 0xA,
        'componentId': 'prompt_1',
        'traceId': 0x1F,
        'trace': trace,
    }


@pytest.mark.asyncio
async def test_dbg_message_has_no_snake_keys():
    """The trace body is camelCase end to end: no id / pipe_id / trace_id survive."""
    events, _ = await _drive('>DBG*BEGIN*0*file.txt*5*{}')
    body = _single_event(events)['body']
    assert not {'id', 'pipe_id', 'trace_id'} & set(body)


@pytest.mark.asyncio
async def test_dbg_message_invalid_trace_json_is_dropped_silently():
    """If the trace blob is not valid JSON, trace is replaced with {}."""
    raw = '>DBG*LEAVE*A*prompt_1*1F*not-json'
    events, _ = await _drive(raw)
    event = _single_event(events)
    assert event['event'] == 'apaevt_trace'
    assert event['body']['trace'] == {}


@pytest.mark.asyncio
async def test_dbg_message_too_few_fields_is_malformed():
    """Fewer than six '*'-separated fields hits the malformed-DBG output path."""
    events, _ = await _drive('>DBG*STEP*A*B*{}')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert 'Malformed DBG message' in event['body']['output']


# ---------------------------------------------------------------------------
# >EXIT — process exit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exit_message_of_a_process_that_exited_dispatches_event_and_disconnect():
    """An EXIT line from a process that exited 0 yields apaevt_exit with its code + a clean disconnect."""
    events, disconnects = await _drive('>EXIT*0*ok', process=_Process(0))
    event = _single_event(events)
    assert event['event'] == 'apaevt_exit'
    assert event['body'] == {'exitCode': 0, 'message': 'ok', 'crash': False}
    assert len(disconnects) == 1
    assert disconnects[0]['has_error'] is False


@pytest.mark.parametrize(
    'line, returncode',
    [
        # The text claims success; the process failed
        ('>EXIT*0*ok', 3),
        # The text claims a failure; the process exited 0
        ('>EXIT*FF*failed', 0),
        ('>EXIT*CANCELLED*user stop*x', 0),
        ('>EXIT*WHAT*broken', 7),
    ],
)
@pytest.mark.asyncio
async def test_exit_message_code_is_the_operating_systems_never_the_text(line, returncode):
    """The exit code and whether the disconnect is an error come from the process's return code."""
    events, disconnects = await _drive(line, process=_Process(returncode))
    assert events[0]['body']['exitCode'] == returncode
    assert disconnects == [{'reason': disconnects[0]['reason'], 'has_error': returncode != 0}]


@pytest.mark.asyncio
async def test_exit_message_crash_marks_a_crash_only_when_the_process_failed():
    """The Crash code labels a crash, with its console line, only when the return code is a failure."""
    events, disconnects = await _drive('>EXIT*Crash*boom*place', process=_Process(0xC0000005))
    assert events[0]['body'] == {'exitCode': 0xC0000005, 'message': 'boom', 'crash': True}
    assert events[1]['body']['output'] == 'Unexpected termination: boom\n'
    assert disconnects[0]['has_error'] is True

    events, disconnects = await _drive('>EXIT*Crash*boom*place', process=_Process(0))
    assert _single_event(events)['body'] == {'exitCode': 0, 'message': 'boom', 'crash': False}
    assert disconnects[0]['has_error'] is False


@pytest.mark.asyncio
async def test_exit_message_too_short_dispatches_incomplete_event_and_disconnect():
    """'>EXIT*' (matches the prefix but lacks fields) hits the incomplete-exit branch."""
    events, disconnects = await _drive('>EXIT*', process=_Process(1))
    event = _single_event(events)
    assert event['event'] == 'apaevt_exit'
    assert event['body']['message'] == 'Incomplete exit message'
    assert disconnects[0]['has_error'] is True


@pytest.mark.parametrize('line', ['>EXIT*0*bye', '>EXIT*Crash*boom*x', '>EXIT*'])
@pytest.mark.asyncio
async def test_exit_message_of_a_running_process_is_ignored_after_the_bound(monkeypatch, line):
    """A process still running after the bound did not send the line: reported, no exit, no disconnect."""
    monkeypatch.setattr(transport_stdio, 'CONST_EXIT_FRAME_WAIT_SECONDS', 0.05)
    process = _Process(None)
    events, disconnects = await _drive(line, channel='stderr', process=process)
    assert process.waited == 1
    assert events == [{'type': 'event', 'event': 'apaevt_exit_ignored', 'body': {'channel': 'stderr'}}]
    assert disconnects == []


@pytest.mark.asyncio
async def test_exit_message_with_no_process_known_is_ignored():
    """No process to ask: the line cannot be believed."""
    events, disconnects = await _drive('>EXIT*0*bye')
    assert [e['event'] for e in events] == ['apaevt_exit_ignored'] and disconnects == []


async def _judged_with_a_late_source(monkeypatch, process):
    """A stub whose exit source (a pod's launch) has no code past the bound, after it judged an exit line."""
    monkeypatch.setattr(transport_stdio, 'CONST_EXIT_FRAME_WAIT_SECONDS', 0.05)
    stub = _Stub()
    stub._process = process
    source = _Process(None)
    stub.set_exit_source(source)
    await TransportStdio._process_message(stub, 'stdout', '>EXIT*Crash*boom*x')
    await stub._exit_judging
    return stub, source


@pytest.mark.parametrize(
    'code, bodies',
    [
        (
            139,
            [
                {'exitCode': 139, 'message': 'boom', 'crash': True},
                {'category': 'console', 'output': 'Unexpected termination: boom\n'},
            ],
        ),
        (None, []),
    ],
    ids=['code-came', 'code-never-came'],
)
@pytest.mark.asyncio
async def test_an_exit_line_whose_process_ended_before_its_sources_code_is_kept_for_that_code(
    monkeypatch, code, bodies
):
    """The process carrying the stdio has ended, its exit source's code is late: kept, then told with the code, once."""
    stub, source = await _judged_with_a_late_source(monkeypatch, _Process(0))
    # Nothing yet, and no disconnect: the end of the output ends the run
    assert stub.events == [] and stub.disconnects == []

    source.returncode = code
    await stub.settle_exit()
    await stub.settle_exit()
    assert [e['body'] for e in stub.events] == bodies and stub.disconnects == []


@pytest.mark.asyncio
async def test_an_exit_line_whose_process_still_runs_is_ignored_with_an_exit_source_too(monkeypatch):
    """A late exit source keeps no line of a process still running: a node printed it."""
    stub, source = await _judged_with_a_late_source(monkeypatch, _Process(None))
    assert stub.events == [{'type': 'event', 'event': 'apaevt_exit_ignored', 'body': {'channel': 'stdout'}}]

    source.returncode = 0
    await stub.settle_exit()
    assert len(stub.events) == 1 and stub.disconnects == []


@pytest.mark.asyncio
@pytest.mark.full
async def test_an_exit_line_never_stalls_the_reader_and_one_is_judged_at_a_time(monkeypatch):
    """A forged line from a running process returns at once; repeats while one is judged start nothing new."""
    monkeypatch.setattr(transport_stdio, 'CONST_EXIT_FRAME_WAIT_SECONDS', 0.5)
    stub = _Stub()
    stub._process = _Process(None)

    # Step 1: the reader is handed back at once, long before the bound
    started = asyncio.get_running_loop().time()
    await TransportStdio._process_message(stub, 'stdout', '>EXIT*0*bye')
    assert asyncio.get_running_loop().time() - started < 0.2
    first = stub._exit_judging
    await asyncio.sleep(0)  # the judgement starts waiting for the process
    assert first is not None and not first.done()

    # Step 2: more forged lines meanwhile are dropped; the next ordinary line is read at once
    for _ in range(5):
        await TransportStdio._process_message(stub, 'stdout', '>EXIT*0*again')
    assert stub._exit_judging is first and stub._process.waited == 1
    await TransportStdio._process_message(stub, 'stdout', '>USR*["still read"]')
    assert [e['event'] for e in stub.events] == ['apaevt_status_user']

    # Step 3: the one judgement ends as forged, with no disconnect
    await first
    assert [e['event'] for e in stub.events] == ['apaevt_status_user', 'apaevt_exit_ignored'] and stub.disconnects == []


# ---------------------------------------------------------------------------
# >SSE — server-sent event JSON
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sse_message_parses_json_payload():
    """SSE yields apaevt_sse with the decoded JSON body."""
    payload = {'pipeId': 1, 'traceId': 7, 'message': 'hello', 'data': {}}
    events, _ = await _drive('>SSE*' + json.dumps(payload))
    event = _single_event(events)
    assert event['event'] == 'apaevt_sse'
    assert event['body'] == payload


@pytest.mark.asyncio
async def test_sse_message_bad_json_is_silently_dropped():
    """Malformed JSON in an SSE line is logged but does not emit an event."""
    events, _ = await _drive('>SSE*{bad}')
    assert events == []  # no dispatched event


# ---------------------------------------------------------------------------
# Unknown control + regular console output
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unknown_control_message_emits_output_event():
    """Any '>'-prefixed line we do not recognize falls through to a console output."""
    events, _ = await _drive('>UNKNOWN*x*y')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert event['body']['category'] == 'console'
    assert 'Unknown control' in event['body']['output']


@pytest.mark.asyncio
async def test_regular_text_becomes_console_output():
    """A line without a '>' prefix is treated as ordinary console output."""
    events, _ = await _drive('hello from subprocess')
    event = _single_event(events)
    assert event['event'] == 'output'
    assert event['body'] == {'category': 'console', 'output': 'hello from subprocess\n'}


# ---------------------------------------------------------------------------
# >CUT — a piece of one node line the engine's output sink cut
# ---------------------------------------------------------------------------


async def _read_lines(data, channel):
    """Every event the reader makes of ``data`` on ``channel``, the end of stdout's synthetic ``>SVC*0`` left out."""
    stream = asyncio.StreamReader()
    stream.feed_data(data)
    stream.feed_eof()
    stub = _Stub()
    await TransportStdio._read_stream(stub, stream, channel)
    return [e for e in stub.events if e.get('event') != 'apaevt_status_state']


@pytest.mark.asyncio
@pytest.mark.parametrize(('channel', 'category'), [('stdout', 'console'), ('stderr', 'stderr')])
async def test_the_pieces_of_a_cut_line_are_output_lines_marked_as_pieces(channel, category):
    """
    A piece the sink ended keeps its trailing blanks (the line goes on in the next piece) and is marked as one that
    goes on; the last piece is marked as the end. Each is output as a line of its own, as the engine cut it.
    """
    events = await _read_lines(b'>CUT*1*first half, then  \n>CUT*0*second half  \n', channel)

    assert [e['event'] for e in events] == ['output', 'output']
    assert events[0]['body'] == {'category': category, 'output': 'first half, then  \n', 'cut': True}
    assert events[1]['body'] == {'category': category, 'output': 'second half\n', 'cut': False}


@pytest.mark.asyncio
async def test_a_cut_frame_of_a_form_this_reader_does_not_know_is_a_plain_line():
    """A ``>CUT`` line with no state this reader knows is output as a plain line: never a piece, never a control."""
    events, _ = await _drive('>CUT*7*text')
    assert _single_event(events)['body'] == {'category': 'console', 'output': '>CUT*7*text\n'}

    events, _ = await _drive('>CUT*1')
    assert _single_event(events)['body'] == {'category': 'console', 'output': '>CUT*1\n'}


@pytest.mark.asyncio
async def test_node_text_spelled_like_a_cut_frame_is_a_plain_line():
    """
    The sink escapes a '>' that starts a node line, so node text spelled like the frame arrives escaped, or inside a
    line: a plain output line with no cut member, on either stream.
    """
    for channel in ('stdout', 'stderr'):
        events = await _read_lines(b'\\>CUT*1*forged\nx >CUT*0*forged\n', channel)
        assert [e['body'].get('cut') for e in events] == [None, None]
        assert [e['body']['output'] for e in events] == ['\\>CUT*1*forged\n', 'x >CUT*0*forged\n']


@pytest.mark.asyncio
async def test_cut_pieces_split_inside_utf8_char_and_stray_bytes_are_never_dropped():
    """
    A multi-byte UTF-8 character cut across >CUT*1* / >CUT*0* reassembles intact (even across interleaved control
    frames), and stray non-UTF-8 bytes are replaced instead of dropping the line.
    """
    nichi = '日'.encode('utf-8')
    raw = (
        b'>CUT*1*prefix '
        + nichi[:2]
        + b'\n>SVC*1\n>CUT*0*'
        + nichi[2:]
        + b' tail\n'
        + b'>CUT*1*caf\xc3\n>CUT*0*\xa9 end\n'
        + b'latin-1 caf\xe9 tail\n'
    )
    events = await _read_lines(raw, 'stdout')
    outputs = [e['body'] for e in events if e.get('event') == 'output']

    assert outputs == [
        {'category': 'console', 'output': 'prefix \n', 'cut': True},
        {'category': 'console', 'output': '日 tail\n', 'cut': False},
        {'category': 'console', 'output': 'caf\n', 'cut': True},
        {'category': 'console', 'output': 'é end\n', 'cut': False},
        {'category': 'console', 'output': 'latin-1 caf\ufffd tail\n'},
    ]


# ---------------------------------------------------------------------------
# Constructor — basic shape
# ---------------------------------------------------------------------------


def test_constructor_without_subprocess():
    """TransportStdio with no subprocess argument stores None and empty tasks."""
    transport = TransportStdio()
    assert transport._process is None
    assert transport._stdout_task is None
    assert transport._stderr_task is None


def test_constructor_with_subprocess_argument():
    """TransportStdio remembers the subprocess passed at construction."""
    fake_proc = object()  # any sentinel — TransportBase does not introspect it
    transport = TransportStdio(subprocess=fake_proc)
    assert transport._process is fake_proc


# ---------------------------------------------------------------------------
# connect — type validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_connect_rejects_non_subprocess():
    """connect() rejects a subprocess argument that is not an asyncio.subprocess.Process."""
    transport = TransportStdio(subprocess=object())  # not a real Process
    with pytest.raises(ValueError, match='asyncio.subprocess.Process'):
        await transport.connect()


# ---------------------------------------------------------------------------
# send — protocol framing + error paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_writes_json_with_newline(monkeypatch):
    """send() JSON-encodes the message and appends a newline before writing to stdin."""
    transport = TransportStdio()
    transport._connected = True

    written = []

    class _Stdin:
        """In-memory stdin double that records what was written."""

        def write(self, data):
            """Record the bytes written so the test can inspect them."""
            written.append(data)

        async def drain(self):
            """No-op — matches asyncio.StreamWriter.drain signature."""

    # Bypass is_connected() — it checks self._process.returncode by default.
    monkeypatch.setattr(transport, 'is_connected', lambda: True)

    fake_proc = type('P', (), {})()
    fake_proc.stdin = _Stdin()
    transport._process = fake_proc

    await transport.send({'command': 'pause', 'n': 1})

    assert len(written) == 1
    assert written[0].endswith(b'\n')
    payload = json.loads(written[0].decode('utf-8').strip())
    assert payload == {'command': 'pause', 'n': 1}


@pytest.mark.asyncio
async def test_send_raises_when_not_connected():
    """If the transport is not connected, send() raises ConnectionError."""
    transport = TransportStdio()
    transport._connected = False
    with pytest.raises(ConnectionError, match='not connected'):
        await transport.send({'command': 'whatever'})


@pytest.mark.asyncio
async def test_send_raises_when_stdin_missing(monkeypatch):
    """A connected transport with no stdin yields a clear ConnectionError."""
    transport = TransportStdio()
    transport._connected = True
    monkeypatch.setattr(transport, 'is_connected', lambda: True)
    fake_proc = type('P', (), {})()
    fake_proc.stdin = None
    transport._process = fake_proc

    with pytest.raises(ConnectionError, match='stdin not available'):
        await transport.send({'command': 'x'})


# ---------------------------------------------------------------------------
# disconnect — cleans up tasks and process state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_disconnect_is_safe_when_already_disconnected():
    """disconnect() on an unconnected transport is a no-op."""
    transport = TransportStdio()
    transport._connected = False
    await transport.disconnect()  # must not raise
    assert transport._process is None


# ---------------------------------------------------------------------------
# _read_stream — line parsing + oversized-line recovery (crash hardening)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_stream_processes_normal_lines_in_order():
    """Normal-traffic regression: each newline-delimited message is parsed."""
    reader = asyncio.StreamReader()
    reader.feed_data(b'>SVC*1\n>JOB*hello\n')
    reader.feed_eof()

    stub = _Stub()
    await TransportStdio._read_stream(stub, reader, 'stderr')

    kinds = [e.get('event') for e in stub.events]
    assert kinds == ['apaevt_status_state', 'apaevt_status_message']


@pytest.mark.asyncio
async def test_read_stream_skips_oversized_line_and_keeps_going():
    """Regression: a line over the reader limit is skipped, not fatal to the reader."""
    reader = asyncio.StreamReader(limit=64)
    # oversized line + newline, then a normal message
    reader.feed_data(b'X' * 500 + b'\n' + b'>SVC*1\n')
    reader.feed_eof()

    stub = _Stub()
    await TransportStdio._read_stream(stub, reader, 'stderr')

    assert any(e.get('event') == 'apaevt_status_state' for e in stub.events), (
        f'message after the oversized line was not processed: {stub.events!r}'
    )


class _Exiting:
    """A process that exits right behind its exit line, the operating system reporting it a moment later."""

    def __init__(self, returncode, delay):
        """Exit with ``returncode``, reported ``delay`` seconds after the wait starts."""
        self.returncode = None
        self._code = returncode
        self._delay = delay

    async def wait(self):
        """The exit, as the operating system reports it after the delay."""
        await asyncio.sleep(self._delay)
        self.returncode = self._code
        return self._code


class _Ordered(_Stub):
    """The stub, keeping events and disconnects in the one order they happened."""

    def __init__(self):
        """Empty logs."""
        super().__init__()
        self.order: list = []

    async def _transport_receive(self, message):
        """Log the event, in order."""
        self.events.append(message)
        self.order.append(('event', message.get('event')))

    async def _transport_disconnected(self, reason='', has_error=False):
        """Log the disconnect, in order."""
        self.disconnects.append({'reason': reason, 'has_error': has_error})
        self.order.append(('disconnect', reason))


@pytest.mark.asyncio
async def test_the_end_of_stdout_waits_for_its_exit_line_to_be_judged():
    """
    A crash frame, then at once the end of the stream: the run ends with the frame's crash, never the signal alone.

    On Linux the engine abort()s right behind its crash frame, so the end of
    stdout followed the line before its judge heard the exit, and the run ended
    with no exit event (the caller saw "SIGABRT (code 6)").
    """
    stream = asyncio.StreamReader()
    stream.feed_data(b'>EXIT*Crash*Application received system signal: SIGSEGV*signal.cpp:97\n')
    stream.feed_eof()
    stub = _Ordered()
    stub._process = _Exiting(-6, 0.2)

    await TransportStdio._read_stream(stub, stream, 'stdout')

    # The exit, with the frame's text, before the end of the stream ended the run
    exits = [e for e in stub.events if e.get('event') == 'apaevt_exit']
    assert [e['body'] for e in exits] == [
        {'exitCode': -6, 'message': 'Application received system signal: SIGSEGV', 'crash': True}
    ]
    first_disconnect = next(i for i, (kind, _) in enumerate(stub.order) if kind == 'disconnect')
    assert stub.order.index(('event', 'apaevt_exit')) < first_disconnect


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_cancelled_reader_does_not_wait_for_an_exit_line_to_be_judged():
    """
    disconnect() cancels the reader before it terminates the process: the reader ends at once, the judge left running.

    A process that printed an exit line and kept running would otherwise hold
    an explicit stop for the judge's whole bound.
    """
    stream = asyncio.StreamReader()
    stream.feed_data(b'>EXIT*0*a claim*place\n')
    stub = _Ordered()
    stub._process = _Exiting(0, 60)  # still running
    reader = asyncio.ensure_future(TransportStdio._read_stream(stub, stream, 'stdout'))
    try:
        while stub._exit_judging is None:
            await asyncio.sleep(0.01)
        started = asyncio.get_running_loop().time()
        reader.cancel()
        await asyncio.wait_for(reader, 2)
        assert asyncio.get_running_loop().time() - started < 1.0
        assert not stub._exit_judging.done()
        assert [kind for kind, _ in stub.order].count('disconnect') == 1
    finally:
        stub._exit_judging.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await stub._exit_judging


# ---------------------------------------------------------------------------
# >CHN — channel signals
# ---------------------------------------------------------------------------


async def test_chn_ready_signal_without_an_id():
    """``>CHN*1`` reports the listener up; no connection id yet."""
    events, _ = await _drive('>CHN*1')
    event = _single_event(events)
    assert event['event'] == 'apaevt_channel'
    assert event['body'] == {'state': '1', 'id': None}


async def test_chn_signal_names_the_closed_connection():
    """``>CHN*1*<id>`` names the engine's connection that ended; ``>CHN*2`` closes startup."""
    events, _ = await _drive('>CHN*1*0123abcd')
    assert _single_event(events)['body'] == {'state': '1', 'id': '0123abcd'}
    events, _ = await _drive('>CHN*2')
    assert _single_event(events)['body'] == {'state': '2', 'id': None}


# ---------------------------------------------------------------------------
# The reader: a frame starts in column 0
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('channel', ['stdout', 'stderr'])
async def test_an_indented_frame_line_is_output_never_a_frame(channel):
    """The log's continuation of a multi-line message is indented: a ``>`` line there is plain output, on either stream."""
    stream = asyncio.StreamReader()
    stream.feed_data(b'[22MB] x\n       >EXIT*0*bye\r\n\t>SSE*{"traceId":8}\n>CHN*2\r\n')
    stream.feed_eof()
    stub = _Stub()
    await TransportStdio._read_stream(stub, stream, channel)
    events = [e for e in stub.events if e.get('event') != 'apaevt_status_state']  # stdout's end-of-stream >SVC*0
    assert [e['event'] for e in events] == ['output', 'output', 'output', 'apaevt_channel']
    assert [e['body']['output'] for e in events[:3]] == ['[22MB] x\n', '       >EXIT*0*bye\n', '\t>SSE*{"traceId":8}\n']
    assert stub._exit_judging is None


# ---------------------------------------------------------------------------
# disconnect() hands back the teardown the base declares
# ---------------------------------------------------------------------------


class _Running:
    """A subprocess that is alive until it is terminated, and records how it was ended."""

    def __init__(self):
        """Alive: a returncode of None is what the teardown's terminate branch keys on."""
        self.returncode = None
        self.terminated = 0
        self.killed = 0

    def terminate(self):
        """Exit on the terminate, as a process that honours it does."""
        self.terminated += 1
        self.returncode = 0

    def kill(self):
        """The fallback when a terminate is not honoured within the bound."""
        self.killed += 1
        self.returncode = -9

    async def wait(self):
        """The code it exited with."""
        return self.returncode


class _Closing(_Stub):
    """A stub that is connected, so the teardown has a subprocess and tasks to deal with."""

    def __init__(self, process=None):
        """Connected, with no stream tasks: the teardown's own fields, nothing more."""
        super().__init__()
        self._connected = True
        self._stdout_task = None
        self._stderr_task = None
        self._process = process


@pytest.mark.asyncio
async def test_a_disconnect_nobody_awaits_still_tears_the_subprocess_down():
    """``TransportBase`` declares the Task return and documents the fire-and-forget shape.

    This transport was an ``async def`` returning None, so ``transport.disconnect()`` on its own
    handed back a coroutine nobody awaited: the stream tasks were never cancelled, the subprocess
    was never terminated, and the only sign was an un-awaited-coroutine warning. A client that
    holds this transport through the base reaches it by that declaration
    (``ConnectionMixin._internal_disconnect``), so the declaration has to be true of it.
    """
    process = _Running()
    stub = _Closing(process)

    task = stub.disconnect()  # the base's first shape, deliberately not awaited here

    assert isinstance(task, asyncio.Task), 'the base declares a Task; a coroutine is dropped here'
    assert not inspect.iscoroutinefunction(TransportStdio.disconnect), 'an async def cannot be fired and forgotten'
    # The flag itself, because this base has no accessor for it: ``TransportStdio`` extends the
    # client package's ``TransportBase``, where ``is_draining()`` arrives with the client's own
    # connection-lifecycle work rather than with this one. Calling it here raised AttributeError,
    # so the case proved nothing at all; the flag is what the close actually sets.
    assert stub._draining is True, 'draining is set before the first suspension, not when the task runs'

    await asyncio.wait_for(task, timeout=5)

    assert process.terminated == 1, 'the subprocess was never terminated'
    assert process.killed == 0
    assert stub._connected is False
    assert stub.disconnects == [{'reason': 'Disconnected by request', 'has_error': False}]


@pytest.mark.asyncio
async def test_a_second_disconnect_joins_the_teardown_already_running():
    """The base asks that this be safe to call twice, and this is what makes it so.

    A second call returns THAT task rather than starting another, so two callers cannot terminate
    the same subprocess twice and either of them can await the one teardown that is happening.
    """
    process = _Running()
    stub = _Closing(process)

    first = stub.disconnect()
    second = stub.disconnect()

    assert second is first, 'a second close started a second teardown of the same subprocess'

    await asyncio.wait_for(first, timeout=5)

    assert process.terminated == 1
    assert len(stub.disconnects) == 1, 'the disconnect was reported twice'


@pytest.mark.asyncio
async def test_a_disconnect_of_a_transport_already_closed_does_nothing():
    """Nothing to tear down is not an error: the task completes and reports no disconnect."""
    stub = _Closing(_Running())
    stub._connected = False

    await asyncio.wait_for(stub.disconnect(), timeout=5)

    assert stub.disconnects == []


# ---------------------------------------------------------------------------
# A teardown does not wait for the task that asked for it
# ---------------------------------------------------------------------------


async def _forever() -> None:
    """A stream task that is reading and will not finish on its own."""
    await asyncio.Event().wait()


@pytest.mark.asyncio
async def test_the_teardown_leaves_the_stream_task_that_asked_for_it_alone():
    """The close a reader asks for must not wait for that reader, and must not cancel it either.

    This is the shape every real close takes: the process dies, ``_read_stream`` leaves its loop
    and reports the close through ``_transport_disconnected``, and the owner's teardown runs ON
    that call and reaches ``disconnect()``. So the asking task is parked on the teardown task.

    Waiting for it is a two-way wait, and the cancel makes it worse rather than breaking it:
    awaiting a task makes the waiter its canceller, so cancelling the asker travels back into the
    teardown task itself. Cancelling it is also wrong on its own terms -- the chain that writes the
    run's terminal state is running on that task -- so the teardown leaves it strictly alone.
    """
    process = _Running()
    stub = _Closing(process)

    async def reader() -> None:
        # The reader's own last act, exactly as the EOF path reaches it
        await stub.disconnect()

    asking = asyncio.ensure_future(reader())
    stub._stdout_task = asking  # registered before the task is first scheduled

    # Its own bound: on the unguarded code this never returns, and the case fails here
    await asyncio.wait_for(asking, timeout=5)

    assert process.terminated == 1, 'the subprocess was never terminated'
    assert not asking.cancelled(), 'the asking task carries the owner teardown; cancelling it ends the run badly'
    assert stub._connected is False
    assert stub._drain_asked_by is None, 'the identity is cleared, or the next close skips the wrong task'


@pytest.mark.asyncio
async def test_the_stderr_reader_asking_is_left_alone_too():
    """Either stream can be the one that noticed, so the rule cannot be about stdout alone."""
    process = _Running()
    stub = _Closing(process)

    async def reader() -> None:
        await stub.disconnect()

    asking = asyncio.ensure_future(reader())
    other = asyncio.ensure_future(_forever())
    stub._stderr_task = asking
    stub._stdout_task = other

    await asyncio.wait_for(asking, timeout=5)

    assert process.terminated == 1
    assert not asking.cancelled()
    # Held in a local: a finished teardown drops both task fields, so reading them here reads None
    assert other.cancelled(), 'the OTHER reader is still cancelled and waited for'


@pytest.mark.asyncio
async def test_a_second_caller_does_not_take_the_askers_place():
    """A caller joining the teardown in flight gets that task, and does not become "the asker".

    The identity is recorded only where the teardown is STARTED. Were it recorded on every call,
    the second caller would be mistaken for the one the teardown must not touch, and the reader it
    does have to cancel would be waited for instead.
    """
    process = _Running()
    stub = _Closing(process)

    async def reader() -> None:
        await stub.disconnect()

    asking = asyncio.ensure_future(reader())
    other = asyncio.ensure_future(_forever())
    stub._stdout_task = asking
    stub._stderr_task = other

    # Let the reader start the teardown, then join it from a task of no special standing
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    joined = stub.disconnect()

    await asyncio.wait_for(asyncio.gather(asking, joined), timeout=5)

    assert process.terminated == 1, 'one teardown, one termination'
    assert not asking.cancelled()
    assert other.cancelled(), 'the second caller did not displace the asker'


@pytest.mark.asyncio
async def test_a_close_asked_by_another_task_still_cancels_both_readers():
    """The guard is about one task, not about the waits: an ordinary close is unchanged.

    Nothing is parked on the teardown here, so both readers are cancelled and waited for, which is
    what makes the transport safe to reuse after a close.

    Deliberately asserts nothing the guard alone can satisfy, so that it passes on the code before
    the guard as well: it is the control for the three cases that deadlock there, and a control
    that fails for its own reasons tells you nothing about them.
    """
    process = _Running()
    stub = _Closing(process)
    out = asyncio.ensure_future(_forever())
    err = asyncio.ensure_future(_forever())
    stub._stdout_task = out
    stub._stderr_task = err

    await asyncio.wait_for(stub.disconnect(), timeout=5)

    assert out.cancelled(), 'a reader nobody waits on is still cancelled'
    assert err.cancelled()
    assert process.terminated == 1


# ---------------------------------------------------------------------------
# A cancelled caller does not skip the teardown's tail
# ---------------------------------------------------------------------------


class _SlowToEnd(_Running):
    """A subprocess whose ``wait()`` takes a moment, so a close can be cancelled while it runs."""

    async def wait(self):
        """Not instant: this is the window a caller's cancellation lands in."""
        await asyncio.sleep(0.05)
        return self.returncode


async def _await_close(stub) -> None:
    """A CALLER: its own task, awaiting the teardown ``disconnect()`` handed back.

    Not ``ensure_future(stub.disconnect())``, which returns the shared teardown itself and would
    make the case cancel the teardown directly rather than a caller of it -- the shape the engine
    actually uses is ``await self._debug_stdio.disconnect()`` from a task of its own.
    """
    await stub.disconnect()


async def _settled(stub, tries: int = 200) -> None:
    """Wait for the close to report itself, since the tail may finish in a task of its own."""
    for _ in range(tries):
        if stub.disconnects:
            return
        await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_caller_cancelled_mid_close_does_not_skip_the_teardown():
    """The close a caller is cancelled out of still ends the transport and tells its owner.

    ``disconnect()`` hands back THIS task and its caller awaits it bare, so cancelling the caller
    cancels the future it is parked on -- the teardown. ``CancelledError`` is a ``BaseException``,
    so the body's ``except Exception`` did not catch it and the tail was skipped: no state reset and
    no ``_transport_disconnected``, which is the owner's whole run-end chain. The transport was left
    claiming to be connected with its run never ended.
    """
    process = _SlowToEnd()
    stub = _Closing(process)

    waiter = asyncio.ensure_future(_await_close(stub))
    await asyncio.sleep(0)  # let the teardown start and reach the subprocess wait
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    await _settled(stub)

    assert stub._connected is False, 'the transport still claims to be connected'
    assert stub.disconnects == [{'reason': 'Disconnected while closing', 'has_error': True}], (
        'the owner was told exactly once, and told that the close was interrupted'
    )
    assert process.terminated == 1, 'the subprocess was left running'


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_second_awaiter_sees_the_teardown_complete_when_the_first_is_cancelled():
    """What a co-awaiter gets, said plainly rather than implied.

    The cancellation travels into the shared task, so a second awaiter of it is cancelled too --
    this fix does not rescue the waiters, it rescues the TEARDOWN. The close completes: the state is
    reset and the owner is told once, which is what the second awaiter was waiting for.
    """
    process = _SlowToEnd()
    stub = _Closing(process)

    first = asyncio.ensure_future(_await_close(stub))
    second = asyncio.ensure_future(_await_close(stub))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert first is not second, 'two callers, two tasks, one shared teardown between them'

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    # The second is parked on the same teardown, so it ends cancelled as well
    with pytest.raises(asyncio.CancelledError):
        await second

    await _settled(stub)

    assert stub._connected is False
    assert len(stub.disconnects) == 1, 'the run-end chain ran once, not once per awaiter'
    assert process.terminated == 1


@pytest.mark.asyncio
async def test_a_close_that_has_already_reported_does_not_report_again():
    """The tail is reachable twice -- from the body and from the cancellation path -- and runs once.

    Running it twice would put the owner's run-end chain through a second time, which is a worse
    failure than the one being fixed: a run cannot end twice.
    """
    process = _Running()
    stub = _Closing(process)

    await stub._report_close('Disconnected by request', has_error=False)
    await stub._report_close('Disconnected while closing', has_error=True)

    assert stub.disconnects == [{'reason': 'Disconnected by request', 'has_error': False}]
    assert stub._connected is False


@pytest.mark.asyncio
@pytest.mark.parametrize(('channel', 'category'), [('stdout', 'console'), ('stderr', 'stderr')])
async def test_cut_decoder_finalizes_incomplete_utf8_at_eof(channel, category):
    """An incomplete UTF-8 byte buffered in >CUT*1* is flushed as a replacement char on normal EOF."""
    events = await _read_lines(b'>CUT*1*caf\xe9\n', channel)
    assert [e['event'] for e in events] == ['output', 'output']
    assert events[0]['body'] == {'category': category, 'output': 'caf\n', 'cut': True}
    assert events[1]['body'] == {'category': category, 'output': '\ufffd\n', 'cut': False}
