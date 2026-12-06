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
Every id the doors hand a binding is that binding's alone (Status, after DA-6).

One control serves every caller of a public rung on one engine, of any org.
Alice's binding (org-1) and Bob's (org-2) share the engine and the control;
each id Alice's binding was given, presented by Bob's, is refused, while
Alice's binding lives and after it ends:

- a handle of each door (database, vector, graph): handle_gone;
- a transaction open on Alice's handle: Bob can neither commit it nor roll
  it back through her handle, and it stays Alice's to commit;
- the operations on her handle's cursors and reads, which travel on the
  handle: handle_gone.

The siblings already proven elsewhere: the files door's handles
(test_node_doors, audit/test_files_handle_across_callers), a parked page's
cursor (gw.page) and a state lock token (audit/test_sibling_ids_across_callers),
and a gate's one-time login token, which answers only the libpq connection
the door made for that connection and is burned at its match
(test_pg_gate.py).
"""

from __future__ import annotations

import asyncio

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors.service import KIND_HANDLE_GONE
from tests.ai.egress.doors.test_service import Rig, _error

#: Bob, of another org, calling the same public control.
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


def _with_bob(rig: Rig) -> None:
    """Admit Bob's binding ``bob1`` on Alice's engine and control."""
    control, _ = rig.engines['e1'].bindings['c1']
    rig.engines['e1'].admit('bob1', control, BOB)


@pytest.mark.parametrize(
    'door, op',
    [
        ('database', 'gw.db.execute'),
        ('database', 'gw.db.read'),
        ('database', 'gw.db.begin'),
        ('vector', 'gw.vec.search'),
        ('graph', 'gw.graph.query'),
    ],
)
def test_each_doors_handle_answers_only_the_binding_that_opened_it(tmp_path, door, op):
    async def run():
        rig = Rig(tmp_path)
        _with_bob(rig)
        held = await rig.open(cid='c1', door=door)
        body, _ = await rig.ask('e1', op, {'correlationId': 'bob1', 'handle': held})
        assert _error(body)['kind'] == KIND_HANDLE_GONE, f'while Alice lives: {body}'
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e1', op, {'correlationId': 'bob1', 'handle': held})
        assert _error(body)['kind'] == KIND_HANDLE_GONE, f'after her end: {body}'

    asyncio.run(run())


@pytest.mark.parametrize('verb', ['gw.db.commit', 'gw.db.rollback'])
def test_a_transaction_open_on_alices_handle_is_hers_to_end(tmp_path, verb):
    async def run():
        rig = Rig(tmp_path)
        _with_bob(rig)
        held = await rig.open(cid='c1')
        begun, _ = await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': held})
        assert 'error' not in begun, begun
        # Bob can neither commit nor roll back Alice's transaction through her handle
        body, _ = await rig.ask('e1', verb, {'correlationId': 'bob1', 'handle': held})
        assert _error(body)['kind'] == KIND_HANDLE_GONE, body
        # ... and it is still Alice's: her commit ends it
        ended, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': held})
        assert 'error' not in ended, ended

    asyncio.run(run())
