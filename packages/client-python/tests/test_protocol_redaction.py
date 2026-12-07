"""
Protocol tracing never prints a binding's fetch token or a credential.get reply's body.

The DebugProtocol level prints whole DAP frames. These run the real transports' send and receive paths with tracing
on (a bound ``on_debug_protocol``) and check what was printed.
"""

import asyncio

from rocketride.core.redaction import WITHHELD, loggable
from rocketride.core.transport_websocket import TransportWebSocket

TOKEN = 'TOKEN-abcdefghijklmnopqrstuvwxyz0123456789ABC'
SECRET = 'connection-SECRET-value-0123'

#: The frame that starts a binding, as the server stamps it
OPEN = {
    'type': 'request',
    'command': 'apaext_process',
    'arguments': {'subcommand': 'open', '_caller': {'correlationId': 'cid-1', 'fetchToken': TOKEN}},
}

#: A node's fetch, as the engine sends it
FETCH = {
    'type': 'request',
    'command': 'credential.get',
    'arguments': {'correlationId': 'cid-1', 'fetchToken': TOKEN, 'node': 'n', 'type': 'qdrant'},
}

#: The server's answer to it
REPLY = {
    'type': 'response',
    'command': 'credential.get',
    'success': True,
    'body': {'type': 'qdrant', 'fields': {'apikey': SECRET}, 'targets': [], 'expires': None},
}


def test_loggable_withholds_every_token_and_a_credential_replys_body():
    assert loggable(OPEN)['arguments']['_caller'] == {'correlationId': 'cid-1', 'fetchToken': WITHHELD}
    assert loggable(FETCH)['arguments']['fetchToken'] == WITHHELD
    assert loggable(REPLY)['body'] == WITHHELD
    assert loggable(REPLY)['success'] is True


def test_loggable_never_changes_the_frame():
    loggable(OPEN)
    loggable(REPLY)
    assert OPEN['arguments']['_caller']['fetchToken'] == TOKEN
    assert REPLY['body']['fields']['apikey'] == SECRET


def test_loggable_withholds_a_token_in_frame_text():
    text = '{"arguments": {"_caller": {"fetchToken": "' + TOKEN + '", "correlationId": "cid-1"}}}'
    assert TOKEN not in loggable(text)
    assert 'cid-1' in loggable(text)


def test_another_responses_body_is_printed_as_it_is():
    other = {'type': 'response', 'command': 'apaext_process', 'body': {'pipeId': 3}}
    assert loggable(other) == other


class _Socket:
    """A client socket that records what is sent."""

    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data)


def _traced():
    """A websocket transport with protocol tracing on: what it prints is collected."""
    printed = []
    transport = TransportWebSocket('ws://localhost:1')
    transport.bind(on_debug_protocol=printed.append)
    transport._websocket = _Socket()
    transport._connected = True
    return transport, printed


def test_sending_with_tracing_on_prints_no_token_and_no_credential_fields():
    transport, printed = _traced()

    for frame in (OPEN, FETCH, REPLY):
        asyncio.run(transport.send(frame))

    trace = '\n'.join(printed)
    assert printed, 'tracing printed nothing'
    assert TOKEN not in trace and SECRET not in trace
    # What went on the wire is the frame itself
    assert any(TOKEN in str(sent) for sent in transport._websocket.sent)


def test_receiving_with_tracing_on_prints_no_token_and_no_credential_fields():
    transport, printed = _traced()

    for frame in (OPEN, FETCH, REPLY):
        asyncio.run(transport._transport_receive(frame))

    trace = '\n'.join(printed)
    assert printed, 'tracing printed nothing'
    assert TOKEN not in trace and SECRET not in trace


# ---- Security review B1 residue -----------------------------------------------------------------------------


def test_a_token_in_a_list_frame_in_nested_text_and_in_a_python_repr_is_withheld():
    import json

    assert TOKEN not in str(loggable([OPEN, FETCH]))
    nested = {'type': 'event', 'body': {'output': json.dumps(OPEN)}}
    assert TOKEN not in str(loggable(nested))
    assert TOKEN not in loggable(repr(OPEN)), "Python's quoting"


def test_a_credential_reply_as_text_is_withheld_whole():
    import json

    assert SECRET not in loggable(json.dumps(REPLY))
    assert SECRET not in loggable(repr(REPLY))


def test_a_frame_deeper_than_the_walk_is_withheld_past_it_and_never_fails():
    from rocketride.core.redaction import MAX_DEPTH, traced

    deep = {'fetchToken': TOKEN}
    for _ in range(5000):
        deep = {'next': deep}

    line = traced('RECV', deep)

    assert TOKEN not in line and WITHHELD in line
    shallow = {'a': {'fetchToken': TOKEN}}
    assert loggable(shallow) == {'a': {'fetchToken': WITHHELD}} and MAX_DEPTH > 2


def test_a_frame_that_cannot_be_redacted_is_withheld_whole_never_raised(monkeypatch):
    from rocketride.core import redaction

    def broken(message):
        raise RuntimeError('redaction failed')

    monkeypatch.setattr(redaction, 'loggable', broken)

    assert redaction.traced('SEND', OPEN) == f'SEND: {WITHHELD} (the frame could not be redacted)'


def test_with_tracing_off_no_copy_of_a_frame_is_made(monkeypatch):
    """A receive and a send build their trace line only while the trace is on."""
    from rocketride.core import transport as base
    from rocketride.core import transport_websocket

    def must_not_run(prefix, message):
        raise AssertionError('a trace line was built with tracing off')

    monkeypatch.setattr(base, 'traced', must_not_run)
    monkeypatch.setattr(transport_websocket, 'traced', must_not_run)
    transport = TransportWebSocket('ws://localhost:1')
    received = []

    async def on_receive(message):
        received.append(message)

    transport.bind(on_receive=on_receive)
    transport._websocket = _Socket()
    transport._connected = True

    asyncio.run(transport._transport_receive(OPEN))
    asyncio.run(transport.send(FETCH))

    assert received == [OPEN] and transport._websocket.sent


def test_a_late_response_and_an_unhandled_frame_are_logged_redacted():
    """Security review F4: a debug line that prints a whole frame goes through traced (a late reply after a timed-out request)."""
    from rocketride.core.dap_client import DAPClient

    client = DAPClient(module='DATA', transport=TransportWebSocket('ws://localhost:1'))
    lines = []
    client._call_debug_message = lines.append
    done = asyncio.new_event_loop().create_future()
    done.set_result({'answered': True})
    client._pending_requests[7] = done

    asyncio.run(client.on_receive({**REPLY, 'request_seq': 7}))
    asyncio.run(client.on_receive({'type': 'surprise', 'arguments': {'fetchToken': TOKEN}}))

    logged = '\n'.join(lines)
    assert len(lines) == 2 and TOKEN not in logged and SECRET not in logged
