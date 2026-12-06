# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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

"""
Doors audit, area A (Status's follow-up to DA-6): every id a node holds from one call, presented in another org's call.

DA-6: a ``self.files`` handle crossed callers of one shared control. The
siblings: each other id a node can carry from binding A (Alice, org-1) into
binding B (Bob, org-2) on the SAME control and engine, while A lives and after
A ends: a database or vector door handle, a parked page's cursor
(``gw.page``), a state lock token. Each must be refused (or reach only B's own
scope).

Not live: the doors service over its own test fakes (test_service.Rig) and
the real channel dispatch for state (the doubles of test_node_doors.py).
"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from ai.account.models import AccountInfo
from ai.account.state_store import MemoryStateStore, install_state_store
from ai.egress.doors.service import KIND_HANDLE_GONE
from ai.modules.task import node_doors  # noqa: F401 - registers the channel commands
from ai.modules.task.task_channel import ChannelStreams, handle
from ai.modules.task.task_control import TaskControl
from tests.ai.egress.doors.test_service import Rig, _error

BOB = AccountInfo(
    userId='bob',
    organization={
        'id': 'org-2',
        'name': 'org-2',
        'permissions': [],
        'teams': [{'id': 'team-b', 'name': 'B', 'permissions': ['task.data']}],
    },
    teamOrder=['team-b'],
)

_OP = {'database': 'gw.db.execute', 'vector': 'gw.vec.search'}


@pytest.mark.parametrize('door', ['database', 'vector'])
def test_a_door_handle_is_refused_to_another_orgs_binding_of_the_same_control(tmp_path, door):
    """Alice's binding opens a handle; Bob's binding (org-2) of the same control presents it: handle_gone, before and after her end."""

    async def run():
        rig = Rig(tmp_path)
        control, _ = rig.engines['e1'].bindings['c1']
        rig.engines['e1'].admit('bob1', control, BOB)
        held = await rig.open(cid='c1', door=door)
        body, _ = await rig.ask('e1', _OP[door], {'correlationId': 'bob1', 'handle': held})
        assert _error(body)['kind'] == KIND_HANDLE_GONE, f'while alive: {body}'
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e1', _OP[door], {'correlationId': 'bob1', 'handle': held})
        assert _error(body)['kind'] == KIND_HANDLE_GONE, f'after her end: {body}'

    asyncio.run(run())


def test_a_parked_page_is_refused_to_another_orgs_binding_of_the_same_control(tmp_path):
    """Alice's result is parked in pages; Bob's binding presents her handle and page cursor: refused, before and after her end."""

    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        control, _ = rig.engines['e1'].bindings['c1']
        rig.engines['e1'].admit('bob1', control, BOB)
        held = await rig.open(cid='c1')
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': held, 'count': 20})
        cursor = body['cursor']
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'bob1', 'handle': held, 'cursor': cursor})
        assert 'rows' not in page and _error(page)['class'] == 'refused', f'while alive: {page}'
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'bob1', 'handle': held, 'cursor': cursor})
        assert 'rows' not in page and _error(page)['class'] == 'refused', f'after her end: {page}'

    asyncio.run(run())


# ==== state: a lock token ==========================================================

ALICE = AccountInfo(
    userId='alice',
    organization={
        'id': 'org-1',
        'name': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-a', 'name': 'A', 'permissions': ['task.data']}],
    },
    teamOrder=['team-a'],
)

PUBLIC = TaskControl(
    key='=control/' + uuid.uuid4().hex,
    address='acme.tool.webhook',
    project_id='tool',
    rung='public',
    owner_kind='org',
    userId='',
    teamId='',
    orgId='org-1',
    env_team='',
    caller_id='',
    ttl=0,
)


class _Engine:
    def __init__(self):
        self.engine_id = 42
        self.streams = ChannelStreams()
        self.bindings = {}
        self.self_driven = False

    def binding_control(self, correlation_id):
        return self.bindings.get(correlation_id or '', (None, None))[0]

    def binding_caller(self, correlation_id):
        return self.bindings.get(correlation_id or '', (None, None))[1]

    def binding_is_dispatch(self, correlation_id):
        return False


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


async def _ask(engine, command, **arguments):
    response = await handle(
        engine, _Client(), engine.streams, {'command': command, 'arguments': arguments}, startup_open=False
    )
    if not response['success']:
        raise RuntimeError(response['message'])
    return response['body']


@pytest.fixture
def state():
    store = MemoryStateStore()
    install_state_store(store)
    yield store
    install_state_store(None)


async def test_a_state_lock_token_never_reaches_another_callers_key(state):
    """Alice locks and writes her key; Bob (org-2) presents her token on the same key name: only his own key is touched."""
    engine = _Engine()
    engine.bindings['a1'] = (PUBLIC, ALICE)
    await _ask(engine, 'state.put', correlationId='a1', key='k', value='alice')
    locked = await _ask(engine, 'state.lock', correlationId='a1', key='k')
    assert locked['acquired']
    del engine.bindings['a1']
    engine.bindings['b1'] = (PUBLIC, BOB)
    released = await _ask(engine, 'state.unlock', correlationId='b1', key='k', token=locked['token'])
    assert released['released'] is False
    try:  # refused (the token fences Bob's own key, which holds no lock), or a write to Bob's own key: both safe
        await _ask(engine, 'state.put', correlationId='b1', key='k', value='bob', token=locked['token'])
    except RuntimeError:
        pass
    engine.bindings['a2'] = (PUBLIC, ALICE)
    assert (await _ask(engine, 'state.get', correlationId='a2', key='k')).get('value') == 'alice'
    again = await _ask(engine, 'state.lock', correlationId='a2', key='k')
    assert again['acquired'] is False, "Bob's unlock with Alice's token released her lease"
