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
Doors audit, area A: every decision on another team is audited, and the account layer fails closed.

Claim 1 of the brief: "every decision on another team is audited". The
doors' one decision path is ``authorize.authorize_door``. These tests stub
the account layer and break each of its three calls in turn:

- the audit hook raises on an ALLOW of a named team: the open must not
  proceed unrecorded (today the code says "the audit is a record, not the
  decision" and lets it through: authorize.py audit_door);
- ``authorize_door_target`` raises: the open must be refused (fail closed);
- ``credential_limits`` raises: refused (the code does this).

Not live.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai.egress.doors.authorize import DoorTargetRefused, authorize_door
from ai.modules.task.door_scope import DoorScope


class _Decision:
    def __init__(self, allowed: bool, reason: str) -> None:
        self.allowed, self.reason = allowed, reason

    def __bool__(self) -> bool:
        return self.allowed


class _Account:
    """An account layer whose calls can each be made to fail."""

    def __init__(self, *, allow=True, audit_fails=False, decide_fails=False, limits_fail=False) -> None:
        self.allow, self.audit_fails, self.decide_fails, self.limits_fail = (
            allow,
            audit_fails,
            decide_fails,
            limits_fail,
        )
        self.audited = []

    async def credential_limits(self, caller, deploy=False):
        if self.limits_fail:
            raise RuntimeError('limits store down')
        return {}

    async def authorize_door_target(self, target):
        if self.decide_fails:
            raise RuntimeError('account store down')
        return _Decision(self.allow, 'member' if self.allow else 'not_member')

    async def audit(self, *args, **kwargs):
        if self.audit_fails:
            raise RuntimeError('audit store down')
        self.audited.append((args, kwargs))


_TASK = SimpleNamespace(binding_is_dispatch=lambda correlation_id: False)
_CONTROL = SimpleNamespace(owner_type='user', owner_id='u-1', control_id='c-1', rung='me')
_CALLER = SimpleNamespace(userId='u-1', organization={'id': 'org-a', 'teams': [{'id': 't-2'}]})
_NAMED = DoorScope('org-a', '=team/t-2')


def _open(account, door='database', word='=team/t-2'):
    return asyncio.run(authorize_door(account, _TASK, 'b-1', _CONTROL, _CALLER, _NAMED, word, door))


@pytest.mark.parametrize('door', ['database', 'vector', 'graph', 'state', 'files'])
def test_an_allow_on_another_team_is_never_granted_unrecorded(door):
    """The audit hook fails on a named-team allow: the open is refused, or the allow is recorded elsewhere."""
    account = _Account(audit_fails=True)
    try:
        target = _open(account, door=door)
    except DoorTargetRefused:
        return
    pytest.fail(f'the {door} door opened {target["kind"]}/{target["id"]} ({target["how"]}) with its audit entry lost')


@pytest.mark.parametrize('door', ['database', 'vector', 'graph', 'state', 'files'])
def test_an_account_decision_that_fails_refuses_the_open(door):
    """``authorize_door_target`` raises: the open fails closed (refused), never allowed."""
    account = _Account(decide_fails=True)
    with pytest.raises(Exception) as raised:
        _open(account, door=door)
    assert not isinstance(raised.value, AssertionError)


def test_unreadable_credential_limits_refuse_the_open():
    """``credential_limits`` raises: refused in words."""
    with pytest.raises(DoorTargetRefused):
        _open(_Account(limits_fail=True))


def test_a_named_team_allow_and_every_denial_are_audited():
    """The audit gets one row for a named-team allow and one for a denial, with no content."""
    allowed = _Account()
    _open(allowed)
    denied = _Account(allow=False)
    with pytest.raises(DoorTargetRefused):
        _open(denied)
    assert len(allowed.audited) == 1 and len(denied.audited) == 1
    for account in (allowed, denied):
        kwargs = account.audited[0][1]
        assert set(kwargs['request_data']) == {'door', 'kind', 'id', 'how', 'control_id', 'rung'}


class _SlowFailingAudit(_Account):
    """An audit store that takes a moment, then fails: the window in which a second request can slip through."""

    async def audit(self, *args, **kwargs):
        await asyncio.sleep(0.2)
        raise RuntimeError('audit store down')


def test_a_concurrent_second_named_team_request_is_never_allowed_while_the_first_ones_audit_fails():
    """Two requests of one binding on one named team at once, the audit store failing: neither is allowed."""
    account = _SlowFailingAudit()

    async def both():
        return await asyncio.gather(
            authorize_door(account, _TASK, 'b-1', _CONTROL, _CALLER, _NAMED, '=team/t-2', 'database'),
            authorize_door(account, _TASK, 'b-1', _CONTROL, _CALLER, _NAMED, '=team/t-2', 'database'),
            return_exceptions=True,
        )

    results = asyncio.run(both())
    allowed = [r for r in results if not isinstance(r, BaseException)]
    print(f'\noutcomes: {[type(r).__name__ for r in results]}')
    assert not allowed, f'{len(allowed)} of 2 concurrent requests reached team t-2 with no audit row written'
