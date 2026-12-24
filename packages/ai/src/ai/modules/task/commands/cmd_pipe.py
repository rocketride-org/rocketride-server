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

# =============================================================================
# CMD PIPE — DAP router for the rrext_deploy_pipe command (pipe deploy control)
#
# rrext_deploy_pipe carries the PIPE-specific half of deployment, over the
# account module's deployments_* interface (OSS: files; SaaS: DB):
#
#   deploy        point an audience — a team, '@me' or the store '@public' — at a
#                 published version (promotion/rollback alike)
#   list/get      deployments (registry-joined)
#   enable/disable  the whole-deployment kill switch (disabled = NOTHING runs)
#   remove        SOFT remove (history and artifacts retained)
#   schedule_set  per-source cron on any deployment of the pipe (paused flag untouched)
#   schedule_pause/schedule_resume  pause ONE source's schedule (cron/ttl kept)
#   source_config one source's execution settings (trace level + debug output)
#   run           start one deployed source NOW (the smoke-test / run-now path)
#
# What takes a schedule is the source's kind (``interfaces.schedule_refusal``):
# a request source takes neither a schedule nor a run-now (its callers start
# it), a listener's schedule needs a run window, and a component that is no
# source takes neither; set, resume and run refuse what does not fit, while
# clear and pause are always allowed.
#   preview       THE single cron evaluator (validate + next-N occurrences)
#   interfaces    the callable nodes of the publication that answers an address
#                 for the caller, by classType — a pure read, no engine (plan 3.6)
#
# Scheduling and run dispatch are PIPE-only, which is why they live here and
# not on rrext_deploy (the generic rail door — add + rail reads). Uploading is
# rrext_deploy add; app publish control is rrext_deploy_app; the marketplace is
# rrext_app. The shared identity/permission/dispatch/broadcast helpers live on
# ``_DeployBase`` (cmd_deploy.py), which this mixin inherits.
#
# Permission model (checked HERE, at the command layer — the account module is
# mechanical). Reads follow the VISIBILITY model: an org admin sees anything
# deployed anywhere (any team, any user's personal space); a regular user
# sees their own personal space, the organization's store publications and
# the teams they are a MEMBER of. Mutations, runs, and scheduling need
# task.control on the TARGET team; '@me' needs none (your own space), and
# '@public' takes the app door's rule for the store (a developer
# organization, a name in its namespace) plus the store's review gate on
# deploy.
# =============================================================================

from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from croniter import croniter

from ai.account import account
from ai.account.app_deploy import _UPLOADING_VERSIONS, is_withdrawn_version, publish_block_of
from ai.account.audience import PUBLIC_AUDIENCE, org_audience, team_audience, user_audience
from ai.account.deployment_backend import DEFAULT_REVIEW_STATE
from ai.account.file_store import normalize_path, parse_scope, roots_problem
from ai.account.roots import KIND_TEAM
from ai.account.pipe_deploy import (
    incomplete_build_of,
    incomplete_build_refusal,
    listing_of,
    version_deploy_failed,
    version_readme_refusal,
)
from ai.common.dap import TransportBase
from ai.common.list_rows import paginate_rows

from .artifact_check import look_at_rung, require_not_overtaken, require_whole_artifact
from .cmd_deploy import _DEPLOY_DONE_SESSION_CHANGED, _RUN_SESSION_CHANGED, _DeployBase
from .. import connection_uses
from ..task_control import DeploymentRef, unattended_attribution
from ..types import session_standing


def _names_a_team(root_text: str) -> bool:
    """True when a declared root names a team by NAME (``@Development/kb``), not by id (``=team/<tid>/kb``)."""
    try:
        root = parse_scope(normalize_path(root_text))
    except (ValueError, PermissionError):
        # Not a valid root at all: the start refuses it with its own message
        return False
    return root.kind == KIND_TEAM and not root.by_id


if TYPE_CHECKING:
    from ..task_server import TaskServer


# Cron preset aliases accepted in addition to 5-field expressions.
_CRON_PRESETS = frozenset(
    {
        '@yearly',
        '@annually',
        '@monthly',
        '@weekly',
        '@daily',
        '@midnight',
        '@hourly',
    }
)

# How many upcoming occurrences preview returns by default (and at most).
_PREVIEW_DEFAULT = 5
_PREVIEW_MAX = 50


def _validate_schedule(schedule: str) -> None:
    """
    Raise ValueError unless ``schedule`` is one the scheduler can fire: 'manual', a preset, or a 5-field cron.

    The cron is read by the scheduler's own computation of its next firing
    (``croniter(...).get_next``, as ``task_scheduler`` makes it), so a schedule
    stored here is one that fires. Six or seven fields are croniter's seconds
    and year forms, not the five-field cron a schedule takes; fields that name
    no date (the 31st of February) parse but never fire.

    Args:
        schedule: The schedule as sent.

    Raises:
        ValueError: The schedule is none of these.
    """
    # 'manual' is no cron: it clears the schedule
    if schedule == 'manual':
        return
    # A preset is one word croniter reads; any other cron is exactly five fields
    fields = schedule.split() if isinstance(schedule, str) else []
    if schedule in _CRON_PRESETS or len(fields) == 5:
        try:
            # The next firing, as the scheduler computes it: a cron it cannot compute one for never fires
            croniter(schedule, datetime.now()).get_next(datetime)
            return
        except Exception:
            pass
    raise ValueError(
        f'Invalid schedule {schedule!r}. Expected "manual", a cron preset (@hourly etc.), or a 5-field cron expression.'
    )


def _pipeline_name(pipeline: Any) -> str:
    """
    A pipeline's display name: its own ``name``, trimmed, or '' when it has none.

    The interfaces body carries it so every front end names the agent the
    way the pipeline file does (as an app's manifest names the app), never
    by its id.

    Args:
        pipeline: The pipeline spec (a live control's, or a pinned artifact).

    Returns:
        The name, or ''.
    """
    name = pipeline.get('name') if isinstance(pipeline, dict) else None
    return name.strip() if isinstance(name, str) else ''


# =============================================================================
# PIPE DEPLOY COMMANDS MIXIN — rrext_deploy_pipe
# =============================================================================


class DeployPipeCommands(_DeployBase):
    """
    DAP router for the ``rrext_deploy_pipe`` command — PIPE-specific deploy
    control.

    Points a team at a published version and owns its lifecycle, scheduling,
    and run-now dispatch. Every handler resolves the caller's org, verifies the
    team permission the action needs, then calls the account module's virtual
    ``deployments_*`` interface. Inherits the shared identity/permission/
    dispatch/broadcast helpers from ``_DeployBase`` (cmd_deploy.py).
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the pipe-deploy subcommand handler lookup table."""
        # Only pipe-specific control lives here; the kind-agnostic rail door
        # (add + rail reads) is DeployCommands (cmd_deploy.py). All other state
        # lives on TaskConn via the other mixins.
        self._deploy_pipe_subcommand_handlers = {
            'deploy': self._deploy_deploy,
            'list': self._deploy_list,
            'get': self._deploy_get,
            'enable': self._deploy_enable,
            'disable': self._deploy_disable,
            'remove': self._deploy_remove,
            'schedule_set': self._deploy_schedule_set,
            'source_config': self._deploy_source_config,
            'schedule_pause': self._deploy_schedule_pause,
            'schedule_resume': self._deploy_schedule_resume,
            'preview': self._deploy_preview,
            'run': self._deploy_run,
            'interfaces': self._deploy_interfaces,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_deploy_pipe(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Handle DAP ``rrext_deploy_pipe`` — PIPE-specific deploy control.

        Subcommands: ``deploy`` (point a team at a version), ``list``/``get``,
        ``enable``/``disable``/``remove``, the scheduling verbs
        (``schedule_set``/``schedule_pause``/``schedule_resume``/
        ``source_config``), ``preview``, ``run`` and ``interfaces`` (the
        callable nodes of the publication that answers an address, plan 3.6).
        Scheduling and run dispatch are pipe-only, which is why they live here
        and not on ``rrext_deploy``.
        """
        return await self._dispatch_deploy(request, self._deploy_pipe_subcommand_handlers, 'Pipe deploy')

    # =========================================================================
    # SHARED GUARD
    # =========================================================================

    async def _require_source_in_artifact(
        self,
        org_id: str,
        team_id: str,
        project_id: str,
        source_id: str,
        *,
        unattended: bool = False,
        fires: Optional[str] = None,
        window: Optional[int] = None,
    ) -> Dict[str, Any]:
        """The team's deployment, after proving ``source_id`` is in its artifact.

        A schedule or per-source setting for a component id the deployed
        version does not contain would otherwise fail on every cron tick
        with nothing but a server log line — reject it at write time, where
        the caller gets a real error. ``unattended`` (a schedule, a run-now):
        the run has no session, so a team NAME in the pipeline's declared
        roots (``@Development/kb``) cannot be resolved when it starts (plan
        2.5); it is refused here, naming the id form to declare instead.
        ``fires`` (``'schedule'`` or ``'run'``): the source must be one that
        takes a schedule (of run window ``window``) or a run-now, by its
        provider's ``sourceKind`` (``interfaces.schedule_refusal``): never a
        request source, a listener's schedule only with a window, and never a
        component that is no source.
        """
        from .. import services_catalog
        from ..interfaces import schedule_refusal

        # Step 1: the deployment and the version it points at
        dep = await account.deployments_get(org_id, team_id, project_id)
        if dep is None or dep.get('state') == 'removed':
            raise ValueError(f'No deployment of {project_id} for team {team_id}')
        pipeline = await account.deployments_artifact(org_id, project_id, dep['version'])

        # Step 2: the source is a component of that version
        components = pipeline.get('components') or []
        if source_id not in {c.get('id') for c in components if isinstance(c, dict)}:
            raise ValueError(f'sourceId {source_id!r} is not a component of version {dep["version"]}')

        # Step 3: an unattended run resolves no team name
        if unattended:
            problem = roots_problem(pipeline.get('roots'))
            if problem:
                raise ValueError(f'Version {dep["version"]} of {project_id} can never start: {problem}')
            named = [text for text in pipeline.get('roots') or [] if isinstance(text, str) and _names_a_team(text)]
            if named:
                raise ValueError(
                    f'Version {dep["version"]} of {project_id} declares roots by team name ({", ".join(named)}): '
                    'a scheduled or run-now run has no session to resolve a name, so declare each as =team/<tid>/...'
                )

        # Step 4: what fires it must be something its kind of source takes, its node read as the rail serves
        # it with no caller: a scheduled or run-now run has none, and the scheduler judges each firing by
        # that same read, so the version the caller's own rungs serve them is not the one that will run
        if fires is not None:
            refusal = await schedule_refusal(
                pipeline,
                source_id,
                services_catalog.lookup_for(None),
                run_now=fires == 'run',
                window=window,
            )
            if refusal:
                raise ValueError(refusal)
        return dep

    async def _require_resumable(self, org_id: str, team_id: str, project_id: str, source_id: str) -> None:
        """Refuse to resume a schedule its source does not take, by the rule a schedule set follows.

        The deployed version's source and the stored schedule's run window
        are judged by ``interfaces.schedule_refusal``: a request source never
        takes one, nor does a component that is no source, and a listener's
        needs a window. A deployment that is gone, or a source the version
        does not contain, is left to the resume's own handling: only the kind
        of source is checked here.
        """
        from .. import services_catalog
        from ..interfaces import schedule_refusal

        # Step 1: the deployment, and the window its stored schedule carries
        dep = await account.deployments_get(org_id, team_id, project_id)
        if dep is None or dep.get('state') == 'removed':
            return
        window = ((dep.get('schedules') or {}).get(source_id) or {}).get('ttl')

        # Step 2: the version it points at, its source judged by the one rule, its node read with no caller
        # as the firing reads it
        pipeline = await account.deployments_artifact(org_id, project_id, dep['version'])
        refusal = await schedule_refusal(pipeline, source_id, services_catalog.lookup_for(None), window=window)
        if refusal:
            raise ValueError(refusal)

    # =========================================================================
    # DEPLOY (bind a team to a version)
    # =========================================================================

    async def _deploy_deploy(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Point an audience (a team, '@me' or '@public') at a published version — promotion and rollback alike.

        The reply is the deployment row with what the version uses (``uses``) and the uses no connection at the
        audience's levels provides (``unavailable``, ``connection_uses.publication_uses``): a warning, never a
        refusal. Neither is answered for a version that records nothing.
        """
        project_id = self._registry_id(args.get('projectId'))
        version = args.get('version')
        if not isinstance(version, int):
            raise ValueError('version is required and must be an integer')

        # The org and the actor of one session, read before the first await:
        # the pointer must never carry this session's org beside the next
        # session's dev team or actor. The check after the awaits
        # (_require_same_session) refuses the write when a second `auth`
        # replaced the session meanwhile
        org_id = self._org_id()
        standing, actor = self._session_snapshot()

        # The target, with the publish permission of the artifact's own kind:
        # a pipeline's or a node's, which only the registry tells apart
        team_id, kind = await self._require_publish_target(args, org_id, project_id)

        # The billing decision happens HERE, at pointer time (absolute):
        # team audiences bill themselves; @me stamps the publisher's dev
        # team or refuses; @org and @public bill no team. Runs read the stamp
        # and never resolve
        billing_team = self._billing_team_of(team_id)

        # A start refuses a version whose stored artifact is gone or changed, so no rung is moved to one. The read may
        # take long, so it comes before the gate, and what the rung served before it is kept for the last check
        # (@public's gate reads the artifact itself)
        before = await look_at_rung(account, org_id, team_id, project_id)
        if team_id != PUBLIC_AUDIENCE:
            await require_whole_artifact(account, org_id, project_id, version)

        # The store takes the app door's gate (plan 10.1): only an approved
        # version where the server reviews; where it has no reviewer (OSS)
        # any version that did not fail. The internal rungs ('@me', a team,
        # '@org') take the same gate's internal rule: any version that did
        # not fail, since a failed one's content never fully landed and no
        # rung serves or runs it. Nor one whose seed did not store all its
        # files (its build is not 'ok'), as for the store; plus refusing
        # versions whose content is still uploading (and explicit 'private'
        # rows on a ladder-less server, where finished deploys promote to
        # 'ready'). A version missing from the rail is refused here on an
        # internal rung so a concurrent publish cannot slip past these checks
        entries = await account.deployments_versions(org_id, project_id)
        entry = next((e for e in entries if int(e.get('version', 0)) == version), None)
        if team_id == PUBLIC_AUDIENCE:
            await self._require_store_publishable(org_id, project_id, version)
            entry = entry or {}
        else:
            if entry is None:
                raise ValueError(f'version {version} is not published for {project_id}')
            refusal = publish_block_of(
                project_id,
                version,
                str(entry.get('state') or DEFAULT_REVIEW_STATE),
                False,
                bool(account.review_ladder),
            )
            if not refusal:
                refusal = incomplete_build_refusal(project_id, version, incomplete_build_of(entries, version))
            if not refusal and (org_id, project_id, version) in _UPLOADING_VERSIONS:
                refusal = (
                    f'Version {version} of {project_id} is still uploading — '
                    'wait for the upload to finish before deploying'
                )
            elif (
                not refusal
                and not account.review_ladder
                and entry.get('state') == 'private'
                and not await is_withdrawn_version(account, org_id, project_id, version)
            ):
                refusal = (
                    f'Version {version} of {project_id} is not ready to deploy (state {entry["state"]!r}): '
                    'its deploy did not finish, so deploy it again'
                )
            if refusal:
                raise ValueError(refusal)
        # A node version's credential form, as the audience's validate will read it: a rollback included
        await self._require_served_credential(team_id, entry)

        # A pipe version goes live on any audience only with a real README (plan 5)
        refusal = await version_readme_refusal(account, org_id, project_id, version)
        if refusal:
            raise ValueError(refusal)

        now = await look_at_rung(account, org_id, team_id, project_id)
        self._require_same_session(standing)
        require_not_overtaken(project_id, version, before, now)
        dep = await account.deployments_deploy(org_id, team_id, project_id, version, actor, billing_team)
        self._scheduler.sync(org_id, dep)
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_deploy',
            request_data={'projectId': project_id, 'teamId': team_id, 'version': version},
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, 'deploy', kind=kind)
        # What the version uses, and which of those connections the audience's people have none of: a warning,
        # never a refusal. Imported here: task_consent imports the task package's modules this one does
        from ..task_consent import publication_subject

        used = await connection_uses.publication_uses(
            entry,
            team_id,
            org_id=org_id,
            account_info=self._account_info,
            subject=publication_subject(org_id, project_id, version),
        )
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body={**self._describe(dep), **used})

    async def _with_uses(self, org_id: str, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Deployment rows, each with what the version it points at uses (``uses``) when that version records it.

        The registry entries are read in one request (``deployments_version_entries``), each project once.

        Args:
            org_id: The org whose registry holds the versions.
            rows: The deployment rows (``projectId``, ``version``).

        Returns:
            The rows, each a copy with ``uses`` where its version records it.
        """
        wanted = [
            (org_id, str(row.get('projectId') or ''), row.get('version'))
            for row in rows
            if row.get('projectId') and isinstance(row.get('version'), int)
        ]
        entries = await account.deployments_version_entries(list(dict.fromkeys(wanted))) if wanted else {}
        return [
            connection_uses.with_uses(row, entries.get((org_id, str(row.get('projectId') or ''), row.get('version'))))
            for row in rows
        ]

    # =========================================================================
    # READS
    # =========================================================================

    async def _deploy_list(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Deployments for one addressed scope (``teamId``) or everything visible.

        Visibility model: an org admin sees the WHOLE org — every team and
        every user's personal space. A regular user sees their own personal
        space, the organization's store publications, its org-rung
        publications (every member's rung, plan 3.2) and the teams they are
        a member of. Each row carries what its version uses (``uses``) when
        that version records it.
        """
        org_id = self._org_id()
        # The org and the visible slice are one session's, read before the
        # first await, and the rows go back only to that session: a
        # second `auth` during the query never filters this org's rows by the
        # next session's teams, nor receives them
        standing = session_standing(getattr(self, '_account_info', None))
        if args.get('teamId'):
            team_id = self._visible_team_ref(args)
            deployments = await account.deployments_list(org_id, team_id)
        else:
            # ONE org-wide query, then the caller's visible slice — admins
            # keep every row; users keep member teams + their own space.
            visible = None
            if not self._is_org_admin():
                visible = {team_audience(team_id) for team_id in self._member_team_ids()}
                user_id = getattr(self._account_info, 'userId', '')
                if user_id:
                    visible.add(user_audience(user_id))
                # The store rows are the organization's own publications:
                # public by definition, so every member sees them
                visible.add(PUBLIC_AUDIENCE)
                # The org rung is every member's (plan 3.2), as a list scoped
                # to '@org' already shows them
                visible.add(org_audience(org_id))
            deployments = await account.deployments_list(org_id, None)
            if visible is not None:
                deployments = [d for d in deployments if d.get('teamId') in visible]
        deployments = await self._with_uses(org_id, deployments)
        self._require_same_session(standing)
        deployments = [self._describe(d) for d in deployments]
        # Standard list-API envelope ({rows,total,page,pageSize}): rows are
        # already materialized (bounded per-org), so the shared in-Python
        # convention applies. History, by contrast, pages in the BACKEND
        # (unbounded audit trail).
        body = paginate_rows(
            deployments,
            args,
            searchable_keys=('projectId', 'pipelineName', 'teamId', 'handle'),
            default_sort=('updatedAt', 'desc'),
            tiebreak_key='projectId',
        )
        return self.build_response(request, body=body)

    async def _deploy_get(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """One team deployment, registry-joined (visibility-gated scope), with what its version uses (``uses``)."""
        project_id = self._registry_id(args.get('projectId'))
        team_id = self._visible_team_ref(args)

        org_id = self._org_id()
        dep = await account.deployments_get(org_id, team_id, project_id)
        if dep is None:
            raise ValueError(f'No deployment of {project_id} for team {team_id}')
        (dep,) = await self._with_uses(org_id, [dep])
        return self.build_response(request, body=self._describe(dep))

    # =========================================================================
    # STATE / REMOVE / SCHEDULES
    # =========================================================================

    async def _set_state(
        self, request: Dict[str, Any], args: Dict[str, Any], state: str, reason: str
    ) -> Dict[str, Any]:
        """Shared body of enable/disable/remove: flip state, resync, audit."""
        project_id = self._registry_id(args.get('projectId'))
        org_id = self._org_id()
        # One session's org and actor: the audit row names who flipped it
        standing, actor = self._session_snapshot()
        # Enabling, disabling and removing a publication are publishing: the
        # publish permission of the artifact's own kind, on the target
        team_id, kind = await self._require_publish_target(args, org_id, project_id)
        # Enabling @public makes its version serve again, and on the platform's org its credential form with it:
        # held to the platform's other forms of its type, as a deploy there is
        if state == 'enabled' and team_id == PUBLIC_AUDIENCE:
            current = await account.deployments_get(org_id, team_id, project_id)
            if current and current.get('state') != 'enabled':
                bound = int(current.get('version') or 0)
                entries = await account.deployments_versions(org_id, project_id)
                entry = next((e for e in entries if int(e.get('version', 0)) == bound), None)
                if entry:
                    await self._require_served_credential(team_id, entry)
        self._require_same_session(standing)

        dep = await account.deployments_set_state(org_id, team_id, project_id, state, actor)
        self._scheduler.sync(org_id, dep)
        await account.audit(
            actor['userId'],
            'deploy',
            reason,
            request_data={'projectId': project_id, 'teamId': team_id},
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, state, kind=kind)
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body=self._describe(dep))

    async def _deploy_disable(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Disable a team deployment — the kill switch: NOTHING runs."""
        return await self._set_state(request, args, 'disabled', 'deploy_disable')

    async def _deploy_enable(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Enable a disabled team deployment."""
        return await self._set_state(request, args, 'enabled', 'deploy_enable')

    async def _deploy_remove(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """SOFT-remove a team deployment — history and artifacts remain."""
        return await self._set_state(request, args, 'removed', 'deploy_remove')

    async def _deploy_schedule_set(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Set (or clear) one source's schedule on any deployment of the pipe: '@me', a team or '@public'.

        A scheduled run is the publisher running their own publication on a
        timer, billed to the team stamped on the pointer when it was published.
        """
        project_id = self._registry_id(args.get('projectId'))
        source_id = args.get('sourceId')
        if not source_id:
            raise ValueError('sourceId is required')
        cron: Optional[str] = args.get('schedule')
        if cron is not None:
            _validate_schedule(cron)
            if cron == 'manual':
                # 'manual' means "no schedule row" — normalize to a clear.
                cron = None

        # Run window: None/absent = until the pipeline finishes; a positive
        # integer = seconds the task stays up (the 'fixed window' option).
        ttl = args.get('ttl')
        if ttl is not None and (not isinstance(ttl, int) or ttl <= 0):
            raise ValueError('ttl must be a positive integer (seconds) or omitted')

        team_id = self._require_team(args, 'task.control', unattended=True)
        org_id = self._org_id()
        # One session's org and actor, before the artifact check awaits
        standing, actor = self._session_snapshot()

        # The source must exist in the deployed artifact — a schedule for a
        # phantom source would fail on every tick.
        # Setting a schedule makes an unattended run; clearing one makes none,
        # so only a set meets the declared-roots refusal and the source-kind
        # rule (no request source; a listener only with a run window).
        # Clearing is always allowed, so a schedule that no longer fits can go
        await self._require_source_in_artifact(
            org_id,
            team_id,
            project_id,
            source_id,
            unattended=bool(cron),
            fires='schedule' if cron else None,
            window=ttl,
        )

        # The paused flag is NOT part of this call: editing cron/ttl keeps
        # it, and schedule_pause/schedule_resume own flipping it.
        self._require_same_session(standing)
        dep = await account.deployments_schedule_set(org_id, team_id, project_id, source_id, cron, actor, ttl)
        self._scheduler.sync(org_id, dep)
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_schedule_set',
            request_data={'projectId': project_id, 'teamId': team_id, 'sourceId': source_id, 'schedule': cron},
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, 'schedule')
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body=self._describe(dep))

    async def _set_schedule_paused(
        self, request: Dict[str, Any], args: Dict[str, Any], paused: bool, reason: str
    ) -> Dict[str, Any]:
        """Shared body of schedule_pause/schedule_resume: flip, resync, audit.

        A resume makes the schedule fire again, so it meets the source-kind
        rule a schedule set meets; a pause is always allowed.
        """
        project_id = self._registry_id(args.get('projectId'))
        source_id = args.get('sourceId')
        if not source_id:
            raise ValueError('sourceId is required')
        team_id = self._require_team(args, 'task.control', unattended=True)
        org_id = self._org_id()
        # One session's org and actor, before the resumable check awaits
        standing, actor = self._session_snapshot()

        # A schedule its source no longer takes stays paused
        if not paused:
            await self._require_resumable(org_id, team_id, project_id, source_id)

        self._require_same_session(standing)
        dep = await account.deployments_schedule_set_paused(org_id, team_id, project_id, source_id, paused, actor)
        self._scheduler.sync(org_id, dep)
        await account.audit(
            actor['userId'],
            'deploy',
            reason,
            request_data={'projectId': project_id, 'teamId': team_id, 'sourceId': source_id},
            org_id=org_id,
        )
        await self._notify_deploy_changed(
            org_id, team_id, project_id, 'schedule_pause' if paused else 'schedule_resume'
        )
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body=self._describe(dep))

    async def _deploy_source_config(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Set one source's execution settings (trace level + debug output)."""
        project_id = self._registry_id(args.get('projectId'))
        source_id = args.get('sourceId')
        if not source_id:
            raise ValueError('sourceId is required')

        # traceLevel: an explicit dev-run verbosity, or None = the deploy default (full).
        trace_level = args.get('traceLevel')
        if trace_level is not None and trace_level not in ('none', 'metadata', 'summary', 'full'):
            raise ValueError(
                'traceLevel must be one of none|metadata|summary|full, or omitted for the deploy default (full)'
            )
        debug_out = bool(args.get('debugOut', False))

        team_id = self._require_team(args, 'task.control')
        org_id = self._org_id()

        # One session's org and actor, before the artifact check awaits
        standing, actor = self._session_snapshot()

        # Same artifact-membership guard as schedule_set (shared argument).
        await self._require_source_in_artifact(org_id, team_id, project_id, source_id)

        self._require_same_session(standing)
        dep = await account.deployments_source_config_set(
            org_id, team_id, project_id, source_id, trace_level, debug_out, actor
        )
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_source_config',
            request_data={
                'projectId': project_id,
                'teamId': team_id,
                'sourceId': source_id,
                'traceLevel': trace_level,
                'debugOut': debug_out,
            },
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, 'source_config')
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body=self._describe(dep))

    async def _deploy_schedule_pause(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Pause ONE source's schedule (cron/ttl kept; it just stops firing)."""
        return await self._set_schedule_paused(request, args, True, 'deploy_schedule_pause')

    async def _deploy_schedule_resume(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Resume a paused source schedule."""
        return await self._set_schedule_paused(request, args, False, 'deploy_schedule_resume')

    # =========================================================================
    # RUN — manual trigger (the smoke-test / run-now path)
    # =========================================================================

    async def _deploy_run(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Start one deployed source NOW.

        The same trusted dispatch the scheduler uses (no stored credential
        — the run is its publication's row of the unattended rung table, plan
        8.3: the publisher's on ``@me``, the team's with no human identity on
        ``@team``, the org's on ``@org`` and ``@public``; who fired it is
        recorded by the audit call below). Only org admins run an ``@org`` or
        ``@public`` publication now. Without this a deployment could only
        ever run from a cron tick — no way to smoke-test a version or fire an
        unscheduled source on demand.
        """
        project_id = self._registry_id(args.get('projectId'))
        source_id = args.get('sourceId')
        if not source_id:
            raise ValueError('sourceId is required')
        team_id = self._require_team(args, 'task.control', unattended=True)
        org_id = self._org_id()
        # One session's org and actor, before the first await: the run
        # starts only while that session is the connection's, and its audit
        # row names who fired it
        standing, actor = self._session_snapshot()

        # The deployment must exist and be runnable — a disabled or errored
        # deployment must not run "just this once" through the back door.
        # Same artifact-membership guard as schedule_set/source_config: a
        # sourceId the deployed version does not contain must fail HERE as a
        # validation error, not at launch with an engine-level message. A
        # request source takes no run-now: its callers start it
        dep = await self._require_source_in_artifact(
            org_id, team_id, project_id, source_id, unattended=True, fires='run'
        )
        if dep.get('state') != 'enabled':
            raise ValueError(f'Deployment is {dep.get("state")} — enable it first')

        # A version whose deploy failed is served and run by no rung (the
        # serving gate, pipe_serving_block_of): its content never fully landed
        # and the state is terminal, so a run-now of it is refused before any
        # slot is reserved, as a pinned call and a scheduled firing refuse it
        entries = await account.deployments_versions(org_id, project_id)
        if version_deploy_failed(entries, dep['version']):
            raise ValueError(
                f'Version {dep["version"]} of {project_id} failed to deploy and is never run; deploy it again'
            )
        # Nor is a seeded version whose files were not all stored (a rung left on one from before the door
        # refused it)
        refusal = incomplete_build_refusal(project_id, dep['version'], incomplete_build_of(entries, dep['version']))
        if refusal:
            raise ValueError(refusal)

        # The manual path honors the SAME overlap guard as the cron loop:
        # two concurrent runs of one source would share the team storage
        # anchor (teams/<team>/files/tasks/<project>). RESERVE the slot now,
        # atomically (no await between check and claim) — checking here and
        # only registering the token after the awaits below let two concurrent
        # run-now requests both pass and both start. Everything after the
        # reservation runs under a try that releases the slot on any failure,
        # so a failed start never wedges the guard.
        if not self._scheduler.try_reserve_run(team_id, project_id, source_id):
            raise ValueError(f'A run of {project_id}/{source_id} is already active for team {team_id}')

        try:
            # The pointed-at artifact, sha256-verified: what was published is
            # what runs. The chosen source becomes the run's entry point.
            pipeline = dict(await account.deployments_artifact(org_id, project_id, dep['version']))
            pipeline['source'] = source_id

            # Function-level import: the facade imports TaskConn, and this
            # module is a TaskConn mixin — a top-level import would be circular.
            from ..task_server_facade import start_server_task_as_team

            # The run's row of the unattended rung table (plan 8.3): a
            # personal (@me) pointer's run is the publisher's (private
            # storage/logs/visibility), billed to the stamp written at pointer
            # time — a missing one (stamped team deleted, or a pre-stamp
            # record) refuses loudly instead of resolving anything; a team
            # pointer's is the team's; an org or store pointer's the org's.
            attribution = unattended_attribution(
                team_id, org_id=org_id, billing_stamp=str(dep.get('billingTeamId') or '')
            )

            # A manual run honors the source's execution settings but NOT its
            # run window: the ttl window belongs to scheduled fires — a run the
            # user started runs until it finishes or the user stops it.
            sched = (dep.get('schedules') or {}).get(source_id) or {}
            # The store listing of the version this run starts (plan 8.4)
            listing = await listing_of(account, org_id, project_id, dep['version'])
            # The artifact, the listing and the source check awaited: a
            # session replaced meanwhile is refused here, nothing started and
            # the reservation released below
            self._require_same_session(standing)
            key = await start_server_task_as_team(
                self._server,
                pipeline,
                attribution=attribution,
                deployment=DeploymentRef(org_id=org_id, team_id=team_id, project_id=project_id),
                trigger='manual',
                ttl=None,
                trace_level=sched.get('traceLevel') or 'full',
                debug_out=bool(sched.get('debugOut')),
                listing=listing,
            )
        except BaseException:
            # The start never completed — free the reservation so a retry (or
            # the cron tick) can dispatch. register_manual_run below is what
            # promotes the reservation to a real token on success.
            self._scheduler.release_run(team_id, project_id, source_id)
            raise

        # Register the control key with the scheduler so the next cron tick
        # sees this run and skips instead of dispatching a second one (this
        # overwrites the reservation marker with the real run key).
        self._scheduler.register_manual_run(team_id, project_id, source_id, key)
        await account.deployments_mark_run(org_id, team_id, project_id, source_id)
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_run',
            request_data={'projectId': project_id, 'teamId': team_id, 'sourceId': source_id, 'version': dep['version']},
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, 'run')
        self._require_same_session(standing, done=_RUN_SESSION_CHANGED)
        # The client gets the CONTROL ID in the token slot, the address beside
        # it, like every other starter (plan section 1): terminate, status and
        # the data verbs name the run by that id
        control = self._server.control_by_key(key)
        return self.build_response(
            request, body={'token': control.control_id, 'address': control.address, 'version': dep['version']}
        )

    # =========================================================================
    # PREVIEW — the single cron evaluator
    # =========================================================================

    async def _deploy_preview(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Validate a schedule and return its next occurrences.

        THE one evaluator: panel validation, "next:" lines, and DVR ghost
        tracks all render from this — nothing client-side parses cron, so the
        preview can never disagree with what the scheduler actually fires.
        """
        schedule = args.get('schedule')
        if not isinstance(schedule, str) or not schedule:
            raise ValueError('schedule is required')

        count = args.get('count', _PREVIEW_DEFAULT)
        if not isinstance(count, int) or count < 1:
            raise ValueError('count must be a positive integer')
        count = min(count, _PREVIEW_MAX)

        try:
            _validate_schedule(schedule)
        except ValueError as e:
            return self.build_response(request, body={'valid': False, 'error': str(e), 'next': []})

        occurrences: List[float] = []
        if schedule != 'manual':
            # croniter accepts some calendar-impossible expressions at
            # construction and only fails in get_next — report those as
            # invalid schedules too, never as a DAP error.
            try:
                it = croniter(schedule, datetime.now())
                occurrences = [it.get_next(datetime).timestamp() for _ in range(count)]
            except Exception as e:
                return self.build_response(request, body={'valid': False, 'error': str(e), 'next': []})
        return self.build_response(request, body={'valid': True, 'next': occurrences})

    # =========================================================================
    # INTERFACES — what the publication that answers an address offers (plan 3.6)
    # =========================================================================

    async def _deploy_interfaces(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The interface map of the publication that would answer ``address`` for this caller.

        ONE pure read, no engine, no hold, no billing: the address is resolved
        the way ``submit()`` resolves a name (the caller's ``@me`` row, their
        teams in team order, the publisher's ``@public`` row — plan 3.2), the
        pinned version's artifact is read SERVER-SIDE (the spec never leaves
        the server), and the components are projected through the node
        catalog's ``classType`` words. A caller learns nothing about a pipe it
        could not call: a scoped key is refused outside its ``endpoints``, and
        an address no rung serves is ``TASK_NOT_REGISTERED``.

        Arguments: ``address`` (``[<root>/]developerId.pipelineId[.source]``;
        the address resolves exactly as ``submit()`` resolves it, a source
        segment included (on a rung with live controls it is that source's
        control that answers, and a publication whose artifact lacks that
        source yields to the next candidate, as it does for ``submit()``),
        so discovery and execution pick the same publication; the map
        covers the whole pipe whichever source is named; a root
        names the one rung to read, ``@<team>/...`` or ``=team/<tid>/...``
        for one team's publication). The retired ``team`` option is refused.

        Body: ``{address, rung, version, teamId?, handle?, interfaces,
        sources, permission, parameters}``. ``teamId`` (the team's audience,
        as a deployment row carries it) and ``handle`` (the team as the caller
        knows it) are there only when a team's rung answers. ``interfaces``
        is ``{address: {classType: [{nodeId, name}]}}`` — sources under their own address, every other
        node under the pipe address (see ``interfaces.pipe_interfaces``) —
        and ``sources`` is ``{source address: {nodeId, name, title, kind,
        entry, lanes}}``, what each source's service declares about it (see
        ``interfaces.pipe_sources``); ``permission`` is the most permissive of
        its nodes' (``interfaces.pipe_permission``). The caller's own ``@me``
        control answers before any publication (for a pipeline they sent, the
        spec it submitted; ``version`` is None), as it does for ``submit()``; a
        live control of a publication reports the version it serves, and a
        publication with no live control the version that would start;
        nothing has to be running on any rung.
        """
        from .. import node_store, services_catalog
        from ..address import build_address, refuse_team_option
        from ai.common.parameters import describe_parameters

        from ..interfaces import pipe_interfaces, pipe_permission, pipe_sources
        from ..task_control import RESOLVE_READ

        # Step 1: who asks, for what
        address = args.get('address')
        if not isinstance(address, str) or not address:
            raise ValueError('address is required')
        account_info = self._account_info
        if account_info is None:
            raise PermissionError('Not authenticated')
        # The resolution is for this session: one replaced while it awaits
        # (a second `auth`) gets no permission check and no map
        standing = session_standing(getattr(self, '_account_info', None))
        refuse_team_option(args)

        # Step 2: THE decision every name call makes (TaskServer.resolve_target
        # in read mode, plan 3.2): what answers this target for this caller, in
        # the ladder's order — @me, the teams in team order, @org, @public, or
        # the one rung a root names — without starting anything. The answer is
        # the caller's registered control (a sent pipeline's has no
        # publication, and a dormant control's spec stays readable) or a
        # publication's pin with the registry artifact the decision read.
        # Nothing has to be running on any rung; no rung answering is
        # TASK_NOT_REGISTERED.
        resolution = await self._server.resolve_target(account_info, address, 'task.data', mode=RESOLVE_READ)
        self._require_same_session(standing)
        if resolution.pin is None:
            body = await self._interfaces_of_control(resolution.control)
            self._require_same_session(standing)
            return self.build_response(request, body=body)
        parsed = resolution.target.address
        pipe_address = build_address(parsed.developer_id, parsed.pipe_id)
        pin = resolution.pin
        deployment = pin.deployment
        if pin.rung == 'team':
            # A team publication is read with the same permission a data
            # request on it needs; @me is the caller's own, @public is anyone's
            self.verify_team_permission(deployment.team, 'task.data')
        team = self._team_fields(deployment.team) if pin.rung == 'team' else {}

        # Step 3: the pinned artifact the decision read, projected through the catalog: its nodes resolved
        # once, as the rail serves them to the caller (one it is not served describes nothing, and counts
        # as destructive), for the interfaces, the sources, the permission and the parameters alike
        nodes = await node_store.resolve(account_info, resolution.artifact, strict=False)
        self._require_same_session(standing)
        node_store.use(nodes)
        lookup = services_catalog.lookup_in(nodes)
        interfaces = await pipe_interfaces(resolution.artifact, parsed.developer_id, parsed.pipe_id, lookup)
        sources = await pipe_sources(resolution.artifact, parsed.developer_id, parsed.pipe_id, lookup)
        permission = await pipe_permission(resolution.artifact, lookup)
        body: Dict[str, Any] = {
            'address': pipe_address,
            'rung': pin.rung,
            'version': pin.version,
            'interfaces': interfaces,
            'sources': sources,
            'permission': permission,
            'parameters': describe_parameters(resolution.artifact),
        }
        name = _pipeline_name(resolution.artifact)
        if name:
            body['name'] = name
        body.update(team)
        self._require_same_session(standing)
        return self.build_response(request, body=body)

    def _team_fields(self, team_id: str) -> Dict[str, str]:
        """
        The team that answers, as a deployment row names it: ``teamId`` (its audience) and ``handle``.

        A client passes ``teamId`` back unchanged and shows ``handle``.

        Args:
            team_id: The answering team's bare id.

        Returns:
            ``{teamId, handle}``, the handle as THIS caller reads it.
        """
        audience = team_audience(team_id)
        return {'teamId': audience, 'handle': self._describe({'teamId': audience})['handle']}

    async def _interfaces_of_control(self, control: Any) -> Dict[str, Any]:
        """
        The interfaces body for a live control: the spec IT submitted, unresolved.

        Args:
            control: The resolved control.

        Returns:
            ``{address, rung, version, name?, teamId?, handle?, app?, interfaces,
            sources, permission, parameters}``: ``version`` is the registry version
            a live run of a publication serves (the one a ``:N`` call named, or the
            rung's), None for a pipeline its caller sent. ``teamId`` and
            ``handle`` name the answering team as a deployment row does
            (``_team_fields``), on the team rung only. ``app`` is ``{appId, pipe,
            version}`` on a run of an app's own pipe (R252), the app version it
            was loaded from. ``runKind`` is ``deploy`` for a publication's run,
            a run-now or a schedule included (whose ``version`` may be None),
            and ``dev`` for a pipeline its caller sent.
        """
        from .. import node_store, services_catalog
        from ..address import build_address, parse_address
        from ai.common.parameters import describe_parameters

        from ..interfaces import pipe_interfaces, pipe_permission, pipe_sources

        # ONE reading of the control, before anything awaits: a restart may
        # put another spec on the control while the catalog is being read
        # below, and the answer must describe one spec throughout (its
        # interfaces and sources from one, its name and parameters from
        # another would be an agent that never existed)
        parsed = parse_address(control.address)
        pipeline = control.pipeline
        rung = control.rung
        version = control.version
        run_kind = control.run_kind
        ref = control.by_reference
        team = self._team_fields(control.owner_id) if rung == 'team' else {}
        # The spec's nodes as the control resolved them at its start, read with the spec
        nodes = {**control.platform_nodes, **control.nodes}
        node_store.use(nodes)
        lookup = services_catalog.lookup_in(nodes)

        interfaces = await pipe_interfaces(pipeline, parsed.developer_id, parsed.pipe_id, lookup)
        sources = await pipe_sources(pipeline or {}, parsed.developer_id, parsed.pipe_id, lookup)
        permission = await pipe_permission(pipeline or {}, lookup)
        body: Dict[str, Any] = {
            'address': build_address(parsed.developer_id, parsed.pipe_id),
            'rung': rung,
            'version': version,
            'runKind': run_kind,
            'interfaces': interfaces,
            'sources': sources,
            'permission': permission,
            'parameters': describe_parameters(pipeline or {}),
        }
        name = _pipeline_name(pipeline)
        if name:
            body['name'] = name
        body.update(team)
        if ref is not None:
            body['app'] = {'appId': ref.app_id, 'pipe': ref.path, 'version': ref.version}
        return body
