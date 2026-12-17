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
# it), a listener's schedule needs a run window; set, resume and run refuse
# what does not fit, while clear and pause are always allowed.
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

import json
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional

from croniter import croniter

from ai.constants import CONST_DISPATCH_PAYLOAD_MAX

from ai.account import account
from ai.account.audience import PUBLIC_AUDIENCE, org_audience, team_audience, user_audience
from ai.account.file_store import normalize_path, parse_scope
from ai.account.roots import KIND_TEAM
from ai.account.pipe_deploy import listing_of
from ai.common.dap import TransportBase
from ai.common.list_rows import paginate_rows

from .cmd_deploy import _DEPLOY_DONE_SESSION_CHANGED, _RUN_SESSION_CHANGED, _DeployBase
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

# A run-now of a dispatched source with nothing to ask, the stored question
# and the call's own both blank (the scheduler's NO_QUESTION, for a run-now)
_NO_QUESTION_RUN = 'The run carries no question to ask: store a prompt for this source, or pass one with the run.'


def _validate_schedule(schedule: str) -> None:
    """Raise ValueError unless schedule is 'manual', a preset, or valid 5-field cron."""
    if schedule == 'manual' or schedule in _CRON_PRESETS:
        return
    try:
        croniter(schedule, datetime.now())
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
        request source, a listener's schedule only with a window, and a
        ``dispatched`` source both (its schedule carries the dispatch).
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
        takes one, a listener's needs a window. A deployment that is gone, or
        a source the version does not contain, is left to the resume's own
        handling: only the kind of source is checked here.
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
        """Point an audience (a team, '@me' or '@public') at a published version — promotion and rollback alike."""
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
        team_id = await self._require_publish_target(args, org_id, project_id)

        # The billing decision happens HERE, at pointer time (absolute):
        # team audiences bill themselves; @me stamps the publisher's dev
        # team or refuses; @org and @public bill no team. Runs read the stamp
        # and never resolve
        billing_team = self._billing_team_of(team_id)

        # The store takes the app door's gate (plan 10.1): only an approved
        # version where the server reviews; where it has no reviewer (OSS)
        # any version that did not fail. The internal rungs keep their rule.
        if team_id == PUBLIC_AUDIENCE:
            await self._require_store_publishable(org_id, project_id, version)

        self._require_same_session(standing)
        dep = await account.deployments_deploy(org_id, team_id, project_id, version, actor, billing_team)
        self._scheduler.sync(org_id, dep)
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_deploy',
            request_data={'projectId': project_id, 'teamId': team_id, 'version': version},
            org_id=org_id,
        )
        await self._notify_deploy_changed(org_id, team_id, project_id, 'deploy')
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        return self.build_response(request, body=self._describe(dep))

    # =========================================================================
    # READS
    # =========================================================================

    async def _deploy_list(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Deployments for one addressed scope (``teamId``) or everything visible.

        Visibility model: an org admin sees the WHOLE org — every team and
        every user's personal space. A regular user sees their own personal
        space, the organization's store publications, its org-rung
        publications (every member's rung, plan 3.2) and the teams they are
        a member of.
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
        """One team deployment, registry-joined (visibility-gated scope)."""
        project_id = self._registry_id(args.get('projectId'))
        team_id = self._visible_team_ref(args)

        dep = await account.deployments_get(self._org_id(), team_id, project_id)
        if dep is None:
            raise ValueError(f'No deployment of {project_id} for team {team_id}')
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
        team_id = await self._require_publish_target(args, org_id, project_id)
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
        await self._notify_deploy_changed(org_id, team_id, project_id, state)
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

    @staticmethod
    def _dispatch_args(args: Mapping[str, Any]) -> Dict[str, Any]:
        """The stored dispatch out of a request's arguments, validated (plan package 2).

        The work a ``dispatched`` source's fire carries: ``payload``, the
        question to ask, and ``params``, the values to ask it with by the
        public name the pipeline exposes. Both are optional, and absent
        means "leave what is stored" — only ``''`` and ``{}`` clear them.

        A param value is a scalar or a whole list, the same rule the open's
        own admission applies (``TaskControl.check_params``), so a value
        refused at fire time is refused here instead, where whoever stores
        it is listening. The size is bounded because this rides a deployment
        record, not a pipe.

        Args:
            args: The request's arguments.

        Returns:
            The keyword arguments for the store call: ``payload`` and
            ``params``, each present only when the request named it.

        Raises:
            ValueError: A payload that is not a string or is too long; a
                params map that is not a mapping, names an empty name,
                carries a value that is neither a scalar nor a list, or is
                too long.
        """
        out: Dict[str, Any] = {}

        payload = args.get('payload')
        if payload is not None:
            if not isinstance(payload, str):
                raise ValueError('payload must be a string: the text the dispatch writes')
            if len(payload) > CONST_DISPATCH_PAYLOAD_MAX:
                raise ValueError(f'payload is longer than {CONST_DISPATCH_PAYLOAD_MAX} characters')
            out['payload'] = payload

        params = args.get('params')
        if params is not None:
            if not isinstance(params, Mapping):
                raise ValueError('params must be a mapping of public parameter name to value')
            for name, value in params.items():
                if not isinstance(name, str) or not name:
                    raise ValueError('every param name must be a non-empty string')
                if isinstance(value, (dict, tuple, set)):
                    raise ValueError(f'the value of {name} must be a scalar or a whole list')
            if len(json.dumps(dict(params), default=str)) > CONST_DISPATCH_PAYLOAD_MAX:
                raise ValueError(f'params are longer than {CONST_DISPATCH_PAYLOAD_MAX} characters')
            out['params'] = dict(params)

        return out

    async def _deploy_source_config(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Set one source's execution settings, and the dispatch its fires carry."""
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

        # The work a dispatched source's fire carries, refused here if its
        # shape or size is wrong rather than at fire time
        dispatch = self._dispatch_args(args)

        # A stored dispatch is the work an unattended fire or run-now carries,
        # so a save that sets or clears it is held to the check those verbs
        # meet (on @public: org admins only). A settings-only save keeps the
        # plain check: trace level and debug output start nothing
        team_id = self._require_team(args, 'task.control', unattended=bool(dispatch))
        org_id = self._org_id()

        # One session's org and actor, before the artifact check awaits
        standing, actor = self._session_snapshot()

        # Same artifact-membership guard as schedule_set (shared argument).
        await self._require_source_in_artifact(org_id, team_id, project_id, source_id)

        self._require_same_session(standing)
        dep = await account.deployments_source_config_set(
            org_id, team_id, project_id, source_id, trace_level, debug_out, actor, **dispatch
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
                # The dispatch's own text is not audited: a stored prompt is
                # the publisher's content, and the row says only that it moved
                **({'payloadChars': len(dispatch['payload'])} if 'payload' in dispatch else {}),
                **({'paramNames': sorted(dispatch['params'])} if 'params' in dispatch else {}),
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

    async def _run_dispatch(
        self,
        pipeline: Dict[str, Any],
        source_id: str,
        dep: Dict[str, Any],
        args: Dict[str, Any],
    ) -> 'tuple[Optional[str], Optional[Dict[str, Any]]]':
        """The dispatch this run-now carries, or ``(None, None)`` for a source that takes none.

        The stored dispatch is the deployment's own (``source_config``); the
        call's ``payload`` and ``params`` replace it, params by NAME, so a
        caller may change the topic and keep the stored recipient.

        Args:
            pipeline: The artifact being started.
            source_id: The source it starts at.
            dep: The deployment record (its stored dispatch).
            args: The run request's arguments.

        Returns:
            ``(payload, params)`` for a dispatched source; ``(None, None)``
            otherwise.

        Raises:
            ValueError: The call's payload or params are the wrong shape, or
                the payload, after the call's own over the stored one, is
                blank: a scheduled fire refuses the same state
                (``task_scheduler.NO_QUESTION``), and a run-now starts no run
                that would answer an empty object.
        """
        from .. import services_catalog
        from ..interfaces import CONST_DISPATCHED_SOURCE_KIND, source_kind_of

        # Step 1: only a dispatched source takes one. Its kind is its
        # provider's, read by the one reader of that fact, its node read
        # with no caller as the firing reads it (a run-now run has none)
        kind = await source_kind_of(pipeline, source_id, services_catalog.lookup_for(None))
        if kind != CONST_DISPATCHED_SOURCE_KIND:
            return None, None

        # Step 2: the stored dispatch, and this call's values over it
        stored = (dep.get('schedules') or {}).get(source_id) or {}
        asked = self._dispatch_args(args)
        payload = str(asked.get('payload', stored.get('payload') or ''))
        params = {**(stored.get('params') or {}), **asked.get('params', {})}

        # Step 3: nothing to ask is refused, as the scheduler refuses a fire
        # with no stored question: the pipeline would answer an empty object
        # and the history would show a run that worked
        if not payload.strip():
            raise ValueError(_NO_QUESTION_RUN)
        return payload, params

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

        A ``dispatched`` source's run-now carries the work, like its
        schedule's fire (plan package 2): the stored ``payload`` and
        ``params``, with this call's own replacing them by name. So "run the
        research agent on IBM's Q4 right now" is the deployment's own
        question, asked once with a different topic, and nothing of it is
        stored.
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

            # A dispatched source's start carries the work: the stored
            # dispatch, with this call's own values over it. Every other
            # kind of source starts with nothing (None, not '': a source
            # that takes no dispatch must be given no pipe to answer)
            dispatch_payload, dispatch_params = await self._run_dispatch(pipeline, source_id, dep, args)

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
                dispatch_payload=dispatch_payload,
                dispatch_params=dispatch_params,
            )
        except BaseException:
            # The start never completed — free the reservation so a retry (or
            # the cron tick) can dispatch. register_manual_run below is what
            # promotes the reservation to a real token on success.
            self._scheduler.release_run(team_id, project_id, source_id)
            raise

        # What the answer names, read before the first await below: a
        # dispatch's delivery runs in the background from here, and when it
        # ends it stops the run, which removes the control. Nothing has
        # yielded to the loop since the start returned, so the control is
        # still registered; after the awaits it may not be, though the run
        # did start and execute
        control = self._server.control_by_key(key)
        token, address = control.control_id, control.address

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
        return self.build_response(request, body={'token': token, 'address': address, 'version': dep['version']})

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

        Body: ``{address, rung, version, teamId?, interfaces, sources,
        parameters}`` where ``interfaces`` is ``{address: {classType:
        [{nodeId, name}]}}`` — sources under their own address, every other
        node under the pipe address (see ``interfaces.pipe_interfaces``) —
        and ``sources`` is ``{source address: {nodeId, name, title, kind,
        entry, lanes}}``, what each source's service declares about it (see
        ``interfaces.pipe_sources``). The caller's ``@spec``
        control answers before any publication (the spec it submitted;
        ``version`` is None), as it does for ``submit()``; nothing has to be
        running on any rung.
        """
        from .. import node_store, services_catalog
        from ..address import build_address, refuse_team_option
        from ai.common.parameters import describe_parameters

        from ..interfaces import pipe_interfaces, pipe_sources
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
        # the ladder's order — @spec, @me, the teams in team order, @public, or
        # the one rung a root names — without starting anything. The answer is
        # the caller's registered control (the spec it submitted; @spec has no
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

        # Step 3: the pinned artifact the decision read, projected through the catalog: its nodes resolved
        # once, as the rail serves them to the caller (one it is not served describes nothing), for the
        # interfaces, the sources and the parameters alike
        nodes = await node_store.resolve(account_info, resolution.artifact, strict=False)
        self._require_same_session(standing)
        node_store.use(nodes)
        lookup = services_catalog.lookup_in(nodes)
        interfaces = await pipe_interfaces(resolution.artifact, parsed.developer_id, parsed.pipe_id, lookup)
        sources = await pipe_sources(resolution.artifact, parsed.developer_id, parsed.pipe_id, lookup)
        body: Dict[str, Any] = {
            'address': pipe_address,
            'rung': pin.rung,
            'version': pin.version,
            'interfaces': interfaces,
            'sources': sources,
            'parameters': describe_parameters(resolution.artifact),
        }
        name = _pipeline_name(resolution.artifact)
        if name:
            body['name'] = name
        if pin.rung == 'team':
            body['teamId'] = deployment.team
        self._require_same_session(standing)
        return self.build_response(request, body=body)

    async def _interfaces_of_control(self, control: Any) -> Dict[str, Any]:
        """
        The interfaces body for a live control: the spec IT submitted, unresolved.

        Args:
            control: The resolved control.

        Returns:
            ``{address, rung, version: None, name?, teamId?, interfaces, sources,
            parameters}`` — a live run has no registry version to report.
        """
        from .. import node_store, services_catalog
        from ..address import build_address, parse_address
        from ai.common.parameters import describe_parameters

        from ..interfaces import pipe_interfaces, pipe_sources

        # ONE reading of the control, before anything awaits: a restart may
        # put another spec on the control while the catalog is being read
        # below, and the answer must describe one spec throughout (its
        # interfaces and sources from one, its name and parameters from
        # another would be an agent that never existed)
        parsed = parse_address(control.address)
        pipeline = control.pipeline
        rung = control.rung
        owner_id = control.owner_id
        # The spec's nodes as the control resolved them at its start, read with the spec
        nodes = {**control.platform_nodes, **control.nodes}
        node_store.use(nodes)
        lookup = services_catalog.lookup_in(nodes)

        interfaces = await pipe_interfaces(pipeline, parsed.developer_id, parsed.pipe_id, lookup)
        sources = await pipe_sources(pipeline or {}, parsed.developer_id, parsed.pipe_id, lookup)
        body: Dict[str, Any] = {
            'address': build_address(parsed.developer_id, parsed.pipe_id),
            'rung': rung,
            'version': None,
            'interfaces': interfaces,
            'sources': sources,
            'parameters': describe_parameters(pipeline or {}),
        }
        name = _pipeline_name(pipeline)
        if name:
            body['name'] = name
        if rung == 'team':
            body['teamId'] = owner_id
        return body
