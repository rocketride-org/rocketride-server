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
The account layer fails closed.

The doors' one decision path is ``authorize.authorize_door``. This test
stubs the account layer and breaks its decision: when
``authorize_door_target`` raises, the open must be refused (fail closed).

Not live.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai.egress.doors.authorize import authorize_door
from ai.modules.task.door_scope import DoorScope


class _Decision:
    def __init__(self, allowed: bool, reason: str) -> None:
        self.allowed, self.reason = allowed, reason

    def __bool__(self) -> bool:
        return self.allowed


class _Account:
    """An account layer whose decision can be made to fail."""

    def __init__(self, *, allow=True, decide_fails=False) -> None:
        self.allow, self.decide_fails = allow, decide_fails
        self.audited = []

    async def credential_limits(self, caller, deploy=False):
        return {}

    async def authorize_door_target(self, target):
        if self.decide_fails:
            raise RuntimeError('account store down')
        return _Decision(self.allow, 'member' if self.allow else 'not_member')

    async def audit(self, *args, **kwargs):
        self.audited.append((args, kwargs))


_TASK = SimpleNamespace(binding_is_dispatch=lambda correlation_id: False)
_CONTROL = SimpleNamespace(owner_type='user', owner_id='u-1', control_id='c-1', rung='me')
_CALLER = SimpleNamespace(userId='u-1', organization={'id': 'org-a', 'teams': [{'id': 't-2'}]})
_NAMED = DoorScope('org-a', '=team/t-2')


def _open(account, door='database', word='=team/t-2'):
    return asyncio.run(authorize_door(account, _TASK, 'b-1', _CONTROL, _CALLER, _NAMED, word, door))


@pytest.mark.parametrize('door', ['database'])
def test_an_account_decision_that_fails_refuses_the_open(door):
    """``authorize_door_target`` raises: the open fails closed (refused), never allowed."""
    account = _Account(decide_fails=True)
    with pytest.raises(Exception) as raised:
        _open(account, door=door)
    assert not isinstance(raised.value, AssertionError)
