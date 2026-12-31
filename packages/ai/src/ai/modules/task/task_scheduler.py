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

"""
TaskScheduler — background asyncio loop that fires TEAM deployments on schedule.

Teams-as-environments model: schedule entries are keyed
``(team_id, project_id, source_id)`` — the same project deployed by two teams
(Staging and Production) runs independently, and each SOURCE of a deployment
carries its own cron. On startup the scheduler reads every ENABLED deployment
from the account module (``deployments_iter_enabled`` — OSS files or SaaS DB,
this layer never knows) and builds an in-memory min-heap of next-run entries.

Dispatch is the TRUSTED path (``start_server_task_as_team``): no stored
credential — the run executes as its publication's row of the unattended rung
table (plan 8.3, ``unattended_attribution``): the publisher on ``@me``, the
team on ``@team``, the org on ``@org`` and ``@public``; who scheduled it lives
in the audit log only. At fire time the deployment is RE-READ so a
disable/remove/pointer-move or schedule pause between ticks always wins, a
version whose deploy failed never runs (the deployment is marked errored), and
the artifact is sha256-verified before it runs. Its source must still take a
schedule (``interfaces.schedule_refusal``: no request source, a listener only
with a run window, nothing that is no source); one that no longer does is
paused, the publication left serving.

Caller responsibilities:
  • Call scheduler.sync(org_id, deployment) after every mutation
    (deploy / enable / disable / remove / schedule_set / schedule_pause /
    schedule_resume).
  • Do NOT call start() more than once.
"""

import asyncio
import heapq
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from croniter import croniter
from rocketlib import debug, error, warning

from ai.account import account
from ai.account.deployment_backend import DeploymentMoved
from ai.account.pipe_deploy import incomplete_build_of, incomplete_build_refusal, listing_of, version_deploy_failed
from ai.constants import CONST_CUSTOM_NODE_RETRY_REASONS, CONST_CUSTOM_NODE_RETRY_SECONDS, CONST_SHUTDOWN_REASON
from . import deployment_failures, services_catalog
from .deploy_events import broadcast_deploy_changed
from .interfaces import schedule_refusal
from .task_control import DeploymentRef, unattended_attribution
from .task_server_facade import start_server_task_as_team
from .types import TaskError

if TYPE_CHECKING:
    from .task_server import TaskServer


# The audit identity used when the SCHEDULER itself mutates a deployment
# (e.g. marking it errored after a failed dispatch). No user id: it names a
# row of the users table on SaaS, and the scheduler has none.
_SCHEDULER_ACTOR = {'userId': None, 'display': 'Scheduler', 'email': ''}

# Placeholder token held in _active_tokens while a dispatch is starting up.
# It closes the guard gap between "tick decided to fire" and "dispatch
# returned a real token" — a tick due in that window must still skip.
_DISPATCHING = '__dispatching__'

# Consecutive-skip counts at which a wedged schedule (the overlap guard
# never clears because the previous run never completes, e.g. a
# non-terminating source) gets a visibility warning. Edit this tuple to
# change the cadence.
_SKIP_WARN_THRESHOLDS = (3, 10, 100)

# (team_id, project_id, source_id) — the schedule identity.
RunKey = Tuple[str, str, str]


@dataclass(order=True)
class ScheduledRun:
    """One (team, project, source) cron entry in the min-heap."""

    next_run: float
    key: RunKey = field(compare=False)
    org_id: str = field(compare=False)
    cron: str = field(compare=False)
    cancelled: bool = field(default=False, compare=False)
    # Another try of an occurrence that found no custom node slot or container (_try_again)
    retry: bool = field(default=False, compare=False)


class TaskScheduler:
    """Asyncio-native cron scheduler for team-scoped pipeline deployments."""

    def __init__(self, task_server: 'TaskServer') -> None:
        """Bind to the task server; state is built by start()/sync()."""
        self._server = task_server
        # min-heap ordered by ScheduledRun.next_run
        self._schedule: List[ScheduledRun] = []
        # key -> current valid entry; absence means unscheduled
        self._entries: Dict[RunKey, ScheduledRun] = {}
        # key -> token of the most-recently dispatched run (overlap guard)
        self._active_tokens: Dict[RunKey, str] = {}
        # key -> consecutive skip count (overlap guard visibility, issue #1838)
        self._skip_counts: Dict[RunKey, int] = {}
        self._scheduling: asyncio.Task | None = None
        self._inflight_starts: set[asyncio.Task] = set()

    # =========================================================================
    # PUBLIC — sync/start/shutdown
    # =========================================================================

    def sync(self, org_id: str, deployment: Dict[str, Any]) -> None:
        """Reconcile the heap with one team deployment's current state.

        Drops every entry for (team, project), then re-adds one entry per
        UNPAUSED schedule when the deployment is enabled — so a single call
        after any mutation (deploy, enable, disable, remove, schedule_set,
        schedule_pause/resume) makes the heap agree with the store.

        Args:
            org_id:     The deployment's organisation.
            deployment: The account-module deployment dict
                        (teamId, projectId, state, schedules{source: {...}}).
        """
        team_id = deployment.get('teamId', '')
        project_id = deployment.get('projectId', '')
        if not team_id or not project_id:
            return

        # Cancel every existing entry for this (team, project).
        for key in [k for k in self._entries if k[0] == team_id and k[1] == project_id]:
            self._entries.pop(key).cancelled = True

        self._debug_sync(team_id, project_id, deployment)

        if deployment.get('state') != 'enabled':
            # Disabled/errored/removed deployments also lose their overlap guards.
            for key in [k for k in self._active_tokens if k[0] == team_id and k[1] == project_id]:
                self._active_tokens.pop(key, None)
            for key in [k for k in self._skip_counts if k[0] == team_id and k[1] == project_id]:
                self._skip_counts.pop(key, None)
            return

        scheduled_keys = set()
        for source_id, sched in (deployment.get('schedules') or {}).items():
            cron = (sched or {}).get('cron')
            if not cron or sched.get('paused', False):
                continue
            try:
                next_run = croniter(cron, datetime.now()).get_next(datetime).timestamp()
            except Exception as e:
                error(f'[SCHEDULER] {team_id}/{project_id}/{source_id}: bad cron {cron!r}: {e}')
                continue
            entry = ScheduledRun(next_run=next_run, key=(team_id, project_id, source_id), org_id=org_id, cron=cron)
            self._entries[entry.key] = entry
            heapq.heappush(self._schedule, entry)
            scheduled_keys.add(entry.key)

        # A source that was removed, paused, or has a bad cron no longer has
        # a live entry - drop its skip count too, or a later resume would
        # continue a stale streak and could fire a false warning.
        for key in [k for k in self._skip_counts if k[0] == team_id and k[1] == project_id and k not in scheduled_keys]:
            self._skip_counts.pop(key, None)

    def is_run_active(self, team_id: str, project_id: str, source_id: str) -> bool:
        """True while a dispatched run of the source is starting or running.

        The manual run path (cmd_deploy) asks this BEFORE dispatching so a
        run-now can never overlap a scheduled run of the same source — both
        would share the team storage anchor.
        """
        return self._is_previous_run_active((team_id, project_id, source_id))

    def try_reserve_run(self, team_id: str, project_id: str, source_id: str) -> bool:
        """Atomically claim the overlap slot for a manual run; False if taken.

        The manual path used to check ``is_run_active`` and only register the
        token AFTER several awaits (artifact read, task start). Two concurrent
        run-now requests for one source both passed the check and both started,
        corrupting the shared team storage anchor. This does the check AND the
        reservation with NO await between (asyncio is single-threaded, so this
        is atomic), planting the same ``_DISPATCHING`` marker the cron tick
        uses. The caller MUST release_run() if the start then fails, and
        register_manual_run() overwrites the marker with the real token on
        success.
        """
        key = (team_id, project_id, source_id)
        if self._is_previous_run_active(key):
            return False
        self._active_tokens[key] = _DISPATCHING
        return True

    def release_run(self, team_id: str, project_id: str, source_id: str) -> None:
        """Drop a reservation planted by try_reserve_run when the start fails.

        Only clears the placeholder; a slot already overwritten with a real
        run token (register_manual_run) is left intact.
        """
        key = (team_id, project_id, source_id)
        if self._active_tokens.get(key) == _DISPATCHING:
            self._active_tokens.pop(key, None)

    def register_manual_run(self, team_id: str, project_id: str, source_id: str, token: str) -> None:
        """Record a manually-dispatched run under the overlap guard.

        Without this the next cron tick would not see the manual token and
        could dispatch a second concurrent run of the same source.
        """
        self._active_tokens[(team_id, project_id, source_id)] = token

    def start(self) -> None:
        """Start the scheduler in the background: load deployments, then run the loop."""
        self._scheduling = asyncio.create_task(self._main())

    async def _main(self) -> None:
        """Load all persisted deployments, then run the scheduling loop."""
        await self._load()
        await self._run()

    async def shutdown(self) -> None:
        """Cancel the scheduler loop (including any in-flight load), then drain in-flight dispatches."""
        if self._scheduling and not self._scheduling.done():
            self._scheduling.cancel()
            try:
                await self._scheduling
            except asyncio.CancelledError:
                pass
        self._scheduling = None

        if self._inflight_starts:
            await asyncio.gather(*self._inflight_starts, return_exceptions=True)

    # =========================================================================
    # STARTUP LOAD
    # =========================================================================

    async def _load(self) -> None:
        """Populate the schedule from every enabled deployment, all orgs."""
        try:
            count = 0
            async for dep in account.deployments_iter_enabled():
                try:
                    self.sync(dep['orgId'], dep)
                    count += 1
                except Exception as e:
                    error(f'[SCHEDULER] {dep.get("projectId")}: failed to schedule: {e}')
            debug(f'[SCHEDULER] loaded {count} active deployment(s), {len(self._entries)} schedule entrie(s)')
        except Exception as e:
            error(f'[SCHEDULER] startup scan failed: {e}')

        await self._warn_legacy_records()

    async def _warn_legacy_records(self) -> None:
        """One startup warning when pre-teams user-scoped deployments exist.

        The old model stored records at users/<uid>/deployments/ with a
        replayable user token. Those are NOT migrated (the credential model
        changed) — owners re-deploy. Capped scan so a large SaaS user tree
        cannot slow boot.
        """
        try:
            store = self._server.store._store
            users = await store.list_entries('users/', recursive=False, include_files=False)
            for user_prefix in users[:200]:
                legacy = await store.list_entries(
                    f'{user_prefix}deployments/', recursive=False, include_dirs=False, name_pattern='*.json'
                )
                if legacy:
                    warning(
                        '[SCHEDULER] legacy user-scoped deployment records found '
                        f'(e.g. under {user_prefix}deployments/). These are no longer '
                        'scheduled — re-deploy each pipeline to a team.'
                    )
                    return
        except Exception:
            # Purely informational — never let the warning path affect boot.
            pass

    # =========================================================================
    # LOOP
    # =========================================================================

    async def _run(self) -> None:
        """Fire due entries forever; sleep until the soonest one (max 60 s)."""
        while True:
            now = datetime.now().timestamp()

            while self._schedule:
                entry = self._schedule[0]  # peek

                if entry.cancelled:
                    heapq.heappop(self._schedule)
                    continue

                if entry.next_run > now:
                    break  # front entry not due yet

                heapq.heappop(self._schedule)

                try:
                    # Requeue the next occurrence first, so a dispatch failure
                    # can never silently stop the cadence.
                    next_run = croniter(entry.cron, datetime.now()).get_next(datetime).timestamp()
                    new_entry = ScheduledRun(next_run=next_run, key=entry.key, org_id=entry.org_id, cron=entry.cron)
                    self._entries[entry.key] = new_entry
                    heapq.heappush(self._schedule, new_entry)

                    # Skip if the previous run for this (team, project, source)
                    # is still active — schedules never overlap themselves.
                    if self._is_previous_run_active(entry.key):
                        self._debug_skip(entry.key)
                        self._note_skip(entry.key)
                        continue

                    # A tick is about to dispatch: only consecutive skips matter.
                    self._skip_counts.pop(entry.key, None)

                    # Mark the key in-flight BEFORE the dispatch task exists,
                    # so a tick due during startup sees the guard closed.
                    # _start_run replaces it with the real token (or clears
                    # it when the dispatch does not happen).
                    self._active_tokens[entry.key] = _DISPATCHING
                    task_start = asyncio.create_task(self._start_run(entry, new_entry))
                    self._inflight_starts.add(task_start)
                    task_start.add_done_callback(self._inflight_starts.discard)

                except Exception as e:
                    error(f'[SCHEDULER] {entry.key}: scheduling tick failed: {e}')

            # Sleep until the next scheduled run (max 60 s).
            if self._schedule:
                delay = max(1.0, self._schedule[0].next_run - datetime.now().timestamp())
                delay = min(delay, 60.0)
            else:
                delay = 60.0

            await asyncio.sleep(delay)

    # =========================================================================
    # DISPATCH
    # =========================================================================

    def _is_previous_run_active(self, key: RunKey) -> bool:
        """THE overlap guard: is the last run for ``key`` still going?

        True while a dispatch is in flight (the ``_DISPATCHING`` marker) or
        the dispatched task has not completed. One predicate shared by the
        tick loop and the manual run path, so the two can never disagree.
        """
        token = self._active_tokens.get(key)
        if not token:
            return False
        if token == _DISPATCHING:
            return True
        ctrl = self._server._task_control.get(token)
        return bool(ctrl and not ctrl.task.is_task_complete())

    def _note_skip(self, key: RunKey) -> None:
        """Count a consecutive overlap-guard skip and warn at thresholds.

        A source that never terminates leaves the guard closed forever, so
        the schedule stops firing while still reporting itself active. This
        only makes that visible in the logs — it never changes the guard's
        decision or the deployment's state.
        """
        count = self._skip_counts.get(key, 0) + 1
        self._skip_counts[key] = count
        if count in _SKIP_WARN_THRESHOLDS:
            warning(
                f'[SCHEDULER] {key}: {count} consecutive skips - the previous run has not '
                'completed, so this schedule is not firing'
            )

    async def _start_run(self, entry: ScheduledRun, following: Optional[ScheduledRun] = None) -> None:
        """
        Fire one (team, project, source) occurrence via trusted dispatch.

        Args:
            entry: The occurrence that is due.
            following: The occurrence queued after it (``_run``); read from the entries now when not given.
        """
        team_id, project_id, source_id = entry.key
        org_id = entry.org_id
        # Read before the first await: an entry that a sync queues during the dispatch is another one
        if following is None:
            following = self._entries.get(entry.key)

        try:
            # Re-read the deployment at fire time: a disable/remove/pointer-move
            # or schedule pause between ticks must always win over the in-memory
            # heap.
            state_epoch = time.monotonic()
            try:
                dep = await account.deployments_get(org_id, team_id, project_id)
            except Exception as e:
                error(f'[SCHEDULER] {entry.key}: failed to load deployment: {e}')
                return
            if dep is None or dep.get('state') != 'enabled':
                self.sync(org_id, dep or {'teamId': team_id, 'projectId': project_id, 'state': 'removed'})
                return
            sched = (dep.get('schedules') or {}).get(source_id)
            if not sched or sched.get('paused', False):
                self.sync(org_id, dep)
                return

            # A version whose deploy failed is served by no rung (the serving
            # gate, pipe_serving_block_of): its content never fully landed and
            # the state is terminal, so it is refused like an unusable artifact
            # and the deployment stops retrying. A registry read that fails is
            # transient: the next tick reads it again.
            try:
                entries = await account.deployments_versions(org_id, project_id)
            except Exception as e:
                error(f'[SCHEDULER] {entry.key}: failed to read the versions of {project_id}: {e}')
                return
            if version_deploy_failed(entries, dep['version']):
                error(f'[SCHEDULER] {entry.key}: version {dep["version"]} failed to deploy; marking errored')
                await self._record_refusal(
                    entry.key, org_id, dep, f'Version {dep["version"]} failed to deploy and is never run'
                )
                await self._mark_errored(org_id, team_id, project_id, dep.get('version'))
                return
            # Nor a seeded version whose files were not all stored, left on the rung from before the door
            # refused it: the firing is refused and recorded. Only a FAILED build marks the deployment
            # errored, so it stops retrying: no writer moves a failed build again (a repaired seed is a new
            # version, which the rung must be moved to), so the mark is never older than what it judged. A
            # build still 'seeding' may end 'ok' while this tick awaits, and the deployment be re-enabled
            # on the same version; an errored mark written after that would stop every schedule on a
            # complete version (the mark checks only the version). So that firing is only refused, and the
            # next tick reads the build again
            build = incomplete_build_of(entries, dep['version'])
            refusal = incomplete_build_refusal(project_id, dep['version'], build)
            if refusal:
                await self._record_refusal(entry.key, org_id, dep, refusal)
                if build != 'failed':
                    warning(f'[SCHEDULER] {entry.key}: {refusal}; not run this time')
                    return
                error(f'[SCHEDULER] {entry.key}: {refusal}; marking errored')
                await self._mark_errored(org_id, team_id, project_id, dep.get('version'))
                return

            # Load the pointed-at artifact — sha256-verified; a tampered or
            # missing artifact must never run.
            try:
                pipeline = await account.deployments_artifact(org_id, project_id, dep['version'])
            except Exception as e:
                error(f'[SCHEDULER] {entry.key}: artifact v{dep.get("version")} unusable: {e}; marking errored')
                await self._record_refusal(entry.key, org_id, dep, 'The version could not be loaded')
                await self._mark_errored(org_id, team_id, project_id, dep.get('version'))
                return

            # Per-source execution: a task IS project.source — the schedule's
            # source becomes the pipeline entry point for this run.
            pipeline = dict(pipeline)
            pipeline['source'] = source_id

            # The version the pointer names now may have changed the source:
            # a schedule it no longer takes (a request source, a listener's
            # with no run window, a component that is no source) is paused, and
            # the publication keeps serving
            # The source's node as the rail serves it with no caller (the run has none): the public binding
            refusal = await schedule_refusal(
                pipeline, source_id, services_catalog.lookup_for(None), window=sched.get('ttl')
            )
            if refusal:
                await self._record_refusal(entry.key, org_id, dep, refusal)
                await self._pause_unfit(org_id, entry.key, refusal)
                return

            # The run's row of the unattended rung table (plan 8.3): a personal
            # (@me) pointer's run is the publisher's, billed to the stamp
            # written at pointer time (fires only ever read it); a team
            # pointer's is the team's, with no user; an org or store
            # pointer's is the org's, with no user and no team. A missing @me
            # stamp (team deleted, pre-stamp record) is permission-shaped:
            # permanent until a human re-publishes, so mark errored, don't retry.
            try:
                attribution = unattended_attribution(
                    team_id, org_id=org_id, billing_stamp=str(dep.get('billingTeamId') or '')
                )
            except ValueError as e:
                error(f'[SCHEDULER] {entry.key}: {e}; marking errored')
                await self._record_refusal(entry.key, org_id, dep, str(e))
                await self._mark_errored(org_id, team_id, project_id, dep.get('version'))
                return

            try:
                ttl = sched.get('ttl')
                # The store listing of the version this run starts (plan 8.4):
                # the control's store gate holds for anyone who reaches it
                listing = await listing_of(account, org_id, project_id, dep['version'])
                control_id = await start_server_task_as_team(
                    self._server,
                    pipeline,
                    attribution=attribution,
                    deployment=DeploymentRef(org_id=org_id, team_id=team_id, project_id=project_id),
                    # A disable/remove between the state read above and the
                    # registration refuses the run instead of starting it
                    deployment_epoch=state_epoch,
                    trigger='schedule',
                    ttl=int(ttl) if isinstance(ttl, (int, float)) and ttl else None,
                    # Per-source execution settings ride the schedule record.
                    trace_level=sched.get('traceLevel') or 'full',
                    debug_out=bool(sched.get('debugOut')),
                    listing=listing,
                )
            except PermissionError as e:
                # Permission-shaped failures are permanent until a human acts —
                # mark errored instead of retrying every tick.
                error(f'[SCHEDULER] {entry.key}: dispatch denied: {e}; marking errored')
                await self._record_refusal(entry.key, org_id, dep, str(e))
                await self._mark_errored(org_id, team_id, project_id, dep.get('version'))
                return
            except TaskError as e:
                # One that may have run in part is not fired again: its next occurrence is the next run
                if getattr(e, 'reason', None) in CONST_CUSTOM_NODE_RETRY_REASONS and not getattr(
                    e, 'mayHaveRun', False
                ):
                    warning(f'[SCHEDULER] {entry.key}: no room to run it yet: {e}')
                    if not entry.retry:
                        await self._record_refusal(entry.key, org_id, dep, str(e))
                    self._try_again(entry, following)
                    return
                if e.code != TaskError.AUTH_REQUIRED:
                    await self._start_failed(entry.key, org_id, dep, e, str(e))
                    return
                # A run refused for credentials (the unattended run's own
                # connections) refuses the same way every tick until a person
                # adds or fixes a connection: this schedule is paused, with
                # the refusal's own sentence as the reason. The deployment
                # keeps serving: a caller's run reads the caller's connections
                await self._record_refusal(entry.key, org_id, dep, str(e))
                await self._pause_unfit(org_id, entry.key, str(e))
                return
            except Exception as e:
                # An exception no refusal names may carry the server's internals: the record says only that it failed
                await self._start_failed(entry.key, org_id, dep, e, 'The run could not be started')
                return

            self._active_tokens[entry.key] = control_id
            await account.deployments_mark_run(org_id, team_id, project_id, source_id)
            await self._notify_deploy_changed(org_id, team_id, project_id, 'run')
            self._debug_dispatch(entry.key, control_id, ttl)
        finally:
            # A dispatch that succeeded replaced the in-flight marker with
            # the real token above; every other exit clears the marker so
            # the guard reopens for the next tick.
            if self._active_tokens.get(entry.key) == _DISPATCHING:
                self._active_tokens.pop(entry.key, None)

    def _try_again(self, entry: ScheduledRun, following: Optional[ScheduledRun]) -> None:
        """
        Fire ``entry`` again in a minute, for a run the server had no room for; its next occurrence comes first.

        The try takes the place of the next occurrence in the heap, and firing it queues that occurrence again
        (``_run``), so a schedule never has two entries. One paused, removed, changed or queued anew by a sync
        meanwhile is left as it is.

        Args:
            entry: The occurrence that was refused.
            following: The occurrence that was queued after it when its dispatch began.
        """
        again = datetime.now().timestamp() + CONST_CUSTOM_NODE_RETRY_SECONDS
        if following is None or self._entries.get(entry.key) is not following or following.next_run <= again:
            return
        following.cancelled = True
        self._entries[entry.key] = replace(following, next_run=again, cancelled=False, retry=True)
        heapq.heappush(self._schedule, self._entries[entry.key])

    async def _start_failed(self, key: RunKey, org_id: str, dep: Dict[str, Any], exc: Exception, text: str) -> None:
        """
        Log a fire whose start failed, and record it for the publishing team.

        A start that the server's own stop refused or cut short is no refusal of the deployment: it is only logged.

        Args:
            key: The schedule's (team, project, source).
            org_id: The deployment's organisation.
            dep: The deployment record (its ``version``).
            exc: What the start raised, for the server's log.
            text: What the record says.
        """
        if isinstance(exc, TaskError) and getattr(exc, 'reason', None) == CONST_SHUTDOWN_REASON:
            warning(f'[SCHEDULER] {key}: the stop of the server met this fire: {exc}')
            return
        error(f'[SCHEDULER] {key}: dispatch failed: {exc}')
        await self._record_refusal(key, org_id, dep, text)

    async def _record_refusal(self, key: RunKey, org_id: str, dep: Dict[str, Any], text: str) -> None:
        """
        Write a refused schedule fire to the deployment's history, for the team that publishes it (deployment_failures).

        The text is the server's own refusal: a scheduled run has no outside caller, so nothing of anyone else's is in
        it. Best-effort, like ``mark_run``: a failed write is logged and the tick goes on.

        Args:
            key: The schedule's (team, project, source).
            org_id: The deployment's organisation.
            dep: The deployment record (its ``version``).
            text: What refused the run.
        """
        team_id, project_id, source_id = key
        await deployment_failures.record(
            account,
            org_id,
            project_id,
            dep.get('version'),
            deployment_failures.KIND_SCHEDULE_REFUSED,
            deployment_failures.SCHEDULE_REFUSED_SENTENCE,
            text=deployment_failures.clip_text(text),
            source=source_id,
            audience=team_id,
        )

    async def _pause_unfit(self, org_id: str, key: RunKey, refusal: str) -> None:
        """Pause one schedule its source no longer takes, and say so.

        Only that schedule stops: the deployment stays enabled and keeps
        serving (``_mark_errored`` would take the whole deployment down). The
        refusal is logged, the paused flag persisted, the heap resynced and
        the deploy-changed event sent, so the deploy surfaces show it paused.

        Args:
            org_id: The deployment's organisation.
            key: The schedule's ``(team, project, source)``.
            refusal: Why its source takes no schedule (``schedule_refusal``).
        """
        team_id, project_id, source_id = key

        # Step 1: the reason, in the server log
        warning(f'[SCHEDULER] {key}: {refusal}; pausing the schedule')

        # Step 2: persisted, resynced and announced; a failure is logged and
        # the next tick meets the same rule
        try:
            dep = await account.deployments_schedule_set_paused(
                org_id, team_id, project_id, source_id, True, _SCHEDULER_ACTOR
            )
            self.sync(org_id, dep)
            await self._notify_deploy_changed(org_id, team_id, project_id, 'schedule_pause')
        except Exception as e:
            error(f'[SCHEDULER] {key}: failed to pause the schedule: {e}')

    async def _mark_errored(self, org_id: str, team_id: str, project_id: str, version: Any) -> None:
        """Flip a deployment to 'errored' and drop its schedule entries, while it still points at ``version``.

        Persisting the state lets the UI surface the failure; the sync stops
        the cron from re-attempting a doomed dispatch every tick until a
        human re-deploys or re-enables.

        ``version`` is the one this tick judged. A publish that moved the
        deployment to another version while the tick awaited is not this
        tick's to fail: the write is refused in the same update that would
        make it, the new version is left enabled, and the next tick judges it.
        """
        try:
            dep = await account.deployments_set_state(
                org_id, team_id, project_id, 'errored', _SCHEDULER_ACTOR, only_version=version
            )
        except DeploymentMoved as e:
            debug(f'[SCHEDULER] {team_id}/{project_id}: not marked errored: {e}')
            return
        except Exception as e:
            error(f'[SCHEDULER] {team_id}/{project_id}: failed to persist errored state: {e}')
            return
        try:
            self.sync(org_id, dep)
            await self._notify_deploy_changed(org_id, team_id, project_id, 'errored')
        except Exception as e:
            error(f'[SCHEDULER] {team_id}/{project_id}: failed to persist errored state: {e}')

    async def _notify_deploy_changed(self, org_id: str, team_id: str, project_id: str, action: str) -> None:
        """Push the org-scoped deployment-change invalidation event.

        Delegates to the ONE shared builder (``deploy_events``) — same
        contract as the DAP handlers' notifier (cmd_deploy): receivers
        re-fetch on receipt; the body is identity only. Best-effort — a
        failed broadcast never fails the scheduler's bookkeeping.
        """
        await broadcast_deploy_changed(self._server, org_id, team_id, project_id, action)

    # =========================================================================
    # LOGGING
    # =========================================================================

    def _debug_sync(self, team_id: str, project_id: str, deployment: Dict[str, Any]) -> None:
        """Log the deployment state a sync applies.

        Enabled: every schedule with its cron, run window and pause state.
        Otherwise: the runs whose overlap guard the sync is about to drop —
        they are not stopped and keep running.
        """
        state = deployment.get('state')
        if state == 'enabled':
            schedules = [
                f"{source_id} '{sched['cron']}' ttl={self._format_ttl(sched.get('ttl'))}"
                + (' (paused)' if sched.get('paused', False) else '')
                for source_id, sched in (deployment.get('schedules') or {}).items()
                if (sched or {}).get('cron')
            ]
            debug(
                f'[SCHEDULER] {team_id}/{project_id}: sync state=enabled, schedules: {", ".join(schedules) or "none"}'
            )
            return

        running = [
            f'"{self._server._task_control[token].id}"'
            for key, token in self._active_tokens.items()
            if key[0] == team_id
            and key[1] == project_id
            and token != _DISPATCHING
            and self._is_previous_run_active(key)
        ]
        suffix = f', still running: {", ".join(running)} (not stopped)' if running else ''
        debug(f'[SCHEDULER] {team_id}/{project_id}: sync state={state}{suffix}')

    def _debug_skip(self, key: RunKey) -> None:
        """Log a fire skipped by the overlap guard, naming the run that holds it.

        Runs are named by task id, never by token: a task token is a bearer
        credential for the task.
        """
        token = self._active_tokens.get(key)
        ctrl = self._server._task_control.get(token) if token and token != _DISPATCHING else None
        if ctrl and ctrl.task:
            start = ctrl.task.get_status().startTime
            running = f' (task "{ctrl.id}", running {int(time.time() - start) if start else 0}s)'
        else:
            running = ''
        debug(f'[SCHEDULER] {key}: previous run still active{running}, skipping')

    def _debug_dispatch(self, key: RunKey, control_id: str, ttl: Any) -> None:
        """Log a successful dispatch with the run window it was given."""
        ctrl = self._server._task_control.get(control_id)
        task = f'"{ctrl.id}"' if ctrl else 'started'
        debug(f'[SCHEDULER] {key}: dispatched -> task {task} (ttl: {self._format_ttl(ttl)})')

    @staticmethod
    def _format_ttl(ttl: Any) -> str:
        """Render a run window as '1500s', or 'none' when unset."""
        return f'{int(ttl)}s' if isinstance(ttl, (int, float)) and ttl else 'none'
