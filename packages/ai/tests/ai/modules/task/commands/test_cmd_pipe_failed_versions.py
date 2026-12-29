# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""A version whose deploy failed is never pointed at by any rung, and never run now.

A failed version's content never fully landed and the state is terminal: the
pipe door refuses to point ``@me``, a team or ``@org`` at it, as it refuses
the store, and the run-now of a deployment that names it starts nothing.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.modules.task.commands.cmd_deploy as cmd_mod
import ai.modules.task.commands.cmd_pipe as pipe_mod

from .test_cmd_deploy import ARTIFACT_PATH, HAS_README, README, _account_info, _make_conn, _store_readme


@pytest.fixture
def rail(monkeypatch):
    """The account module both pipe mixins call, with one deployment on version 1 of a one-version rail."""
    dep = {
        'teamId': '=team/team-1',
        'projectId': 'proj-1',
        'state': 'enabled',
        'version': 1,
        'schedules': {},
        'billingTeamId': 'team-1',
    }
    stub = SimpleNamespace(
        review_ladder=True,
        deployments_deploy=AsyncMock(return_value=dep),
        deployments_get=AsyncMock(return_value=dep),
        # A deploy looks at the place's last move in the history before and after it reads the artifact
        deployments_history=AsyncMock(return_value={'rows': [], 'total': 0, 'page': 1, 'pageSize': 1}),
        deployments_versions=AsyncMock(return_value=[{'version': 1, 'state': 'private', **HAS_README}]),
        deployments_artifact=AsyncMock(
            return_value={'schema': 2, 'project_id': 'proj-1', 'components': [{'id': 's1'}]}
        ),
        deployments_mark_run=AsyncMock(),
        audit=AsyncMock(),
    )
    # Each command module binds `account` itself: patch both so either mixin reads the stub
    monkeypatch.setattr(cmd_mod, 'account', stub)
    monkeypatch.setattr(pipe_mod, 'account', stub)
    asyncio.run(_store_readme(ARTIFACT_PATH, README))
    return stub


def _admin():
    """An org admin of org-1 with task.control on team-1: every internal rung is a target it may publish to."""
    info = _account_info()
    info.organization['permissions'] = ['org.admin']
    return info


class TestPointingAtAFailedVersion:
    @pytest.mark.asyncio
    @pytest.mark.parametrize('target', ['@me', '=team/team-1', '@org'])
    async def test_no_internal_rung_is_pointed_at_a_failed_version(self, rail, target):
        rail.deployments_versions.return_value = [{'version': 1, 'state': 'failed', **HAS_README}]
        conn = _make_conn(_admin())
        with pytest.raises(ValueError, match='Version 1 of acme.proj-1 failed processing'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
        rail.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('state', ['private', 'submit', 'ready', 'rejected'])
    @pytest.mark.parametrize('target', ['@me', '=team/team-1', '@org'])
    async def test_an_internal_rung_takes_any_version_that_did_not_fail(self, rail, target, state):
        rail.deployments_versions.return_value = [{'version': 1, 'state': state, **HAS_README}]
        conn = _make_conn(_admin())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
        rail.deployments_deploy.assert_awaited_once()


def _seeded(status, kind='node'):
    """A seeded version: born 'ready', its build recording whether its files were all stored."""
    return {'version': 1, 'state': 'ready', 'kind': kind, 'metadata': {'build': {'status': status}}}


class TestPointingAtAnIncompleteSeed:
    @pytest.mark.asyncio
    @pytest.mark.parametrize('kind', ['node', 'pipe'])
    @pytest.mark.parametrize('status', ['seeding', 'failed'])
    @pytest.mark.parametrize('target', ['@me', '=team/team-1', '@org'])
    async def test_no_internal_rung_is_pointed_at_a_seed_that_did_not_store_its_files(self, rail, target, status, kind):
        rail.deployments_versions.return_value = [_seeded(status, kind)]
        conn = _make_conn(_admin())
        with pytest.raises(ValueError, match=rf"Version 1 of acme.proj-1 is not complete \(build '{status}'\)"):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
        rail.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('version', [_seeded('ok'), {'version': 1, 'state': 'ready', 'kind': 'node'}])
    @pytest.mark.parametrize('target', ['@me', '=team/team-1', '@org'])
    async def test_an_internal_rung_takes_a_complete_seed_or_an_upload(self, rail, target, version):
        rail.deployments_versions.return_value = [version]
        conn = _make_conn(_admin())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
        rail.deployments_deploy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_apps_build_is_left_to_the_app_door(self, rail):
        """An app version builds after it is pointed at; its serving gate waits for the build, not this door."""
        rail.deployments_versions.return_value = [_seeded('running', kind='app')]
        conn = _make_conn(_admin())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@org'})
        rail.deployments_deploy.assert_awaited_once()


class TestRunningAFailedVersionNow:
    @pytest.mark.asyncio
    async def test_run_now_refuses_a_deployment_on_a_failed_version(self, rail, monkeypatch):
        dispatch = AsyncMock(return_value='=control/c0ffee00c0ffee00c0ffee00c0ffee00')
        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatch)
        rail.deployments_versions.return_value = [{'version': 1, 'state': 'failed', **HAS_README}]
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='Version 1 of acme.proj-1 failed to deploy and is never run'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        # Nothing started, nothing reserved, nothing recorded as a run
        dispatch.assert_not_awaited()
        conn._test_scheduler.try_reserve_run.assert_not_called()
        rail.deployments_mark_run.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('status', ['seeding', 'failed'])
    async def test_run_now_refuses_a_deployment_left_on_an_incomplete_seed(self, rail, monkeypatch, status):
        """A rung pointed at a seed whose files were not all stored, before the door refused it, runs nothing."""
        dispatch = AsyncMock(return_value='=control/c0ffee00c0ffee00c0ffee00c0ffee00')
        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatch)
        rail.deployments_versions.return_value = [_seeded(status, 'pipe')]
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match=rf"Version 1 of acme.proj-1 is not complete \(build '{status}'\)"):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        dispatch.assert_not_awaited()
        conn._test_scheduler.try_reserve_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_now_starts_a_deployment_on_a_version_that_did_not_fail(self, rail, monkeypatch):
        dispatch = AsyncMock(return_value='=control/c0ffee00c0ffee00c0ffee00c0ffee00')
        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatch)
        conn = _make_conn(_account_info())
        conn._server.control_by_key = MagicMock(
            return_value=SimpleNamespace(
                address='acme.proj-1.s1', control_id='=control/c0ffee00c0ffee00c0ffee00c0ffee00'
            )
        )
        result = await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        assert result['body']['version'] == 1
        dispatch.assert_awaited_once()


class TestPointingAtAnInFlightUpload:
    @pytest.mark.asyncio
    @pytest.mark.parametrize('target', ['@me', '=team/team-1', '@org'])
    async def test_ladderless_server_refuses_explicit_private_version(self, rail, target):
        rail.review_ladder = False
        rail.deployments_versions.return_value = [{'version': 1, 'state': 'private'}]
        conn = _make_conn(_admin())
        with pytest.raises(ValueError, match='not ready to deploy'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
        rail.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ladderless_server_accepts_ready_and_legacy_stateless_versions(self, rail):
        rail.review_ladder = False
        conn = _make_conn(_admin())
        for row in ({'version': 1, 'state': 'ready', **HAS_README}, {'version': 1, **HAS_README}):
            rail.deployments_versions.return_value = [row]
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@me'})
        assert rail.deployments_deploy.await_count == 2

    @pytest.mark.asyncio
    async def test_ladder_server_refuses_while_uploading_then_accepts_private(self, rail, monkeypatch):
        started = asyncio.Event()
        release = asyncio.Event()
        rail.deployments_publish = AsyncMock(return_value={'version': 1, 'state': 'private', 'sha256': 'abc'})
        rail.deployments_versions.return_value = [{'version': 1, 'state': 'private', **HAS_README}]
        monkeypatch.setattr(cmd_mod, 'broadcast_deploy_changed', AsyncMock())

        async def slow_write(org_id, user_id, entry):
            started.set()
            await release.wait()

        conn = _make_conn(_admin())
        upload = asyncio.create_task(
            conn._add_version({}, {}, 'acme.proj-1', {'kind': 'node'}, {'node': {}}, slow_write)
        )
        await started.wait()
        with pytest.raises(ValueError, match='still uploading'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@me'})
        rail.deployments_deploy.assert_not_awaited()

        release.set()
        await upload
        assert ('org-1', 'acme.proj-1', 1) not in cmd_mod._UPLOADING_VERSIONS
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@me'})
        rail.deployments_deploy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_missing_version_is_refused_before_deploy(self, rail):
        rail.deployments_versions.return_value = []
        with pytest.raises(ValueError, match='version 1 is not published for acme.proj-1'):
            await _make_conn(_admin())._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@me'})
        rail.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancelled_upload_marks_failed_and_clears_inflight(self, rail):
        started = asyncio.Event()
        rail.deployments_publish = AsyncMock(return_value={'version': 1, 'state': 'private', 'sha256': 'abc'})
        rail.set_artifact_state = AsyncMock(return_value={'version': 1, 'state': 'failed'})

        async def blocked_write(org_id, user_id, entry):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            _make_conn(_admin())._add_version({}, {}, 'acme.proj-1', {'kind': 'node'}, {'node': {}}, blocked_write)
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        rail.set_artifact_state.assert_awaited_once_with(
            'org-1', 'acme.proj-1', 1, 'failed', rail.set_artifact_state.await_args.args[4]
        )
        assert ('org-1', 'acme.proj-1', 1) not in cmd_mod._UPLOADING_VERSIONS
