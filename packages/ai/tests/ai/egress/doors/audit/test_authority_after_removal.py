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
Doors audit, area A (DA-15): a named team's handle after its caller is removed from the team.

Status's rule (2026-12-05): a handle on @team, @org or a named team is decided
again once 60 s of USE have passed since its last decision (not on every
operation: that would be an account call per operation). So after a removal,
an operation inside the window may be served; every operation more than 60 s
after the last decision is refused, the backend is closed, and an open
transaction is reported rolled back. On 4a7a0576b1 the decision runs only at
the handle's open and at a reopen after an idle close (service._admit), so
these tests fail there.

Not live: the doors service over its own test fakes (test_service.Rig).
"""

from __future__ import annotations

import asyncio

import pytest

from tests.ai.egress.doors.test_service import Rig

#: Seconds of use after which a team handle is decided again (Status's rule).
_WINDOW = 60.0


async def _opened_then_removed(tmp_path):
    """A named-team handle, decided at its open (the clock's now), then the account starts denying (the removal)."""
    rig = Rig(tmp_path)
    handle = await rig.open(scope='@development')
    decided_at = rig.clock.now
    body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
    assert 'error' not in body, body
    rig.account.allowed = False
    return rig, handle, decided_at


@pytest.mark.parametrize('after, served', [(30.0, True), (59.0, True), (61.0, False), (91.0, False), (300.0, False)])
def test_a_removed_members_team_handle_is_refused_once_the_window_has_passed(tmp_path, after, served):
    """``after`` seconds past the last decision: served inside the 60 s window, refused past it (59 s / 61 s the edges)."""

    async def run():
        rig, handle, decided_at = await _opened_then_removed(tmp_path)
        rig.clock.now = decided_at + after
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        got = 'error' not in body
        print(f'\n{after:.0f} s after the last decision: {"served" if got else "refused"} {body.get("error", "")}')
        assert got == served, (
            f'{after:.0f} s after the last decision the operation was {"served" if got else "refused"}'
        )

    asyncio.run(run())


def test_nothing_is_served_more_than_60_s_after_the_removal_while_the_handle_stays_busy(tmp_path):
    """Operations every 30 s after the removal: none past the window is served (a busy handle never escapes it)."""

    async def run():
        rig, handle, decided_at = await _opened_then_removed(tmp_path)
        late = []
        for step in range(1, 7):
            rig.clock.now = decided_at + 30.0 * step
            body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
            if 'error' not in body and 30.0 * step > _WINDOW:
                late.append(30.0 * step)
        assert not late, f'served at {late} s after the last decision, past the {_WINDOW:.0f} s window'

    asyncio.run(run())


def test_a_transaction_held_open_past_the_window_is_rolled_back_and_said_so(tmp_path):
    """Begin before the removal; the first operation past the window is refused, the transaction rolled back in words."""

    async def run():
        rig, handle, decided_at = await _opened_then_removed(tmp_path)
        rig.account.allowed = True
        body, _ = await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        assert 'error' not in body, body
        rig.account.allowed = False
        rig.clock.now = decided_at + 61.0
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert 'error' in body, (
            f'an operation 61 s after the last decision was served inside an open transaction: {body}'
        )
        words = str(body['error']).lower()
        assert 'roll' in words, f'the refusal does not say the transaction was rolled back: {body["error"]}'
        assert rig.made[-1].closed, 'the backend of the refused handle is still open'

    asyncio.run(run())
