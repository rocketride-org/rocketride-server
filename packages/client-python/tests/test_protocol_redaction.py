"""
Protocol tracing never prints a credential.get reply's body, a login's credential or a session or task token.

The DebugProtocol level prints whole DAP frames. These run the real transports' send and receive paths with tracing
on (a bound ``on_debug_protocol``) and check what was printed.
"""

import asyncio
import json
from pathlib import Path

from rocketride.core.redaction import (
    _CREDENTIAL_FIELDS,
    _CREDENTIAL_SUFFIXES,
    WITHHELD,
    loggable,
    traced,
)
from rocketride.core.transport_websocket import TransportWebSocket

_REDACTION_FIXTURE = json.loads(
    (Path(__file__).resolve().parent / 'fixtures' / 'protocol_redaction_fields.json').read_text(encoding='utf-8')
)

SECRET = 'connection-SECRET-value-0123'

#: A node's fetch, as the engine sends it
FETCH = {
    'type': 'request',
    'command': 'credential.get',
    'arguments': {'correlationId': 'cid-1', 'node': 'n', 'type': 'qdrant'},
}

#: The server's answer to it
REPLY = {
    'type': 'response',
    'command': 'credential.get',
    'success': True,
    'body': {'type': 'qdrant', 'fields': {'apikey': SECRET}},
}


def test_loggable_withholds_a_credential_replys_body_and_never_changes_the_frame():
    assert loggable(REPLY)['body'] == WITHHELD
    assert loggable(FETCH) == FETCH
    assert REPLY['body']['fields']['apikey'] == SECRET


def test_a_credential_reply_nested_in_another_frame_is_withheld_and_the_frame_unchanged():
    event = {'type': 'event', 'body': {'frame': REPLY, 'quoted': json.dumps(REPLY), 'list': [REPLY]}}

    printed = loggable(event)

    assert SECRET not in str(printed)
    assert printed['body']['frame']['body'] == WITHHELD
    assert event['body']['frame']['body']['fields']['apikey'] == SECRET


def test_another_responses_body_is_printed_as_it_is():
    other = {'type': 'response', 'command': 'apaext_process', 'body': {'pipeId': 3}}
    assert loggable(other) == other


def test_a_credential_reply_as_text_is_withheld_whole():
    assert SECRET not in loggable(json.dumps(REPLY))
    assert SECRET not in loggable(repr(REPLY))
    assert loggable(json.dumps(FETCH)) == json.dumps(FETCH)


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


def test_sending_with_tracing_on_prints_no_credential_fields():
    transport, printed = _traced()

    for frame in (FETCH, REPLY):
        asyncio.run(transport.send(frame))

    assert printed, 'tracing printed nothing'
    assert SECRET not in '\n'.join(printed)
    # What went on the wire is the frame itself
    assert any(SECRET in str(sent) for sent in transport._websocket.sent)


def test_receiving_with_tracing_on_prints_no_credential_fields():
    transport, printed = _traced()

    for frame in (FETCH, REPLY):
        asyncio.run(transport._transport_receive(frame))

    assert printed, 'tracing printed nothing'
    assert SECRET not in '\n'.join(printed)


def test_a_frame_that_cannot_be_redacted_is_withheld_whole_never_raised(monkeypatch):
    from rocketride.core import redaction

    def broken(message):
        raise RuntimeError('redaction failed')

    monkeypatch.setattr(redaction, 'loggable', broken)

    assert redaction.traced('SEND', REPLY) == f'SEND: {WITHHELD} (the frame could not be redacted)'


def test_with_tracing_off_no_trace_line_is_built(monkeypatch):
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

    asyncio.run(transport._transport_receive(REPLY))
    asyncio.run(transport.send(FETCH))

    assert received == [REPLY] and transport._websocket.sent


#: The login a client sends, as ConnectionMixin._internal_login builds it
APIKEY = 'rr_live_APIKEY-0123456789'  # gitleaks:allow (a fixture)
LOGIN = {
    'type': 'request',
    'seq': 1,
    'command': 'auth',
    'arguments': {'auth': APIKEY, 'protocol': 2, 'clientName': 'Python SDK'},
}

#: The server's answer to it: the session token the client keeps for reconnects
USER_TOKEN = 'rr_user_SESSION-TOKEN-0123'
LOGIN_REPLY = {
    'type': 'response',
    'request_seq': 1,
    'command': 'auth',
    'success': True,
    'body': {'userToken': USER_TOKEN, 'userId': 'u-1', 'displayName': 'Ada'},
}

#: A request addressed to a running task by its token
TASK_TOKEN = 'tk_TASK-TOKEN-0123456789'
TASK_REQUEST = {
    'type': 'request',
    'seq': 2,
    'command': 'rrext_process',
    'arguments': {'subcommand': 'open', 'token': TASK_TOKEN, 'mimeType': 'text/plain'},
}


def test_a_login_traced_on_send_prints_no_api_key():
    """The ``auth`` request's credential never reaches the protocol trace; the wire still carries it."""
    transport, printed = _traced()

    asyncio.run(transport.send(LOGIN))

    assert printed, 'tracing printed nothing'
    assert APIKEY not in '\n'.join(printed)
    # The rest of the frame is still there to debug with
    assert "'command': 'auth'" in printed[0] and "'protocol': 2" in printed[0]
    assert any(APIKEY in str(sent) for sent in transport._websocket.sent)


def test_a_login_reply_traced_on_receive_prints_no_session_token():
    """The ``userToken`` a login answers with is a credential too: withheld from the trace."""
    transport, printed = _traced()

    asyncio.run(transport._transport_receive(LOGIN_REPLY))

    assert printed, 'tracing printed nothing'
    assert USER_TOKEN not in '\n'.join(printed)
    assert "'userId': 'u-1'" in printed[0]


def test_a_task_token_is_withheld_from_the_trace_and_the_frame_is_unchanged():
    """A request's ``token`` addresses a running task and is withheld, as TypeScript's trace withholds it."""
    printed = loggable(TASK_REQUEST)

    assert TASK_TOKEN not in str(printed)
    assert printed['arguments']['subcommand'] == 'open'
    assert TASK_REQUEST['arguments']['token'] == TASK_TOKEN


def test_credential_fields_are_withheld_whatever_their_spelling_or_depth():
    """The field names TypeScript's trace withholds, matched without case or separators, at any depth."""
    frame = {
        'type': 'event',
        'body': {
            'nested': [{'apiKey': 'S1', 'access_token': 'S2', 'Authorization': 'S3', 'client-secret': 'S4'}],
            'password': 'S5',
            'refreshToken': 'S6',
        },
    }

    printed = str(loggable(frame))

    for secret in ('S1', 'S2', 'S3', 'S4', 'S5', 'S6'):
        assert f"'{secret}'" not in printed


def test_a_late_response_is_logged_redacted():
    """A debug line that prints a whole frame goes through traced (a late reply after a timed-out request)."""
    from rocketride.core.dap_client import DAPClient

    client = DAPClient(module='DATA', transport=TransportWebSocket('ws://localhost:1'))
    lines = []
    client._call_debug_message = lines.append
    done = asyncio.new_event_loop().create_future()
    done.set_result({'answered': True})
    client._pending_requests[7] = done

    asyncio.run(client.on_receive({**REPLY, 'request_seq': 7}))
    asyncio.run(client.on_receive({'type': 'surprise', 'body': 'text'}))

    assert len(lines) == 2 and SECRET not in '\n'.join(lines) and 'text' in lines[1]
    assert traced('RECV', REPLY) == f'RECV: {loggable(REPLY)}'


def test_binary_payload_in_received_frame_is_summarized_not_repr_dumped():
    """Binary fields inside a traced frame summarize as '<N bytes>' without mutating the frame or leaking credential lengths."""
    payload = bytes(range(256)) * 4
    frame = {
        'type': 'request',
        'seq': 1,
        'command': 'rrext_process',
        'arguments': {
            'data': payload,
            'buf': bytearray(b'\x00\x01\x02'),
            'view': memoryview(b'abcd').cast('I'),
            'secret': b'do-not-leak-length',
        },
    }
    transport, printed = _traced()

    asyncio.run(transport._transport_receive(frame))

    assert len(printed) == 1
    assert f'<{len(payload)} bytes>' in printed[0]
    assert '<3 bytes>' in printed[0]
    assert '<4 bytes>' in printed[0]
    assert "b'\\x00\\x01" not in printed[0]
    assert f"'secret': '{WITHHELD}'" in printed[0]
    assert '<18 bytes>' not in printed[0]
    # Original frame is never mutated
    assert frame['arguments']['data'] is payload


def test_throwing_protocol_callback_does_not_drop_received_or_sent_frames():
    """An exception in on_protocol_message never drops an incoming frame or aborts an outgoing send."""
    received = []
    debug_lines = []
    transport = TransportWebSocket('ws://localhost:1')
    transport._connected = True
    transport._websocket = _Socket()

    def boom(_line: str) -> None:
        raise RuntimeError('trace boom')

    async def on_receive(msg):
        received.append(msg)

    transport.bind(on_debug_protocol=boom, on_debug_message=debug_lines.append, on_receive=on_receive)

    frame = {'type': 'response', 'request_seq': 1, 'command': 'rrext_ping', 'success': True}
    asyncio.run(transport._transport_receive(frame))
    assert received == [frame]
    assert any('trace boom' in line for line in debug_lines)

    # SEND path is also isolated, even when on_debug_message raises too
    transport.bind(on_debug_protocol=boom, on_debug_message=boom, on_receive=on_receive)
    asyncio.run(transport.send({'type': 'request', 'seq': 2, 'command': 'rrext_ping'}))
    assert len(transport._websocket.sent) == 1


def test_redaction_rules_match_shared_cross_sdk_fixture():
    """Python and TypeScript SDKs withhold the exact same key and suffix sets."""
    assert sorted(_CREDENTIAL_FIELDS) == sorted(_REDACTION_FIXTURE['sensitive_keys'])
    assert sorted(_CREDENTIAL_SUFFIXES) == sorted(_REDACTION_FIXTURE['sensitive_suffixes'])

    payload = {field: f'secret-{index}' for index, field in enumerate(_REDACTION_FIXTURE['redact'])}
    for index, field in enumerate(_REDACTION_FIXTURE['preserve']):
        payload[field] = f'public-{index}'
    frame = {'type': 'event', 'body': {'config': payload}}

    redacted = loggable(frame)
    redacted_config = redacted['body']['config']

    for index, field in enumerate(_REDACTION_FIXTURE['redact']):
        assert redacted_config[field] == WITHHELD, f'expected {field!r} to be withheld'
        assert f'secret-{index}' not in str(redacted)
        assert frame['body']['config'][field] == f'secret-{index}'

    for index, field in enumerate(_REDACTION_FIXTURE['preserve']):
        assert redacted_config[field] == f'public-{index}', f'expected {field!r} to stay readable'
