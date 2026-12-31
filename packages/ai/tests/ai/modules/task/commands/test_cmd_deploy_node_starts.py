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

from ai.account import account, node_bundle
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


@pytest.mark.asyncio
async def test_an_upload_refused_while_another_is_built_is_not_one_of_the_hours_starts(rail, monkeypatch):  # noqa: F811
    async def policy(org_id, user_id, nodes):
        return {'startsPerHour': 5}

    monkeypatch.setattr(account, 'custom_node_policy', policy)
    monkeypatch.setattr(node_bundle, '_building', {'org-1'})
    conn = _conn()
    conn._server.custom_node_launcher.return_value = SimpleNamespace(isolated=True)

    class _Unread(CustomNodeControl):
        """It has no store to read."""

        async def read_usage(self, org_id):
            return None

    used = conn._server._custom_nodes = _Unread()
    with pytest.raises(node_bundle.BundleUnavailable, match='is being uploaded'):
        await _add(conn, _package())

    assert used.starts_in_hour('org-1') == 0
    assert await _versions() == []

    # A node with an IEndpoint has nothing built: it is added while the other build goes on
    added = await _add(conn, _package(files={'IEndpoint.py': ''}))
    assert added['body']['box']['route'] == 'whole' and len(await _versions()) == 1
    assert used.starts_in_hour('org-1') == 0  # and nothing started for it


@pytest.mark.asyncio
async def test_a_node_with_an_endpoint_is_no_start_of_the_hour(rail, monkeypatch):  # noqa: F811
    """Nothing is built for it: it is added with the hour's starts used up, and uses none."""

    async def policy(org_id, user_id, nodes):
        return {'startsPerHour': 1}

    monkeypatch.setattr(account, 'custom_node_policy', policy)
    conn = _conn()
    conn._server.custom_node_launcher.return_value = SimpleNamespace(isolated=True)

    class _Unread(CustomNodeControl):
        """It has no store to read."""

        async def read_usage(self, org_id):
            return None

    used = conn._server._custom_nodes = _Unread()
    used.note_start('org-1')
    with pytest.raises(PermissionError, match='used up'):
        await _add(conn, _package())

    added = await _add(conn, _package(files={'IEndpoint.py': ''}))
    assert added['body']['box']['route'] == 'whole' and len(await _versions()) == 1
    assert used.starts_in_hour('org-1') == 1


def _limited(monkeypatch, launcher):
    """A connection of org-1, which may start once an hour, on a server whose boxes ``launcher`` starts."""

    async def policy(org_id, user_id, nodes):
        return {'startsPerHour': 1}

    monkeypatch.setattr(account, 'custom_node_policy', policy)
    conn = _conn()
    conn._server.custom_node_launcher.return_value = launcher

    class _Unread(CustomNodeControl):
        """It has no store to read."""

        async def read_usage(self, org_id):
            return None

    used = conn._server._custom_nodes = _Unread()
    return conn, used


@pytest.mark.asyncio
async def test_an_upload_whose_build_fails_before_its_container_is_asked_for_is_no_start(rail, monkeypatch):  # noqa: F811
    """The start is kept while the build is prepared, and given back when nothing was started."""
    from ai.nodebox import wire

    async def start_box(spec):
        raise AssertionError('no container is asked for')

    conn, used = _limited(monkeypatch, SimpleNamespace(isolated=True, start_box=start_box))
    seen = []

    def no_room(*_):
        seen.append(used.starts_in_hour('org-1'))
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(wire, 'link', no_room)
    with pytest.raises(OSError, match='No space left'):
        await _add(conn, _package())

    assert seen == [1]  # kept meanwhile: nothing else takes its place
    assert used.starts_in_hour('org-1') == 0
    assert await _versions() == []


@pytest.mark.asyncio
async def test_an_upload_that_finds_no_place_to_build_is_no_start(rail, monkeypatch):  # noqa: F811
    import asyncio

    async def start_box(spec):
        raise AssertionError('no container is asked for')

    conn, used = _limited(monkeypatch, SimpleNamespace(isolated=True, start_box=start_box))
    monkeypatch.setattr(node_bundle, '_slots', asyncio.Semaphore(0))
    monkeypatch.setattr(node_bundle, 'BUILD_SECONDS', 0.05)
    with pytest.raises(node_bundle.BundleUnavailable, match='took over'):
        await _add(conn, _package())

    assert used.starts_in_hour('org-1') == 0
    assert await _versions() == []


@pytest.mark.asyncio
async def test_an_upload_whose_container_was_asked_for_is_a_start_however_it_goes(rail, monkeypatch):  # noqa: F811
    seen = []

    async def start_box(spec):
        seen.append(used.starts_in_hour('org-1'))
        raise RuntimeError('the runtime is away')

    conn, used = _limited(monkeypatch, SimpleNamespace(isolated=True, start_box=start_box))
    with pytest.raises(node_bundle.BundleUnavailable, match='could not be prepared'):
        await _add(conn, _package())

    assert seen == [1] and used.starts_in_hour('org-1') == 1
    with pytest.raises(PermissionError, match='used up'):
        await _add(conn, _package())


def test_a_start_that_is_held_is_settled_once():
    used = CustomNodeControl()
    settle = used.hold_start('org-1')
    assert used.starts_in_hour('org-1') == 1
    settle(False)
    settle(True)
    assert used.starts_in_hour('org-1') == 0
