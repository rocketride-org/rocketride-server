# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""The server bus: a closed set of topics, messages checked as data, in-process delivery, the gap hook, the install."""

import json
from types import SimpleNamespace

import pytest

from ai.account import server_bus
from ai.account.server_bus import (
    TOPIC_CONSENT_REVOKED,
    TOPIC_DOORS_RETIRE_TARGET,
    TOPIC_CREDENTIALS_CHANGED,
    TOPIC_HOLDS_RELEASE_DEPLOYMENT,
    TOPIC_HOLDS_RELEASE_ORG,
    TOPIC_HOLDS_RELEASE_PUBLISHER,
    TOPIC_HOLDS_RELEASE_TEAM,
    TOPIC_HOLDS_RELEASE_VERSION,
    TARGET_KEY_LENGTH,
    TOPICS,
    MemoryServerBus,
    ServerBusError,
    Subscribers,
    check_message,
    encode_message,
    install_server_bus,
)
from ai.doors.targets import provisioner_key
from ai.constants import (
    CONST_SERVER_BUS_MAX_FIELD_LENGTH,
    CONST_SERVER_BUS_MAX_MESSAGE_BYTES,
    CONST_SERVER_BUS_MAX_SENDER_LENGTH,
)

# ==== Constants ==================================================================

#: The publishing process's id in the messages below.
SENDER = 'a' * 32

#: Text that must never appear in a log line about a dropped message.
SECRET = 'sk-SECRET-in-a-payload'  # gitleaks:allow (a fixture)

#: The messages the bus never delivers, as (topic, payload, sender), each carrying SECRET where it can.
MALFORMED = [
    pytest.param(SECRET, {'revoked': '0', 'row_id': 'row-1'}, SENDER, id='unknown-topic'),
    pytest.param(None, {'revoked': '0', 'row_id': 'row-1'}, SENDER, id='no-topic'),
    pytest.param(
        TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1', 'secret': SECRET}, SENDER, id='extra-field'
    ),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'id': SECRET}, SENDER, id='other-field'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {}, SENDER, id='no-field'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 7}, SENDER, id='not-a-string'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': [SECRET]}, SENDER, id='a-list'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': ''}, SENDER, id='empty'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': 'yes', 'row_id': 'row-1'}, SENDER, id='flag-too-long'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'row_id': 'row-1'}, SENDER, id='no-flag'),
    pytest.param(
        TOPIC_CREDENTIALS_CHANGED,
        {
            'revoked': '0',
            'row_id': (SECRET * CONST_SERVER_BUS_MAX_FIELD_LENGTH)[: CONST_SERVER_BUS_MAX_FIELD_LENGTH + 1],
        },
        SENDER,
        id='too-long',
    ),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, [SECRET], SENDER, id='payload-not-a-dict'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, SECRET, SENDER, id='payload-a-string'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, '', id='empty-sender'),
    pytest.param(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, None, id='no-sender'),
    pytest.param(
        TOPIC_CREDENTIALS_CHANGED,
        {'revoked': '0', 'row_id': 'row-1'},
        's' * (CONST_SERVER_BUS_MAX_SENDER_LENGTH + 1),
        id='long-sender',
    ),
]


@pytest.fixture
def said(monkeypatch):
    """Every warning the bus logs."""
    lines = []
    monkeypatch.setattr(server_bus, 'warning', lines.append)
    return lines


def _recorder():
    """A handler that keeps each message it is given."""
    heard = []
    return heard, heard.append


# ==== The topics =================================================================


def test_the_topics_are_a_closed_set_each_carrying_its_ids_only():
    assert TOPIC_CREDENTIALS_CHANGED == 'credentials.changed'
    assert TOPIC_HOLDS_RELEASE_DEPLOYMENT == 'holds.release_deployment'
    assert TOPIC_HOLDS_RELEASE_TEAM == 'holds.release_team'
    assert TOPIC_HOLDS_RELEASE_VERSION == 'holds.release_version'
    assert TOPIC_HOLDS_RELEASE_ORG == 'holds.release_org'
    assert TOPIC_HOLDS_RELEASE_PUBLISHER == 'holds.release_publisher'
    assert TOPIC_DOORS_RETIRE_TARGET == 'doors.retire_target'
    assert TOPIC_CONSENT_REVOKED == 'consent.revoked'
    bound = CONST_SERVER_BUS_MAX_FIELD_LENGTH
    assert {topic: dict(fields) for topic, fields in TOPICS.items()} == {
        TOPIC_CREDENTIALS_CHANGED: {'row_id': bound, 'revoked': 1},
        # A person who can no longer reach a row: their runs on it end on every process, stamped when heard
        'credentials.unreachable': {'user_id': bound, 'row_id': bound},
        TOPIC_CONSENT_REVOKED: {
            'org_id': bound,
            'owner_kind': 4,
            'owner_id': bound,
            'publisher_org_id': bound,
            'subject_key': 64,
        },
        TOPIC_HOLDS_RELEASE_DEPLOYMENT: {'org_id': bound, 'team_id': bound, 'project_id': bound},
        # A deleted version: its runs end on every process
        TOPIC_HOLDS_RELEASE_VERSION: {'org_id': bound, 'project_id': bound, 'version': bound},
        TOPIC_HOLDS_RELEASE_TEAM: {'org_id': bound, 'team_id': bound},
        TOPIC_HOLDS_RELEASE_ORG: {'org_id': bound},
        TOPIC_HOLDS_RELEASE_PUBLISHER: {'user_id': bound},
        TOPIC_DOORS_RETIRE_TARGET: {'target_key': TARGET_KEY_LENGTH},
        # A member's waiting consent request was answered or refused: their sessions are refreshed on every process
        'consent.answered': {'user_id': bound},
        # A seed wrote node rows: every process reads the types again and its open screens fetch the node list
        'nodes.changed': {'org_id': bound},
    }
    # read-only: a topic is added in the source, never at run time, and so is a field
    with pytest.raises(TypeError):
        TOPICS['billing.anything'] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        TOPICS[TOPIC_HOLDS_RELEASE_ORG]['user_id'] = 64  # type: ignore[index]


def test_a_valid_message_passes_the_check():
    assert check_message(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, SENDER) is None
    assert (
        check_message(
            TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'r' * CONST_SERVER_BUS_MAX_FIELD_LENGTH}, SENDER
        )
        is None
    )


#: One valid payload of each hold-release topic.
RELEASES = [
    pytest.param(
        TOPIC_HOLDS_RELEASE_DEPLOYMENT,
        {'org_id': 'org-1', 'team_id': '=team/team-1', 'project_id': 'docBrain'},
        id='deployment',
    ),
    pytest.param(
        TOPIC_HOLDS_RELEASE_VERSION, {'org_id': 'org-1', 'project_id': 'acme.docBrain', 'version': '2'}, id='version'
    ),
    pytest.param(TOPIC_HOLDS_RELEASE_TEAM, {'org_id': 'org-1', 'team_id': 'team-1'}, id='team'),
    pytest.param(TOPIC_HOLDS_RELEASE_ORG, {'org_id': 'org-1'}, id='org'),
]


@pytest.mark.parametrize(('topic', 'payload'), RELEASES)
def test_a_hold_release_of_its_exact_ids_passes_the_check_and_travels_as_sent(topic, payload):
    assert check_message(topic, payload, SENDER) is None
    longest = {name: 'x' * CONST_SERVER_BUS_MAX_FIELD_LENGTH for name in payload}
    assert check_message(topic, longest, SENDER) is None

    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(topic, handler)
    assert subscribers.deliver_encoded(encode_message(topic, payload, SENDER)) == 1
    assert [(m.topic, dict(m.payload), m.sender) for m in heard] == [(topic, payload, SENDER)]


@pytest.mark.parametrize(('topic', 'payload'), RELEASES)
@pytest.mark.parametrize(
    'spoil',
    [
        pytest.param(lambda p: {**p, 'secret': SECRET}, id='extra-field'),
        pytest.param(lambda p: dict(list(p.items())[1:]) if len(p) > 1 else {}, id='a-field-missing'),
        pytest.param(lambda p: {**p, 'org_id': ''}, id='empty-org'),
        pytest.param(lambda p: {**p, 'org_id': 7}, id='org-not-a-string'),
        pytest.param(
            lambda p: {
                **p,
                'org_id': (SECRET * CONST_SERVER_BUS_MAX_FIELD_LENGTH)[: CONST_SERVER_BUS_MAX_FIELD_LENGTH + 1],
            },
            id='org-too-long',
        ),
    ],
)
def test_a_hold_release_of_another_shape_is_refused_on_publish_and_dropped_on_receipt(said, topic, payload, spoil):
    bad = spoil(dict(payload))
    bus = MemoryServerBus()
    heard, handler = _recorder()
    bus.subscribe(topic, handler)

    with pytest.raises(ServerBusError) as refused:
        bus.publish(topic, bad, sender=SENDER)
    subscribers = Subscribers()
    subscribers.add(topic, handler)
    assert subscribers.deliver(topic, bad, SENDER) == 0

    assert heard == []
    assert SECRET not in str(refused.value)
    assert len(said) == 1 and SECRET not in said[0] and 'org-1' not in said[0]


def test_a_release_on_one_topic_reaches_no_subscriber_of_another():
    bus = MemoryServerBus()
    team, on_team = _recorder()
    org, on_org = _recorder()
    bus.subscribe(TOPIC_HOLDS_RELEASE_TEAM, on_team)
    bus.subscribe(TOPIC_HOLDS_RELEASE_ORG, on_org)

    bus.publish(TOPIC_HOLDS_RELEASE_ORG, {'org_id': 'org-1'}, sender=SENDER)

    assert team == [] and [dict(m.payload) for m in org] == [{'org_id': 'org-1'}]


def test_a_database_retirement_of_its_key_only_travels_as_sent():
    payload = {'target_key': 'user:org-1:u1'}
    assert check_message(TOPIC_DOORS_RETIRE_TARGET, payload, SENDER) is None

    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(TOPIC_DOORS_RETIRE_TARGET, handler)
    assert subscribers.deliver_encoded(encode_message(TOPIC_DOORS_RETIRE_TARGET, payload, SENDER)) == 1
    assert [(m.topic, dict(m.payload), m.sender) for m in heard] == [(TOPIC_DOORS_RETIRE_TARGET, payload, SENDER)]


def test_a_database_key_of_two_ids_each_at_the_field_bound_travels():
    # Failing first: target_key was held to one field bound, so a user key of two long ids (org and user, each
    # within the bound the other topics put on an id) was refused, and its retirement reached no other process
    longest = provisioner_key('user', 'o' * CONST_SERVER_BUS_MAX_FIELD_LENGTH, 'u' * CONST_SERVER_BUS_MAX_FIELD_LENGTH)
    assert len(longest) == TARGET_KEY_LENGTH > CONST_SERVER_BUS_MAX_FIELD_LENGTH
    assert check_message(TOPIC_DOORS_RETIRE_TARGET, {'target_key': longest}, SENDER) is None
    team = provisioner_key('team', 'o', 't' * CONST_SERVER_BUS_MAX_FIELD_LENGTH)
    assert check_message(TOPIC_DOORS_RETIRE_TARGET, {'target_key': team}, SENDER) is None


@pytest.mark.parametrize(
    'payload',
    [
        pytest.param({'target_key': 'team:t1', 'dsn': SECRET}, id='extra-field'),
        pytest.param({'scope': 'team', 'owner_id': 't1'}, id='other-fields'),
        pytest.param({'target_key': ''}, id='empty'),
        pytest.param({'target_key': 'k' * (TARGET_KEY_LENGTH + 1)}, id='too-long'),
    ],
)
def test_a_database_retirement_of_another_shape_is_refused_on_publish_and_dropped_on_receipt(said, payload):
    bus = MemoryServerBus()
    heard, handler = _recorder()
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, handler)

    with pytest.raises(ServerBusError) as refused:
        bus.publish(TOPIC_DOORS_RETIRE_TARGET, payload, sender=SENDER)
    subscribers = Subscribers()
    subscribers.add(TOPIC_DOORS_RETIRE_TARGET, handler)
    assert subscribers.deliver(TOPIC_DOORS_RETIRE_TARGET, payload, SENDER) == 0

    assert heard == []
    assert SECRET not in str(refused.value)
    assert len(said) == 1 and SECRET not in said[0]


# ==== The in-process bus =========================================================


def test_a_publish_reaches_every_subscriber_of_its_topic_with_its_sender():
    bus = MemoryServerBus()
    first, handler_1 = _recorder()
    second, handler_2 = _recorder()
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler_1)
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler_2)

    bus.publish(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, sender=SENDER)

    for heard in (first, second):
        assert len(heard) == 1
        message = heard[0]
        assert (message.topic, dict(message.payload), message.sender) == (
            TOPIC_CREDENTIALS_CHANGED,
            {'revoked': '0', 'row_id': 'row-1'},
            SENDER,
        )


def test_the_payload_a_handler_receives_is_its_own_read_only_copy():
    bus = MemoryServerBus()
    heard, handler = _recorder()
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler)
    sent = {'revoked': '0', 'row_id': 'row-1'}

    bus.publish(TOPIC_CREDENTIALS_CHANGED, sent, sender=SENDER)
    sent['row_id'] = 'changed-after'

    assert heard[0].payload['row_id'] == 'row-1'
    with pytest.raises(TypeError):
        heard[0].payload['row_id'] = 'x'  # type: ignore[index]


def test_an_ended_subscription_hears_nothing_and_ending_it_twice_does_nothing():
    bus = MemoryServerBus()
    heard, handler = _recorder()
    unsubscribe = bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler)

    unsubscribe()
    unsubscribe()
    bus.publish(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, sender=SENDER)

    assert heard == []


def test_a_subscription_to_a_topic_outside_the_set_is_refused():
    with pytest.raises(ServerBusError, match='no such topic'):
        MemoryServerBus().subscribe('billing.webhook', lambda message: None)


@pytest.mark.parametrize(('topic', 'payload', 'sender'), MALFORMED)
def test_a_publish_of_an_unknown_topic_or_a_bad_shape_is_refused_and_reaches_no_one(topic, payload, sender):
    bus = MemoryServerBus()
    heard, handler = _recorder()
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler)

    with pytest.raises(ServerBusError) as refused:
        bus.publish(topic, payload, sender=sender)

    assert heard == []
    assert SECRET not in str(refused.value)


@pytest.mark.parametrize(('topic', 'payload', 'sender'), MALFORMED)
def test_a_received_message_of_an_unknown_topic_or_a_bad_shape_is_dropped_with_a_warning_quoting_none_of_it(
    said, topic, payload, sender
):
    """What arrives from the bus is data: checked, and a bad one dropped naming at most its topic."""
    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, handler)

    assert subscribers.deliver(topic, payload, sender) == 0

    assert heard == []
    assert len(said) == 1 and said[0].startswith('The server bus dropped')
    assert SECRET not in said[0] and 'row-1' not in said[0]


def test_a_subscriber_that_raises_never_stops_the_next_and_is_logged_by_its_type_only(said):
    bus = MemoryServerBus()
    heard, handler = _recorder()

    def failing(message):
        raise RuntimeError(f'could not forget {message.payload["row_id"]}: {SECRET}')

    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, failing)
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, handler)

    bus.publish(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, sender=SENDER)

    assert [dict(message.payload) for message in heard] == [{'revoked': '0', 'row_id': 'row-1'}]
    assert len(said) == 1 and 'RuntimeError' in said[0] and TOPIC_CREDENTIALS_CHANGED in said[0]
    assert SECRET not in said[0] and 'row-1' not in said[0]


# ==== The wire form a networked backend uses =====================================


def test_an_envelope_is_encoded_checked_and_delivered_as_it_was_sent():
    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, handler)

    text = encode_message(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, SENDER)

    assert json.loads(text) == {
        'topic': TOPIC_CREDENTIALS_CHANGED,
        'sender': SENDER,
        'payload': {'revoked': '0', 'row_id': 'row-1'},
    }
    assert subscribers.deliver_encoded(text) == 1
    assert subscribers.deliver_encoded(text.encode('utf-8')) == 1
    assert [(m.topic, dict(m.payload), m.sender) for m in heard] == [
        (TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, SENDER)
    ] * 2


@pytest.mark.parametrize(('topic', 'payload', 'sender'), MALFORMED)
def test_an_envelope_of_a_bad_message_is_never_encoded(topic, payload, sender):
    with pytest.raises(ServerBusError) as refused:
        encode_message(topic, payload, sender)
    assert SECRET not in str(refused.value)


@pytest.mark.parametrize(
    'data',
    [
        pytest.param(f'not json {SECRET}', id='not-json'),
        pytest.param(b'\xff\xfe' + SECRET.encode(), id='not-utf8'),
        pytest.param(json.dumps([SECRET]), id='a-list'),
        pytest.param(
            json.dumps({'topic': TOPIC_CREDENTIALS_CHANGED, 'payload': {'revoked': '0', 'row_id': SECRET}}),
            id='no-sender',
        ),
        pytest.param(
            json.dumps(
                {
                    'topic': TOPIC_CREDENTIALS_CHANGED,
                    'sender': SENDER,
                    'payload': {'revoked': '0', 'row_id': 'r'},
                    'extra': SECRET,
                }
            ),
            id='extra-key',
        ),
        pytest.param(
            json.dumps(
                {
                    'topic': TOPIC_CREDENTIALS_CHANGED,
                    'sender': SENDER,
                    'payload': {'revoked': '0', 'row_id': 'r', 'x': SECRET},
                }
            ),
            id='bad-payload',
        ),
        pytest.param(
            json.dumps(
                {
                    'topic': TOPIC_CREDENTIALS_CHANGED,
                    'sender': SENDER,
                    'payload': {'revoked': '0', 'row_id': SECRET * CONST_SERVER_BUS_MAX_MESSAGE_BYTES},
                }
            ),
            id='oversize',
        ),
    ],
)
def test_a_received_envelope_that_is_not_one_is_dropped_with_a_warning_quoting_none_of_it(said, data):
    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, handler)

    assert subscribers.deliver_encoded(data) == 0

    assert heard == []
    assert len(said) == 1 and said[0].startswith('The server bus dropped')
    assert SECRET not in said[0]


def test_a_received_envelope_nested_past_the_decoders_depth_is_dropped_never_raised(said, monkeypatch):
    """
    JSON nested deeper than the decoder recurses raises RecursionError, not a ValueError: it is dropped all the same.

    The deepest nesting that fits the size bound reaches the decoder for
    real; whether it recurses past the limit depends on the interpreter, so
    the decoder's own RecursionError is also raised directly.
    """
    subscribers = Subscribers()
    heard, handler = _recorder()
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, handler)
    depth = (CONST_SERVER_BUS_MAX_MESSAGE_BYTES - 1) // 2

    assert subscribers.deliver_encoded('[' * depth + ']' * depth) == 0

    def recursing(data):
        raise RecursionError('maximum recursion depth exceeded while decoding a JSON array')

    monkeypatch.setattr(server_bus, 'json', SimpleNamespace(loads=recursing, dumps=json.dumps))
    assert subscribers.deliver_encoded('[[[0]]]') == 0

    assert heard == []
    assert len(said) == 2 and all(line.startswith('The server bus dropped') for line in said)


# ==== The gap ====================================================================


def test_a_gap_reaches_each_subscription_that_set_a_hook_with_its_topic(said):
    subscribers = Subscribers()
    gaps = []
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, lambda message: None, gaps.append)
    subscribers.add(TOPIC_CREDENTIALS_CHANGED, lambda message: None)
    ended = subscribers.add(TOPIC_CREDENTIALS_CHANGED, lambda message: None, gaps.append)
    ended()

    def failing(topic):
        raise RuntimeError(SECRET)

    subscribers.add(TOPIC_CREDENTIALS_CHANGED, lambda message: None, failing)

    subscribers.gap()

    assert gaps == [TOPIC_CREDENTIALS_CHANGED]
    # a hook that raises is logged by its type and never stops another
    assert len(said) == 1 and 'RuntimeError' in said[0] and SECRET not in said[0]


def test_the_in_process_bus_never_reports_a_gap():
    bus = MemoryServerBus()
    gaps = []
    bus.subscribe(TOPIC_CREDENTIALS_CHANGED, lambda message: None, on_gap=gaps.append)

    bus.publish(TOPIC_CREDENTIALS_CHANGED, {'revoked': '0', 'row_id': 'row-1'}, sender=SENDER)

    assert gaps == []


# ==== The process bus ============================================================


def test_the_server_bus_is_the_installed_backend_else_the_in_process_one():
    installed = MemoryServerBus()
    install_server_bus(installed)
    try:
        assert server_bus.server_bus() is installed
    finally:
        install_server_bus(None)
    assert isinstance(server_bus.server_bus(), MemoryServerBus)
    assert server_bus.server_bus() is not installed
