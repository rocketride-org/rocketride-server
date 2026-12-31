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

"""TaskScheduler unit tests — teams-as-environments scheduling.

Covers the heap/sync lifecycle keyed (team, project, source), the fire-time
re-read (store state always beats the in-memory heap), sha-verified artifact
dispatch through the trusted team path, per-source pipeline targeting, the
overlap guard, and errored-marking on permanent (permission-shaped) failures.

The account module and the dispatch facade are monkeypatched at the
scheduler's module scope — these are unit tests of scheduling behavior, not
of the backend (covered by test_deployment_backend) or dispatch (covered by
cmd/task tests).
"""

import asyncio
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.modules.task.task_scheduler as sched_mod
from ai.account.deployment_backend import _actor_record
from ai.modules.task.task_scheduler import TaskScheduler
from ai.modules.task.task_server import ControlRegistry
from ai.modules.task.types import TaskError
from tests.loop_sleep import break_after, patch_module_sleep


# ============================================================================
# Helpers
# ============================================================================


# The scheduler as the audit trail stores it: a name without a user id
_BY_SCHEDULER = {'userId': None, 'display': 'Scheduler', 'email': ''}


def _dep(
    *,
    team='=team/team-1',
    project='proj-1',
    state='enabled',
    version=1,
    schedules=None,
    updated_by=None,
):
    """An account-module deployment dict as deployments_get returns it."""
    return {
        'teamId': team,
        'projectId': project,
        'state': state,
        'version': version,
        'schedules': schedules if schedules is not None else {'src-1': {'cron': '* * * * *', 'paused': False}},
        'updatedBy': updated_by or {'userId': 'user-1', 'display': 'Rod', 'email': ''},
    }


@pytest.fixture
def scheduler():
    """A TaskScheduler over a stub server (no loop started)."""
    server = MagicMock()
    server._task_control = ControlRegistry()
    # broadcast_server_event is AWAITED by the deploy-change notifier; a
    # plain MagicMock attribute returns a non-awaitable, the await raises,
    # and the notifier's best-effort catch swallows it — the apaevt_deploy
    # contract would then have zero coverage here.
    server.broadcast_server_event = AsyncMock()
    return TaskScheduler(server)


@pytest.fixture
def account_stub(monkeypatch):
    """Replace the scheduler's account module with controllable stubs."""
    stub = SimpleNamespace(
        deployments_get=AsyncMock(return_value=_dep()),
        deployments_versions=AsyncMock(return_value=[]),
        deployments_artifact=AsyncMock(
            return_value={'schema': 2, 'project_id': 'proj-1', 'source': 'orig', 'components': []}
        ),
        deployments_set_state=AsyncMock(return_value=_dep(state='errored', schedules={})),
        deployments_mark_run=AsyncMock(),
        deployments_iter_enabled=MagicMock(),
    )
    monkeypatch.setattr(sched_mod, 'account', stub)
    return stub


@pytest.fixture
def dispatch(monkeypatch):
    """Replace the trusted dispatch with a capture mock."""
    mock = AsyncMock(return_value='tk_dispatched')
    monkeypatch.setattr(sched_mod, 'start_server_task_as_team', mock)
    return mock


# ============================================================================
# sync — heap reconciliation
# ============================================================================


class TestSync:
    def test_enabled_deployment_adds_one_entry_per_unpaused_schedule(self, scheduler):
        scheduler.sync(
            'org-1',
            _dep(
                schedules={
                    'src-a': {'cron': '* * * * *', 'paused': False},
                    'src-b': {'cron': '@hourly', 'paused': False},
                    'src-off': {'cron': '@hourly', 'paused': True},
                }
            ),
        )
        assert ('=team/team-1', 'proj-1', 'src-a') in scheduler._entries
        assert ('=team/team-1', 'proj-1', 'src-b') in scheduler._entries
        assert ('=team/team-1', 'proj-1', 'src-off') not in scheduler._entries

    def test_disabled_or_removed_drops_all_entries(self, scheduler):
        scheduler.sync('org-1', _dep())
        assert scheduler._entries
        scheduler.sync('org-1', _dep(state='disabled', schedules={}))
        assert not scheduler._entries

    def test_resync_replaces_prior_entries(self, scheduler):
        scheduler.sync('org-1', _dep())
        first = scheduler._entries[('=team/team-1', 'proj-1', 'src-1')]
        scheduler.sync('org-1', _dep(schedules={'src-1': {'cron': '@daily', 'paused': False}}))
        second = scheduler._entries[('=team/team-1', 'proj-1', 'src-1')]
        assert first.cancelled is True
        assert second.cron == '@daily'

    def test_same_project_two_teams_coexist(self, scheduler):
        scheduler.sync('org-1', _dep(team='=team/team-stag'))
        scheduler.sync('org-1', _dep(team='=team/team-prod'))
        assert ('=team/team-stag', 'proj-1', 'src-1') in scheduler._entries
        assert ('=team/team-prod', 'proj-1', 'src-1') in scheduler._entries

    def test_bad_cron_is_skipped_not_fatal(self, scheduler):
        scheduler.sync('org-1', _dep(schedules={'src-1': {'cron': 'not a cron', 'paused': False}}))
        assert not scheduler._entries


# ============================================================================
# _start_run — fire-time behavior
# ============================================================================


def _entry(scheduler, org='org-1', team='=team/team-1', project='proj-1', source='src-1'):
    """A due entry as the loop would pop it."""
    scheduler.sync(org, _dep(team=team, project=project, schedules={source: {'cron': '* * * * *', 'paused': False}}))
    return scheduler._entries[(team, project, source)]


class TestStartRun:
    @pytest.mark.asyncio
    async def test_happy_path_dispatches_as_team_with_source_override(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        await scheduler._start_run(entry)

        dispatch.assert_awaited_once()
        kwargs = dispatch.await_args.kwargs
        pipeline = dispatch.await_args.args[1]
        # Per-source execution: the schedule's source becomes the entry point.
        assert pipeline['source'] == 'src-1'
        # The unattended row of plan 8.3: the team owns and bills it, no user
        attribution = kwargs['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id) == ('team', 'team', 'team-1')
        assert (attribution.org_id, attribution.user_id, attribution.team_id) == ('org-1', '', 'team-1')
        assert kwargs['trigger'] == 'schedule'
        # No person's session rides it either: a credential refusal of a scheduled run is told to no one, so it
        # names no connection (test_credentials: a run through the trusted dispatch with no caller account)
        assert kwargs.get('caller_account') is None
        # Execution settings ride the dispatch; unset trace defaults to FULL.
        assert kwargs['trace_level'] == 'full'
        assert kwargs['debug_out'] is False
        # No actor rides the dispatch — the run is owned by the team alone;
        # who deployed lives in the deployment history, not on the run.
        assert 'actor' not in kwargs
        # Overlap guard armed + lastRunAt stamped.
        assert scheduler._active_tokens[entry.key] == 'tk_dispatched'
        account_stub.deployments_mark_run.assert_awaited_once()
        # The apaevt_deploy push replaces the deploy surfaces' polling — pin
        # the org-scoped envelope and the identity-only body.
        from rocketride import EVENT_TYPE

        scheduler._server.broadcast_server_event.assert_awaited_once_with(
            EVENT_TYPE.DEPLOY,
            {
                'event': 'apaevt_deploy',
                'body': {
                    'orgId': 'org-1',
                    'teamId': '=team/team-1',
                    'audience': '=team/team-1',
                    'projectId': 'proj-1',
                    'action': 'run',
                },
            },
            org_id='org-1',
        )

    @pytest.mark.asyncio
    async def test_fire_time_reread_beats_the_heap(self, scheduler, account_stub, dispatch):
        # Deployment was disabled between ticks: the heap says fire, the
        # store
        # says no — the store must win, and the stale entries must drop.
        entry = _entry(scheduler)
        account_stub.deployments_get.return_value = _dep(state='disabled', schedules={})
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        assert not scheduler._entries

    @pytest.mark.asyncio
    async def test_schedule_removed_between_ticks_skips(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        account_stub.deployments_get.return_value = _dep(schedules={})
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_schedule_paused_between_ticks_skips(self, scheduler, account_stub, dispatch):
        # The per-source pause must win at fire time even when the heap
        # entry predates it.
        entry = _entry(scheduler)
        account_stub.deployments_get.return_value = _dep(schedules={'src-1': {'cron': '* * * * *', 'paused': True}})
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unusable_artifact_marks_errored(self, scheduler, account_stub, dispatch):
        from ai.account.store import StorageError

        entry = _entry(scheduler)
        account_stub.deployments_artifact.side_effect = StorageError('sha256 mismatch')
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        account_stub.deployments_set_state.assert_awaited_once()
        assert account_stub.deployments_set_state.await_args.args[3] == 'errored'
        # The scheduler is no user: an id here breaks the write on SaaS, where it is a foreign key
        assert _actor_record(account_stub.deployments_set_state.await_args.args[4]) == _BY_SCHEDULER

    @pytest.mark.asyncio
    async def test_a_version_whose_deploy_failed_never_fires_and_marks_errored(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        # A version marked failed is served by no rung: its schedule is
        # refused like an unusable artifact's, recorded, and stops retrying
        recorded = AsyncMock(return_value=True)
        monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
        account_stub.deployments_versions.return_value = [{'version': 1, 'kind': 'pipe', 'state': 'failed'}]
        entry = _entry(scheduler)
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        account_stub.deployments_set_state.assert_awaited_once()
        assert account_stub.deployments_set_state.await_args.args[3] == 'errored'
        # The write names the version this tick judged, so a deployment moved meanwhile is left alone
        assert account_stub.deployments_set_state.await_args.kwargs == {'only_version': 1}
        recorded.assert_awaited_once()
        assert 'failed' in recorded.await_args.kwargs['text']

    @pytest.mark.asyncio
    async def test_a_deployment_left_on_a_failed_seed_never_fires_and_marks_errored(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        # A rung pointed at a seeded version whose files failed to store, before the door refused it:
        # no rung serves that version and no writer changes a failed build, so its schedule is refused
        # and stops retrying, as a failed version's
        recorded = AsyncMock(return_value=True)
        monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
        account_stub.deployments_versions.return_value = [
            {'version': 1, 'kind': 'pipe', 'state': 'ready', 'metadata': {'build': {'status': 'failed'}}}
        ]
        await scheduler._start_run(_entry(scheduler))
        dispatch.assert_not_awaited()
        account_stub.deployments_artifact.assert_not_awaited()
        assert account_stub.deployments_set_state.await_args.args[3] == 'errored'
        assert account_stub.deployments_set_state.await_args.kwargs == {'only_version': 1}
        assert "is not complete (build 'failed')" in recorded.await_args.kwargs['text']

    @pytest.mark.asyncio
    async def test_a_deployment_on_a_seed_still_running_is_refused_and_not_marked_errored(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        """Failing first: the tick that read 'seeding' marked the deployment errored, and that write landed even after
        the seed ended 'ok' and the deployment was re-enabled on the same version (the mark checks only the version),
        stopping every schedule on a complete version. Now that firing is only refused, and the next tick runs it.
        """
        recorded = AsyncMock(return_value=True)
        monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
        account_stub.deployments_versions.return_value = [
            {'version': 1, 'kind': 'pipe', 'state': 'ready', 'metadata': {'build': {'status': 'seeding'}}}
        ]
        entry = _entry(scheduler)
        # The tick loop marks the key in flight before it starts the run
        scheduler._active_tokens[entry.key] = sched_mod._DISPATCHING
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        account_stub.deployments_artifact.assert_not_awaited()
        account_stub.deployments_set_state.assert_not_awaited()
        assert "is not complete (build 'seeding')" in recorded.await_args.kwargs['text']
        # The schedule stays as it was, and the in-flight mark is gone, so the next tick may fire it
        assert scheduler._entries.get(entry.key) is entry
        assert entry.key not in scheduler._active_tokens

        # The seed ends 'ok': the next tick fires the same entry, with no re-sync and nothing cleared by hand
        account_stub.deployments_versions.return_value = [
            {'version': 1, 'kind': 'pipe', 'state': 'ready', 'metadata': {'build': {'status': 'ok'}}}
        ]
        scheduler._active_tokens[entry.key] = sched_mod._DISPATCHING
        await scheduler._start_run(entry)
        dispatch.assert_awaited_once()
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_complete_seed_or_an_upload_fires(self, scheduler, account_stub, dispatch):
        for version in (
            {'version': 1, 'kind': 'pipe', 'state': 'ready', 'metadata': {'build': {'status': 'ok'}}},
            {'version': 1, 'kind': 'pipe', 'state': 'ready'},
        ):
            account_stub.deployments_versions.return_value = [version]
            scheduler._active_tokens.clear()
            await scheduler._start_run(_entry(scheduler))
        assert dispatch.await_count == 2
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_deployment_moved_to_another_version_meanwhile_is_not_marked_errored(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        """Failing first: a publish that landed while the tick awaited had its healthy version marked errored."""
        from ai.account.deployment_backend import DeploymentMoved

        monkeypatch.setattr(sched_mod.deployment_failures, 'record', AsyncMock(return_value=True))
        account_stub.deployments_versions.return_value = [{'version': 1, 'kind': 'pipe', 'state': 'failed'}]
        account_stub.deployments_set_state.side_effect = DeploymentMoved('points at version 2')
        notified = AsyncMock()
        monkeypatch.setattr(scheduler, '_notify_deploy_changed', notified)
        entry = _entry(scheduler)
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        # Refused by the write itself: nobody is told the deployment errored
        notified.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_version_list_that_cannot_be_read_skips_the_tick_and_marks_nothing(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        # A failed registry read is transient: this tick starts nothing, records no refusal and leaves the
        # deployment enabled with its schedule on the heap, so the next tick reads the versions again
        recorded = AsyncMock(return_value=True)
        monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
        account_stub.deployments_versions.side_effect = RuntimeError('registry unavailable')
        entry = _entry(scheduler)

        await scheduler._start_run(entry)

        dispatch.assert_not_awaited()
        account_stub.deployments_artifact.assert_not_awaited()
        account_stub.deployments_set_state.assert_not_awaited()
        recorded.assert_not_awaited()
        assert entry.key in scheduler._entries

    @pytest.mark.asyncio
    async def test_a_version_in_another_state_fires(self, scheduler, account_stub, dispatch):
        # Only 'failed' refuses: a private or ready version is the team's to run
        for state in ('private', 'ready'):
            account_stub.deployments_versions.return_value = [{'version': 1, 'kind': 'pipe', 'state': state}]
            scheduler._active_tokens.clear()
            await scheduler._start_run(_entry(scheduler))
        assert dispatch.await_count == 2
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_permission_failure_marks_errored(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        dispatch.side_effect = PermissionError('denied')
        await scheduler._start_run(entry)
        account_stub.deployments_set_state.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_run_refused_for_credentials_pauses_its_schedule_and_the_deployment_keeps_serving(
        self, scheduler, account_stub, dispatch, monkeypatch
    ):
        # The unattended run's own connections refuse it the same way every tick, until a person
        # adds or fixes one: the schedule is paused with the refusal's sentence, never retried each tick,
        # and the deployment is not marked errored (a caller's run reads the caller's connections)
        from ai.modules.task.types import TaskError

        sentence = (
            'The pipeline needs a credential for "store_1" (qdrant: no Qdrant connection called "Docs" is '
            'available to you)'
        )
        account_stub.deployments_schedule_set_paused = AsyncMock(
            return_value=_dep(schedules={'src-1': {'cron': '* * * * *', 'paused': True}})
        )
        warned = []
        monkeypatch.setattr(sched_mod, 'warning', warned.append)
        entry = _entry(scheduler)
        dispatch.side_effect = TaskError(TaskError.AUTH_REQUIRED, sentence, missing=[])

        await scheduler._start_run(entry)

        paused = account_stub.deployments_schedule_set_paused.await_args.args
        assert paused[:5] == ('org-1', '=team/team-1', 'proj-1', 'src-1', True)
        account_stub.deployments_set_state.assert_not_awaited()
        # The reason the server logs is the refusal's own sentence (a run no person is told of: no connection id)
        assert len(warned) == 1 and sentence in warned[0] and 'pausing the schedule' in warned[0]
        # The resync took the paused schedule off the heap: no later tick dispatches it again
        assert ('=team/team-1', 'proj-1', 'src-1') not in scheduler._entries

    @pytest.mark.asyncio
    async def test_another_task_error_is_retried_not_paused(self, scheduler, account_stub, dispatch):
        from ai.modules.task.types import TaskError

        account_stub.deployments_schedule_set_paused = AsyncMock()
        entry = _entry(scheduler)
        dispatch.side_effect = TaskError(TaskError.ENGINE_START_FAILED, 'the engine did not start')

        await scheduler._start_run(entry)

        account_stub.deployments_schedule_set_paused.assert_not_awaited()
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transient_failure_does_not_mark_errored(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        dispatch.side_effect = RuntimeError('subprocess died')
        await scheduler._start_run(entry)
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_run_with_no_custom_node_slot_is_tried_again_in_a_minute(self, scheduler, account_stub, dispatch):
        scheduler.sync('org-1', _dep(schedules={'src-1': {'cron': '0 0 1 1 *', 'paused': False}}))
        entry = scheduler._entries[('=team/team-1', 'proj-1', 'src-1')]
        account_stub.deployments_get.return_value = _dep(schedules={'src-1': {'cron': '0 0 1 1 *', 'paused': False}})
        dispatch.side_effect = TaskError(TaskError.ENGINE_UNAVAILABLE, 'busy', reason='custom_node_slots')
        await scheduler._start_run(entry)
        again = scheduler._entries[entry.key]
        assert again.retry and 0 < again.next_run - datetime.now().timestamp() <= 60
        # It stands in for the next occurrence, which firing it queues again
        assert [e for e in scheduler._schedule if not e.cancelled] == [again]

    @pytest.mark.asyncio
    async def test_a_run_that_may_have_run_in_part_is_not_fired_again_before_its_next_occurrence(
        self, scheduler, account_stub, dispatch
    ):
        scheduler.sync('org-1', _dep(schedules={'src-1': {'cron': '0 0 1 1 *', 'paused': False}}))
        entry = scheduler._entries[('=team/team-1', 'proj-1', 'src-1')]
        account_stub.deployments_get.return_value = _dep(schedules={'src-1': {'cron': '0 0 1 1 *', 'paused': False}})
        dispatch.side_effect = TaskError(
            TaskError.ENGINE_UNAVAILABLE, 'in part', reason='custom_node_start_failed', mayHaveRun=True
        )
        await scheduler._start_run(entry)
        following = scheduler._entries[entry.key]
        assert not following.retry and following.next_run - datetime.now().timestamp() > 60
        assert [e for e in scheduler._schedule if not e.cancelled] == [following]

    @pytest.mark.asyncio
    async def test_a_schedule_queued_anew_during_a_refused_dispatch_keeps_its_next_occurrence(
        self, scheduler, account_stub, dispatch
    ):
        """A pause and resume while the run was refused queue another entry: the try does not take its place."""
        dep = _dep(schedules={'src-1': {'cron': '0 0 1 1 *', 'paused': False}})
        scheduler.sync('org-1', dep)
        entry = scheduler._entries[('=team/team-1', 'proj-1', 'src-1')]
        account_stub.deployments_get.return_value = dep

        async def refused(*args, **kwargs):
            scheduler.sync('org-1', dep)
            raise TaskError(TaskError.ENGINE_UNAVAILABLE, 'busy', reason='custom_node_slots')

        dispatch.side_effect = refused
        await scheduler._start_run(entry)

        fresh = scheduler._entries[entry.key]
        assert fresh is not entry and not fresh.retry and not fresh.cancelled
        assert [e for e in scheduler._schedule if not e.cancelled] == [fresh]

    @pytest.mark.asyncio
    async def test_deployment_gone_drops_entries(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        account_stub.deployments_get.return_value = None
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        assert not scheduler._entries

    @pytest.mark.asyncio
    async def test_a_store_schedule_fires_on_the_public_rung_owned_by_the_org(self, scheduler, account_stub, dispatch):
        # Plan 8.3: an unattended @public run is the org's: no user, no team,
        # whatever stamp the row carries; it sits on the public rung
        entry = _entry(scheduler, team='@public')
        account_stub.deployments_get.return_value = {**_dep(team='@public'), 'billingTeamId': 'team-dev'}
        await scheduler._start_run(entry)
        kwargs = dispatch.await_args.kwargs
        attribution = kwargs['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id) == ('public', 'org', 'org-1')
        assert (attribution.user_id, attribution.team_id, attribution.env_team) == ('', '', '')
        assert kwargs['deployment'].team_id == '@public'
        # An unstamped store row fires the same way: the store bills no team
        dispatch.reset_mock()
        account_stub.deployments_get.return_value = _dep(team='@public')
        await scheduler._start_run(entry)
        assert dispatch.await_args.kwargs['attribution'].team_id == ''
        account_stub.deployments_set_state.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_org_schedule_bills_the_org_alone(self, scheduler, account_stub, dispatch):
        # C.35: an @org schedule is the org's: owned and paid by it, no user, no team
        entry = _entry(scheduler, team='=org/org-1')
        account_stub.deployments_get.return_value = _dep(team='=org/org-1')
        await scheduler._start_run(entry)
        attribution = dispatch.await_args.kwargs['attribution']
        assert (attribution.rung, attribution.owner_kind, attribution.owner_id, attribution.org_id) == (
            'org',
            'org',
            'org-1',
            'org-1',
        )
        assert (attribution.user_id, attribution.team_id, attribution.env_team) == ('', '', '')

    @pytest.mark.asyncio
    async def test_an_unstamped_personal_row_is_errored(self, scheduler, account_stub, dispatch):
        # Billing never guesses: an @me pointer without its stamp is permanent until re-published
        entry = _entry(scheduler, team='=user/user-1')
        account_stub.deployments_get.return_value = _dep(team='=user/user-1')
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        account_stub.deployments_set_state.assert_awaited_once()
        assert account_stub.deployments_set_state.await_args.args[1:4] == ('=user/user-1', 'proj-1', 'errored')


# ============================================================================
# _start_run — a source that no longer takes its schedule
# ============================================================================


@pytest.fixture
def kinds(monkeypatch, account_stub):
    """The catalog's declared source kinds; the pause the scheduler persists answers the paused row."""

    async def get_service(name, account_info=None):
        """The entry of ``name``: its declared kind, or nothing for a provider the catalog does not know."""
        # The three kinds by provider; anything else is unknown
        kind = {'rocketride.webhook': 'request', 'rocketride.telegram': 'listener', 'rocketride.filesys': 'scan'}.get(
            name
        )
        return {'sourceKind': kind} if kind else None

    monkeypatch.setattr(sched_mod.services_catalog, 'get_service', get_service)
    account_stub.deployments_schedule_set_paused = AsyncMock(
        return_value=_dep(schedules={'src-1': {'cron': '* * * * *', 'paused': True}})
    )
    return account_stub


def _artifact(provider):
    """The version the pointer names now: its ``src-1`` component of ``provider``."""
    return {'schema': 2, 'project_id': 'proj-1', 'components': [{'id': 'src-1', 'provider': provider}]}


class TestUnfitSchedule:
    @pytest.mark.asyncio
    async def test_a_pointer_moved_to_a_version_whose_source_takes_requests_pauses_the_schedule(
        self, scheduler, account_stub, dispatch, kinds
    ):
        # The schedule was set on a scan source; the version deployed since
        # made src-1 a webhook, which has nothing to do at fire time
        entry = _entry(scheduler)
        account_stub.deployments_artifact.return_value = _artifact('rocketride.webhook')
        await scheduler._start_run(entry)

        # Nothing ran; the one schedule is paused, the deployment is not errored
        dispatch.assert_not_awaited()
        paused = account_stub.deployments_schedule_set_paused.await_args.args
        assert paused[:5] == ('org-1', '=team/team-1', 'proj-1', 'src-1', True)
        assert _actor_record(paused[5]) == _BY_SCHEDULER
        account_stub.deployments_set_state.assert_not_awaited()

        # The heap holds no entry for it, the guard reopened, the surfaces told
        assert entry.key not in scheduler._entries and entry.key not in scheduler._active_tokens
        body = scheduler._server.broadcast_server_event.await_args.args[1]['body']
        assert body['action'] == 'schedule_pause'

    @pytest.mark.asyncio
    async def test_a_listener_schedule_fires_only_with_a_window(self, scheduler, account_stub, dispatch, kinds):
        entry = _entry(scheduler)
        account_stub.deployments_artifact.return_value = _artifact('rocketride.telegram')
        await scheduler._start_run(entry)
        dispatch.assert_not_awaited()
        account_stub.deployments_schedule_set_paused.assert_awaited_once()

        # With a run window it fires, and the window rides the dispatch
        account_stub.deployments_get.return_value = _dep(
            schedules={'src-1': {'cron': '* * * * *', 'paused': False, 'ttl': 3600}}
        )
        entry = _entry(scheduler)
        await scheduler._start_run(entry)
        assert dispatch.await_args.kwargs['ttl'] == 3600

    @pytest.mark.asyncio
    async def test_a_scan_source_and_an_unknown_provider_fire(self, scheduler, account_stub, dispatch, kinds):
        for provider in ('rocketride.filesys', 'rocketride.my_custom_source'):
            account_stub.deployments_artifact.return_value = _artifact(provider)
            await scheduler._start_run(_entry(scheduler))
        assert dispatch.await_count == 2
        account_stub.deployments_schedule_set_paused.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize('declared', [{'classType': ['target']}, {'classType': ['tool']}, {}])
    async def test_a_schedule_on_a_component_that_is_no_source_is_paused_and_says_why(
        self, scheduler, account_stub, dispatch, monkeypatch, declared
    ):
        """It failed at every firing, for good: nothing starts from a node that is no source."""
        monkeypatch.setattr(sched_mod.services_catalog, 'get_service', AsyncMock(return_value=declared))
        account_stub.deployments_schedule_set_paused = AsyncMock(
            return_value=_dep(schedules={'src-1': {'cron': '* * * * *', 'paused': True}})
        )
        account_stub.deployments_artifact.return_value = _artifact('rocketride.response_text')
        logged = MagicMock()
        monkeypatch.setattr(sched_mod, 'warning', logged)
        recorded = AsyncMock()
        monkeypatch.setattr(scheduler, '_record_refusal', recorded)

        entry = _entry(scheduler)
        await scheduler._start_run(entry)

        # Nothing ran, and that one schedule is paused; the deployment is not marked errored
        dispatch.assert_not_awaited()
        paused = account_stub.deployments_schedule_set_paused.await_args.args
        assert paused[:5] == ('org-1', '=team/team-1', 'proj-1', 'src-1', True)
        account_stub.deployments_set_state.assert_not_awaited()
        assert entry.key not in scheduler._entries
        # The reason is in the server log and in the deployment's failure list
        reason = '"src-1" is not a source: only a source takes a schedule or a run-now'
        assert reason in logged.call_args.args[0] and recorded.await_args.args[-1] == reason

    @pytest.mark.asyncio
    async def test_the_other_schedules_of_the_deployment_go_on(self, scheduler, account_stub, dispatch, monkeypatch):
        """One component of two is no source: its schedule stops, the other still fires."""
        kinds = {
            'rocketride.response_text': {'classType': ['target']},
            'rocketride.filesys': {'classType': ['source'], 'sourceKind': 'scan'},
        }

        async def get_service(name, account_info=None):
            """A target and a file scan."""
            return kinds.get(name)

        monkeypatch.setattr(sched_mod.services_catalog, 'get_service', get_service)
        every_minute = {'cron': '* * * * *', 'paused': False}
        both = _dep(schedules={'src-1': dict(every_minute), 'src-2': dict(every_minute)})
        account_stub.deployments_get.return_value = both
        account_stub.deployments_artifact.return_value = {
            'schema': 2,
            'project_id': 'proj-1',
            'components': [
                {'id': 'src-1', 'provider': 'rocketride.response_text'},
                {'id': 'src-2', 'provider': 'rocketride.filesys'},
            ],
        }
        left = _dep(schedules={'src-1': {**every_minute, 'paused': True}, 'src-2': dict(every_minute)})
        account_stub.deployments_schedule_set_paused = AsyncMock(return_value=left)
        scheduler.sync('org-1', both)
        entries = {key[2]: entry for key, entry in scheduler._entries.items()}

        await scheduler._start_run(entries['src-1'])
        assert [key[2] for key in scheduler._entries] == ['src-2']
        # Only the schedule that does not fit was paused
        assert [c.args[3] for c in account_stub.deployments_schedule_set_paused.await_args_list] == ['src-1']
        dispatch.assert_not_awaited()
        account_stub.deployments_get.return_value = left
        await scheduler._start_run(entries['src-2'])
        dispatch.assert_awaited_once()


# ============================================================================
# Overlap guard (loop-level state exercised directly)
# ============================================================================


class TestOverlapGuard:
    @pytest.mark.asyncio
    async def test_active_previous_run_is_detectable(self, scheduler, account_stub, dispatch):
        entry = _entry(scheduler)
        await scheduler._start_run(entry)

        # Simulate the previous task still running in the registry.
        running = MagicMock()
        running.task.is_task_complete.return_value = False
        scheduler._server._task_control['tk_dispatched'] = running

        # Assert the scheduler's OWN predicate — the exact guard the tick
        # loop and the manual run path evaluate.
        assert scheduler._is_previous_run_active(entry.key)

        # And it reopens once the task completes.
        running.task.is_task_complete.return_value = True
        assert not scheduler._is_previous_run_active(entry.key)

    @pytest.mark.asyncio
    async def test_inflight_dispatch_closes_the_guard(self, scheduler):
        # The tick loop marks the key BEFORE the dispatch task exists; the
        # guard must already be closed in that window.
        key = ('=team/team-1', 'proj-1', 'src-1')
        scheduler._active_tokens[key] = sched_mod._DISPATCHING
        assert scheduler._is_previous_run_active(key)

    def test_manual_run_registers_under_the_guard(self, scheduler):
        # A registered manual token with a live control entry closes the
        # guard for the next cron tick.
        running = MagicMock()
        running.task.is_task_complete.return_value = False
        scheduler._server._task_control['tk_manual'] = running
        scheduler.register_manual_run('=team/team-1', 'proj-1', 'src-1', 'tk_manual')
        assert scheduler.is_run_active('=team/team-1', 'proj-1', 'src-1')


# ============================================================================
# Skip visibility (issue #1838) — a non-terminating source closes the
# overlap guard forever, so the schedule stops firing while still reporting
# itself active. These pin the added consecutive-skip counter and its
# threshold warnings; the guard's own skip/dispatch decision is untouched
# and stays covered by TestOverlapGuard/TestStartRun above.
# ============================================================================


class TestSkipVisibility:
    KEY = ('=team/team-1', 'proj-1', 'src-1')

    def test_sync_drops_skip_counts_when_disabled(self, scheduler):
        """Disabling/removing a deployment drops its skip counts, not just its schedule entries."""
        scheduler.sync('org-1', _dep())
        scheduler._skip_counts[self.KEY] = 5

        scheduler.sync('org-1', _dep(state='disabled', schedules={}))

        assert self.KEY not in scheduler._skip_counts

    @pytest.mark.parametrize(
        'remaining_schedules',
        [
            pytest.param({'src-2': {'cron': '* * * * *', 'paused': False}}, id='removed'),
            pytest.param(
                {
                    'src-1': {'cron': '* * * * *', 'paused': True},
                    'src-2': {'cron': '* * * * *', 'paused': False},
                },
                id='paused',
            ),
        ],
    )
    def test_sync_prunes_only_the_affected_sources_skip_count(self, scheduler, remaining_schedules):
        """Removing or pausing one source prunes only its own skip count - a sibling source stays untouched."""
        scheduler.sync(
            'org-1',
            _dep(
                schedules={
                    'src-1': {'cron': '* * * * *', 'paused': False},
                    'src-2': {'cron': '* * * * *', 'paused': False},
                }
            ),
        )
        key1 = ('=team/team-1', 'proj-1', 'src-1')
        key2 = ('=team/team-1', 'proj-1', 'src-2')
        scheduler._skip_counts[key1] = 5
        scheduler._skip_counts[key2] = 7

        scheduler.sync('org-1', _dep(schedules=remaining_schedules))

        assert key1 not in scheduler._skip_counts
        assert scheduler._skip_counts[key2] == 7  # the blanket-wipe failure mode this guards against

    @pytest.mark.parametrize('threshold', sched_mod._SKIP_WARN_THRESHOLDS)
    def test_warns_at_threshold_not_before(self, scheduler, monkeypatch, threshold):
        """A warning fires exactly at each configured threshold, never before it."""
        warn = MagicMock()
        monkeypatch.setattr(sched_mod, 'warning', warn)

        # Seed one skip short of the threshold directly, rather than looping
        # _note_skip from zero - a loop would cross any SMALLER threshold on
        # the way (e.g. 3, on the way to 10), firing a warning that has
        # nothing to do with the one under test here.
        scheduler._skip_counts[self.KEY] = threshold - 2

        scheduler._note_skip(self.KEY)  # count == threshold - 1
        warn.assert_not_called()

        scheduler._note_skip(self.KEY)  # count == threshold
        warn.assert_called_once()
        message = warn.call_args.args[0]
        assert 'src-1' in message
        assert str(threshold) in message

    def test_no_repeat_warning_between_thresholds(self, scheduler, monkeypatch):
        """No warning repeats on every skip between two thresholds."""
        warn = MagicMock()
        monkeypatch.setattr(sched_mod, 'warning', warn)

        for _ in range(9):  # consecutive skips 1-9; next threshold is 10
            scheduler._note_skip(self.KEY)
        assert warn.call_count == 1  # only the 3rd skip warned

    def test_dispatch_resets_the_counter(self, scheduler, monkeypatch):
        """Resetting the counter (as a dispatch does) breaks a skip streak."""
        warn = MagicMock()
        monkeypatch.setattr(sched_mod, 'warning', warn)

        scheduler._note_skip(self.KEY)
        scheduler._note_skip(self.KEY)
        # Mirrors the tick loop's reset line exactly: a tick that dispatches
        # clears the counter before the next skip streak can accumulate.
        scheduler._skip_counts.pop(self.KEY, None)

        scheduler._note_skip(self.KEY)
        scheduler._note_skip(self.KEY)
        warn.assert_not_called()  # only 2 consecutive skips since the reset

    @staticmethod
    async def _run_one_tick(scheduler, monkeypatch):
        """
        Drive _run() itself through exactly one batch of due entries, with
        no real waiting: _run()'s tick-processing is fully synchronous up to
        its trailing `await asyncio.sleep(delay)`, so patching that one call
        to raise immediately stops the loop right after the batch - no
        restructuring of _run(), no real elapsed time, nothing timing-
        dependent to flake.
        """
        # The scheduler's own wait, and nobody else's: installed on the scheduler module rather
        # than on asyncio itself, so a coroutine elsewhere in the loop cannot take the cancel.
        patch_module_sleep(monkeypatch, sched_mod, break_after(0, asyncio.CancelledError))
        with pytest.raises(asyncio.CancelledError):
            await scheduler._run()

    @pytest.mark.asyncio
    async def test_run_loop_increments_skip_count_on_skip(self, scheduler, account_stub, dispatch, monkeypatch):
        """
        Exercises the _note_skip call added inside _run() itself, not a
        reimplementation of it.
        """
        entry = _entry(scheduler)
        entry.next_run = time.time() - 1  # due now, no real wait

        running = MagicMock()
        running.task.is_task_complete.return_value = False
        scheduler._active_tokens[entry.key] = 'tk_running'
        scheduler._server._task_control['tk_running'] = running

        await self._run_one_tick(scheduler, monkeypatch)

        assert scheduler._skip_counts[entry.key] == 1
        # The count alone doesn't prove a skip caused it. dispatch not being
        # awaited plus _active_tokens left untouched (the dispatch branch's
        # own distinguishing side effect, `_active_tokens[key] = _DISPATCHING`)
        # together rule out the dispatch branch having run at all.
        dispatch.assert_not_awaited()
        assert scheduler._active_tokens[entry.key] == 'tk_running'

    @pytest.mark.asyncio
    async def test_run_loop_clears_skip_count_on_dispatch(self, scheduler, account_stub, dispatch, monkeypatch):
        """
        Exercises the reset pop added inside _run() itself, not a
        reimplementation of it.
        """
        entry = _entry(scheduler)
        entry.next_run = time.time() - 1  # due now, no real wait
        scheduler._skip_counts[entry.key] = 5  # a prior skip streak

        await self._run_one_tick(scheduler, monkeypatch)

        assert entry.key not in scheduler._skip_counts
        # Let the dispatch task this tick created finish before the test ends.
        await asyncio.gather(*scheduler._inflight_starts, return_exceptions=True)
        # The count being gone isn't enough on its own - a change that cleared
        # counters without dispatching would pass that alone. Pin that a
        # dispatch is what happened, not merely that the count is absent.
        dispatch.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_skip_and_dispatch_decisions_are_unchanged(self, scheduler, account_stub, dispatch):
        """
        The fix must be purely additive: the same ticks skip and the same
        ticks dispatch, with or without it. This drives the pre-existing
        tick-loop decision (_is_previous_run_active -> skip, else
        _start_run -> dispatch) over a short sequence and pins the exact
        outcome. It references no symbol this change added, so it must
        pass against unmodified source too — that is what proves additive.
        """
        entry = _entry(scheduler)
        decisions = []

        async def _tick():
            if scheduler._is_previous_run_active(entry.key):
                decisions.append('skip')
            else:
                await scheduler._start_run(entry)
                decisions.append('dispatch')

        await _tick()  # nothing active yet -> dispatch

        running = MagicMock()
        running.task.is_task_complete.return_value = False
        scheduler._server._task_control['tk_dispatched'] = running

        await _tick()  # previous run still going -> skip
        await _tick()  # still going -> skip

        running.task.is_task_complete.return_value = True

        await _tick()  # previous run finished -> guard reopens -> dispatch

        assert decisions == ['dispatch', 'skip', 'skip', 'dispatch']
        assert dispatch.await_count == 2


# ============================================================================
# The publishing team's failure record of a refused fire (deployment_failures)
# ============================================================================


def _refusal_cases():
    """Each refusal that was only a log line, with how to cause it and the text the record must carry."""
    from ai.account.store import StorageError
    from ai.modules.task.types import TaskError

    return [
        (
            'artifact',
            StorageError('C:/store/org-1/acme.proj-1/v3.json: sha256 mismatch'),
            'The version could not be loaded',
        ),
        ('dispatch', PermissionError('Permission task.control denied'), 'Permission task.control denied'),
        ('dispatch', TaskError(TaskError.ENGINE_START_FAILED, 'the engine did not start'), 'the engine did not start'),
        (
            'dispatch',
            TaskError(TaskError.AUTH_REQUIRED, 'no Qdrant connection chosen', missing=[]),
            'no Qdrant connection chosen',
        ),
        ('dispatch', RuntimeError('subprocess died at 0x7ff (internal)'), 'The run could not be started'),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize('where, raised, text', _refusal_cases())
async def test_a_refused_fire_is_recorded_for_the_team_that_publishes_it(
    scheduler, account_stub, dispatch, monkeypatch, where, raised, text
):
    """
    Each way a scheduled fire is refused writes one schedule_refused row: the refusal's own sentence, or a fixed one
    where the exception could carry the server's internals (a path, an address), with the source and the audience.
    """
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
    account_stub.deployments_schedule_set_paused = AsyncMock(return_value=_dep())
    if where == 'artifact':
        account_stub.deployments_artifact.side_effect = raised
    else:
        dispatch.side_effect = raised

    await scheduler._start_run(_entry(scheduler))

    recorded.assert_awaited_once()
    args, kwargs = recorded.await_args.args, recorded.await_args.kwargs
    assert args[1:5] == ('org-1', 'proj-1', _dep()['version'], 'schedule_refused')
    assert kwargs == {'text': text, 'source': 'src-1', 'audience': '=team/team-1'}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'raised, by_the_stop',
    [
        (TaskError.server_stopping(), True),
        (TaskError.server_stopping(may_have_run=True), True),
        (TaskError(TaskError.STOPPED, 'Engine exited with code 1'), False),
        (RuntimeError('image not found'), False),
        (TaskError(TaskError.ENGINE_UNAVAILABLE, 'the limit of active runs', reason='concurrency_limit'), False),
        (TaskError(TaskError.ENGINE_START_FAILED, 'the engine did not start'), False),
    ],
    ids=['by the stop', 'as it started', 'ended by itself', 'launch failed', 'over the limit', 'did not start'],
)
async def test_a_fire_the_servers_stop_ends_is_no_refusal(
    scheduler, account_stub, dispatch, monkeypatch, raised, by_the_stop
):
    """The team that publishes the deployment reads no failure for a run the server's own stop ended (#4532).

    A refusal the deployment would get at any time is recorded, the server's stop or not.
    """
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)
    dispatch.side_effect = raised
    scheduler._server.is_stopping = lambda: True

    await scheduler._start_run(_entry(scheduler))

    assert recorded.await_count == (0 if by_the_stop else 1)
    account_stub.deployments_mark_run.assert_not_awaited()
    assert scheduler._active_tokens == {}


@pytest.mark.asyncio
async def test_a_fire_that_starts_records_nothing(scheduler, account_stub, dispatch, monkeypatch):
    """A fire that dispatches is no failure."""
    recorded = AsyncMock(return_value=True)
    monkeypatch.setattr(sched_mod.deployment_failures, 'record', recorded)

    await scheduler._start_run(_entry(scheduler))

    dispatch.assert_awaited_once()
    recorded.assert_not_awaited()
