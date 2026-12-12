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
Every id the doors hand a binding is that binding's alone.

One control serves every caller of a public rung on one engine, of any org.
Alice's binding (org-1) and Bob's (org-2) share the engine and the control;
a handle Alice's binding was given, presented by Bob's, is refused
(handle_gone), while Alice's binding lives and after it ends. Every door's
operation on a handle (a read, an execute, a commit or rollback, a vector or
graph call) finds it through the same lookup, so one door stands for all.

The siblings already proven elsewhere: the files door's handles and a state
lock token (test_node_doors), a parked page's cursor (gw.page,
audit/test_sibling_ids_across_callers), and a gate's one-time login token,
which answers only the libpq connection the door made for that connection
and is burned at its match (test_pg_gate.py).
"""

from __future__ import annotations

import asyncio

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


def test_each_doors_handle_answers_only_the_binding_that_opened_it(tmp_path):
    # Every door's operation, commit and rollback included, finds its handle through one lookup (_owned)
    door, op = 'database', 'gw.db.execute'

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
