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
A parked page's cursor a node holds from one call is refused when presented in another org's call on the same control.

A node can carry a parked page's cursor (``gw.page``) from binding A (Alice,
org-1) into binding B (Bob, org-2) on the SAME control and engine, while A
lives and after A ends. It must be refused. The door handles are
test_ids_across_bindings.py's; the state lock token is test_node_doors.py's.

Not live: the doors service over its own test fakes (test_service.Rig).
"""

from __future__ import annotations

import asyncio

from ai.account.models import AccountInfo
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


def test_a_parked_page_is_refused_to_another_orgs_binding_of_the_same_control(tmp_path):
    """Alice's result is parked in pages; Bob's binding presents her handle and cursor: refused, alive or ended."""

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
