# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The registry of an engine's IGlobal sets, and the transport line that feeds it.

The registry is loaded by path, as ``test_engine_key_parity`` loads the engine
key: it is pure, so nothing of the server is needed to test it.
"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_SOURCE = Path(__file__).resolve().parents[4] / 'src' / 'ai' / 'modules' / 'task' / 'global_slots.py'
_spec = importlib.util.spec_from_file_location('global_slots_under_test', _SOURCE)
global_slots = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = global_slots
_spec.loader.exec_module(global_slots)

GlobalSlotRegistry = global_slots.GlobalSlotRegistry

CONTROL = '=control/' + 'a' * 32
OTHER = '=control/' + 'b' * 32
HOLDERS = {CONTROL, OTHER}


def line(action, node='llm_1', control=CONTROL, user='user-1', key='fp-1', incarnation=1, **more):
    """One announcement body, as the transport hands it over."""
    return {
        'action': action,
        'controlId': control,
        'orgId': 'org-1' if user else '',
        'userId': user,
        'globalKey': key,
        'node': node,
        'incarnation': incarnation,
        **more,
    }


def without_incarnation(body):
    """An announcement body with no incarnation."""
    return {name: value for name, value in body.items() if name != 'incarnation'}


def test_slots_of_one_key_across_nodes_are_one_set():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', 'chat_1', stackIndex=0), 10.0, HOLDERS)
    assert key == (CONTROL, 'org-1', 'user-1', 'fp-1')
    assert registry.apply(line('built', 'llm_1', stackIndex=1), 12.0, HOLDERS) == key

    (found,) = registry.sets()
    assert found.key == key
    assert sorted(found.slots) == ['chat_1', 'llm_1']
    assert found.slots['llm_1'].stack_index == 1
    assert found.built_at == 10.0
    assert not found.releasing
    assert len(registry) == 2


def test_each_caller_and_each_configuration_is_a_set_of_its_own():
    registry = GlobalSlotRegistry()
    registry.apply(line('built', user='user-1'), 1.0, HOLDERS)
    registry.apply(line('built', user='user-2'), 2.0, HOLDERS)
    registry.apply(line('built', user='user-1', key='fp-2'), 3.0, HOLDERS)
    registry.apply(line('built', control=OTHER), 4.0, HOLDERS)

    assert len(registry.sets()) == 4
    assert len(registry.sets_of(CONTROL)) == 3
    assert len(registry.sets_of(OTHER)) == 1


def test_releasing_marks_the_set_and_ended_removes_it():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', 'chat_1'), 1.0, HOLDERS)
    registry.apply(line('built', 'llm_1'), 1.0, HOLDERS)

    assert registry.apply(line('releasing', 'llm_1'), 2.0, HOLDERS) == key
    assert registry.get(key).releasing
    # Said twice changes nothing
    assert registry.apply(line('releasing', 'llm_1'), 2.0, HOLDERS) is None

    assert registry.apply(line('ended', 'llm_1', reason='released'), 3.0, HOLDERS) == key
    assert sorted(registry.get(key).slots) == ['chat_1']
    assert not registry.get(key).releasing

    # The last slot going takes the set with it
    assert registry.apply(line('ended', 'chat_1', reason='idle'), 4.0, HOLDERS) == key
    assert registry.get(key) is None
    assert registry.sets() == []
    assert len(registry) == 0


def test_an_end_is_applied_after_the_control_let_go_of_the_engine():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built'), 1.0, HOLDERS)
    # The control released its hold; the engine ends its slots after that
    assert registry.apply(line('ended', reason='released'), 2.0, set()) == key
    assert registry.sets() == []


def test_a_slot_built_for_a_control_that_does_not_hold_the_engine_is_refused():
    registry = GlobalSlotRegistry()
    assert registry.apply(line('built'), 1.0, {OTHER}) is None
    assert registry.sets() == []


def test_the_default_slot_needs_no_holder():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', control='', user='', key=''), 1.0, set())
    assert key == ('', '', '', '')
    assert len(registry.sets_of('')) == 1


def test_an_end_or_a_mark_for_a_slot_not_kept_changes_nothing():
    registry = GlobalSlotRegistry()
    assert registry.apply(line('ended'), 1.0, HOLDERS) is None
    assert registry.apply(line('releasing'), 1.0, HOLDERS) is None
    registry.apply(line('built', 'chat_1'), 1.0, HOLDERS)
    assert registry.apply(line('ended', 'llm_1'), 2.0, HOLDERS) is None
    assert len(registry) == 1


def test_a_slot_built_again_is_taken_as_new():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built'), 1.0, HOLDERS)
    registry.apply(line('releasing'), 2.0, HOLDERS)
    assert registry.apply(line('built'), 3.0, HOLDERS) == key
    assert not registry.get(key).releasing
    assert registry.get(key).built_at == 3.0
    assert len(registry) == 1


def test_an_old_slot_ending_beside_a_new_one_of_its_key_leaves_the_new_one():
    # A released slot stays alive for the binding that holds it, while the next claim builds a new one of the same key
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', incarnation=1), 1.0, HOLDERS)
    assert registry.apply(line('releasing', incarnation=1), 2.0, HOLDERS) == key
    assert registry.apply(line('built', incarnation=2), 3.0, HOLDERS) == key

    # The old one ending is not the current one ending: nothing visible changes
    assert registry.apply(line('ended', incarnation=1, reason='released'), 4.0, HOLDERS) is None
    found = registry.get(key)
    assert found is not None
    assert found.slots['llm_1'].incarnation == 2
    assert not found.releasing
    assert len(registry) == 1

    # Nor does the old one's mark arriving late
    assert registry.apply(line('releasing', incarnation=1), 5.0, HOLDERS) is None
    assert not registry.get(key).releasing

    assert registry.apply(line('ended', incarnation=2, reason='idle'), 6.0, HOLDERS) == key
    assert registry.get(key) is None
    assert len(registry) == 0


def test_an_end_or_a_mark_naming_another_incarnation_changes_nothing():
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', incarnation=5), 1.0, HOLDERS)
    assert registry.apply(line('releasing', incarnation=9), 2.0, HOLDERS) is None
    assert registry.apply(line('ended', incarnation=9, reason='idle'), 3.0, HOLDERS) is None
    assert registry.get(key).slots['llm_1'].incarnation == 5
    assert not registry.get(key).releasing
    assert len(registry) == 1


@pytest.mark.parametrize('action', ['releasing', 'ended'])
def test_an_end_or_a_mark_without_an_incarnation_changes_nothing(action):
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built'), 1.0, HOLDERS)
    assert registry.apply(without_incarnation(line(action)), 2.0, HOLDERS) is None
    assert len(registry) == 1
    assert not registry.get(key).releasing


@pytest.mark.parametrize(
    'body',
    [
        without_incarnation(line('built')),
        line('built', incarnation=None),
        line('built', incarnation=True),
        line('built', incarnation='1'),
        line('built', incarnation=1.0),
        line('built', incarnation=0),
        line('built', incarnation=-1),
    ],
)
def test_a_built_without_an_incarnation_is_refused(body):
    registry = GlobalSlotRegistry()
    assert registry.apply(body, 1.0, HOLDERS) is None
    assert registry.sets() == []


@pytest.mark.parametrize(
    'body',
    [
        None,
        'built',
        [],
        {},
        line('rebuilt'),
        line('built', node=''),
        line('built', node=7),
        line('built', control=None),
        line('built', key='k' * 257),
        {**line('built'), 'orgId': ['org-1']},
    ],
)
def test_a_malformed_announcement_is_refused(body):
    registry = GlobalSlotRegistry()
    assert registry.apply(body, 1.0, HOLDERS) is None
    assert registry.sets() == []


@pytest.mark.parametrize('stack_index', [True, -1, '3', 2.5, None])
def test_a_stack_index_that_is_not_a_position_is_dropped(stack_index):
    registry = GlobalSlotRegistry()
    key = registry.apply(line('built', stackIndex=stack_index), 1.0, HOLDERS)
    assert registry.get(key).slots['llm_1'].stack_index is None


def test_the_registry_is_bounded(monkeypatch):
    monkeypatch.setattr(global_slots, 'CONST_GLOBAL_SLOTS_MAX', 2)
    registry = GlobalSlotRegistry()
    assert registry.apply(line('built', 'a'), 1.0, HOLDERS)
    assert registry.apply(line('built', 'b'), 1.0, HOLDERS)
    assert registry.apply(line('built', 'c'), 1.0, HOLDERS) is None
    assert registry.apply(line('built', user='user-2'), 1.0, HOLDERS) is None
    assert len(registry) == 2
    # Room again once one ends
    registry.apply(line('ended', 'a'), 2.0, HOLDERS)
    assert registry.apply(line('built', 'c'), 3.0, HOLDERS)


def test_clear_forgets_every_set_and_names_what_it_kept():
    registry = GlobalSlotRegistry()
    first = registry.apply(line('built', user='user-1'), 1.0, HOLDERS)
    second = registry.apply(line('built', user='user-2'), 1.0, HOLDERS)
    assert registry.clear() == [first, second]
    assert registry.sets() == []
    assert len(registry) == 0
    assert registry.clear() == []


# ---------------------------------------------------------------------------
# The transport: a '>GLB' line becomes an event for the engine alone
# ---------------------------------------------------------------------------


def _received(message):
    """What the stdio transport hands on for one line of an engine's stdout."""
    transport_stdio = pytest.importorskip('ai.common.dap.transport_stdio')
    transport = transport_stdio.TransportStdio.__new__(transport_stdio.TransportStdio)
    events = []

    async def receive(event):
        events.append(event)

    transport._transport_receive = receive
    transport._debug_message = lambda *_args, **_kwargs: None
    asyncio.run(transport._process_message('stdout', message))
    return events


def test_a_glb_line_becomes_a_global_slot_event():
    body = line('built', stackIndex=2)
    assert _received('>GLB*' + json.dumps(body)) == [
        {'type': 'event', 'event': 'apaevt_global_slot', 'body': body},
    ]


@pytest.mark.parametrize('message', ['>GLB*', '>GLB*not json', '>GLB*[1, 2]', '>GLB*"built"'])
def test_a_malformed_glb_line_is_dropped_and_never_shown(message):
    # The line names controls, so it is not echoed as output the way other malformed lines are
    assert _received(message) == []
