# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
An upload of a node as one of its organization's starts of the hour (``DeployCommands._deploy_add_node``).

The start is counted, and the packages are prepared, for the organization
whose policy was read: a session replaced while its count was read adds
nothing and counts nothing.
"""

from types import SimpleNamespace

import pytest

from ai.account import account
from ai.modules.task.custom_node_control import CustomNodeControl
from ai.modules.task.types import SessionChanged

from ....account.test_node_deploy import _add, _conn, _package, _versions, rail  # noqa: F401


@pytest.mark.asyncio
async def test_a_session_replaced_while_the_starts_were_read_counts_and_builds_nothing(rail, monkeypatch):  # noqa: F811
    async def policy(org_id, user_id, nodes):
        return {'startsPerHour': 5}

    monkeypatch.setattr(account, 'custom_node_policy', policy)
    conn = _conn()
    # A runtime that would start a box: none is started for the replaced session
    conn._server.custom_node_launcher.return_value = SimpleNamespace(isolated=True)
    other = SimpleNamespace(**vars(conn._account_info))
    other.userId, other.organization = 'u2', {**conn._account_info.organization, 'id': 'org-2'}

    class _Replaced(CustomNodeControl):
        """Its read of the count is where a second `auth` replaces the session."""

        async def read_usage(self, org_id):
            conn._account_info = other

    used = conn._server._custom_nodes = _Replaced()
    with pytest.raises(SessionChanged, match='nothing was added'):
        await _add(conn, _package())

    assert (used.starts_in_hour('org-1'), used.starts_in_hour('org-2')) == (0, 0)
    assert await _versions() == []
