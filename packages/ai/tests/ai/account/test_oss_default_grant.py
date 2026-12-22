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

"""
The OSS server's default grant holds only permissions something checks.

``read``, ``write`` and ``execute`` were never checked, so none of them is granted to
the local Development team, nor carried by an org admin's expansion. ``task.debug`` stays
granted and expanded (kept for a new use), though nothing checks it
since the DAP ``launch`` path went.
"""

import asyncio

import pytest

from ai.account.models import _FULL_TEAM_PERMISSIONS
from ai.account.oss import Account

#: Permission names nothing checks any more.
_REMOVED = {'read', 'write', 'execute'}


@pytest.fixture
def account(monkeypatch):
    """An OSS account with no key in the environment and an empty app rail."""
    for name in ('RR_APIKEY', 'ROCKETRIDE_APIKEY'):
        monkeypatch.delenv(name, raising=False)
    acct = Account.__new__(Account)  # the constructor needs a server; authenticate does not

    async def no_apps():
        return []

    monkeypatch.setattr(acct, '_assemble_apps', no_apps)
    return acct


def test_the_oss_default_grant_holds_none_of_the_removed_names(account):
    """The local Development team carries every team permission (task.debug kept, the three publish permissions
    among them), and none of the removed ones.
    """
    info = asyncio.run(account.authenticate('anything'))
    (team,) = info.organization['teams']

    assert not _REMOVED & set(team['permissions'])
    assert set(team['permissions']) == {
        'team.admin',
        'task.control',
        'task.data',
        'task.monitor',
        'task.debug',
        'task.store',
        'app.publish',
        'pipeline.publish',
        'node.publish',
    }
    # The org admin's expansion, which the OSS identity resolves through, carries none of them either
    assert not _REMOVED & set(_FULL_TEAM_PERMISSIONS)
    # task.debug is kept, granted and expanded (before this change it had been removed from both)
    assert 'task.debug' in team['permissions'] and 'task.debug' in _FULL_TEAM_PERMISSIONS
