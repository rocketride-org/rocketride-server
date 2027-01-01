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

"""cmd_deploy handler tests — the command-layer contract.

The account module is stubbed (its behavior is contract-tested in
test_deployment_backend); these tests pin what the COMMAND layer owns:
per-subcommand team-permission checks against the ADDRESSED team, org/actor
resolution, scheduler resyncs after every mutation, audit calls, and the
preview evaluator.
"""

import sys
from decimal import Decimal
from types import MethodType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import asyncio
import json
import uuid

import pytest
from rocketride._pipe_bundle import pipe_readme_stub

import ai.modules.task.commands.cmd_deploy as cmd_mod
import ai.modules.task.commands.cmd_pipe as pipe_mod
from ai.modules.task.commands.cmd_deploy import DeployCommands
from ai.modules.task.commands.cmd_pipe import DeployPipeCommands
from ai.account.audience import PUBLIC_AUDIENCE, org_audience, team_audience, user_audience
from ai.account.models import resolve_team_permissions
from ai.account.store import StorageError
from ai.modules.task.task_control import RESOLVE_READ, DeploymentRef


# ============================================================================
# Harness
# ============================================================================


def _account_info(*, teams=None, dev_team='team-1', user_id='user-1'):
    """AccountInfo-shaped stub with an organization and teams."""
    return SimpleNamespace(
        userId=user_id,
        displayName='Rod C',
        email='rod@example.com',
        devTeam=dev_team,
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'developerId': 'acme',
            'permissions': [],
            'teams': teams
            if teams is not None
            else [
                {
                    'id': 'team-1',
                    'name': 'Development',
                    # Runs and their monitoring, and publishing pipelines to the team's rung
                    'permissions': ['task.control', 'task.monitor', 'pipeline.publish'],
                }
            ],
        },
        sysPermissions=[],
    )


class _DeployConn(DeployCommands, DeployPipeCommands):
    """Both deploy mixins on one connection, exactly as TaskConn composes them.

    Tests drive the generic rail door (rrext_deploy add/reads) and pipe control
    (rrext_deploy_pipe deploy/schedule/run/...) on a single connection.
    """


def _make_conn(account_info, scheduler=None):
    """A conn with both deploy mixins, __init__ bypassed, real permission math."""
    conn = _DeployConn.__new__(_DeployConn)
    DeployCommands.__init__(conn, 1, MagicMock(), MagicMock())
    DeployPipeCommands.__init__(conn, 1, MagicMock(), MagicMock())
    conn._account_info = account_info
    conn.build_response = MagicMock(side_effect=lambda req, body=None: {'type': 'response', 'body': body})
    conn.debug_message = MagicMock()

    # Real team-permission semantics (mirrors TaskConn.verify_team_permission):
    # resolve against the ADDRESSED team, uniform denial.
    def verify_team_permission(self, team_id, perm):
        if perm not in resolve_team_permissions(self._account_info, team_id):
            raise PermissionError(f"Permission '{perm}' denied")

    conn.verify_team_permission = MethodType(verify_team_permission, conn)

    # The _scheduler property walks self._server._server.app.state.scheduler —
    # satisfy the chain on the stub server instead of mutating the class.
    sched = scheduler or MagicMock()
    if scheduler is None:
        # The manual-run overlap guard defaults OPEN: try_reserve_run returns
        # True (slot claimed, no live run) so a bare MagicMock's truthy return
        # doesn't accidentally reserve-then-refuse. Tests exercising the
        # refusal flip it to False themselves.
        sched.try_reserve_run.return_value = True
    server = MagicMock()
    # broadcast_server_event is AWAITED by the deploy-change notifier; a
    # plain MagicMock attribute returns a non-awaitable, the await raises,
    # and the notifier's best-effort catch swallows it — the apaevt_deploy
    # contract would then have zero coverage here.
    server.broadcast_server_event = AsyncMock()
    server._server.app.state.scheduler = sched
    conn._server = server
    conn._test_scheduler = sched
    return conn


@pytest.fixture
def account_stub(monkeypatch):
    """Stub the account module the handlers call."""
    dep = {
        'teamId': '=team/team-1',
        'projectId': 'proj-1',
        'state': 'enabled',
        'version': 1,
        'schedules': {},
        'billingTeamId': 'team-1',
    }
    stub = SimpleNamespace(
        # A review-ladder server (SaaS): a pipe is born 'private' and walks
        # the ladder to the store, like an app (plan S8).
        review_ladder=True,
        deployments_publish=AsyncMock(return_value={'version': 3, 'sha256': 'abc', 'artifactPath': ARTIFACT_PATH}),
        set_artifact_state=AsyncMock(return_value={'version': 3, 'sha256': 'abc', 'state': 'ready'}),
        deployments_deploy=AsyncMock(return_value=dep),
        deployments_set_state=AsyncMock(return_value={**dep, 'state': 'disabled'}),
        deployments_schedule_set=AsyncMock(return_value=dep),
        deployments_schedule_set_paused=AsyncMock(return_value=dep),
        deployments_source_config_set=AsyncMock(return_value=dep),
        deployments_list=AsyncMock(return_value=[dep]),
        deployments_get=AsyncMock(return_value=dep),
        deployments_versions=AsyncMock(return_value=[{'version': 3, **HAS_README}]),
        # The registry entries the deployment rows point at (their records of what they use)
        deployments_version_entries=AsyncMock(return_value={}),
        # The artifact carries the source components schedule_set/source_config
        # validate against (and _deploy_run injects its source into).
        deployments_artifact=AsyncMock(
            return_value={'schema': 2, 'project_id': 'proj-1', 'components': [{'id': 's1'}, {'id': 'webhook_1'}]}
        ),
        deployments_mark_run=AsyncMock(),
        deployments_history=AsyncMock(
            return_value={'rows': [{'action': 'publish', 'seq': 1}], 'total': 1, 'page': 1, 'pageSize': 50}
        ),
        audit=AsyncMock(),
    )
    # Both command mixins import `account` independently — patch each module's
    # binding so pipe handlers (cmd_pipe) hit the stub too.
    monkeypatch.setattr(cmd_mod, 'account', stub)
    monkeypatch.setattr(pipe_mod, 'account', stub)
    # The stubbed version's README sits in the run's store, so it may go live (plan 5)
    asyncio.run(_store_readme(ARTIFACT_PATH, README))
    return stub


PIPE = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}
# The same pipe with a store block: publishable, listed (plan 9, C.17b)
LISTED = {**PIPE, 'store': {'tagline': 'Reads invoices', 'categories': ['finance'], 'readme': 'docs/README.md'}}


def _javascript_number(raw):
    """What a TypeScript client sends for a number with a fraction or an exponent (``JSON.parse``, ``JSON.stringify``)."""
    number = float(raw)
    return int(Decimal(repr(number))) if number.is_integer() and abs(number) < 1e21 else number


def _bundle(pipeline, files=None):
    """One bundle zip: the pipe at the root, the files ({path: text}) with their layout."""
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as zf:
        zf.writestr('proj-1.pipe', json.dumps(pipeline))
        for name, content in (files or {}).items():
            zf.writestr(name, content)
    return buffer.getvalue()


# A pipe version goes live only with a real README (plan 5): what the stubs carry so their versions may
README = '# P\n\nReads an invoice and returns its total.\n'
WITH_README = {**PIPE, 'store': {'readme': 'README.md'}}
README_BUNDLE = _bundle(WITH_README, {'README.md': README})


def _roots_bundle(roots):
    """A bundle that may go live (README and all) whose pipe declares ``roots``."""
    return _bundle({**WITH_README, 'roots': roots}, {'README.md': README})


ARTIFACT_PATH = 'orgs/org-1/files/.deployments/acme.proj-1/v000003-abc.json'
HAS_README = {'artifactPath': ARTIFACT_PATH, 'metadata': {'manifest': {'readme': 'README.md', 'mode': 'free'}}}


async def _store_readme(artifact_path, content):
    """Store a version's README as the pipe door does, under the home its artifactPath names."""
    from ai.account.pipe_bundle import read_pipe_bundle, write_pipe_content

    bundle = read_pipe_bundle(_bundle(WITH_README, {'README.md': content}))
    await write_pipe_content('org-1', 'user-1', {'artifactPath': artifact_path}, bundle, WITH_README['store'])


@pytest.fixture
def any_readme(monkeypatch):
    """The README rule lets every version through, for tests of something else a deploy does (``TestReadmeRule``)."""
    from ai.modules.task.commands import cmd_deploy, cmd_pipe

    monkeypatch.setattr(cmd_deploy, 'readme_refusal', lambda _path, _data: None)
    monkeypatch.setattr(cmd_pipe, 'version_readme_refusal', AsyncMock(return_value=None))


# ============================================================================
# publish
# ============================================================================


class TestPublish:
    @pytest.mark.asyncio
    async def test_publish_calls_registry_with_org_and_actor(self, account_stub):
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'comment': 'note'})

        args = account_stub.deployments_publish.await_args.args
        assert args[0] == 'org-1' and args[1] == 'acme.proj-1'
        # The audit actor is the denormalized caller identity.
        assert args[3] == {'userId': 'user-1', 'display': 'Rod C', 'email': 'rod@example.com'}
        # Every version is born 'private' (plan S8): the door never passes a state
        assert 'state' not in account_stub.deployments_publish.await_args.kwargs
        account_stub.set_artifact_state.assert_not_awaited()
        assert resp['body']['artifact']['version'] == 3
        account_stub.audit.assert_awaited()

    @pytest.mark.asyncio
    async def test_publish_withdraws_stale_pending_reviews(self, account_stub):
        """Deploying supersedes pending reviews (plan S8): older versions still in 'submit' return to 'private'."""
        # v4 is a NEWER submission (another deploy landed and submitted while
        # this one ran): only versions OLDER than the deployed v3 are stale
        account_stub.deployments_versions = AsyncMock(
            return_value=[
                {'version': 4, 'state': 'submit'},
                {'version': 3, 'state': 'private'},
                {'version': 2, 'state': 'submit'},
                {'version': 1, 'state': 'ready'},
            ]
        )
        account_stub.set_artifact_state = AsyncMock(return_value={'version': 2, 'state': 'private'})
        conn = _make_conn(_account_info())
        await conn._deploy_add_pipe({}, {'pipeline': PIPE})

        withdrawn = [call.args[:4] for call in account_stub.set_artifact_state.await_args_list]
        assert withdrawn == [('org-1', 'acme.proj-1', 2, 'private')]

    @pytest.mark.asyncio
    async def test_publish_takes_the_bundle_zip_beside_the_pipeline(self, account_stub, monkeypatch):
        """The bundle (plan 9, C.17b): its pipe is the artifact, its store block the listing, its files the content."""
        from ai.modules.task.commands import cmd_deploy

        written = AsyncMock(return_value=['p'])
        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', written)
        data = _bundle(LISTED, {'docs/README.md': '# Invoice Ingest'})
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'pipeline': LISTED, 'data': data, 'comment': 'v1'})

        args = account_stub.deployments_publish.await_args
        assert args.args[2] == LISTED
        # The manifest is the block plus the pipe's root keys, in the app row's field names
        assert args.kwargs['metadata']['manifest'] == {
            'name': 'P',
            'description': '',
            'defaultSource': '',
            'tagline': 'Reads invoices',
            'categories': ['finance'],
            'tags': [],
            'icon': '',
            'readme': 'docs/README.md',
            'links': {},
            'mode': 'free',
        }
        written.assert_awaited_once()
        org_id, user_id, entry, bundle, block = written.await_args.args
        assert (org_id, user_id, entry) == (
            'org-1',
            'user-1',
            {'version': 3, 'sha256': 'abc', 'artifactPath': ARTIFACT_PATH},
        )
        assert bundle.entries == ['docs/README.md'] and block == LISTED['store']
        assert resp['body']['artifact']['version'] == 3

    @pytest.mark.asyncio
    async def test_a_dict_deploy_without_a_block_gets_the_default_block(self, account_stub, monkeypatch):
        """No block: the door adds the default one, so the artifact, the manifest (a caller-supplied one is replaced) and the content stage all see it."""
        from ai.account.pipe_bundle import default_store_block, is_listed
        from ai.modules.task.commands import cmd_deploy

        written = AsyncMock(return_value=[])
        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', written)
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe(
            {}, {'pipeline': PIPE, 'metadata': {'ci': 'run-7', 'manifest': {'mode': 'paywall', 'name': 'Forged'}}}
        )

        publish = account_stub.deployments_publish.await_args
        # The stored artifact is the pipe WITH the block; the caller's dict is left as sent
        assert publish.args[2] == {**PIPE, 'store': default_store_block()}
        assert 'store' not in PIPE
        metadata = publish.kwargs['metadata']
        assert metadata == {
            'ci': 'run-7',
            'manifest': {
                'name': 'P',
                'description': '',
                'defaultSource': '',
                'tagline': '',
                'categories': ['pipeline'],
                'tags': [],
                'icon': '',
                'readme': '',
                'links': {},
                'mode': 'free',
                'version': '1.0.0',
                'billing': {'plans': []},
            },
            # A pipe of no node uses nothing, and says so
            'uses': [],
        }
        assert is_listed(metadata['manifest'])
        # The content stage runs with no zip and a block that declares no file
        written.assert_awaited_once()
        bundle, block = written.await_args.args[3:]
        assert bundle is None and block == default_store_block()
        assert resp['body']['artifact']['version'] == 3

    @pytest.mark.asyncio
    async def test_a_dict_deploy_without_a_block_stores_no_content_and_does_not_fail(self, account_stub):
        """The REAL content stage: the default block declares no file, so a deploy without a zip writes nothing."""
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'pipeline': PIPE})

        assert account_stub.deployments_publish.await_args.kwargs['metadata']['manifest']['mode'] == 'free'
        account_stub.set_artifact_state.assert_not_awaited()
        assert resp['body']['artifact']['version'] == 3

    @pytest.mark.asyncio
    async def test_a_bundle_whose_pipe_has_no_block_gets_the_default_block_after_the_comparison(
        self, account_stub, monkeypatch
    ):
        """The dict and the bundle's .pipe are compared as sent; the block is added to the pipe both describe."""
        from ai.account.pipe_bundle import default_store_block
        from ai.modules.task.commands import cmd_deploy

        written = AsyncMock(return_value=[])
        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', written)
        conn = _make_conn(_account_info())
        await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'data': _bundle(PIPE, {'notes.txt': 'x'})})

        assert account_stub.deployments_publish.await_args.args[2] == {**PIPE, 'store': default_store_block()}
        bundle, block = written.await_args.args[3:]
        assert bundle.entries == ['notes.txt'] and block == default_store_block()
        # A dict that carries the block is not the bundle's pipe without it: a packer adds it to both
        account_stub.deployments_publish.reset_mock()
        with pytest.raises(ValueError, match="differs from the bundle's .pipe"):
            await conn._deploy_add_pipe(
                {}, {'pipeline': {**PIPE, 'store': default_store_block()}, 'data': _bundle(PIPE)}
            )
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_unknown_store_key_refuses_the_deploy_by_name(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='store: unknown key "category"'):
            await conn._deploy_add_pipe({}, {'pipeline': {**PIPE, 'store': {'category': 'finance'}}})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_bad_mode_and_bad_plans_refuse_the_deploy(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='store.mode must be'):
            await conn._deploy_add_pipe({}, {'pipeline': {**PIPE, 'store': {'mode': 'usage'}}})
        with pytest.raises(ValueError, match='store.billing.plans must be a list of plan objects'):
            await conn._deploy_add_pipe({}, {'pipeline': {**PIPE, 'store': {'billing': {'plans': 'pro'}}}})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_declared_file_missing_from_the_bundle_marks_the_version_failed_by_name(self, account_stub):
        """The REAL content stage: the block names docs/README.md, the zip lacks it, the version fails by name."""
        account_stub.set_artifact_state = AsyncMock()
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='version 3 marked failed.*names readme "docs/README.md"'):
            await conn._deploy_add_pipe({}, {'pipeline': LISTED, 'data': _bundle(LISTED)})
        assert account_stub.set_artifact_state.await_args.args[:4] == ('org-1', 'acme.proj-1', 3, 'failed')

    @pytest.mark.asyncio
    async def test_publish_refuses_a_pipeline_that_differs_from_the_bundles_pipe(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match="differs from the bundle's .pipe"):
            await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'data': _bundle({**PIPE, 'components': [{'id': 'x'}]})})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_publish_flips_the_version_failed_when_the_content_write_fails(self, account_stub, monkeypatch):
        from ai.modules.task.commands import cmd_deploy

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(side_effect=RuntimeError('store down')))
        account_stub.set_artifact_state = AsyncMock()
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='marked failed'):
            await conn._deploy_add_pipe({}, {'data': _bundle(LISTED, {'docs/README.md': '# x'})})
        assert account_stub.set_artifact_state.await_args.args[:4] == ('org-1', 'acme.proj-1', 3, 'failed')

    @pytest.mark.asyncio
    async def test_publish_is_promoted_to_ready_without_a_review_ladder(self, account_stub):
        """Without the ladder (OSS) the developer IS the admin: the version is born 'private' and promoted once stored."""
        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'pipeline': PIPE})

        assert 'state' not in account_stub.deployments_publish.await_args.kwargs
        assert account_stub.set_artifact_state.await_args.args[:4] == ('org-1', 'acme.proj-1', 3, 'ready')
        account_stub.deployments_versions.assert_not_awaited()
        assert resp['body']['artifact']['state'] == 'ready'

    @pytest.mark.asyncio
    async def test_the_upload_lease_is_held_across_the_content_write(self, account_stub, monkeypatch, tmp_path):
        """A peer's restart scan during the content write leaves the leased 'private' row and its content alone."""
        from ai.account.deployment_backend import FileDeploymentBackend
        from ai.account.store_providers.filesystem import FilesystemStore
        from ai.modules.task.commands import cmd_deploy

        store = FilesystemStore(f'filesystem://{tmp_path}')
        backend = FileDeploymentBackend(store)
        account_stub.review_ladder = False
        account_stub._deployment_backend = lambda: backend

        async def publish(org, project, artifact, actor, comment='', metadata=None):
            return await backend.publish(org, project, artifact, actor, comment, metadata=metadata)

        account_stub.deployments_publish = AsyncMock(side_effect=publish)
        account_stub.set_artifact_state = AsyncMock(side_effect=backend.set_artifact_state)
        account_stub.deployments_versions = AsyncMock(side_effect=backend.versions)
        content = 'orgs/org-1/files/partial-content.txt'
        writing = asyncio.Event()
        release = asyncio.Event()

        async def blocking_write(*_args, **_kwargs):
            await store.write_file(content, 'partial')
            writing.set()
            await release.wait()
            return []

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', blocking_write)
        conn = _make_conn(_account_info())
        # The real registry checks the pipe: it needs a source to start it
        webhook = {
            'id': 'webhook_1',
            'provider': 'rocketride.webhook',
            'config': {'hideForm': True, 'mode': 'Source', 'type': 'rocketride.webhook'},
        }
        pipe = {**LISTED, 'source': 'webhook_1', 'components': [webhook]}
        door = asyncio.create_task(conn._deploy_add_pipe({}, {'data': _bundle(pipe, {'docs/README.md': '# x'})}))
        await asyncio.wait_for(writing.wait(), 5)

        peer = FileDeploymentBackend(store)
        assert await peer.fail_incomplete_deploys('org-1', {'userId': 'peer'}) == 0
        rows = await peer.versions('org-1', 'acme.proj-1')
        assert [r['state'] for r in rows] == ['private']
        assert rows[0].get('uploadLeaseId')
        assert len(list((tmp_path / 'orgs/org-1/files/.deployments').glob('.upload-*.lease'))) == 1
        assert (tmp_path / content).exists()

        release.set()
        resp = await asyncio.wait_for(door, 5)
        assert resp['body']['artifact']['state'] == 'ready'
        assert [r['state'] for r in await peer.versions('org-1', 'acme.proj-1')] == ['ready']
        assert not list((tmp_path / 'orgs/org-1/files/.deployments').glob('.upload-*.lease'))

    @pytest.mark.asyncio
    async def test_a_failed_content_write_lands_on_failed_without_a_review_ladder(self, account_stub, monkeypatch):
        """The real transition table: born 'private' the version can still become 'failed' when its bytes never land."""
        from ai.account.deployment_backend import _assert_review_transition
        from ai.modules.task.commands import cmd_deploy

        states = {3: 'private'}

        async def set_state(org_id, project_id, version, new_state, actor):
            """The backend's own guard over a stored state."""
            _assert_review_transition(states[version], new_state)
            states[version] = new_state
            return {'version': version, 'state': new_state}

        account_stub.review_ladder = False
        account_stub.set_artifact_state = AsyncMock(side_effect=set_state)
        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(side_effect=RuntimeError('store down')))
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='marked failed'):
            await conn._deploy_add_pipe({}, {'data': _bundle(LISTED, {'docs/README.md': '# x'})})
        assert states[3] == 'failed'

    @pytest.mark.asyncio
    async def test_publish_compares_the_dict_and_the_bundle_as_one_pipeline(self, account_stub, monkeypatch):
        """A TypeScript client sends 1.0 as 1 and no display name; the server compares canonical values after its own fill."""
        import io
        import zipfile

        from ai.modules.task.commands import cmd_deploy

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(return_value=[]))
        on_disk = {**PIPE, 'components': [{'id': 'c1', 'ttl': 1.0}]}
        on_disk.pop('name', None)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zf:
            zf.writestr('proj-1.pipe', json.dumps(on_disk))
        sent = {**on_disk, 'components': [{'id': 'c1', 'ttl': 1}], 'name': 'proj-1'}
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'pipeline': sent, 'data': buffer.getvalue()})
        assert resp['body']['artifact']['version'] == 3

    @pytest.mark.parametrize(
        ('digits', 'kept'),
        [
            # What the engine keeps as an integer stays one, up to 2^64 - 1 (its uintValue)
            (2**63 - 1, 2**63 - 1),
            (-(2**63), -(2**63)),
            (2**63, 2**63),
            (10**19, 10**19),
            (2**64 - 1, 2**64 - 1),
            # Beyond, the float that holds exactly these digits
            (2**64, 2.0**64),
            (-(2**63) - 2048, -(2.0**63) - 2048),
            (2**1023, 2.0**1023),
            (int(sys.float_info.max), sys.float_info.max),
            # No number changes its value
            (12345678901234567891, 12345678901234567891),
            (2**64 + 1, 2**64 + 1),
            (-(2**63) - 1, -(2**63) - 1),
            (2**1024, 2**1024),
            (-(2**1024), -(2**1024)),
        ],
    )
    def test_digits_are_the_integer_the_engine_takes_or_the_float_that_holds_them(self, digits, kept):
        """Digits beyond the engine's integers become a float only when nothing is lost."""
        result = cmd_mod._canonical_json([digits])[0]
        assert (type(result), result) == (type(kept), kept)

    @pytest.mark.asyncio
    async def test_a_number_of_hundreds_of_digits_is_taken_from_the_web_editor(self, account_stub, monkeypatch):
        """The zip holds the file's digits, the pipeline beside it JavaScript's 8.98846567431158e+307."""
        import io
        import zipfile

        monkeypatch.setattr(cmd_mod, 'write_pipe_content', AsyncMock(return_value=[]))
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zf:
            zf.writestr('proj-1.pipe', json.dumps({**PIPE, 'n': 2**1023}))
        sent = {'pipeline': {**PIPE, 'n': 2.0**1023}, 'data': buffer.getvalue()}
        await _make_conn(_account_info())._deploy_add_pipe({}, sent)
        assert account_stub.deployments_publish.await_args.args[2]['n'] == 2.0**1023

    @pytest.mark.asyncio
    @pytest.mark.parametrize('block', [',"store":{}', ''])
    @pytest.mark.parametrize(
        ('written', 'stored'),
        [
            # A whole number is one value however it is spelled
            ('1.0', '1'),
            ('512', '512'),
            ('1e2', '100'),
            ('-0.0', '0'),
            ('1e16', '10000000000000000'),
            ('9223372036854774784.0', '9223372036854774784'),
            ('-9223372036854775808.0', '-9223372036854775808'),
            # Up to 2^64 - 1 the engine keeps an integer, as a Python node receives it
            ('9223372036854775808.0', '9223372036854775808'),
            ('1e19', '10000000000000000000'),
            ('18446744073709549568.0', '18446744073709549568'),
            # Below -2^63 and from 2^64 on the engine takes no integer, so the number stays a float
            ('-9223372036854777856.0', '-9.223372036854778e+18'),
            ('18446744073709551616.0', '1.8446744073709552e+19'),
            ('1e20', '1e+20'),
            ('[1e19, -1e20, 1.0]', '[10000000000000000000, -1e+20, 1]'),
            ('3.3333333333333333e20', '3.333333333333333e+20'),
            # Nothing else changes
            ('1.5', '1.5'),
            ('1e300', '1e+300'),
            ('"1.0"', '"1.0"'),
            ('true', 'true'),
            ('[1.0, {"a": 2.0}, true, null]', '[1, {"a": 2}, true, null]'),
        ],
    )
    async def test_one_file_is_one_version_from_every_client(self, account_stub, monkeypatch, written, stored, block):
        """Python sends 1.0 as a float, TypeScript as 1, an old client no pipeline beside the zip: one stored text."""
        import io
        import zipfile

        from ai.modules.task.commands import cmd_deploy

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(return_value=[]))
        text = f'{{"schema": 2, "project_id": "proj-1", "name": "P", "components": [], "n": {written}{block}}}'
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zf:
            zf.writestr('proj-1.pipe', text)
        python = json.loads(text)
        # JavaScript writes a whole number below 1e21 as digits: the shortest that name it, then zeros
        typescript = json.loads(text, parse_float=_javascript_number)
        bundle = {'data': buffer.getvalue()}
        doors = [bundle, {'pipeline': python, **bundle}, {'pipeline': python}]
        # Where those digits name another integer than the file's, TypeScript is refused, as before: no whole
        # number below 2^53 is such a case
        if json.dumps(cmd_mod._canonical_json(typescript)) == json.dumps(cmd_mod._canonical_json(python)):
            doors += [{'pipeline': typescript, **bundle}, {'pipeline': typescript}]
        else:
            assert abs(float(written)) > 2**53
            with pytest.raises(ValueError, match="differs from the bundle's .pipe"):
                await _make_conn(_account_info())._deploy_add_pipe({}, {'pipeline': typescript, **bundle})
        for args in doors:
            await _make_conn(_account_info())._deploy_add_pipe({}, args)
        texts = {json.dumps(call.args[2]['n']) for call in account_stub.deployments_publish.await_args_list}
        assert texts == {stored}
        assert (
            len({json.dumps(c.args[2], sort_keys=True) for c in account_stub.deployments_publish.await_args_list}) == 1
        )
        assert account_stub.deployments_publish.await_count == len(doors)

    @pytest.mark.asyncio
    async def test_publish_keeps_a_boolean_apart_from_a_number_in_the_comparison(self, account_stub):
        """`True == 1` in Python; in the file they differ, so a dict with 1 is not the bundle's pipe with true."""
        import io
        import zipfile

        on_disk = {**PIPE, 'components': [{'id': 'c1', 'enabled': True}]}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as zf:
            zf.writestr('proj-1.pipe', json.dumps(on_disk))
        sent = {**on_disk, 'components': [{'id': 'c1', 'enabled': 1}]}
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match="differs from the bundle's .pipe"):
            await conn._deploy_add_pipe({}, {'pipeline': sent, 'data': buffer.getvalue()})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_publish_denied_without_control_anywhere(self, account_stub):
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        with pytest.raises(PermissionError):
            await conn._deploy_add_pipe({}, {'pipeline': PIPE})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_publish_and_deploy_in_one_step(self, account_stub):
        conn = _make_conn(_account_info())
        resp = await conn._deploy_add_pipe({}, {'data': README_BUNDLE, 'deployTo': '=team/team-1'})
        account_stub.deployments_deploy.assert_awaited_once()
        assert resp['body']['deployment']['teamId'] == '=team/team-1'
        assert (resp['body']['deployment']['rung'], resp['body']['deployment']['handle']) == ('team', '@Development')
        conn._test_scheduler.sync.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('deploy_to', 'error'),
        [
            ('=team/team-foreign', PermissionError),
            # The retired spellings, the bare team id among them
            ('team-1', ValueError),
            ('@team/Development', ValueError),
            ('@user', ValueError),
        ],
    )
    async def test_a_refused_deploy_to_writes_nothing(self, account_stub, deploy_to, error):
        """The one-step target is read and authorized before the registry write: no version, no
        withdrawn review, no change notification is left behind by a refused target.
        """
        conn = _make_conn(_account_info())
        conn._notify_deploy_changed = AsyncMock()
        with pytest.raises(error):
            await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': deploy_to})
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.set_artifact_state.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()
        conn._notify_deploy_changed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_deploy_to_needing_a_dev_team_writes_nothing(self, account_stub):
        """The pointer-time billing stamp is checked before the write too: @me without a dev team refuses first."""
        conn = _make_conn(_account_info(dev_team=''))
        with pytest.raises(PermissionError, match='development team'):
            await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': '@me'})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_session_replaced_while_the_content_is_stored_is_refused_the_deploy_and_the_reply(
        self, account_stub, monkeypatch
    ):
        """R314: a second auth during the content write. Every write names the session that deployed, the
        one-step deploy is not made and no reply goes to the next session.
        """
        from ai.modules.task.commands import cmd_deploy
        from ai.modules.task.types import SessionChanged

        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        conn._session_epoch = 0
        writers = []

        async def written_then_replaced(org_id, user_id, entry, bundle, store_block):
            writers.append((org_id, user_id))
            # What TaskConn._end_session and on_auth do to the connection
            conn._session_epoch += 1
            conn._account_info = _account_info(user_id='user-2')
            return []

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', written_then_replaced)
        with pytest.raises(SessionChanged, match='session changed after the version was added, so it was not deployed'):
            await conn._deploy_add_pipe({}, {'data': README_BUNDLE, 'deployTo': '=team/team-1'})

        # The version, its 'ready' state and its audit row are the deploying session's alone
        assert writers == [('org-1', 'user-1')]
        assert account_stub.deployments_publish.await_args.args[3]['userId'] == 'user-1'
        assert [c.args[4]['userId'] for c in account_stub.set_artifact_state.await_args_list] == ['user-1']
        assert account_stub.audit.await_args.args[0] == 'user-1'
        # The one-step deploy and the reply never happen
        account_stub.deployments_deploy.assert_not_awaited()
        conn._test_scheduler.sync.assert_not_called()
        conn.build_response.assert_not_called()


class TestPipeDoorKeepsToPipes:
    """develop #2989 (rocketride-ai/rocketride-saas#1011): the pipe door mints pipes, never app ids or app-owned metadata.

    Develop keeps pipe ids OUT of the developer namespace. Here a pipe's
    registry name is ``developerId.pipeId`` by design (plan S7): it is derived
    from the actor's own developer id, the file carries the short id only, and
    a name has one kind per organization (B37). So the id a caller sends can
    never name an app, its own or another organization's.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize('project_id', ['acme.brandy', 'acme.deep.name', 'other.app'])
    async def test_a_project_id_shaped_like_an_app_id_is_refused_by_the_address_grammar(self, account_stub, project_id):
        """A dotted id cannot be sent: the short id is one segment, so no caller can spell an app id."""
        from ai.modules.task.types import TaskError

        conn = _make_conn(_account_info())
        with pytest.raises(TaskError, match='project_id') as refused:
            await conn._deploy_add_pipe({}, {'pipeline': {**PIPE, 'project_id': project_id}})
        assert refused.value.code == TaskError.INVALID_ARGUMENT
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_registry_name_is_the_actors_namespace_plus_the_short_id(self, account_stub):
        conn = _make_conn(_account_info())
        await conn._deploy_add_pipe({}, {'pipeline': PIPE})
        assert account_stub.deployments_publish.await_args.args[1] == conn._registry_id(PIPE['project_id'])
        assert account_stub.deployments_publish.await_args.args[1].endswith('.' + PIPE['project_id'])

    @pytest.mark.asyncio
    async def test_caller_cannot_forge_the_build_lifecycle(self, account_stub):
        conn = _make_conn(_account_info())
        sent = {'build': {'status': 'ok'}, 'ci': 'run-7', 'projectId': 'p'}
        await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'metadata': sent})

        stored = account_stub.deployments_publish.await_args.kwargs['metadata']
        assert 'build' not in stored
        assert (stored['ci'], stored['projectId']) == ('run-7', 'p')
        # The listing manifest is the server's own (plan 9), beside what the caller sent
        assert 'manifest' in stored
        # The caller's own dict is not mutated.
        assert 'build' in sent

    @pytest.mark.asyncio
    async def test_absent_metadata_carries_the_manifest_the_uses_and_no_build(self, account_stub):
        conn = _make_conn(_account_info())
        await conn._deploy_add_pipe({}, {'pipeline': PIPE})
        assert set(account_stub.deployments_publish.await_args.kwargs['metadata']) == {'manifest', 'uses'}


# ============================================================================
# what a version uses
# ============================================================================

#: One recorded use: an Anthropic connection named "Anthropic".
USE = {'node': 'llm_1', 'type': 'anthropic', 'name': 'Anthropic', 'settings': {}, 'platformNode': True}

# A version that records that use, and carries the README a pipe goes live with
USES_WITH_README = {**HAS_README, 'metadata': {**HAS_README['metadata'], 'uses': [USE]}}


class _Ring:
    """A keyring holding one Anthropic connection at each level of ``held``."""

    def __init__(self, *held):
        self.held = set(held)

    def named(self, *, org_id, levels, provider, name):
        from ai.credentials.keyring import AccountRef

        for kind, owner in levels:
            if (kind, owner) in self.held and provider == 'anthropic':
                return AccountRef(f'{kind}-{owner}', kind, 'anthropic', name, '', {}, {}, status='active')
        return None


@pytest.fixture
def ring_of():
    """Register a keyring holding Anthropic at the levels given; removed after."""
    from ai.credentials.keyring import set_keyring_backend

    def register(*held):
        set_keyring_backend(_Ring(*held))

    yield register
    set_keyring_backend(None)


class TestWhatAVersionUses:
    @pytest.mark.asyncio
    async def test_the_pipe_door_records_what_the_pipe_uses_and_never_a_client_sent_record(
        self, account_stub, monkeypatch
    ):
        from ai.modules.task import connection_uses

        read = []
        monkeypatch.setattr(connection_uses, 'uses_of', lambda pipeline: read.append(pipeline['project_id']) or [USE])
        account_stub.deployments_publish = AsyncMock(
            return_value={'version': 3, 'sha256': 'abc', 'metadata': {'uses': [USE]}}
        )
        conn = _make_conn(_account_info())
        forged = [{'node': 'evil', 'type': 'anthropic', 'name': 'Theirs'}]

        resp = await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'metadata': {'ci': 'run-7', 'uses': forged}})

        stored = account_stub.deployments_publish.await_args.kwargs['metadata']
        assert (stored['uses'], stored['ci'], read) == ([USE], 'run-7', ['proj-1'])
        # The reply describes the version with its record
        assert resp['body']['artifact']['uses'] == [USE]

    @pytest.mark.asyncio
    async def test_the_pipe_door_records_no_uses_for_an_unmarked_pipe_whose_nodes_it_never_read(
        self, account_stub, monkeypatch
    ):
        """Its rail nodes are never resolved (node_store.use), so uses_of would miss their connections: none stored."""
        from ai.modules.task import connection_uses, node_store

        read, resolved = [], []
        monkeypatch.setattr(connection_uses, 'uses_of', lambda pipeline: read.append(pipeline) or [USE])
        monkeypatch.setattr(node_store, 'use', lambda served: resolved.append(served))
        account_stub.deployments_publish = AsyncMock(return_value={'version': 3, 'sha256': 'abc', 'metadata': {}})
        conn = _make_conn(_account_info())
        unmarked = {key: value for key, value in PIPE.items() if key != 'schema'}
        forged = [{'node': 'evil', 'type': 'anthropic', 'name': 'Theirs'}]

        await conn._deploy_add_pipe({}, {'pipeline': unmarked, 'metadata': {'uses': forged}})

        stored = account_stub.deployments_publish.await_args.kwargs['metadata']
        assert (stored['uses'], read, resolved) == ([], [], [])

    @pytest.mark.asyncio
    async def test_the_version_rail_carries_each_versions_record_and_none_where_none_was_recorded(self, account_stub):
        account_stub.deployments_versions = AsyncMock(
            return_value=[{'version': 3, 'metadata': {'uses': [USE]}}, {'version': 2, 'metadata': {}}]
        )
        conn = _make_conn(_account_info())

        rows = (await conn._deploy_versions({}, {'projectId': 'proj-1'}))['body']['rows']

        assert rows[0]['uses'] == [USE] and 'uses' not in rows[1]

    @pytest.mark.asyncio
    async def test_publishing_to_a_team_answers_the_uses_its_people_have_no_connection_for(self, account_stub, ring_of):
        ring_of(('user', 'user-1'))
        account_stub.deployments_versions = AsyncMock(
            return_value=[{'version': 3, 'state': 'private', **USES_WITH_README}]
        )
        conn = _make_conn(_account_info())

        body = (await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'}))['body']

        assert (body['uses'], body['unavailable']) == ([USE], [{**USE, 'reason': 'name_not_found'}])
        assert body['teamId'] == '=team/team-1'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('held', [('team', 'team-1'), ('org', 'org-1')])
    async def test_publishing_to_a_team_lacks_nothing_the_team_or_the_workspace_has(self, account_stub, ring_of, held):
        ring_of(held)
        account_stub.deployments_versions = AsyncMock(
            return_value=[{'version': 3, 'state': 'private', **USES_WITH_README}]
        )
        conn = _make_conn(_account_info())

        body = (await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'}))['body']

        assert body['unavailable'] == []

    @pytest.mark.asyncio
    async def test_publishing_a_version_that_records_nothing_answers_neither(self, account_stub, ring_of):
        ring_of()
        account_stub.deployments_versions = AsyncMock(return_value=[{'version': 3, 'state': 'private', **HAS_README}])
        conn = _make_conn(_account_info())

        body = (await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'}))['body']

        assert 'uses' not in body and 'unavailable' not in body

    @pytest.mark.asyncio
    async def test_the_deployments_listed_and_read_carry_their_versions_record(self, account_stub):
        account_stub.deployments_version_entries = AsyncMock(
            return_value={('org-1', 'proj-1', 1): {'version': 1, 'metadata': {'uses': [USE]}}}
        )
        conn = _make_conn(_account_info())

        listed = (await conn._deploy_list({}, {}))['body']['rows']
        read = (await conn._deploy_get({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'}))['body']

        assert listed[0]['uses'] == [USE] and read['uses'] == [USE]


async def _asked(call) -> Any:
    """What a door answers: the reply's body, or its refusal as ``(the exception's type name, its text)``."""
    try:
        return (await call)['body']
    except Exception as exc:
        return (type(exc).__name__, str(exc))


def _of_connections(body: Any) -> Any:
    """The part of a publish reply that speaks of connections: its ``uses`` and ``unavailable``."""
    return {key: body[key] for key in ('uses', 'unavailable') if key in body} if isinstance(body, dict) else body


def _check(conn, **args) -> Any:
    """The check before publishing (``rrext_deploy uses``), through the door's dispatcher."""
    return _asked(conn.on_rrext_deploy({'arguments': {'subcommand': 'uses', **args}}))


class TestTheCheckBeforePublishing:
    """``rrext_deploy uses``: what a publish of a version, or of a working copy, to an audience would answer."""

    #: The version's record, on a rail of one version
    RAIL = [{'version': 3, 'state': 'private', **USES_WITH_README}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('target', 'admin', 'lacking'),
        [
            # A team and the workspace read their own levels: the publisher's own connection reaches neither
            ('=team/team-1', False, [{**USE, 'reason': 'name_not_found'}]),
            ('@org', True, [{**USE, 'reason': 'name_not_found'}]),
            # A personal space reads the publisher's own levels
            ('@me', False, []),
        ],
    )
    async def test_the_check_answers_what_the_publish_to_that_audience_answers(
        self, account_stub, ring_of, target, admin, lacking
    ):
        ring_of(('user', 'user-1'))
        account_stub.deployments_versions = AsyncMock(return_value=self.RAIL)
        info = _account_info()
        if admin:
            info.organization['permissions'] = ['org.admin']
        conn = _make_conn(info)

        check = await _check(conn, projectId='proj-1', version=3, teamId=target)
        published = await _asked(
            conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'deploy', 'projectId': 'proj-1', 'version': 3, 'teamId': target}}
            )
        )

        assert check == {'uses': [USE], 'unavailable': lacking}
        assert check == _of_connections(published)

    @pytest.mark.asyncio
    async def test_the_check_stores_nothing(self, account_stub, ring_of):
        ring_of()
        account_stub.deployments_versions = AsyncMock(return_value=self.RAIL)
        conn = _make_conn(_account_info())

        check = await _check(conn, projectId='proj-1', version=3, teamId='=team/team-1')

        assert check == {'uses': [USE], 'unavailable': [{**USE, 'reason': 'name_not_found'}]}
        for write in (
            account_stub.deployments_publish,
            account_stub.deployments_deploy,
            account_stub.set_artifact_state,
            account_stub.deployments_set_state,
            account_stub.audit,
        ):
            write.assert_not_awaited()
        conn._test_scheduler.sync.assert_not_called()
        conn._server.broadcast_server_event.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_adding_a_pipe_needs_the_publish_permission_and_not_task_control(self, account_stub, ring_of):
        ring_of(('user', 'user-1'))
        request = {'arguments': {'subcommand': 'add', 'pipeline': PIPE}}

        def holding(*permissions):
            return _make_conn(
                _account_info(teams=[{'id': 'team-1', 'name': 'Development', 'permissions': list(permissions)}])
            )

        with pytest.raises(PermissionError, match='pipeline.publish'):
            await holding('task.control', 'task.monitor').on_rrext_deploy(request)
        account_stub.deployments_publish.assert_not_awaited()
        await holding('pipeline.publish').on_rrext_deploy(request)
        account_stub.deployments_publish.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_person_who_may_not_publish_there_is_refused_as_the_publish_refuses_them(
        self, account_stub, ring_of
    ):
        ring_of(('user', 'user-1'))
        account_stub.deployments_versions = AsyncMock(return_value=self.RAIL)
        # Runs on the team, and no right to publish to it
        conn = _make_conn(
            _account_info(teams=[{'id': 'team-1', 'name': 'Development', 'permissions': ['task.control']}])
        )

        of_version = await _check(conn, projectId='proj-1', version=3, teamId='=team/team-1')
        of_body = await _check(conn, pipeline=PIPE, teamId='=team/team-1')
        deployed = await _asked(
            conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'deploy', 'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'}}
            )
        )
        added = await _asked(
            conn.on_rrext_deploy({'arguments': {'subcommand': 'add', 'pipeline': PIPE, 'deployTo': '=team/team-1'}})
        )

        assert of_version == deployed and of_version[0] == 'PermissionError'
        assert of_body == added and of_body[0] == 'PermissionError'
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_working_copy_is_checked_from_its_body_as_its_publish_would_record_it(
        self, account_stub, ring_of, monkeypatch
    ):
        from ai.modules.task import connection_uses

        ring_of(('user', 'user-1'))
        monkeypatch.setattr(connection_uses, 'uses_of', lambda pipeline: [USE] if pipeline['project_id'] else [])

        # The publish stores what the door recorded, and answers from it
        async def stored(org_id, project_id, artifact, actor, comment='', metadata=None, **_):
            return {'version': 3, 'sha256': 'abc', 'artifactPath': ARTIFACT_PATH, 'metadata': metadata}

        account_stub.deployments_publish = AsyncMock(side_effect=stored)
        conn = _make_conn(_account_info())

        check = await _check(conn, pipeline=PIPE, teamId='=team/team-1')
        account_stub.deployments_publish.assert_not_awaited()
        added = await _asked(
            conn.on_rrext_deploy(
                {'arguments': {'subcommand': 'add', 'data': README_BUNDLE, 'deployTo': '=team/team-1'}}
            )
        )

        assert check == {'uses': [USE], 'unavailable': [{**USE, 'reason': 'name_not_found'}]}
        assert check == {'uses': added['artifact']['uses'], 'unavailable': added['unavailable']}


# ============================================================================
# The README rule (plan 5): a pipe version goes live only with a real README
# ============================================================================

#: What a version's store block names ('' for none) and what that file holds
README_CASES = {
    'no README': ('', None),
    'an empty README': ('README.md', ' \n\r\n'),
    'the unchanged starter': ('README.md', pipe_readme_stub('Invoice reader')),
    'a real README': ('README.md', README),
}
#: The audience each deploy target names, for a member of team-1
AUDIENCES = {'@me': user_audience('user-1'), '=team/team-1': team_audience('team-1')}


class TestReadmeRule:
    @staticmethod
    def _refused(err):
        """The refusal names the rule and how to fix it."""
        assert 'README' in str(err.value) and '"readme": "README.md"' in str(err.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('target', AUDIENCES)
    @pytest.mark.parametrize('case', README_CASES)
    async def test_add_goes_live_only_with_a_real_readme(self, account_stub, case, target):
        path, content = README_CASES[case]
        args = (
            {'pipeline': PIPE} if not path else {'data': _bundle({**PIPE, 'store': {'readme': path}}, {path: content})}
        )
        conn = _make_conn(_account_info())
        if case == 'a real README':
            await conn._deploy_add_pipe({}, {**args, 'deployTo': target})
            assert account_stub.deployments_deploy.await_args.args[1] == AUDIENCES[target]
            return
        with pytest.raises(ValueError) as err:
            await conn._deploy_add_pipe({}, {**args, 'deployTo': target})
        self._refused(err)
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()
        # Without a target it is a draft, which needs no README
        await conn._deploy_add_pipe({}, args)
        account_stub.deployments_publish.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('target', AUDIENCES)
    @pytest.mark.parametrize('case', README_CASES)
    async def test_deploy_goes_live_only_with_a_real_readme(self, account_stub, case, target):
        path, content = README_CASES[case]
        artifact_path = f'orgs/org-1/files/.deployments/acme.proj-1/v000004-{uuid.uuid4().hex[:8]}.json'
        if content is not None:
            await _store_readme(artifact_path, content)
        manifest = {'readme': path, 'mode': 'free'}
        account_stub.deployments_versions.return_value = [
            {'version': 4, 'artifactPath': artifact_path, 'metadata': {'manifest': manifest}}
        ]
        conn = _make_conn(_account_info())
        deploy = {'projectId': 'proj-1', 'version': 4, 'teamId': target}
        if case == 'a real README':
            await conn._deploy_deploy({}, deploy)
            assert account_stub.deployments_deploy.await_args.args[1:4] == (AUDIENCES[target], 'acme.proj-1', 4)
            return
        with pytest.raises(ValueError) as err:
            await conn._deploy_deploy({}, deploy)
        self._refused(err)
        account_stub.deployments_deploy.assert_not_awaited()


class TestDeploy:
    @pytest.mark.asyncio
    async def test_deploy_verifies_control_on_target_team(self, account_stub):
        conn = _make_conn(_account_info())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'})
        account_stub.deployments_deploy.assert_awaited_once_with(
            'org-1',
            '=team/team-1',
            'acme.proj-1',
            3,
            {'userId': 'user-1', 'display': 'Rod C', 'email': 'rod@example.com'},
            'team-1',
        )
        conn._test_scheduler.sync.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('team', ['=team/team-1', '=TEAM/team-1', '@Development', '@development', '@DEVELOPMENT'])
    async def test_deploy_takes_the_audience_or_the_team_name_ignoring_case(self, account_stub, team):
        # A row's audience passed back unchanged, or the name a person typed
        # (the SDKs pass it through, plan 2.5): one team, one stored audience
        conn = _make_conn(_account_info())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': team})
        assert account_stub.deployments_deploy.await_args.args[1] == '=team/team-1'

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('team', 'error'),
        [
            ('@Elsewhere', PermissionError),
            ('=team/team-x', PermissionError),
            ('=user/other', PermissionError),
            ('@org', PermissionError),
            ('=org/org-1', PermissionError),
            ('=org/org-2', PermissionError),
            ('@spec', ValueError),
            ('@team/Development', ValueError),
            ('@user', ValueError),
            ('=team/team-1/x', ValueError),
            ('team-1', ValueError),
            ('Development', ValueError),
        ],
    )
    async def test_deploy_refuses_what_names_no_target_of_the_caller(self, account_stub, team, error):
        conn = _make_conn(_account_info())
        with pytest.raises(error):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': team})
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_org_admin_cannot_target_another_org(self, account_stub):
        # The admin check alone would refuse a non-admin; an admin of org-1
        # is refused a foreign org id too (the org rung is the active org only)
        admin = _account_info()
        admin.organization['permissions'] = ['org.admin']
        conn = _make_conn(admin)
        with pytest.raises(PermissionError):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=org/org-2'})
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('team', 'message'),
        [
            ('@team/Development', '@team/ is retired: publish to @<name> or =team/<tid>'),
            ('@team/team-1', '@team/ is retired: publish to @<name> or =team/<tid>'),
            ('@user', '@user is retired: publish to @me'),
            ('team-1', 'Not a publish target'),
        ],
    )
    async def test_a_retired_spelling_and_a_bare_id_are_refused_naming_the_target(self, account_stub, team, message):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError) as excinfo:
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': team})
        assert message in str(excinfo.value)
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('target', ['@org', '@ORG', '=org/org-1'])
    async def test_an_org_admin_publishes_to_the_org_rung(self, account_stub, target):
        # C.35: the org rung is published by org admins only; its row is the
        # org's audience, billed to no team (plan 8.3)
        admin = _account_info()
        admin.organization['permissions'] = ['org.admin']
        conn = _make_conn(admin)
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': target})
        args = account_stub.deployments_deploy.await_args.args
        assert (args[1], args[-1]) == ('=org/org-1', '')

    @pytest.mark.asyncio
    async def test_deploy_foreign_team_denied(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(PermissionError):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-x'})
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_deploy_requires_integer_version(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='version'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': '3', 'teamId': '=team/team-1'})

    @pytest.mark.asyncio
    async def test_deploy_broadcasts_the_invalidation_event(self, account_stub):
        # The apaevt_deploy push replaces the deploy surfaces' polling —
        # pin the org-scoped envelope and the identity-only body so the
        # cache-invalidation contract cannot regress silently.
        from rocketride import EVENT_TYPE

        conn = _make_conn(_account_info())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '=team/team-1'})
        conn._server.broadcast_server_event.assert_awaited_once_with(
            EVENT_TYPE.DEPLOY,
            {
                'event': 'apaevt_deploy',
                'body': {
                    'orgId': 'org-1',
                    'teamId': '=team/team-1',
                    'audience': '=team/team-1',
                    'projectId': 'acme.proj-1',
                    'action': 'deploy',
                },
            },
            org_id='org-1',
        )


# ============================================================================
# reads
# ============================================================================


class TestReads:
    # The org-wide backend snapshot the visibility tests slice: a member
    # team, a foreign team, the caller's personal space, another user's.
    _ORG_ROWS = [
        {'teamId': '=team/team-1', 'projectId': 'proj-1', 'state': 'enabled', 'version': 1, 'schedules': {}},
        {'teamId': '=team/team-x', 'projectId': 'proj-2', 'state': 'enabled', 'version': 1, 'schedules': {}},
        {'teamId': '=user/user-1', 'projectId': 'proj-3', 'state': 'enabled', 'version': 1, 'schedules': {}},
        {'teamId': '=user/other', 'projectId': 'proj-4', 'state': 'enabled', 'version': 1, 'schedules': {}},
    ]

    @pytest.mark.asyncio
    async def test_list_filters_to_member_teams_and_own_personal_space(self, account_stub):
        # Visibility model: membership alone grants sight — the task.*
        # permission strings are irrelevant to reads. One org-wide backend
        # query; the command layer slices out foreign teams and other
        # users' personal spaces.
        account_stub.deployments_list.return_value = list(self._ORG_ROWS)
        teams = [{'id': 'team-1', 'name': 'A', 'permissions': []}]
        conn = _make_conn(_account_info(teams=teams))
        result = await conn._deploy_list({}, {})
        assert account_stub.deployments_list.await_args.args == ('org-1', None)
        assert [r['teamId'] for r in result['body']['rows']] == ['=team/team-1', '=user/user-1']
        assert [(r['rung'], r['handle']) for r in result['body']['rows']] == [('team', '@A'), ('me', '@me')]

    @pytest.mark.asyncio
    async def test_list_shows_a_member_the_org_rung(self, account_stub):
        # The org rung is every member's (plan 3.2): the unfiltered list shows
        # its rows to a member, as a list scoped to '@org' already does
        org_row = {'teamId': '=org/org-1', 'projectId': 'proj-5', 'state': 'enabled', 'version': 1, 'schedules': {}}
        account_stub.deployments_list.return_value = [*self._ORG_ROWS, org_row]
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'A', 'permissions': []}]))
        result = await conn._deploy_list({}, {})
        assert [r['teamId'] for r in result['body']['rows']] == ['=team/team-1', '=user/user-1', '=org/org-1']

    @pytest.mark.asyncio
    async def test_list_org_admin_sees_everything(self, account_stub):
        # An org admin sees anything deployed anywhere — every team and
        # every user's personal space.
        account_stub.deployments_list.return_value = list(self._ORG_ROWS)
        conn = _make_conn(_account_info(teams=[]))
        conn._account_info.organization['permissions'] = ['org.admin']
        result = await conn._deploy_list({}, {})
        assert len(result['body']['rows']) == len(self._ORG_ROWS)

    @pytest.mark.asyncio
    async def test_list_foreign_team_denied_for_non_admin(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(PermissionError):
            await conn._deploy_list({}, {'teamId': '=team/team-x'})
        # ...but an org admin may address any team in the org.
        admin = _make_conn(_account_info())
        admin._account_info.organization['permissions'] = ['org.admin']
        await admin._deploy_list({}, {'teamId': '=team/team-x'})
        assert account_stub.deployments_list.await_args.args == ('org-1', '=team/team-x')

    @pytest.mark.asyncio
    async def test_list_other_users_personal_space_is_admin_only(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(PermissionError):
            await conn._deploy_list({}, {'teamId': '=user/other'})
        admin = _make_conn(_account_info())
        admin._account_info.organization['permissions'] = ['org.admin']
        await admin._deploy_list({}, {'teamId': '=user/other'})
        assert account_stub.deployments_list.await_args.args == ('org-1', '=user/other')

    @pytest.mark.asyncio
    async def test_get_missing_deployment_is_a_clean_error(self, account_stub):
        account_stub.deployments_get.return_value = None
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='No deployment'):
            await conn._deploy_get({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'})

    @pytest.mark.asyncio
    async def test_versions_needs_org_membership_only(self, account_stub):
        # Registry rail reads carry no team-permission gate: any org user
        # can see what is deployed. Only a caller with NO org is refused.
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        result = await conn._deploy_versions({}, {'projectId': 'proj-1'})
        assert result['body']['rows'] == [{'version': 3, **HAS_README}]
        conn._account_info.organization = None
        with pytest.raises(PermissionError, match='organisation membership'):
            await conn._deploy_versions({}, {'projectId': 'proj-1'})

    @pytest.mark.asyncio
    async def test_publish_requires_a_pipeline_name(self, account_stub):
        # Artifacts are immutable and pipelineName renders everywhere — a
        # nameless publish would show as a GUID forever.
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='pipeline.name'):
            await conn._deploy_add_pipe({}, {'pipeline': {'schema': 2, 'project_id': 'proj-1', 'components': []}})
        account_stub.deployments_publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_dispatches_as_the_team_with_manual_trigger(self, account_stub, monkeypatch):
        # Run-now = the scheduler's trusted dispatch with trigger='manual';
        # the run carries NO human identity (who fired it is recorded by the
        # audit call, not on the run); lastRunAt is stamped. The source's
        # execution settings ride along, but its ttl window does NOT — a
        # manual run has no window (the user stops it).
        dispatched = {}

        async def fake_dispatch(
            server,
            pipeline,
            *,
            attribution,
            deployment,
            trigger,
            ttl=None,
            trace_level=None,
            debug_out=False,
            listing=None,
            version=None,
        ):
            dispatched.update(
                pipeline=pipeline,
                attribution=attribution,
                deployment=deployment,
                trigger=trigger,
                version=version,
                ttl=ttl,
                trace_level=trace_level,
                debug_out=debug_out,
                listing=listing,
            )
            return '=control/c0ffee00c0ffee00c0ffee00c0ffee00'

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        # The run's version (1) is a paid listing; another version is free:
        # the dispatch carries the listing of the version it runs
        account_stub.deployments_versions.return_value = [
            {'version': 3, 'metadata': {'manifest': {'mode': 'free'}}},
            {
                'version': 1,
                'metadata': {'manifest': {'mode': 'subscription', 'billing': {'plans': [{'nickname': 'Pro'}]}}},
            },
        ]
        account_stub.deployments_get.return_value = {
            **account_stub.deployments_get.return_value,
            'schedules': {
                'webhook_1': {
                    'cron': '0 * * * *',
                    'paused': False,
                    'ttl': 900,
                    'traceLevel': 'summary',
                    'debugOut': True,
                }
            },
        }
        conn = _make_conn(_account_info())
        # The dispatch hands back the control KEY (the control id); the client
        # gets that id in the token slot and the address beside it, like every
        # other starter (plan section 1)
        conn._server.control_by_key = MagicMock(
            return_value=SimpleNamespace(
                address='acme.proj-1.webhook_1', control_id='=control/c0ffee00c0ffee00c0ffee00c0ffee00'
            )
        )
        result = await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 'webhook_1', 'teamId': '=team/team-1'})
        assert result['body'] == {
            'token': '=control/c0ffee00c0ffee00c0ffee00c0ffee00',
            'address': 'acme.proj-1.webhook_1',
            'version': 1,
        }
        conn._server.control_by_key.assert_called_once_with('=control/c0ffee00c0ffee00c0ffee00c0ffee00')
        assert dispatched['trigger'] == 'manual'
        # The unattended row of plan 8.3: the team owns and bills it, no user
        attribution = dispatched['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id) == ('team', 'team', 'team-1')
        assert (attribution.org_id, attribution.user_id, attribution.team_id, attribution.env_team) == (
            'org-1',
            '',
            'team-1',
            'team-1',
        )
        # The run names the deployment it resolved through: disabling or
        # removing that deployment releases the run's hold
        assert dispatched['deployment'] == DeploymentRef(
            org_id='org-1', team_id='=team/team-1', project_id='acme.proj-1'
        )
        # The run records the version it starts, so its usage rows name it (TaskEngine._unattended_publication)
        assert dispatched['version'] == 1
        # The run carries the listing of the version it starts, not another version's
        assert (dispatched['listing'].mode, dispatched['listing'].plan) == ('subscription', 'Pro')
        assert dispatched['pipeline']['source'] == 'webhook_1'
        # No actor rides the dispatch — the run is owned by the team alone.
        assert 'actor' not in dispatched
        # The schedule's 900s window is ignored; its execution settings are not.
        assert dispatched['ttl'] is None
        assert dispatched['trace_level'] == 'summary'
        assert dispatched['debug_out'] is True
        account_stub.deployments_mark_run.assert_awaited_once_with('org-1', '=team/team-1', 'acme.proj-1', 'webhook_1')
        # The control KEY lands under the scheduler's overlap guard so the
        # next cron tick sees this run and skips.
        conn._test_scheduler.register_manual_run.assert_called_once_with(
            '=team/team-1', 'acme.proj-1', 'webhook_1', '=control/c0ffee00c0ffee00c0ffee00c0ffee00'
        )

    @pytest.mark.asyncio
    async def test_run_refuses_while_source_run_active(self, account_stub, monkeypatch):
        # The manual path honors the scheduler's overlap guard: a live run of
        # the same (team, project, source) refuses the run-now.
        async def fake_dispatch(*a, **k):
            raise AssertionError('must not dispatch')

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        conn = _make_conn(_account_info())
        # A live run holds the slot: the atomic reservation is refused.
        conn._test_scheduler.try_reserve_run.return_value = False
        with pytest.raises(ValueError, match='already active'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})

    @pytest.mark.asyncio
    async def test_run_refuses_disabled_and_needs_control(self, account_stub, monkeypatch):
        async def fake_dispatch(*a, **k):
            raise AssertionError('must not dispatch')

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        # Disabled deployment: no back-door single runs.
        account_stub.deployments_get.return_value = {**account_stub.deployments_get.return_value, 'state': 'disabled'}
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='disabled'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        # No task.control on the team: uniform denial.
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        with pytest.raises(PermissionError):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})

    @pytest.mark.asyncio
    async def test_artifact_returns_the_pipeline(self, account_stub):
        # The registry is the source of truth for what a deployed version
        # IS — the read-only DESIGN render is built from this body.
        # A teammate pointed team-1 at it, and the caller monitors team-1
        _trail(account_stub, [_row(team_audience('team-1'))])
        conn = _make_conn(_account_info())
        result = await conn._deploy_artifact({}, {'projectId': 'proj-1', 'version': 3})
        assert result['body'] == {
            'schema': 2,
            'project_id': 'proj-1',
            'components': [{'id': 's1'}, {'id': 'webhook_1'}],
        }
        assert account_stub.deployments_artifact.await_args.args == ('org-1', 'acme.proj-1', 3)

    @pytest.mark.asyncio
    async def test_artifact_needs_task_monitor_and_integer_version(self, account_stub):
        # The artifact BODY is the full pipeline JSON: a member with no grant on a team that points at
        # the project is answered as for a version that does not exist, never shown the body
        _trail(account_stub, [_row(team_audience('team-1'))])
        denied = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        with pytest.raises(StorageError, match='acme.proj-1 v1: not in the registry'):
            await denied._deploy_artifact({}, {'projectId': 'proj-1', 'version': 1})
        account_stub.deployments_artifact.assert_not_awaited()
        # With the grant it reads; a non-int version is still refused, and the
        # shape check precedes the gate (so it raises ValueError, not the gate's answer).
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        result = await conn._deploy_artifact({}, {'projectId': 'proj-1', 'version': 1})
        assert result['body']['project_id'] == 'proj-1'
        with pytest.raises(ValueError):
            await conn._deploy_artifact({}, {'projectId': 'proj-1', 'version': '1'})

    @pytest.mark.asyncio
    async def test_list_returns_the_standard_envelope(self, account_stub):
        # The DataGrid contract: {rows,total,page,pageSize}, paged at the
        # command layer (rows are bounded by the caller's memberships).
        conn = _make_conn(_account_info())
        result = await conn._deploy_list({}, {'page_size': 1})
        body = result['body']
        assert set(body) == {'rows', 'total', 'page', 'pageSize'}
        assert (body['total'], body['pageSize']) == (1, 1)
        assert body['rows'][0]['projectId'] == 'proj-1'

    @pytest.mark.asyncio
    async def test_versions_returns_the_standard_envelope(self, account_stub):
        conn = _make_conn(_account_info())
        result = await conn._deploy_versions({}, {'projectId': 'proj-1'})
        body = result['body']
        assert set(body) == {'rows', 'total', 'page', 'pageSize'}
        assert body['rows'] == [{'version': 3, **HAS_README}]

    @pytest.mark.asyncio
    async def test_history_paging_is_delegated_to_the_backend(self, account_stub):
        # History is unbounded: the COMMAND layer never materializes it —
        # the list-args travel to the backend (SQL on saas) untouched.
        conn = _make_conn(_account_info())
        args = {'projectId': 'proj-1', 'page': 3, 'page_size': 10, 'search': 'rollback'}
        result = await conn._deploy_history({}, args)
        passed = account_stub.deployments_history.await_args.args
        assert passed[1] == 'acme.proj-1' and passed[3] is args
        assert result['body']['rows'] == [{'action': 'publish', 'seq': 1}]

    @pytest.mark.asyncio
    async def test_a_publish_rows_audience_reads_with_this_readers_handle(self, account_stub):
        # Publish rows store the pair and its display name, never a handle; a
        # handle an older row stored is replaced by the one composed for the
        # reader (plan 2.5): their own space is @me, a team they know by name
        # @<name>, one they do not by =team/<tid>
        account_stub.deployments_history.return_value = {
            'rows': [
                {'action': 'publish', 'seq': 3, 'teamId': '', 'data': {'audience': {'type': 'user', 'id': 'user-1'}}},
                {
                    'action': 'publish',
                    'seq': 2,
                    'teamId': '',
                    'data': {'audience': {'type': 'team', 'id': 'team-1', 'name': 'Old', 'handle': '@team/Old'}},
                },
                {'action': 'disabled', 'seq': 1, 'teamId': '', 'data': {'audience': {'type': 'team', 'id': 'team-9'}}},
            ],
            'total': 3,
        }
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'Development', 'permissions': []}]))
        result = await conn._deploy_history({}, {'projectId': 'proj-1'})
        handles = [r['data']['audience']['handle'] for r in result['body']['rows']]
        assert handles == ['@me', '@Development', '=team/team-9']

    @pytest.mark.asyncio
    async def test_a_stored_handle_never_reaches_the_reader_where_no_audience_decodes(self, account_stub):
        # A legacy pair with no type, or a type no audience has, is shown
        # without a handle: the one an older row stored is dropped, the rest
        # of the pair kept; a row with no audience pair is untouched
        account_stub.deployments_history.return_value = {
            'rows': [
                {
                    'action': 'publish',
                    'seq': 3,
                    'teamId': '',
                    'data': {'audience': {'id': 'team-1', 'name': 'Old', 'handle': '@team/Old'}},
                },
                {
                    'action': 'publish',
                    'seq': 2,
                    'teamId': '',
                    'data': {'audience': {'type': 'bogus', 'id': 'x', 'name': 'Old', 'handle': '@team/Old'}},
                },
                {'action': 'deploy', 'seq': 1, 'teamId': '', 'data': {'note': 'kept'}},
            ],
            'total': 3,
        }
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'Development', 'permissions': []}]))
        result = await conn._deploy_history({}, {'projectId': 'proj-1'})
        rows = result['body']['rows']
        assert rows[0]['data']['audience'] == {'id': 'team-1', 'name': 'Old'}
        assert rows[1]['data']['audience'] == {'type': 'bogus', 'id': 'x', 'name': 'Old'}
        assert rows[2]['data'] == {'note': 'kept'}


# ============================================================================
# state / schedules
# ============================================================================


def _trail(account_stub, rows, versions=None, *, honour_filter=True):
    """
    Give the stub a project history (and versions) the artifact gate reads.

    The history stub applies the list filter the gate sends as both editions do (a list under
    ``filters.teamId`` is set membership on the row's ``teamId``), and pages by ``page`` / ``page_size``.
    ``honour_filter=False`` stands for a backend that skips the filter, as the file edition does when
    the first row lacks the filtered key: the gate must still admit only by the rows themselves.
    """
    asked = []

    async def history(org_id, project_id, team_id=None, list_args=None):
        args = dict(list_args or {})
        asked.append(args)
        wanted = (args.get('filters') or {}).get('teamId')
        kept = [r for r in rows if not honour_filter or not isinstance(wanted, list) or r.get('teamId') in wanted]
        page, size = int(args.get('page') or 1), int(args.get('page_size') or 50)
        return {'rows': kept[(page - 1) * size : page * size], 'total': len(kept), 'page': page, 'pageSize': size}

    account_stub.deployments_history = AsyncMock(side_effect=history)
    account_stub.deployments_versions = AsyncMock(return_value=list(versions or [{'version': 3}]))
    return asked


def _row(audience, actor='user-9', action='deploy'):
    """One history row: a pointer move into ``audience`` by ``actor`` ('' for a row with no actor)."""
    row = {'action': action, 'teamId': audience}
    if actor:
        row['actor'] = {'userId': actor, 'display': '', 'email': ''}
    return row


def _caller(teams, *, user_id='user-1', admin=False):
    """A conn whose caller holds ``teams`` (``{team id: [permissions]}``), optionally an org admin."""
    info = _account_info(
        teams=[{'id': team_id, 'name': team_id, 'permissions': perms} for team_id, perms in teams.items()],
        user_id=user_id,
    )
    if admin:
        info.organization['permissions'] = ['org.admin']
    return _make_conn(info)


MONITOR = ['task.monitor']
CONTROL = ['task.control', 'task.monitor']


class TestArtifactReaders:
    """Who may read a deployed version's artifact: never anyone the earlier rule refused, narrowed from there."""

    @staticmethod
    async def _read(conn, version=3):
        return await conn._deploy_artifact({}, {'projectId': 'proj-1', 'version': version})

    async def _refused(self, account_stub, conn, version=3):
        with pytest.raises(StorageError) as refused:
            await self._read(conn, version)
        # The registry's own words for a version it does not hold, and the body never loaded
        assert str(refused.value) == f'acme.proj-1 v{version}: not in the registry'
        account_stub.deployments_artifact.assert_not_awaited()

    # ---- point 1: the earlier rule first -------------------------------------------------

    @pytest.mark.asyncio
    async def test_a_member_with_no_monitor_who_points_their_own_space_is_refused(self, account_stub):
        # Any member may point their own space at any project; that pointer never admits them, and with no
        # task.monitor anywhere the earlier rule refused them before any of this
        _trail(account_stub, [_row(user_audience('user-1'), actor='user-1')])
        await self._refused(account_stub, _caller({'team-1': []}))

    @pytest.mark.asyncio
    async def test_a_scoped_key_that_published_the_version_without_monitor_is_refused(self, account_stub):
        _trail(account_stub, [], versions=[{'version': 3, 'publishedBy': {'userId': 'user-1'}}])
        await self._refused(account_stub, _caller({'team-1': ['task.control']}))

    # ---- point 2: admins --------------------------------------------------------------------

    @pytest.mark.asyncio
    async def test_an_org_admin_reads_without_a_history_read(self, account_stub):
        _trail(account_stub, [])
        result = await self._read(_caller({}, admin=True))
        assert result['body']['project_id'] == 'proj-1'
        account_stub.deployments_history.assert_not_awaited()

    # ---- point 3: the publisher of exactly this version -------------------------------------

    @pytest.mark.asyncio
    async def test_the_publisher_with_monitor_somewhere_reads_their_version(self, account_stub):
        _trail(account_stub, [], versions=[{'version': 3, 'publishedBy': {'userId': 'user-1'}}])
        result = await self._read(_caller({'team-2': MONITOR}))
        assert result['body']['project_id'] == 'proj-1'

    @pytest.mark.asyncio
    async def test_another_versions_publisher_is_not_this_ones(self, account_stub):
        _trail(account_stub, [], versions=[{'version': 4, 'publishedBy': {'userId': 'user-1'}}, {'version': 3}])
        await self._refused(account_stub, _caller({'team-1': MONITOR}))

    # ---- point 4: someone else's pointer on a team the caller monitors -----------------------

    @pytest.mark.asyncio
    async def test_a_monitor_on_an_unrelated_team_is_refused(self, account_stub):
        _trail(account_stub, [_row(team_audience('team-2'))])
        await self._refused(account_stub, _caller({'team-1': MONITOR}))

    @pytest.mark.asyncio
    @pytest.mark.parametrize('action', ['deploy', 'rollback'])
    async def test_a_monitor_reads_once_someone_else_pointed_their_team_now_or_before(self, account_stub, action):
        # Someone else set the team's pointer (a deploy or a rollback); it moved on and was removed since. The
        # removal is the caller's own row, and the rows of another team say nothing
        _trail(
            account_stub,
            [
                _row(team_audience('team-1'), actor='user-1', action='remove'),
                _row(team_audience('team-2')),
                _row(team_audience('team-1'), actor='user-7', action=action),
            ],
        )
        result = await self._read(_caller({'team-1': MONITOR}))
        assert result['body']['project_id'] == 'proj-1'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('state', ['disable', 'enable', 'remove', 'disabled', 'enabled', 'removed'])
    async def test_someone_elses_state_change_on_the_callers_own_pointer_admits_nobody(self, account_stub, state):
        # Alice points her team at the project and is refused; Bob disables, enables or removes that pointer,
        # which writes a row on the team with Bob as actor. Alice is still refused: only a row that SET a
        # pointer says someone else pointed the team here
        rows = [_row(team_audience('team-1'), actor='user-1', action='deploy')]
        _trail(account_stub, rows)
        await self._refused(account_stub, _caller({'team-1': CONTROL}))
        rows.append(_row(team_audience('team-1'), actor='user-5', action=state))
        await self._refused(account_stub, _caller({'team-1': CONTROL}))

    @pytest.mark.asyncio
    async def test_a_control_holder_who_points_an_unrelated_team_is_refused_until_someone_else_does(self, account_stub):
        # task.control + task.monitor on team-2, which never had the project: pointing it yourself admits nothing
        rows = [_row(team_audience('team-2'), actor='user-1')]
        _trail(account_stub, rows)
        await self._refused(account_stub, _caller({'team-2': CONTROL}))
        # Someone ELSE's pointer row for the team they monitor: admitted
        rows.append(_row(team_audience('team-2'), actor='user-5'))
        result = await self._read(_caller({'team-2': CONTROL}))
        assert result['body']['project_id'] == 'proj-1'

    @pytest.mark.asyncio
    async def test_a_member_without_monitor_on_a_pointing_team_is_refused(self, account_stub):
        _trail(account_stub, [_row(team_audience('team-1'))])
        await self._refused(account_stub, _caller({'team-1': [], 'team-3': MONITOR}))

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'audience',
        [user_audience('user-2'), user_audience('user-1'), org_audience('org-1'), PUBLIC_AUDIENCE],
        ids=['another-users-space', 'own-space', 'org', 'public'],
    )
    async def test_a_personal_org_or_public_pointer_admits_no_one_but_admins(self, account_stub, audience):
        _trail(account_stub, [_row(audience, actor='user-5')])
        await self._refused(account_stub, _caller({'team-1': MONITOR}))
        assert (await self._read(_caller({}, admin=True)))['body']['project_id'] == 'proj-1'

    @pytest.mark.asyncio
    async def test_a_legacy_row_with_no_team_admits_nobody_even_when_the_filter_is_skipped(self, account_stub):
        # The file edition drops a filter whose key the first row lacks: the rows are checked by the gate itself
        _trail(account_stub, [{'action': 'publish', 'seq': 1}, _row(team_audience('team-2'))], honour_filter=False)
        await self._refused(account_stub, _caller({'team-1': MONITOR}))

    @pytest.mark.asyncio
    async def test_a_row_with_no_actor_admits_nobody(self, account_stub):
        _trail(account_stub, [_row(team_audience('team-1'), actor='')])
        await self._refused(account_stub, _caller({'team-1': MONITOR}))

    @pytest.mark.asyncio
    async def test_every_page_of_the_history_is_read(self, account_stub):
        # 150 rows the caller set themselves, then one by someone else on the second page
        rows = [_row(team_audience('team-1'), actor='user-1') for _ in range(150)] + [_row(team_audience('team-1'))]
        asked = _trail(account_stub, rows)
        result = await self._read(_caller({'team-1': MONITOR}))
        assert result['body']['project_id'] == 'proj-1'
        assert [args['page'] for args in asked] == [1, 2]
        # A list filter: set membership on both editions (a scalar is a substring match on the file edition)
        assert all(args['filters'] == {'teamId': [team_audience('team-1')]} for args in asked)

    # ---- point 5: the session the gate read ----------------------------------------------------

    @pytest.mark.asyncio
    async def test_a_session_replaced_during_the_gate_gets_the_missing_version_answer(self, account_stub):
        conn = _caller({'team-1': MONITOR})
        rows = [_row(team_audience('team-1'))]
        asked = _trail(account_stub, rows)
        history = account_stub.deployments_history.side_effect

        async def replaced_meanwhile(*args, **kwargs):
            # A second auth installs another principal while the gate awaits the history
            conn._account_info = _account_info(teams=[], user_id='user-8')
            return await history(*args, **kwargs)

        account_stub.deployments_history = AsyncMock(side_effect=replaced_meanwhile)
        await self._refused(account_stub, conn)
        assert asked

    @pytest.mark.asyncio
    async def test_a_session_replaced_while_the_body_loads_never_gets_it(self, account_stub):
        conn = _caller({}, admin=True)
        _trail(account_stub, [])
        body = account_stub.deployments_artifact.return_value

        async def replaced_meanwhile(*args, **kwargs):
            conn._account_info = _account_info(teams=[], user_id='user-8')
            return body

        account_stub.deployments_artifact = AsyncMock(side_effect=replaced_meanwhile)
        with pytest.raises(StorageError, match='acme.proj-1 v3: not in the registry'):
            await self._read(conn)


class TestPersonalDeploy:
    """The @me (personal) deploy target: owner key, dispatch identity, billing."""

    @pytest.mark.asyncio
    async def test_me_deploy_binds_the_user_audience_without_a_team_check(self, account_stub):
        # '@me' resolves to the caller's owner key and needs NO team GRANT:
        # the membership here carries ZERO permissions, so any permission
        # path would raise — binding still succeeds into =user/<uid>, and the
        # publisher's dev team is STAMPED as the absolute billing team.
        account_stub.deployments_versions.return_value = [{'version': 1, **HAS_README}]
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'teamId': '@me', 'version': 1})
        args = account_stub.deployments_deploy.await_args.args
        assert args[1] == '=user/user-1'
        assert args[5] == 'team-1'  # the pointer-time billing stamp

    @pytest.mark.asyncio
    async def test_me_deploy_refuses_without_a_valid_dev_team(self, account_stub):
        # Billing never guesses: no dev-team membership in this org means
        # the @me publish itself refuses — the question is answered at
        # POINTER time, never deferred to fires.
        conn = _make_conn(_account_info(teams=[]))
        with pytest.raises(PermissionError, match='development team'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'teamId': '@me', 'version': 1})
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_team_deploy_stamps_its_own_team(self, account_stub):
        # A team audience is unambiguous — it bills itself, stamped at
        # pointer time so every row carries the one absolute answer.
        account_stub.deployments_versions.return_value = [{'version': 1, **HAS_README}]
        conn = _make_conn(_account_info())
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'version': 1})
        args = account_stub.deployments_deploy.await_args.args
        assert args[1] == '=team/team-1' and args[5] == 'team-1'

    @pytest.mark.asyncio
    async def test_me_run_dispatches_user_owned_with_billing_team(self, account_stub, monkeypatch):
        # An @me manual fire dispatches a USER-owned run: the owner rides
        # owner_user_id, billing is READ from the pointer-time stamp (never
        # resolved), and the overlap guard keys on the owner key.
        dispatched = {}

        async def fake_dispatch(server, pipeline, **kw):
            dispatched.update(kw, pipeline=pipeline)
            return '=control/d00dd00dd00dd00dd00dd00dd00dd00d'

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        account_stub.deployments_get.return_value = {
            'teamId': '=user/user-1',
            'projectId': 'proj-1',
            'state': 'enabled',
            'version': 1,
            'schedules': {},
            'billingTeamId': 'team-1',
        }
        conn = _make_conn(_account_info(teams=[]))
        address = 'acme.proj-1.s1'
        conn._server.control_by_key = MagicMock(
            return_value=SimpleNamespace(address=address, control_id='=control/d00dd00dd00dd00dd00dd00dd00dd00d')
        )
        result = await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '@me'})
        assert result['body'] == {
            'token': '=control/d00dd00dd00dd00dd00dd00dd00dd00d',
            'address': address,
            'version': 1,
        }
        attribution = dispatched['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id) == ('me', 'user', 'user-1')
        # Billing team is the deployment's ABSOLUTE stamp, not the target, and
        # the publisher's own layers are the environment (plan 8.3)
        assert (attribution.user_id, attribution.team_id, attribution.env_team) == ('user-1', 'team-1', 'team-1')
        # Overlap guard + mark_run key on the OWNER key.
        conn._test_scheduler.register_manual_run.assert_called_once_with(
            '=user/user-1', 'acme.proj-1', 's1', '=control/d00dd00dd00dd00dd00dd00dd00dd00d'
        )
        account_stub.deployments_mark_run.assert_awaited_once_with('org-1', '=user/user-1', 'acme.proj-1', 's1')

    @pytest.mark.asyncio
    async def test_me_run_refuses_without_a_billing_stamp(self, account_stub, monkeypatch):
        # A personal record with no stamp (stamped team deleted, pre-stamp
        # row) cannot bill or resolve team secrets: refuse rather than
        # misattribute — re-publishing @me re-stamps.
        async def fake_dispatch(*a, **k):
            raise AssertionError('must not dispatch')

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        account_stub.deployments_get.return_value = {
            'teamId': '=user/user-1',
            'projectId': 'proj-1',
            'state': 'enabled',
            'version': 1,
            'schedules': {},
        }
        conn = _make_conn(_account_info(teams=[]))
        with pytest.raises(ValueError, match='billing'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '@me'})

    @pytest.mark.asyncio
    async def test_me_requires_an_authenticated_user(self, account_stub):
        # '@me' with no user identity is meaningless — uniform denial.
        conn = _make_conn(_account_info(user_id='', teams=[]))
        with pytest.raises(PermissionError, match='authenticated'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'teamId': '@me', 'version': 1})


class TestPublicDeploy:
    """The @public (store) target on the pipe door (plan 10.1, 2026-11-20): the
    owner key, the app door's store gate and rule for who, the billing stamp,
    the list, schedules and runs.
    """

    _DEPLOY = {'projectId': 'proj-1', 'teamId': '@public', 'version': 1}

    @staticmethod
    def _rail(account_stub, state):
        """The one-version rail the store gate reads, at a review state."""
        account_stub.deployments_versions.return_value = [{'version': 1, 'state': state, **HAS_README}]

    @pytest.mark.asyncio
    async def test_a_ladder_server_refuses_the_store_an_unapproved_version(self, account_stub):
        conn = _make_conn(_account_info())
        for state in ('private', 'submit', 'rejected', 'failed'):
            self._rail(account_stub, state)
            with pytest.raises(ValueError, match='not approved for the store yet'):
                await conn._deploy_deploy({}, dict(self._DEPLOY))
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_ladder_server_points_the_store_at_an_approved_version_with_the_publishers_stamp(
        self, account_stub
    ):
        # The app door's rule for who: a developer organization on a name in
        # its namespace, no team grant (this membership carries none).
        self._rail(account_stub, 'ready')
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        await conn._deploy_deploy({}, dict(self._DEPLOY))
        args = account_stub.deployments_deploy.await_args.args
        assert (args[1], args[2], args[3]) == ('@public', 'acme.proj-1', 1)
        assert args[5] == ''  # the store bills no team (plan 8.3): no stamp

    @pytest.mark.asyncio
    async def test_a_server_without_a_reviewer_takes_the_ready_version_it_promoted(self, account_stub):
        # Without a ladder the pipe door promotes a version to 'ready' as it is
        # stored, and the store serves a pipe only 'ready' (pipe_serving_block_of):
        # a version left 'private' never finished its deploy
        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        self._rail(account_stub, 'ready')
        await conn._deploy_deploy({}, dict(self._DEPLOY))
        assert account_stub.deployments_deploy.await_args.args[1] == '@public'
        self._rail(account_stub, 'private')
        with pytest.raises(ValueError, match='not ready for the store'):
            await conn._deploy_deploy({}, dict(self._DEPLOY))
        self._rail(account_stub, 'failed')
        with pytest.raises(ValueError, match='failed processing'):
            await conn._deploy_deploy({}, dict(self._DEPLOY))
        assert account_stub.deployments_deploy.await_count == 1

    @pytest.mark.asyncio
    async def test_an_app_version_never_takes_the_pipe_doors_store_pointer(self, account_stub):
        # An app reaches the store through the app door, which keeps its manifest
        account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready', 'kind': 'app'}]
        with pytest.raises(ValueError, match='is an app'):
            await _make_conn(_account_info())._deploy_deploy({}, dict(self._DEPLOY))
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_version_whose_recorded_build_did_not_end_ok_is_refused_the_store(self, account_stub):
        # A seeded version is born 'ready' and its build says whether its files were stored: one whose
        # seed stopped ('seeding') or failed has no package for a run to download
        conn = _make_conn(_account_info())
        for status in ('seeding', 'failed'):
            account_stub.deployments_versions.return_value = [
                {'version': 1, 'state': 'ready', 'metadata': {'build': {'status': status, 'seeded': True}}}
            ]
            with pytest.raises(ValueError, match='is not complete'):
                await conn._deploy_deploy({}, dict(self._DEPLOY))
        account_stub.deployments_deploy.assert_not_awaited()
        account_stub.deployments_versions.return_value = [
            {
                'version': 1,
                'state': 'ready',
                **HAS_README,
                'metadata': {**HAS_README['metadata'], 'build': {'status': 'ok', 'seeded': True}},
            }
        ]
        await conn._deploy_deploy({}, dict(self._DEPLOY))
        assert account_stub.deployments_deploy.await_args.args[1] == '@public'

    @pytest.mark.asyncio
    async def test_only_a_moved_public_binding_reads_the_declarations_again(self, account_stub, monkeypatch):
        import ai.modules.task.node_store as node_store

        changed = AsyncMock()
        monkeypatch.setattr(node_store, 'public_binding_changed', changed)
        monkeypatch.setattr(cmd_mod, 'release_deployment_holds', AsyncMock())
        monkeypatch.setattr(cmd_mod, 'broadcast_deploy_changed', AsyncMock())
        conn = _make_conn(_account_info())

        # A schedule, a source's configuration and a run are a pipeline's: no binding moved
        for action in ('schedule', 'schedule_pause', 'schedule_resume', 'source_config', 'run'):
            await conn._notify_deploy_changed('org-1', PUBLIC_AUDIENCE, 'acme.proj-1', action, kind='node')
        changed.assert_not_awaited()
        # A team's binding is not the public one
        await conn._notify_deploy_changed('org-1', '=team/team-1', 'acme.proj-1', 'deploy', kind='node')
        changed.assert_not_awaited()
        # A pipe's public binding change never alters node credential declarations (R01-C07-02-b2)
        for action in ('deploy', 'enabled', 'disabled', 'removed'):
            await conn._notify_deploy_changed('org-1', PUBLIC_AUDIENCE, 'acme.proj-1', action, kind='pipe')
        changed.assert_not_awaited()

        for action in ('deploy', 'enabled', 'disabled', 'removed'):
            await conn._notify_deploy_changed('org-1', PUBLIC_AUDIENCE, 'acme.proj-1', action, kind='node')
        assert [call.args for call in changed.await_args_list] == [('org-1',)] * 4

    @pytest.mark.asyncio
    async def test_a_version_not_on_the_rail_is_refused_by_name(self, account_stub):
        account_stub.deployments_versions.return_value = []
        with pytest.raises(ValueError, match='version 1 is not published for acme.proj-1'):
            await _make_conn(_account_info())._deploy_deploy({}, dict(self._DEPLOY))

    @pytest.mark.asyncio
    async def test_add_with_deploy_to_public_takes_the_store_gate(self, account_stub):
        # The one-step add+deploy is a door to the store too: on a review-ladder
        # server the version it would add is a draft, so the store refuses it
        # BEFORE storing any version
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='not approved for the store yet'):
            await conn._deploy_add_pipe({}, {'data': README_BUNDLE, 'deployTo': '@public'})
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_add_with_deploy_to_public_refuses_roots_before_storing(self, account_stub):
        # Plan 2.5 / R11-C02-07-b1: a pipeline declaring roots cannot go to
        # @public, so one-step add+deploy refuses it BEFORE storing a version
        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        pipe_with_roots = {**WITH_README, 'roots': ['@org']}
        with pytest.raises(ValueError, match='declares roots'):
            await conn._deploy_add_pipe(
                {}, {'data': _bundle(pipe_with_roots, {'README.md': README}), 'deployTo': '@public'}
            )
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('roots', ['@org', 5, True, {'@org': 1}])
    async def test_add_with_deploy_to_public_refuses_malformed_roots_before_storing(self, account_stub, roots):
        # A roots value no start could take gets the start's own sentence on
        # the one-step path, not a join over a string or a TypeError
        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='"roots" must be a list'):
            await conn._deploy_add_pipe({}, {'data': _roots_bundle(roots), 'deployTo': '@public'})
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('roots', ['@org', 5, True, {'@org': 1}, ['@org'], ['@Development/kb', '@org']])
    async def test_both_store_doors_answer_a_roots_value_alike(self, account_stub, roots):
        # One roots rule: the one-step add and the deploy of a stored version
        # refuse the same roots with the same sentence, after their own subject
        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError) as added:
            await conn._deploy_add_pipe({}, {'data': _roots_bundle(roots), 'deployTo': '@public'})

        self._rail(account_stub, 'ready')
        account_stub.deployments_artifact.return_value = {'schema': 2, 'components': [], 'roots': roots}
        with pytest.raises(ValueError) as stored:
            await conn._deploy_deploy({}, dict(self._DEPLOY))

        assert str(added.value).startswith('acme.proj-1 ')
        assert str(stored.value).startswith('Version 1 of acme.proj-1 ')
        assert str(added.value).removeprefix('acme.proj-1 ') == str(stored.value).removeprefix(
            'Version 1 of acme.proj-1 '
        )
        account_stub.deployments_publish.assert_not_awaited()
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_store_needs_a_developer_organization_and_a_dev_team(self, account_stub):
        self._rail(account_stub, 'ready')
        info = _account_info()
        info.organization['developerId'] = None
        with pytest.raises(ValueError, match='registered as a developer'):
            _make_conn(info)._require_team({'teamId': '@public'}, 'task.control')
        # The store bills no team (plan 8.3), so a publisher with no
        # development team still publishes there; @me still needs one
        await _make_conn(_account_info(teams=[], dev_team=''))._deploy_deploy({}, dict(self._DEPLOY))
        assert account_stub.deployments_deploy.await_args.args[5] == ''
        with pytest.raises(PermissionError, match='@me needs your development team'):
            await _make_conn(_account_info(teams=[], dev_team=''))._deploy_deploy({}, {**self._DEPLOY, 'teamId': '@me'})

    @pytest.mark.asyncio
    async def test_a_pipeline_that_declares_roots_is_refused_on_the_store(self, account_stub):
        # Plan 2.5: declared roots reach the publisher's team or org trees,
        # and the store serves every org's callers
        self._rail(account_stub, 'ready')
        account_stub.deployments_artifact.return_value = {'schema': 2, 'components': [], 'roots': ['@Development/kb']}
        with pytest.raises(ValueError, match='declares roots'):
            await _make_conn(_account_info())._deploy_deploy({}, dict(self._DEPLOY))
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_member_sees_the_store_row_and_reads_it_by_its_handle(self, account_stub):
        account_stub.deployments_list.return_value = [
            {'teamId': '=team/team-1', 'projectId': 'acme.proj-1', 'state': 'enabled', 'version': 1, 'schedules': {}},
            {'teamId': '@public', 'projectId': 'acme.proj-1', 'state': 'enabled', 'version': 1, 'schedules': {}},
            {'teamId': '=team/team-x', 'projectId': 'acme.proj-1', 'state': 'enabled', 'version': 1, 'schedules': {}},
        ]
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'A', 'permissions': []}]))
        result = await conn._deploy_list({}, {})
        assert sorted(r['teamId'] for r in result['body']['rows']) == ['=team/team-1', '@public']
        await conn._deploy_list({}, {'teamId': '@public'})
        assert account_stub.deployments_list.await_args.args == ('org-1', '@public')

    @pytest.mark.asyncio
    async def test_schedules_sit_on_me_and_on_the_store(self, account_stub):
        # Any published pipe can be scheduled: @me and @public take a
        # schedule like a team does, and the scheduler resyncs from the row.
        # An unattended @public run is the org's (plan 8.3): its schedule is
        # an org admin's, as the org rung's is
        member = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        for target in ('@public', '@org'):
            with pytest.raises(PermissionError, match='org admins'):
                await member._deploy_schedule_set(
                    {}, {'projectId': 'proj-1', 'teamId': target, 'sourceId': 's1', 'schedule': '0 2 * * *'}
                )
        admin = _account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}])
        admin.organization['permissions'] = ['org.admin']
        conn = _make_conn(admin)
        for target, slot in (('@me', '=user/user-1'), ('@public', '@public'), ('@org', '=org/org-1')):
            await conn._deploy_schedule_set(
                {}, {'projectId': 'proj-1', 'teamId': target, 'sourceId': 's1', 'schedule': '0 2 * * *'}
            )
            args = account_stub.deployments_schedule_set.await_args.args
            assert (args[1], args[2], args[3], args[4]) == (slot, 'acme.proj-1', 's1', '0 2 * * *')
            conn._test_scheduler.sync.assert_called_with('org-1', account_stub.deployments_schedule_set.return_value)

    @pytest.mark.asyncio
    async def test_an_unattended_run_refuses_roots_declared_by_team_name(self, account_stub):
        # A schedule or run-now has no session to resolve a team NAME in the
        # pipeline's declared roots (plan 2.5): refused when it is set, naming
        # the id form; the same root by id is accepted
        account_stub.deployments_artifact.return_value = {
            'schema': 2,
            'project_id': 'proj-1',
            'components': [{'id': 's1'}],
            'roots': ['@Development/kb'],
        }
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='declare each as =team/<tid>'):
            await conn._deploy_schedule_set(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': '0 2 * * *'}
            )
        with pytest.raises(ValueError, match='declare each as =team/<tid>'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        account_stub.deployments_schedule_set.assert_not_awaited()
        # Clearing a schedule makes no unattended run: it never meets the refusal
        await conn._deploy_schedule_set(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': 'manual'}
        )
        assert account_stub.deployments_schedule_set.await_args.args[4] is None
        account_stub.deployments_schedule_set.reset_mock()
        account_stub.deployments_artifact.return_value = {
            'schema': 2,
            'project_id': 'proj-1',
            'components': [{'id': 's1'}],
            'roots': ['=team/team-1/kb'],
        }
        await conn._deploy_schedule_set(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': '0 2 * * *'}
        )
        account_stub.deployments_schedule_set.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_unattended_store_run_is_the_orgs(self, account_stub, monkeypatch):
        dispatched = {}

        async def fake_dispatch(server, pipeline, **kw):
            dispatched.update(kw)
            return '=control/d00dd00dd00dd00dd00dd00dd00dd00d'

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', fake_dispatch)
        record = {
            'teamId': '@public',
            'projectId': 'acme.proj-1',
            'state': 'enabled',
            'version': 1,
            'schedules': {},
            'billingTeamId': 'team-1',
        }
        account_stub.deployments_get.return_value = record
        member = _make_conn(_account_info(teams=[], dev_team=''))
        with pytest.raises(PermissionError, match='org admins'):
            await member._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '@public'})
        admin = _account_info(teams=[], dev_team='')
        admin.organization['permissions'] = ['org.admin']
        conn = _make_conn(admin)
        conn._server.control_by_key = MagicMock(
            return_value=SimpleNamespace(
                address='acme.proj-1.s1', control_id='=control/d00dd00dd00dd00dd00dd00dd00dd00d'
            )
        )
        await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '@public'})
        assert dispatched['deployment'] == DeploymentRef(org_id='org-1', team_id='@public', project_id='acme.proj-1')
        # Plan 8.3: on the public rung, owned and paid by the org, no user,
        # no team (any stamp the row carries is never read)
        attribution = dispatched['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id) == ('public', 'org', 'org-1')
        assert (attribution.user_id, attribution.team_id, attribution.env_team) == ('', '', '')
        account_stub.deployments_get.return_value = {**record, 'billingTeamId': ''}
        await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '@public'})
        assert dispatched['attribution'].team_id == ''


class TestStateAndSchedules:
    @pytest.mark.asyncio
    async def test_disable_enable_remove_map_to_states(self, account_stub):
        conn = _make_conn(_account_info())
        await conn._deploy_disable({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'})
        await conn._deploy_enable({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'})
        await conn._deploy_remove({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'})
        states = [c.args[3] for c in account_stub.deployments_set_state.await_args_list]
        assert states == ['disabled', 'enabled', 'removed']
        # Every mutation resyncs the scheduler.
        assert conn._test_scheduler.sync.call_count == 3

    @pytest.mark.asyncio
    async def test_schedule_set_validates_cron_and_normalizes_manual(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='Invalid schedule'):
            await conn._deploy_schedule_set(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': 'nope'}
            )
        # 'manual' means "no schedule row" — persisted as a clear (None).
        await conn._deploy_schedule_set(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': 'manual'}
        )
        assert account_stub.deployments_schedule_set.await_args.args[4] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'schedule',
        [
            pytest.param('0 0 31 2 *', id='a date no month has'),
            pytest.param('* * * * * *', id='six fields'),
            pytest.param('0 0 * * * * 2030', id='seven fields'),
        ],
    )
    async def test_schedule_set_refuses_a_cron_the_scheduler_cannot_fire(self, account_stub, schedule):
        """A cron that never fires, or is not five fields, is refused before it is stored, and preview says the same."""
        conn = _make_conn(_account_info())

        with pytest.raises(ValueError, match='Invalid schedule'):
            await conn._deploy_schedule_set(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': schedule}
            )

        account_stub.deployments_schedule_set.assert_not_awaited()
        preview = await conn._deploy_preview({}, {'schedule': schedule})
        assert preview['body']['valid'] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize('schedule', ['*/5 * * * *', '0 2 * * 1-5', '0 0 29 2 *', '@hourly', '@midnight'])
    async def test_schedule_set_takes_a_cron_the_scheduler_fires(self, account_stub, schedule):
        """Five fields that fire (a leap day included) and the presets are stored as written."""
        conn = _make_conn(_account_info())

        await conn._deploy_schedule_set(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'schedule': schedule}
        )

        assert account_stub.deployments_schedule_set.await_args.args[4] == schedule

    @pytest.mark.asyncio
    async def test_schedule_set_rejects_source_not_in_artifact(self, account_stub):
        # A schedule for a source the deployed artifact does not contain
        # would fail on every cron tick — refused at write time instead.
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='not a component'):
            await conn._deploy_schedule_set(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'ghost', 'schedule': '@hourly'}
            )
        account_stub.deployments_schedule_set.assert_not_awaited()
        # source_config shares the guard (same argument, same failure mode).
        with pytest.raises(ValueError, match='not a component'):
            await conn._deploy_source_config(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'ghost', 'traceLevel': 'none'}
            )
        account_stub.deployments_source_config_set.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_schedule_pause_resume_flip_the_flag(self, account_stub):
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_pause({}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1'})
        await conn._deploy_schedule_resume({}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1'})
        flags = [c.args[4] for c in account_stub.deployments_schedule_set_paused.await_args_list]
        assert flags == [True, False]
        # Both flips resync the scheduler and audit.
        assert conn._test_scheduler.sync.call_count == 2
        assert account_stub.audit.await_count == 2

    @pytest.mark.asyncio
    async def test_source_config_validates_and_routes(self, account_stub):
        conn = _make_conn(_account_info())
        # An unknown trace level is refused before anything persists.
        with pytest.raises(ValueError, match='traceLevel'):
            await conn._deploy_source_config(
                {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'traceLevel': 'loud'}
            )
        # Valid config routes with the exact (level, debugOut) pair.
        await conn._deploy_source_config(
            {},
            {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1', 'traceLevel': 'none', 'debugOut': True},
        )
        passed = account_stub.deployments_source_config_set.await_args.args
        assert passed[3] == 's1' and passed[4] == 'none' and passed[5] is True
        account_stub.audit.assert_awaited()

    @pytest.mark.asyncio
    async def test_schedule_pause_requires_source_and_control(self, account_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='sourceId'):
            await conn._deploy_schedule_pause({}, {'projectId': 'proj-1', 'teamId': '=team/team-1'})
        # No task.control on the team: uniform denial.
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        with pytest.raises(PermissionError):
            await conn._deploy_schedule_pause({}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1'})


# ============================================================================
# what takes a schedule — the source's kind
# ============================================================================

#: The services' declared ``sourceKind``, as the catalog serves them
SOURCE_KINDS = {
    'rocketride.webhook': 'request',
    'rocketride.chat': 'request',
    'rocketride.filesys': 'scan',
    'rocketride.telegram': 'listener',
}

#: A deployed version with one source of each kind, and a custom node the catalog does not know
KINDS_ARTIFACT = {
    'schema': 2,
    'project_id': 'proj-1',
    'components': [
        {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'name': 'Inbox hook'},
        {'id': 'files_1', 'provider': 'rocketride.filesys'},
        {'id': 'telegram_1', 'provider': 'rocketride.telegram'},
        {'id': 'custom_1', 'provider': 'rocketride.my_custom_source'},
    ],
}


@pytest.fixture
def kinds(monkeypatch, account_stub):
    """The deployed version holds one source of each kind; the catalog answers their declared kinds."""
    import ai.modules.task.services_catalog as services_catalog

    async def get_service(name, account_info=None):
        """The catalog entry of ``name``: its declared kind, or nothing for a provider it does not know."""
        # A provider the catalog does not know answers None
        return {'sourceKind': SOURCE_KINDS[name]} if name in SOURCE_KINDS else None

    account_stub.deployments_artifact.return_value = KINDS_ARTIFACT
    monkeypatch.setattr(services_catalog, 'get_service', get_service)
    return SOURCE_KINDS


def _schedule(source, schedule='0 2 * * *', **extra):
    """The schedule_set arguments for ``source`` on the team's deployment."""
    return {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': source, 'schedule': schedule, **extra}


class TestWhatTakesASchedule:
    @pytest.mark.asyncio
    async def test_a_request_source_takes_no_schedule_naming_it(self, account_stub, kinds):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError) as err:
            await conn._deploy_schedule_set({}, _schedule('webhook_1'))
        assert str(err.value) == (
            '"Inbox hook" is a request source: its callers start it, so it takes no schedule or run-now'
        )
        account_stub.deployments_schedule_set.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_scan_source_and_a_listener_with_a_window_take_one(self, account_stub, kinds):
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_set({}, _schedule('files_1'))
        await conn._deploy_schedule_set({}, _schedule('telegram_1', ttl=9 * 3600))
        sources = [call.args[3] for call in account_stub.deployments_schedule_set.await_args_list]
        assert sources == ['files_1', 'telegram_1']

    @pytest.mark.asyncio
    async def test_a_listener_without_a_window_is_refused(self, account_stub, kinds):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='"telegram_1" is a listener source: .*needs a run window'):
            await conn._deploy_schedule_set({}, _schedule('telegram_1'))
        account_stub.deployments_schedule_set.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_provider_the_catalog_does_not_know_is_schedulable(self, account_stub, kinds):
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_set({}, _schedule('custom_1'))
        account_stub.deployments_schedule_set.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_clearing_and_pausing_a_request_sources_schedule_are_always_allowed(self, account_stub, kinds):
        # A stored schedule that no longer fits can always be removed or stopped
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_set({}, _schedule('webhook_1', schedule='manual'))
        assert account_stub.deployments_schedule_set.await_args.args[3:5] == ('webhook_1', None)
        # A listener's goes without the run window that setting one needs
        await conn._deploy_schedule_set({}, _schedule('telegram_1', schedule='manual'))
        assert account_stub.deployments_schedule_set.await_args.args[3:5] == ('telegram_1', None)
        await conn._deploy_schedule_pause(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'webhook_1'}
        )
        assert account_stub.deployments_schedule_set_paused.await_args.args[3:5] == ('webhook_1', True)

    @pytest.mark.asyncio
    async def test_run_now_is_refused_on_a_request_source_and_taken_by_a_listener(
        self, account_stub, kinds, monkeypatch
    ):
        conn = _make_conn(_account_info())
        dispatched = AsyncMock(return_value='=control/' + 'b' * 32)
        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatched)
        with pytest.raises(ValueError, match='is a request source'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 'webhook_1', 'teamId': '=team/team-1'})
        dispatched.assert_not_awaited()
        conn._test_scheduler.try_reserve_run.assert_not_called()

        # A listener's run-now runs until it is stopped: no window needed
        conn._server.control_by_key = MagicMock(
            return_value=SimpleNamespace(address='acme.proj-1.telegram_1', control_id='=control/' + 'b' * 32)
        )
        await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 'telegram_1', 'teamId': '=team/team-1'})
        dispatched.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_resume_meets_the_same_rule_as_a_set(self, account_stub, kinds):
        conn = _make_conn(_account_info())
        resume = {'projectId': 'proj-1', 'teamId': '=team/team-1'}

        # A request source's stored schedule stays paused
        with pytest.raises(ValueError, match='is a request source'):
            await conn._deploy_schedule_resume({}, {**resume, 'sourceId': 'webhook_1'})

        # A listener's resumes only with the window it was stored with
        account_stub.deployments_get.return_value = {
            **account_stub.deployments_get.return_value,
            'schedules': {'telegram_1': {'cron': '0 8 * * *', 'paused': True}},
        }
        with pytest.raises(ValueError, match='needs a run window'):
            await conn._deploy_schedule_resume({}, {**resume, 'sourceId': 'telegram_1'})
        account_stub.deployments_schedule_set_paused.assert_not_awaited()
        account_stub.deployments_get.return_value = {
            **account_stub.deployments_get.return_value,
            'schedules': {'telegram_1': {'cron': '0 8 * * *', 'paused': True, 'ttl': 9 * 3600}},
        }
        await conn._deploy_schedule_resume({}, {**resume, 'sourceId': 'telegram_1'})
        assert account_stub.deployments_schedule_set_paused.await_args.args[3:5] == ('telegram_1', False)

    @pytest.mark.asyncio
    async def test_the_source_is_judged_as_the_rail_serves_it_with_no_caller(self, account_stub, monkeypatch):
        """A scheduled or run-now run has no caller, and each firing is judged with none: a version only the
        caller's own rungs serve them decides nothing.
        """
        import ai.modules.task.services_catalog as services_catalog

        async def get_service(name, account_info=None):
            """The caller's own rung serves a version that reads by itself; the public binding's takes requests."""
            return {'sourceKind': 'scan' if account_info is not None else 'request'}

        account_stub.deployments_artifact.return_value = KINDS_ARTIFACT
        monkeypatch.setattr(services_catalog, 'get_service', get_service)
        conn = _make_conn(_account_info())
        target = {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'files_1'}

        with pytest.raises(ValueError, match='is a request source'):
            await conn._deploy_schedule_set({}, _schedule('files_1'))
        with pytest.raises(ValueError, match='is a request source'):
            await conn._deploy_schedule_resume({}, target)
        with pytest.raises(ValueError, match='is a request source'):
            await conn._deploy_run({}, target)
        account_stub.deployments_schedule_set.assert_not_awaited()
        account_stub.deployments_schedule_set_paused.assert_not_awaited()


class TestNoSourceTakesNoSchedule:
    """A component that is no source fired every minute, failed every time, and nothing said why when it was set."""

    @pytest.fixture
    def targets(self, monkeypatch, account_stub):
        """A deployed version with a scan source and the node that returns its text."""
        import ai.modules.task.services_catalog as services_catalog

        async def get_service(name, account_info=None):
            """A file scan and a target, each with what its service declares."""
            return {
                'rocketride.filesys': {'classType': ['source'], 'sourceKind': 'scan'},
                'rocketride.response_text': {'classType': ['target'], 'lanes': {'text': []}},
            }.get(name)

        account_stub.deployments_artifact.return_value = {
            'schema': 2,
            'project_id': 'proj-1',
            'components': [
                {'id': 'files_1', 'provider': 'rocketride.filesys'},
                {'id': 'response_1', 'provider': 'rocketride.response_text', 'name': 'Return text'},
            ],
        }
        monkeypatch.setattr(services_catalog, 'get_service', get_service)

    REFUSAL = '"Return text" is not a source: only a source takes a schedule or a run-now'

    @pytest.mark.asyncio
    async def test_a_set_a_resume_and_a_run_now_are_refused_and_nothing_is_stored_or_started(
        self, account_stub, targets, monkeypatch
    ):
        conn = _make_conn(_account_info())
        dispatched = AsyncMock()
        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatched)
        target = {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'response_1'}
        for call in (
            conn._deploy_schedule_set({}, _schedule('response_1')),
            conn._deploy_schedule_set({}, _schedule('response_1', ttl=3600)),
            conn._deploy_schedule_resume({}, target),
            conn._deploy_run({}, target),
        ):
            with pytest.raises(ValueError) as err:
                await call
            assert str(err.value) == self.REFUSAL
        account_stub.deployments_schedule_set.assert_not_awaited()
        account_stub.deployments_schedule_set_paused.assert_not_awaited()
        dispatched.assert_not_awaited()
        conn._test_scheduler.try_reserve_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_source_beside_it_takes_one(self, account_stub, targets):
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_set({}, _schedule('files_1'))
        assert account_stub.deployments_schedule_set.await_args.args[3] == 'files_1'

    @pytest.mark.asyncio
    async def test_a_stored_one_can_be_cleared_and_paused(self, account_stub, targets):
        conn = _make_conn(_account_info())
        await conn._deploy_schedule_set({}, _schedule('response_1', schedule='manual'))
        assert account_stub.deployments_schedule_set.await_args.args[3:5] == ('response_1', None)
        await conn._deploy_schedule_pause(
            {}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 'response_1'}
        )
        assert account_stub.deployments_schedule_set_paused.await_args.args[3:5] == ('response_1', True)


# ============================================================================
# delete — one version's storage goes, apps and pipes through the one door
# ============================================================================


class TestDelete:
    @pytest.mark.asyncio
    async def test_delete_routes_to_the_registry_name_and_audits(self, account_stub):
        account_stub.deployments_delete_version = AsyncMock(
            return_value={'projectId': 'acme.proj-1', 'version': 2, 'kind': 'pipe', 'sha256': 'abc', 'deleted': True}
        )
        conn = _make_conn(_account_info())
        result = await conn._deploy_delete({}, {'projectId': 'proj-1', 'version': 2})
        # The short id composes into the caller's namespace; an app id (already
        # dotted) passes through the same door.
        assert account_stub.deployments_delete_version.await_args.args[:3] == ('org-1', 'acme.proj-1', 2)
        assert account_stub.deployments_delete_version.await_args.args[3]['userId'] == 'user-1'
        assert result['body']['deleted'] is True and result['body']['orgId'] == 'org-1'
        audit = account_stub.audit.await_args
        assert audit.args[2] == 'deploy_delete'
        assert audit.kwargs['request_data'] == {'projectId': 'acme.proj-1', 'version': 2}
        # Registry rails re-fetch on the org-scoped deploy-changed signal.
        event = conn._server.broadcast_server_event.await_args.args
        body = next(a for a in event if isinstance(a, dict))['body']
        assert (body['projectId'], body['action']) == ('acme.proj-1', 'delete')

        await conn._deploy_delete({}, {'projectId': 'acme.brandy', 'version': 1})
        assert account_stub.deployments_delete_version.await_args.args[1] == 'acme.brandy'

    @pytest.mark.asyncio
    async def test_delete_refusals_pass_through_untouched(self, account_stub):
        # The account layer states the reason (pinned / in review / building);
        # the door neither swallows nor rewrites it, and audits nothing.
        account_stub.deployments_delete_version = AsyncMock(
            side_effect=ValueError('acme.proj-1 v2 is published to @Production; unpublish it first')
        )
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='published to @Production; unpublish it first'):
            await conn._deploy_delete({}, {'projectId': 'proj-1', 'version': 2})
        account_stub.audit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_delete_needs_the_deploy_permission(self, account_stub):
        account_stub.deployments_delete_version = AsyncMock(return_value={'version': 2, 'deleted': True})
        # task.control nowhere (the add gate): refused before the account layer.
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        with pytest.raises(PermissionError, match='task.control'):
            await conn._deploy_delete({}, {'projectId': 'proj-1', 'version': 2})
        account_stub.deployments_delete_version.assert_not_awaited()
        # An org admin holds every team permission (the account record lists
        # every org team; the resolver expands org.admin on each).
        admin = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': []}]))
        admin._account_info.organization['permissions'] = ['org.admin']
        await admin._deploy_delete({}, {'projectId': 'proj-1', 'version': 2})
        account_stub.deployments_delete_version.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delete_validates_its_arguments(self, account_stub):
        account_stub.deployments_delete_version = AsyncMock()
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='projectId'):
            await conn._deploy_delete({}, {'version': 2})
        for bad in (None, '2', 0, -1, 1.5, True):
            with pytest.raises(ValueError, match='positive integer'):
                await conn._deploy_delete({}, {'projectId': 'proj-1', 'version': bad})
        account_stub.deployments_delete_version.assert_not_awaited()


# ============================================================================
# preview — the single evaluator
# ============================================================================


class TestPreview:
    @pytest.mark.asyncio
    async def test_valid_cron_returns_occurrences(self, account_stub):
        conn = _make_conn(_account_info())
        resp = await conn._deploy_preview({}, {'schedule': '*/5 * * * *', 'count': 3})
        body = resp['body']
        assert body['valid'] is True
        assert len(body['next']) == 3
        # Monotonic future timestamps.
        assert body['next'][0] < body['next'][1] < body['next'][2]

    @pytest.mark.asyncio
    async def test_invalid_cron_reports_not_raises(self, account_stub):
        conn = _make_conn(_account_info())
        resp = await conn._deploy_preview({}, {'schedule': 'not a cron'})
        assert resp['body']['valid'] is False
        assert resp['body']['error']

    @pytest.mark.asyncio
    async def test_manual_is_valid_with_no_occurrences(self, account_stub):
        conn = _make_conn(_account_info())
        resp = await conn._deploy_preview({}, {'schedule': 'manual'})
        assert resp['body'] == {'valid': True, 'next': []}

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad_count', [True, False, 0, -1, '3'])
    async def test_preview_rejects_non_positive_int_and_bool_count(self, account_stub, bad_count):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='count must be a positive integer'):
            await conn._deploy_preview({}, {'schedule': '*/5 * * * *', 'count': bad_count})

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad_ttl', [True, False, 0, -5, '60', 1.5])
    async def test_schedule_set_rejects_bool_and_non_positive_int_ttl(self, account_stub, bad_ttl):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='ttl must be a positive integer'):
            await conn._deploy_schedule_set(
                {},
                {'projectId': 'proj-1', 'sourceId': 'fs_1', 'teamId': '@me', 'schedule': '0 9 * * *', 'ttl': bad_ttl},
            )
        account_stub.deployments_schedule_set.assert_not_awaited()


# ============================================================================
# interfaces — the publication that answers an address, by classType (plan 3.6)
# ============================================================================


def _pin(rung='team', team_id='=team/team-1', version=2, org='org-1', project='docBrain'):
    """One serving pin of docBrain."""
    from ai.account.pipe_deploy import Pin

    return Pin(rung=rung, deployment=DeploymentRef(org, team_id, project), version=version)


def _control(rung='dev', owner_id='user-1', address='acme.docBrain.chat', version=None):
    """A registered control holding the spec it submitted, and the nodes it resolved at its start (none on the rail).

    ``version`` is the publication version it serves; None for a pipeline its caller sent.
    """
    return SimpleNamespace(
        rung=rung,
        owner_id=owner_id,
        address=address,
        pipeline=ARTIFACT,
        nodes={},
        platform_nodes={},
        by_reference=None,
        run_kind='dev',
        version=version,
    )


def _answers(conn, *candidates, address='acme.docBrain'):
    """THE decision stub: ``resolve_target`` in read mode answers the first of ``candidates``.

    A pin answers with the artifact the decision read (``ARTIFACT``), as the
    resolver's read does.
    """
    from ai.account.pipe_deploy import Pin
    from ai.modules.task.address import parse_target
    from ai.modules.task.task_server import Resolution
    from ai.modules.task.types import TaskError

    if not candidates:
        refusal = TaskError(TaskError.NOT_REGISTERED, 'nothing answers', rungsTried=['@spec'])
        conn._server.resolve_target = AsyncMock(side_effect=refusal)
        return conn._server.resolve_target
    first = candidates[0]
    pin = first if isinstance(first, Pin) else None
    control = None if pin is not None else first
    resolution = Resolution(parse_target(address), control, pin, False, ARTIFACT if pin is not None else None)
    conn._server.resolve_target = AsyncMock(return_value=resolution)
    return conn._server.resolve_target


CATALOG = {
    'rocketride.chat': {
        'title': 'Chat',
        'classType': ['source', 'chat'],
        'sourceKind': 'request',
        'lanes': {'_source': ['questions']},
    },
    'rocketride.db_postgres': {'classType': ['database', 'tool']},
}

#: What the chat source of ARTIFACT is, under the address the request names.
CHAT_SOURCE = {
    'nodeId': 'chat',
    'name': 'chat',
    'title': 'Chat',
    'kind': 'request',
    'entry': 'data',
    'lanes': ['questions'],
}

ARTIFACT = {
    'schema': 2,
    'project_id': 'docBrain',
    'source': 'chat',
    'components': [
        {'id': 'chat', 'provider': 'rocketride.chat', 'config': {'mode': 'Source'}},
        {'id': 'db_main', 'provider': 'rocketride.db_postgres', 'name': 'Ops DB'},
    ],
}


@pytest.fixture
def interfaces_stub(monkeypatch, account_stub):
    """The artifact above behind the registry, the catalog above behind the lookup, and no node on the rail."""
    import ai.modules.task.node_store as node_store
    import ai.modules.task.services_catalog as services_catalog

    account_stub.deployments_artifact = AsyncMock(return_value=ARTIFACT)

    async def entry_in(name, nodes):
        return CATALOG.get(name)

    monkeypatch.setattr(services_catalog, 'entry_in', entry_in)
    monkeypatch.setattr(node_store, 'resolve', AsyncMock(return_value={}))


def _data_account():
    """A member with task.data on team-1 — what a data request on the team's publication needs."""
    return _account_info(
        teams=[{'id': 'team-1', 'name': 'Development', 'permissions': ['task.control', 'task.monitor', 'task.data']}]
    )


class TestInterfaces:
    @pytest.mark.asyncio
    async def test_a_pin_answers_with_its_artifact_and_no_engine(self, account_stub, interfaces_stub):
        conn = _make_conn(_data_account())
        decide = _answers(conn, _pin())
        resp = await conn.on_rrext_deploy_pipe(
            {'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain.chat'}}
        )
        body = resp['body']
        # The one decision every name call makes, asked with the caller's account, nothing started
        args, kwargs = decide.await_args
        assert args[0] is conn._account_info and args[1] == 'acme.docBrain.chat' and args[2] == 'task.data'
        assert kwargs == {'mode': RESOLVE_READ}
        # The pinned artifact the decision read, for the whole pipe: no second
        # registry read (the resolver loads the pinned version: test_resolve_target)
        account_stub.deployments_artifact.assert_not_awaited()
        assert body['address'] == 'acme.docBrain'
        # The team as a deployment row names it, and as this reader reads it
        assert body['rung'] == 'team' and body['version'] == 2
        assert (body['teamId'], body['handle']) == ('=team/team-1', '@Development')
        assert body['interfaces'] == {
            'acme.docBrain.chat': {
                'source': [{'nodeId': 'chat', 'name': 'chat'}],
                'chat': [{'nodeId': 'chat', 'name': 'chat'}],
            },
            'acme.docBrain': {
                'database': [{'nodeId': 'db_main', 'name': 'Ops DB'}],
                'tool': [{'nodeId': 'db_main', 'name': 'Ops DB'}],
            },
        }
        # What each source is, from its service's declaration
        assert body['sources'] == {'acme.docBrain.chat': CHAT_SOURCE}
        # Nothing was started
        conn._test_scheduler.try_reserve_run.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_pins_team_is_named_as_it_was_when_the_answer_began(self, monkeypatch, interfaces_stub):
        """The handle is read before the nodes and the catalog are: a team renamed meanwhile keeps the name it had."""
        import ai.modules.task.node_store as node_store

        account = _data_account()

        async def resolve(*args, **kwargs):
            """The rename lands while the nodes are read."""
            account.organization['teams'][0]['name'] = 'Renamed'
            return {}

        monkeypatch.setattr(node_store, 'resolve', resolve)
        conn = _make_conn(account)
        _answers(conn, _pin())
        body = (
            await conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain.chat'}}
            )
        )['body']
        assert (body['teamId'], body['handle']) == ('=team/team-1', '@Development')

    @pytest.mark.asyncio
    async def test_a_rooted_address_rides_the_decision(self, interfaces_stub):
        conn = _make_conn(_data_account())
        decide = _answers(conn, _pin(), address='@Development/acme.docBrain')
        await conn.on_rrext_deploy_pipe(
            {'arguments': {'subcommand': 'interfaces', 'address': '@Development/acme.docBrain'}}
        )
        assert decide.await_args.args[1] == '@Development/acme.docBrain'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('typed', ['team-1', '@development', '@DEVELOPMENT', '=team/team-1', '@me', '@QA'])
    async def test_the_retired_team_option_is_refused(self, interfaces_stub, typed):
        # Every form the option ever took is refused before the decision: the
        # team rides the address as its root instead
        from ai.modules.task.types import TaskError

        conn = _make_conn(_data_account())
        decide = _answers(conn, _pin())
        with pytest.raises(TaskError) as excinfo:
            await conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain', 'team': typed}}
            )
        assert excinfo.value.field == 'team' and 'rooted address' in str(excinfo.value)
        decide.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_callers_control_answers_with_the_spec_it_submitted(self, account_stub, interfaces_stub):
        conn = _make_conn(_account_info())
        _answers(conn, _control(), _pin())
        resp = await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        body = resp['body']
        # The first candidate is a control: its own spec, no registry read, no version
        account_stub.deployments_artifact.assert_not_awaited()
        assert body['rung'] == 'dev' and body['version'] is None and body['address'] == 'acme.docBrain'
        assert body['interfaces']['acme.docBrain']['database'] == [{'nodeId': 'db_main', 'name': 'Ops DB'}]
        assert body['sources'] == {'acme.docBrain.chat': CHAT_SOURCE}

    @pytest.mark.asyncio
    async def test_a_team_control_first_in_the_order_reports_its_team(self, interfaces_stub):
        conn = _make_conn(_data_account())
        _answers(conn, _control(rung='team', owner_id='team-1', version=4))
        resp = await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        # A live control of the team's publication reports the version it serves
        assert resp['body']['rung'] == 'team' and resp['body']['version'] == 4
        assert (resp['body']['teamId'], resp['body']['handle']) == ('=team/team-1', '@Development')

    @pytest.mark.asyncio
    @pytest.mark.parametrize('answer', ['a published version', 'a live run'])
    @pytest.mark.parametrize(
        'teams, handle',
        [
            # The name this reader knows the team by; one the address grammar cannot carry, or none, is the id form
            ([{'id': 'team-1', 'name': 'Team One', 'permissions': ['task.data']}], '@Team One'),
            ([{'id': 'team-1', 'name': 'a/b', 'permissions': ['task.data']}], '=team/team-1'),
            ([{'id': 'team-1', 'permissions': ['task.data']}], '=team/team-1'),
        ],
    )
    async def test_the_handle_is_this_readers(self, interfaces_stub, answer, teams, handle):
        conn = _make_conn(_account_info(teams=teams))
        _answers(conn, _pin() if answer == 'a published version' else _control(rung='team', owner_id='team-1'))
        resp = await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        assert (resp['body']['teamId'], resp['body']['handle']) == ('=team/team-1', handle)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('rung, team_id', [('me', '=user/user-1'), ('org', '=org/org-1'), ('public', '@public')])
    async def test_no_other_place_names_a_team(self, interfaces_stub, rung, team_id):
        # A sent run is on ``me`` on this branch (the spec rung is retired), so the ``me`` case covers it
        for candidate in (_pin(rung=rung, team_id=team_id), _control(rung=rung)):
            conn = _make_conn(_data_account())
            _answers(conn, candidate)
            resp = await conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}}
            )
            assert 'teamId' not in resp['body'] and 'handle' not in resp['body']

    @pytest.mark.asyncio
    async def test_the_team_id_passed_back_names_the_same_deployment(self, account_stub, interfaces_stub):
        """It was the bare id, which every deployment command refuses."""
        conn = _make_conn(_data_account())
        _answers(conn, _pin())
        resp = await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        await conn._deploy_get({}, {'projectId': 'proj-1', 'teamId': resp['body']['teamId']})
        assert account_stub.deployments_get.await_args.args[:2] == ('org-1', '=team/team-1')

    @pytest.mark.asyncio
    async def test_no_candidate_is_not_registered(self, account_stub, interfaces_stub):
        from ai.modules.task.types import TaskError

        conn = _make_conn(_account_info())
        _answers(conn)
        with pytest.raises(TaskError) as excinfo:
            await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        assert excinfo.value.code == TaskError.NOT_REGISTERED
        account_stub.deployments_artifact.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_team_pin_needs_task_data_on_that_team(self, account_stub, interfaces_stub):
        conn = _make_conn(_account_info(teams=[{'id': 'team-1', 'name': 'D', 'permissions': ['task.monitor']}]))
        _answers(conn, _pin())
        with pytest.raises(PermissionError):
            await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain'}})
        account_stub.deployments_artifact.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_public_pin_answers_with_the_artifact_the_decision_read(self, account_stub, interfaces_stub):
        conn = _make_conn(_account_info())
        _answers(
            conn,
            _pin(rung='public', team_id='@public', org='org-9', project='docBrain', version=7),
            address='zeta.docBrain',
        )
        resp = await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces', 'address': 'zeta.docBrain'}})
        account_stub.deployments_artifact.assert_not_awaited()
        assert resp['body']['rung'] == 'public' and resp['body']['version'] == 7 and 'teamId' not in resp['body']
        assert 'zeta.docBrain.chat' in resp['body']['interfaces']

    @pytest.mark.asyncio
    async def test_address_is_required(self, interfaces_stub):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError):
            await conn.on_rrext_deploy_pipe({'arguments': {'subcommand': 'interfaces'}})


# ============================================================================
# The registry name: developerId.pipeId, composed at the door (plan 2.3, B37)
# ============================================================================


class TestRegistryId:
    """Clients send the short id; the door stores the pipe inside the caller's namespace."""

    def test_short_id_is_composed_from_the_callers_developer_id(self):
        conn = _make_conn(_account_info())
        assert conn._registry_id('proj-1') == 'acme.proj-1'

    def test_a_name_in_the_callers_namespace_passes_through(self):
        conn = _make_conn(_account_info())
        assert conn._registry_id('acme.proj-1') == 'acme.proj-1'

    def test_a_name_in_another_namespace_is_refused(self):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='outside your developer namespace'):
            conn._registry_id('other.proj-1')

    def test_a_dotted_short_id_is_refused_by_the_grammar(self):
        from ai.modules.task.types import TaskError

        conn = _make_conn(_account_info())
        with pytest.raises(ValueError):
            conn._registry_id('a.b.c')
        with pytest.raises(TaskError):
            conn._registry_id('bad id')

    def test_no_developer_id_is_refused_with_the_claim_message(self):
        info = _account_info()
        info.organization['developerId'] = None
        conn = _make_conn(info)
        with pytest.raises(ValueError, match='requires a registered developer id'):
            conn._registry_id('proj-1')

    def test_no_organization_is_the_membership_refusal(self):
        info = _account_info()
        info.organization = None
        conn = _make_conn(info)
        with pytest.raises(PermissionError, match='organisation membership'):
            conn._registry_id('proj-1')

    @pytest.mark.asyncio
    async def test_add_stores_the_registry_name_and_keeps_the_short_id_in_the_file(self, account_stub):
        conn = _make_conn(_account_info())
        pipeline = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'source': 'webhook_1', 'components': []}
        resp = await conn._deploy_add_pipe({}, {'pipeline': pipeline})
        args = account_stub.deployments_publish.await_args.args
        assert args[1] == 'acme.proj-1'
        assert args[2]['project_id'] == 'proj-1'
        assert resp['body']['fullName'] == 'acme.proj-1'


# ============================================================================
# R314: a session replaced while a deploy handler awaits
# ============================================================================


def _replace_session(conn) -> None:
    """What a second `auth` on the connection does: TaskConn._end_session bumps the epoch, on_auth installs the next identity."""
    conn._session_epoch += 1
    conn._account_info = _account_info(user_id='user-2', dev_team='team-9')


def _session_conn(account=None):
    """A deploy connection at session epoch 0."""
    conn = _make_conn(account or _account_info())
    conn._session_epoch = 0
    return conn


def _replacing(conn, value=None):
    """An awaited step that replaces the session, then answers ``value``."""

    async def step(*args, **kwargs):
        _replace_session(conn)
        return value

    return step


class TestSessionReplacedMidHandler:
    """Every mutating rail handler takes ONE snapshot (org, actor) before its first await and refuses once the
    session moved: nothing is written with the next session's actor, and no reply goes to it.
    """

    @pytest.mark.asyncio
    async def test_deploy_to_the_store_points_nothing_when_the_gate_awaits_a_replacement(self, account_stub):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        conn._require_store_publishable = _replacing(conn)
        with pytest.raises(SessionChanged, match='session changed'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '@public'})
        account_stub.deployments_deploy.assert_not_awaited()
        account_stub.audit.assert_not_awaited()
        conn.build_response.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('handler', 'args', 'guard', 'write'),
        [
            (
                '_deploy_schedule_set',
                {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1', 'schedule': '0 2 * * *'},
                '_require_source_in_artifact',
                'deployments_schedule_set',
            ),
            (
                '_deploy_schedule_resume',
                {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'},
                '_require_resumable',
                'deployments_schedule_set_paused',
            ),
            (
                '_deploy_source_config',
                {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1', 'traceLevel': 'full'},
                '_require_source_in_artifact',
                'deployments_source_config_set',
            ),
        ],
    )
    async def test_a_schedule_or_source_change_writes_nothing_when_its_check_awaits_a_replacement(
        self, account_stub, handler, args, guard, write
    ):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        setattr(conn, guard, _replacing(conn))
        with pytest.raises(SessionChanged, match='session changed'):
            await getattr(conn, handler)({}, args)
        getattr(account_stub, write).assert_not_awaited()
        account_stub.audit.assert_not_awaited()
        conn._test_scheduler.sync.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_run_now_starts_nothing_when_its_checks_await_a_replacement(self, account_stub, monkeypatch):
        from ai.modules.task.types import SessionChanged

        started = []

        async def dispatch(*args, **kwargs):
            started.append(kwargs)
            return '=control/c0ffee00c0ffee00c0ffee00c0ffee00'

        monkeypatch.setattr('ai.modules.task.task_server_facade.start_server_task_as_team', dispatch)
        conn = _session_conn()
        conn._require_source_in_artifact = _replacing(conn, {'state': 'enabled', 'version': 1, 'schedules': {}})
        with pytest.raises(SessionChanged, match='session changed'):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'sourceId': 's1', 'teamId': '=team/team-1'})
        assert started == []
        # The overlap reservation is released, as for any start that never completed
        conn._test_scheduler.release_run.assert_called_once()
        conn._test_scheduler.register_manual_run.assert_not_called()
        account_stub.audit.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('handler', 'args', 'write'),
        [
            ('_deploy_disable', {'projectId': 'proj-1', 'teamId': '=team/team-1'}, 'deployments_set_state'),
            ('_deploy_delete', {'projectId': 'proj-1', 'version': 2}, 'deployments_delete_version'),
        ],
    )
    async def test_a_write_awaiting_a_replacement_is_audited_for_who_made_it_and_answers_no_one(
        self, account_stub, handler, args, write
    ):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        setattr(account_stub, write, AsyncMock(side_effect=_replacing(conn, {'teamId': '=team/team-1', 'version': 2})))
        with pytest.raises(SessionChanged, match='session changed'):
            await getattr(conn, handler)({}, args)
        # The write was the snapshot's (its actor), and so is the audit row: never the next session's user
        assert getattr(account_stub, write).await_args.args[-1]['userId'] == 'user-1'
        assert account_stub.audit.await_args.args[0] == 'user-1'
        conn.build_response.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_org_wide_list_goes_to_no_one_when_its_query_awaits_a_replacement(self, account_stub):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        account_stub.deployments_list = AsyncMock(side_effect=_replacing(conn, [{'teamId': '@public'}]))
        with pytest.raises(SessionChanged, match='session changed'):
            await conn._deploy_list({}, {})
        conn.build_response.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_interface_map_goes_to_no_one_when_its_resolution_awaits_a_replacement(
        self, account_stub, interfaces_stub
    ):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn(_data_account())
        decide = _answers(conn, _pin())
        answered = decide.return_value
        conn._server.resolve_target = AsyncMock(side_effect=_replacing(conn, answered))
        with pytest.raises(SessionChanged, match='session changed'):
            await conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'interfaces', 'address': 'acme.docBrain.chat'}}
            )
        conn.build_response.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_content_write_failing_after_a_replacement_tells_the_next_session_only_that_it_changed(
        self, account_stub, monkeypatch
    ):
        """The write's error names the previous session's version and storage: the replacing session gets the
        session refusal instead, and the version is still marked failed by the session that stored it.
        """
        from ai.modules.task.commands import cmd_deploy
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()

        async def replaced_then_failed(*args, **kwargs):
            _replace_session(conn)
            raise RuntimeError('store down at /orgs/org-1/acme.proj-1/3')

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', replaced_then_failed)
        with pytest.raises(SessionChanged) as err:
            await conn.on_rrext_deploy({'arguments': {'subcommand': 'add', 'pipeline': PIPE}})
        assert 'store down' not in str(err.value) and 'version' not in str(err.value)
        assert err.value.__cause__ is None and err.value.__suppress_context__
        # The version was stored before the write failed: never "nothing was changed", never a plain resend
        assert 'nothing was changed' not in str(err.value)
        assert 'read the deployment to see what stands' in str(err.value)
        # The failed-state flip still ran, as the session that stored the version
        assert [(c.args[3], c.args[4]['userId']) for c in account_stub.set_artifact_state.await_args_list] == [
            ('failed', 'user-1')
        ]

    @pytest.mark.asyncio
    async def test_a_store_gate_refusing_after_a_replacement_tells_the_next_session_only_that_it_changed(
        self, account_stub, monkeypatch
    ):
        """The one-step deploy's store gate names the version's review state: after a replacement its refusal
        is the session refusal, and nothing is pointed.
        """
        from ai.modules.task.commands import cmd_deploy
        from ai.modules.task.types import SessionChanged

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(return_value=[]))
        account_stub.review_ladder = False
        conn = _session_conn()

        async def replaced_then_refused(*args, **kwargs):
            _replace_session(conn)
            raise ValueError("Version 3 of acme.proj-1 is not ready for the store (state 'private')")

        conn._require_store_publishable = replaced_then_refused
        with pytest.raises(SessionChanged) as err:
            await conn.on_rrext_deploy(
                {'arguments': {'subcommand': 'add', 'data': README_BUNDLE, 'deployTo': '@public'}}
            )
        assert 'Version 3' not in str(err.value)
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_handler_that_may_write_and_answers_after_a_replacement_never_says_to_send_it_again(
        self, account_stub
    ):
        """A writing subcommand's answer after another principal took the connection is refused, pointing at what
        stands: it may have written before it answered (an error it returned included), so a resend could write twice.
        A read's refusal still says to send it again.
        """
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()

        async def wrote_then_answered(request, args):
            _replace_session(conn)
            return {'ok': False, 'error': 'the audit write failed after the version was stored'}

        conn._deploy_subcommand_handlers['add'] = wrote_then_answered
        with pytest.raises(SessionChanged) as err:
            await conn.on_rrext_deploy({'arguments': {'subcommand': 'add', 'pipeline': PIPE}})
        assert 'read the deployment to see what stands' in str(err.value)
        assert 'send it again' not in str(err.value).replace('before sending it again', '')

        conn = _session_conn()
        conn._deploy_subcommand_handlers['versions'] = _replacing(conn, {'versions': []})
        with pytest.raises(SessionChanged, match='its answer was not sent: send it again'):
            await conn.on_rrext_deploy({'arguments': {'subcommand': 'versions', 'projectId': 'proj-1'}})

    @pytest.mark.asyncio
    async def test_a_failure_in_an_unchanged_session_is_still_its_own_error(self, account_stub, monkeypatch):
        """The dispatcher swaps nothing while the session is the one that asked: the detailed error stands."""
        from ai.modules.task.commands import cmd_deploy

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(side_effect=RuntimeError('store down')))
        conn = _session_conn()
        with pytest.raises(ValueError, match='store down'):
            await conn.on_rrext_deploy({'arguments': {'subcommand': 'add', 'pipeline': PIPE}})


def _refresh_session(conn) -> None:
    """A second `auth` that refreshes the same person's token: the epoch moves, the person and their rights do not."""
    conn._session_epoch += 1
    conn._account_info = _account_info()


class TestAnswersGoOnlyToTheSessionThatAsked:
    """R324: a rail read awaits the registry, then describes its rows with the connection's identity. Its answer
    goes back only while the same principal holds the connection (a refresh of the same person with the same
    rights does), and a refusal after a change was made says what stands instead of "send it again".
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ('door', 'subcommand', 'args', 'read'),
        [
            ('on_rrext_deploy', 'versions', {'projectId': 'proj-1'}, 'deployments_versions'),
            ('on_rrext_deploy', 'history', {'projectId': 'proj-1', 'teamId': '=team/team-1'}, 'deployments_history'),
            ('on_rrext_deploy_pipe', 'get', {'projectId': 'proj-1', 'teamId': '=team/team-1'}, 'deployments_get'),
        ],
    )
    async def test_a_read_answers_no_one_once_another_person_holds_the_connection(
        self, account_stub, door, subcommand, args, read
    ):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        answer = getattr(account_stub, read).return_value
        setattr(account_stub, read, _replacing(conn, answer))

        with pytest.raises(SessionChanged, match='its answer was not sent: send it again'):
            await getattr(conn, door)({'arguments': {'subcommand': subcommand, **args}})

    @pytest.mark.asyncio
    async def test_a_read_spanning_a_refresh_of_the_same_persons_session_is_answered(self, account_stub):
        conn = _session_conn()
        answer = account_stub.deployments_get.return_value

        async def refreshed(*args, **kwargs):
            _refresh_session(conn)
            return answer

        account_stub.deployments_get = refreshed
        result = await conn.on_rrext_deploy_pipe(
            {'arguments': {'subcommand': 'get', 'projectId': 'proj-1', 'teamId': '=team/team-1'}}
        )
        assert result['body']['projectId'] == 'proj-1'

    @pytest.mark.asyncio
    async def test_a_deploy_spanning_a_refresh_of_the_same_persons_session_is_made_and_answered(
        self, account_stub, monkeypatch
    ):
        """A refresh of the same person's token during the add is no change: the one-step deploy is made and answered."""
        from ai.modules.task.commands import cmd_deploy

        account_stub.review_ladder = False
        conn = _make_conn(_account_info())
        conn._session_epoch = 0

        async def written_then_refreshed(org_id, user_id, entry, bundle, store_block):
            _refresh_session(conn)
            return []

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', written_then_refreshed)
        await conn._deploy_add_pipe({}, {'data': README_BUNDLE, 'deployTo': '=team/team-1'})

        account_stub.deployments_deploy.assert_awaited_once()
        conn.build_response.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_failure_spanning_a_refresh_of_the_same_persons_session_is_still_its_own_error(
        self, account_stub, monkeypatch
    ):
        """The dispatcher swaps a failure for "the session changed" only when another principal holds the connection."""
        from ai.modules.task.commands import cmd_deploy

        conn = _session_conn()

        async def refreshed_then_failed(*args, **kwargs):
            _refresh_session(conn)
            raise RuntimeError('store down')

        monkeypatch.setattr(cmd_deploy, 'write_pipe_content', refreshed_then_failed)
        with pytest.raises(ValueError, match='store down'):
            await conn.on_rrext_deploy({'arguments': {'subcommand': 'add', 'pipeline': PIPE}})

    @pytest.mark.asyncio
    async def test_a_refresh_that_takes_a_teams_permission_away_is_a_change(self, account_stub):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        answer = account_stub.deployments_get.return_value

        async def demoted(*args, **kwargs):
            conn._session_epoch += 1
            conn._account_info = _account_info(teams=[{'id': 'team-1', 'name': 'Development', 'permissions': []}])
            return answer

        account_stub.deployments_get = demoted
        with pytest.raises(SessionChanged):
            await conn.on_rrext_deploy_pipe(
                {'arguments': {'subcommand': 'get', 'projectId': 'proj-1', 'teamId': '=team/team-1'}}
            )

    @pytest.mark.asyncio
    async def test_a_delete_made_before_the_session_changed_says_it_was_made(self, account_stub):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        account_stub.deployments_delete_version = _replacing(conn, {'deleted': True})
        with pytest.raises(SessionChanged) as refused:
            await conn._deploy_delete({}, {'projectId': 'proj-1', 'version': 2})
        assert 'after the change was made' in str(refused.value)
        assert 'send it again' not in str(refused.value)

    @pytest.mark.asyncio
    async def test_a_run_started_before_the_session_changed_says_it_is_the_previous_sessions(
        self, account_stub, monkeypatch
    ):
        from ai.modules.task.types import SessionChanged

        conn = _session_conn()
        conn._server.control_by_key = MagicMock(return_value=SimpleNamespace(control_id='c1', address='acme.proj-1'))
        monkeypatch.setattr(
            'ai.modules.task.task_server_facade.start_server_task_as_team', AsyncMock(return_value='key-1')
        )
        monkeypatch.setattr(pipe_mod, 'listing_of', AsyncMock(return_value=None))
        account_stub.deployments_mark_run = _replacing(conn)
        with pytest.raises(SessionChanged, match="it is the previous session's"):
            await conn._deploy_run({}, {'projectId': 'proj-1', 'teamId': '=team/team-1', 'sourceId': 's1'})


# ============================================================================
# The failure record (deployment_failures): who reads it, and what the trail shows of it
# ============================================================================


FAILURE = {
    'action': 'engine_failed',
    'teamId': '',
    'version': 3,
    'data': {
        'kind': 'failed_to_start',
        'sentence': 'The shared engine failed to start',
        'text': "Node 'llm_1' could not load",
    },
}


def _trail_with_failures(account_stub, versions=(3,)):
    """A history whose gate rows point team-1 at the project, and whose failure rows answer the failures query."""
    asked = []
    gate_rows = [_row(team_audience('team-1'))]

    async def history(org_id, project_id, team_id=None, list_args=None):
        args = dict(list_args or {})
        asked.append(args)
        filters = args.get('filters') or {}
        if filters.get('action') == 'engine_failed':
            wanted = filters.get('version')
            rows = [FAILURE] if 3 in (wanted if isinstance(wanted, list) else [wanted]) else []
        else:
            rows = [r for r in gate_rows if r.get('teamId') in (filters.get('teamId') or [r.get('teamId')])]
        return {'rows': rows, 'total': len(rows), 'page': 1, 'pageSize': 50}

    account_stub.deployments_history = AsyncMock(side_effect=history)
    account_stub.deployments_versions = AsyncMock(return_value=[{'version': v} for v in versions])
    return asked


class TestFailures:
    """The failures read: each version's rows for whoever may read its artifact."""

    @pytest.mark.asyncio
    async def test_a_monitor_of_the_pointers_team_reads_the_record_with_its_text(self, account_stub):
        asked = _trail_with_failures(account_stub)
        conn = _caller({'team-1': ['task.monitor']})

        result = await conn._deploy_failures({}, {'projectId': 'proj-1', 'version': 3})

        assert result['body']['rows'] == [FAILURE]
        assert asked[-1]['filters'] == {'action': 'engine_failed', 'version': [3]}

    @pytest.mark.asyncio
    async def test_a_member_without_the_grant_is_answered_as_for_a_missing_version(self, account_stub):
        asked = _trail_with_failures(account_stub)
        conn = _caller({'team-1': []})

        with pytest.raises(StorageError, match='acme.proj-1 v3: not in the registry'):
            await conn._deploy_failures({}, {'projectId': 'proj-1', 'version': 3})
        assert not [a for a in asked if (a.get('filters') or {}).get('action') == 'engine_failed']

    @pytest.mark.asyncio
    async def test_without_a_version_only_the_versions_the_caller_may_read_are_asked(self, account_stub, monkeypatch):
        asked = _trail_with_failures(account_stub, versions=(2, 3))
        conn = _caller({'team-1': ['task.monitor']})

        async def may_read(org_id, project_id, version):
            return version == 3

        monkeypatch.setattr(conn, '_may_read_artifact', may_read)

        result = await conn._deploy_failures({}, {'projectId': 'proj-1'})

        assert result['body']['rows'] == [FAILURE]
        assert asked[-1]['filters'] == {'action': 'engine_failed', 'version': [3]}

    @pytest.mark.asyncio
    async def test_a_caller_who_may_read_no_version_gets_an_empty_page(self, account_stub):
        asked = _trail_with_failures(account_stub)
        conn = _caller({'team-1': []})

        result = await conn._deploy_failures({}, {'projectId': 'proj-1'})

        assert (result['body']['rows'], result['body']['total']) == ([], 0)
        assert not [a for a in asked if (a.get('filters') or {}).get('action') == 'engine_failed']

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'paging, expected',
        [({'page': 2, 'page_size': 25}, (2, 25)), ({}, (1, 50))],
        ids=['asked', 'defaults'],
    )
    async def test_an_empty_failures_page_is_paged_like_any_list(self, account_stub, paging, expected):
        # Failing first: the empty answer was written by hand, page 1 always and a size of 0 when none was asked
        _trail_with_failures(account_stub)
        conn = _caller({'team-1': []})

        result = await conn._deploy_failures({}, {'projectId': 'proj-1', **paging})

        assert (result['body']['page'], result['body']['pageSize']) == expected
        assert (result['body']['rows'], result['body']['total']) == ([], 0)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'asked_version, sent, rows',
        [
            (2, [2], []),
            ([3, 9], [3], [FAILURE]),
            ([9], None, []),
            ('3', [3], [FAILURE]),
            # As every list reads a filter: an empty value is the filter off, and a number written 3.0 is 3
            ([], [2, 3], [FAILURE]),
            ('', [2, 3], [FAILURE]),
            ('3.0', [3], [FAILURE]),
        ],
        ids=[
            'one-readable',
            'list-narrowed',
            'none-readable',
            'sent-as-text',
            'empty-list-off',
            'empty-text-off',
            'as-a-number',
        ],
    )
    async def test_a_version_filter_narrows_the_readable_versions(self, account_stub, asked_version, sent, rows):
        # Failing first: the readable versions replaced the caller's own version filter, so asking for version 2 got
        # version 3's rows too. Now the filter is intersected with what the caller may read; nothing left is an empty
        # page, with no failures query at all
        asked = _trail_with_failures(account_stub, versions=(2, 3))
        conn = _caller({'team-1': ['task.monitor']})

        result = await conn._deploy_failures({}, {'projectId': 'proj-1', 'filters': {'version': asked_version}})

        failure_queries = [a for a in asked if (a.get('filters') or {}).get('action') == 'engine_failed']
        assert [a['filters']['version'] for a in failure_queries] == ([sent] if sent is not None else [])
        assert result['body']['rows'] == rows

    @pytest.mark.asyncio
    async def test_the_generic_trail_shows_a_failure_row_without_its_record(self, account_stub):
        account_stub.deployments_history = AsyncMock(
            return_value={'rows': [FAILURE, {'action': 'deploy', 'teamId': '', 'data': None}], 'total': 2}
        )
        conn = _caller({'team-1': []})

        result = await conn._deploy_history({}, {'projectId': 'proj-1'})

        failure, deploy = result['body']['rows']
        assert failure['action'] == 'engine_failed' and 'data' not in failure and failure['version'] == 3
        assert 'data' in deploy

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        'lever',
        [
            {'filters': {'action': ['engine_failed'], 'data': 'secret'}},
            {'filters': {'data': 'secret'}},
            {'sort': [{'field': 'data', 'dir': 'asc'}]},
            {'search': 'secret'},
        ],
        ids=['data-filter', 'data-filter-alone', 'data-sort', 'search'],
    )
    async def test_the_generic_trail_answers_the_same_whatever_a_failure_rows_record_holds(self, account_stub, lever):
        """
        Failing first (the data filter and the data sort): the file backend matched a filter or a sort on `data`
        before the trail took the failure record off, so a member who may not read the record learned from the
        rows, the total and the order whether it held what the member sent. Now the generic trail answers the same
        whatever the record holds. Search reads `action` and `teamId` only, so it already did: pinned here.
        """
        from ai.common.list_rows import paginate_rows

        def trail(texts):
            rows = [
                {'seq': 0, 'action': 'deploy', 'teamId': '', 'version': 3, 'data': None},
                *(
                    {
                        'seq': i + 1,
                        'action': 'engine_failed',
                        'teamId': '',
                        'version': 3,
                        'data': {**FAILURE['data'], 'text': text},
                    }
                    for i, text in enumerate(texts)
                ),
            ]

            async def history(org_id, project_id, team_id=None, list_args=None):
                # As the file backend lists it (DeploymentBackend.history)
                return paginate_rows(
                    rows,
                    list_args or {},
                    searchable_keys=('action', 'teamId'),
                    default_sort=('seq', 'desc'),
                    tiebreak_key='seq',
                )

            return AsyncMock(side_effect=history)

        conn = _caller({'team-1': []})
        answers = []
        # One record holds the text the member sends, then none does (and the two records' order by text flips)
        for texts in (['a secret', 'b other'], ['c plain', 'b other']):
            account_stub.deployments_history = trail(texts)
            body = (await conn._deploy_history({}, {'projectId': 'proj-1', **lever}))['body']
            answers.append(([row['seq'] for row in body['rows']], body['total']))

        assert answers[0] == answers[1]

    @pytest.mark.asyncio
    async def test_a_failure_rows_engine_actor_has_no_user_id_key_in_either_read(self, account_stub, monkeypatch):
        """
        Failing first: a failure row's actor is the engine, which has no user, and both reads answered its userId
        as null, which the clients' DeployActor (userId a string when present) does not allow. Now both leave the
        key out; the rest of the actor is unchanged.
        """
        monkeypatch.setitem(FAILURE, 'actor', {'userId': None, 'display': 'RocketRide'})
        # The failures read, for a monitor of the pointer's team
        _trail_with_failures(account_stub)
        failures = (await _caller({'team-1': ['task.monitor']})._deploy_failures({}, {'projectId': 'proj-1'}))['body']
        # The generic trail, for any member
        account_stub.deployments_history = AsyncMock(return_value={'rows': [FAILURE], 'total': 1})
        trail = (await _caller({'team-1': []})._deploy_history({}, {'projectId': 'proj-1'}))['body']

        assert failures['rows'] and trail['rows']
        for row in (*failures['rows'], *trail['rows']):
            assert row['actor'] == {'display': 'RocketRide'}

    def test_failures_is_a_read(self):
        from ai.modules.task.commands.cmd_deploy import _READ_SUBCOMMANDS

        assert 'failures' in _READ_SUBCOMMANDS


class TestBoolVersionRejected:
    """Boolean values must not pass isinstance(version, int) checks as version 1 or 0."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad_version', [True, False])
    async def test_deploy_rejects_bool_version(self, account_stub, bad_version):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='version is required and must be an integer'):
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'teamId': 'team-1', 'version': bad_version})
        account_stub.deployments_deploy.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad_version', [True, False])
    async def test_artifact_rejects_bool_version(self, account_stub, bad_version):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='version is required and must be an integer'):
            await conn._deploy_artifact({}, {'projectId': 'proj-1', 'version': bad_version})
        account_stub.deployments_artifact.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad_version', [True, False])
    async def test_failures_rejects_bool_version(self, account_stub, bad_version):
        conn = _make_conn(_account_info())
        with pytest.raises(ValueError, match='version must be an integer'):
            await conn._deploy_failures({}, {'projectId': 'proj-1', 'version': bad_version})
        account_stub.deployments_history.assert_not_awaited()
