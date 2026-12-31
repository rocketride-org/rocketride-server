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
# CMD DEPLOY — DAP router for the rrext_deploy command (the GENERIC rail door)
#
# rrext_deploy is the KIND-AGNOSTIC deploy interface: put any kind of object on
# the server, and read the rail. Over the account module's deployments_*
# interface (OSS: files; SaaS: DB — this layer never knows):
#
#   add           deploy any kind of object as an immutable org-registry
#                 version vN (kind='pipe' default: pipeline dict, optionally
#                 with its folder zip as ``data`` (the store block's files);
#                 kind='app': built-bundle zip, routed to app_deploy)
#   versions      the registry entries for a project (the version strip);
#                 each row says whether it is ``deletable`` right now
#   artifact      one immutable artifact's JSON, sha256-verified on load
#   history       the immutable audit trail (who/what/when)
#   uses          what publishing a version (or a pipeline not yet one) to
#                 an audience would answer of its connections: ``uses`` and
#                 ``unavailable``; it changes nothing
#   delete        remove one deployed version's storage from the server
#                 (apps and pipes alike) while nothing points at it: refused
#                 when a rung pins it, it is in review, or its build runs
#
# PIPE-specific deploy control — pointing a team at a version, its lifecycle,
# scheduling and running — lives on rrext_deploy_pipe (cmd_pipe.py). App
# publish control lives on rrext_deploy_app; the marketplace on rrext_app. The
# identity/permission/dispatch helpers shared by rrext_deploy and
# rrext_deploy_pipe live on _DeployBase, which both inherit.
#
# Permission model (checked HERE, at the command layer — the account module is
# mechanical). READS follow the VISIBILITY model: an org admin sees anything
# deployed anywhere (any team, any user's personal space); a regular user
# sees their own personal space and the teams they are a MEMBER of —
# membership alone grants sight. Registry rail reads (versions/artifact and
# unscoped history) need org membership only. MUTATIONS are the gated
# surface: add needs task.control on at least one membership team (the
# artifact is inert until a team is pointed at it), and pointing/controlling
# a team needs task.control on THAT team (cmd_pipe.py).
# =============================================================================

import asyncio
import json
import os
import sys
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Tuple

from rocketlib import debug

from ai.account import account
from ai.account.app_deploy import (
    _UPLOADING_VERSIONS,
    _assert_owns_namespace,
    _developer_id_of,
    developer_id_required,
    publish_block_of,
)
from ai.account.audience import (
    PUBLIC_AUDIENCE,
    Audience,
    compose_audience,
    compose_handle,
    describe,
    org_audience,
    parse_audience,
    parse_target,
    team_audience,
    user_audience,
)
from ai.account.deployment_backend import DEFAULT_REVIEW_STATE, audience_handle, upload_lease
from ai.account.file_store import roots_problem, roots_text
from ai.account.store import StorageError
from ai.account.models import PUBLISH_PERMISSIONS, resolve_team_permissions, team_id_of_name
from ai.account.pipe_deploy import build_status_of, incomplete_build_refusal
from ai.account.pipe_bundle import (
    bundle_readme,
    default_store_block,
    pipe_manifest,
    read_pipe_bundle,
    readme_refusal,
    validate_store_block,
    write_pipe_content,
)
from ai.common.dap import DAPConn, TransportBase
from ai.common.utils.string_utils import reject_lone_surrogates
from ai.common.list_rows import paginate_rows, split_range_suffix

from .artifact_check import look_at_rung, require_not_overtaken, require_whole_artifact
from .. import connection_uses
from ..address import validate_component_ids, validate_segment
from ..deploy_events import broadcast_deploy_changed, broadcast_review_state, release_deployment_holds
from ..deployment_failures import FAILURE_ACTION
from ..types import SessionChanged, require_standing, session_standing, standing_holds

#: The history actions that set an audience's pointer (``deployments_deploy``): the only rows that say who
#: pointed a team at a project, for the artifact read (``_may_read_artifact``)
_POINTER_SETTING_ACTIONS = frozenset({'deploy', 'rollback'})

#: The refusal of a deploy request whose session was replaced while it awaited, before it changed anything
_DEPLOY_SESSION_CHANGED = 'The session changed while the request ran, so nothing was changed: send it again'

#: The refusal of a deploy request whose session was replaced after its change was made: sending it again
#: would make the change twice, so the caller is pointed at what stands
_DEPLOY_DONE_SESSION_CHANGED = (
    'The session changed after the change was made, so its answer was not sent: read the deployment to see it'
)

#: The refusal of a run whose session was replaced after it started: the run is the previous session's
_RUN_SESSION_CHANGED = "The session changed after the run started: it is the previous session's"

#: The refusal of an answer whose session was replaced while it was read: one session's rows, described
#: with the next session's identity, never reach it
_DEPLOY_READ_SESSION_CHANGED = 'The session changed while the request ran, so its answer was not sent: send it again'

#: The refusal of a request that may write, once the session was replaced and nothing tells how far it got: an add
#: may have stored its version before it failed or answered, so the caller is pointed at what stands, never told
#: that nothing changed or to send it again, which could make the change twice
_DEPLOY_MAY_HAVE_CHANGED = (
    'The session changed while the request ran, so its answer was not sent: it may have changed the deployment '
    'already, so read the deployment to see what stands before sending it again'
)

#: The subcommands, on either door, that only read: a refusal of one may say that nothing changed and to send it
#: again. Every other subcommand may write, and an unknown one is treated as one that does
_READ_SUBCOMMANDS = frozenset(
    {'versions', 'artifact', 'history', 'failures', 'uses', 'list', 'get', 'preview', 'interfaces'}
)

if TYPE_CHECKING:
    from ..task_scheduler import TaskScheduler
    from ..task_server import TaskServer


#: The engine keeps an integer from the int64 low end up to, not including, the end of uint64: its JSON reader
#: stores a plain integer literal up to 2^64 - 1 as an integer (``uintValue`` above 2^63 - 1), and a Python node
#: receives it as an int (``IJson.cpp``)
_ENGINE_INT_LOW = -(2.0**63)
_ENGINE_INT_END = 2.0**64


def _canonical_json(value: Any) -> Any:
    """A pipeline dict with each whole number spelled one way: how a client's dict is compared, and how a version is stored.

    JavaScript has no integer type: a TypeScript client sends ``1.0`` as
    ``1``, while the bundle's ``.pipe`` text parses to the Python float
    ``1.0``. Both describe one pipeline; the comparison must say so, and the
    version stored from either must be the same bytes. The caller compares
    the sorted JSON of the result, never Python equality: ``True == 1``
    there, and a boolean is not a number in the file.

    A whole number is an int where the engine keeps one, from -2^63 up to
    2^64 - 1, and a float beyond (JavaScript sends ``1e20`` as digits). Digits
    beyond that no float holds exactly are left as sent.
    """
    if type(value) is int or (isinstance(value, float) and value.is_integer()):
        if _ENGINE_INT_LOW <= value < _ENGINE_INT_END:
            return int(value)
        if abs(value) <= sys.float_info.max and float(value) == value:
            return float(value)
    if isinstance(value, dict):
        return {key: _canonical_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical_json(item) for item in value]
    return value


# =============================================================================
# SHARED DEPLOY BASE
# Identity, permissions, the scheduler accessor, subcommand dispatch, and the
# deploy-changed invalidation signal — shared by rrext_deploy (this file) and
# rrext_deploy_pipe (cmd_pipe.py). Carries no on_* command method of its own.
# =============================================================================


class _DeployBase(DAPConn):
    """
    Shared foundation for the deploy command mixins.

    Both ``DeployCommands`` (``rrext_deploy``) and ``DeployPipeCommands``
    (``rrext_deploy_pipe``) inherit this: caller identity/permission helpers,
    the scheduler accessor, the subcommand dispatcher, and the deploy-changed
    broadcast. Composed onto ``TaskConn`` via the two command mixins.
    """

    @property
    def _scheduler(self) -> 'TaskScheduler':
        """The deployment scheduler, created and stored in server state at module init."""
        return self._server._server.app.state.scheduler

    def _org_id(self) -> str:
        """The caller's organisation id — every deployment call is org-scoped."""
        org = getattr(self._account_info, 'organization', None)
        org_id = (org or {}).get('id') if isinstance(org, dict) else getattr(org, 'id', None)
        if not org_id:
            raise PermissionError('Deployments require an organisation membership')
        return org_id

    def _actor(self) -> Dict[str, str]:
        """The audit identity persisted with every action (denormalized)."""
        return {
            'userId': self._account_info.userId,
            'display': getattr(self._account_info, 'displayName', '') or '',
            'email': getattr(self._account_info, 'email', '') or '',
        }

    def _session_snapshot(self) -> Tuple[Tuple[Any, ...], Dict[str, str]]:
        """
        The session a mutating deploy handler acts for, read before its first await.

        A second ``auth`` on the connection replaces ``_account_info`` while a
        handler may be suspended: one that reads its org before an await and
        its actor after it would write one session's org beside another's
        actor. A handler takes this snapshot with its org (no await between),
        writes every audit identity from it, and calls
        ``_require_same_session`` before each effect and its reply. What it
        holds is the session's standing (``session_standing``): a
        refresh of the same person's token with the same rights is no change,
        so a deploy that spans one is made and answered.

        Returns:
            ``(standing, actor)``: the session's standing and the audit identity (``_actor``).
        """
        return session_standing(getattr(self, '_account_info', None)), self._actor()

    def _require_same_session(self, standing: Tuple[Any, ...], done: str = '') -> None:
        """
        Refuse once another principal holds the session a deploy handler snapshotted.

        Args:
            standing: The standing ``_session_snapshot`` returned.
            done: The refusal once the handler's change was made ('' before
                it): it says what stands, never "send it again", which would
                make the change twice.

        Raises:
            SessionChanged: The session changed: nothing more is written and
                no reply goes to the next session.
        """
        require_standing(self, standing, done or _DEPLOY_SESSION_CHANGED)

    def _registry_id(self, project_id: Any) -> str:
        """
        The registry name a client's ``projectId`` argument addresses.

        A ``.pipe`` file carries only the SHORT pipe id; the name a pipe is
        registered, published and resolved under is ``developerId.pipeId``,
        the developer id being the one the PUBLISHING organization holds
        (plan 2.3, B37: one namespace per developer id across apps, pipes
        and nodes). Clients therefore send the short id and this door
        composes the stored name from the caller's organization; an id that
        already carries its namespace (an app id, or a pipe name a client
        read back from a registry row) is checked against the caller's
        namespace and passed through.

        Args:
            project_id: The client's ``projectId`` argument.

        Returns:
            The two-segment registry name.

        Raises:
            ValueError: No ``projectId``, or the organization has no developer
                id yet (``developer_id_required`` names the ways to claim one),
                or the name is outside the caller's namespace.
            TaskError: ``TASK_INVALID_ARGUMENT`` when a segment breaks the
                address grammar.
        """
        if not project_id:
            raise ValueError('projectId is required')
        # No organization, no namespace: the membership refusal comes first
        self._org_id()
        developer_id = _developer_id_of(self)
        if '.' in str(project_id):
            full_name = str(project_id)
        else:
            if not developer_id:
                raise ValueError(developer_id_required('Deploying or publishing a pipeline'))
            full_name = f'{developer_id}.{validate_segment(project_id, "projectId")}'
        _assert_owns_namespace(self, full_name)
        return full_name

    def _teams_with(self, perm: str) -> List[str]:
        """Ids of the caller's teams that grant ``perm`` (resolver-expanded)."""
        org = getattr(self._account_info, 'organization', None) or {}
        teams = org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)
        out: List[str] = []
        for team in teams or []:
            team_id = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            if team_id and perm in resolve_team_permissions(self._account_info, team_id):
                out.append(team_id)
        return out

    def _team_names(self) -> Dict[str, str]:
        """The caller's team names by team id (what a handle may name)."""
        org = getattr(self._account_info, 'organization', None) or {}
        teams = org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)
        out: Dict[str, str] = {}
        for team in teams or []:
            team_id = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            name = team.get('name') if isinstance(team, dict) else getattr(team, 'name', None)
            if team_id and name:
                out[str(team_id)] = str(name)
        return out

    def _describe(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """
        A deployment row as THIS caller reads it: its ``audience``, ``rung`` and ``handle`` (plan 2.5).

        The backend's row carries the audience as ``teamId``; the rung
        (``me`` or ``personal`` for a personal space) and the handle (a team
        by the name the caller knows it by) depend on who reads, so they are
        composed here. A client shows the handle and passes the audience
        back unchanged; it parses neither.

        Args:
            row: A deployment row whose ``teamId`` is an audience.

        Returns:
            A copy of the row with the three fields.
        """
        org = getattr(self._account_info, 'organization', None) or {}
        org_id = (org.get('id') if isinstance(org, dict) else getattr(org, 'id', None)) or ''
        described = describe(
            str(row.get('teamId') or ''),
            caller_id=str(self._account_info.userId or ''),
            team_names=self._team_names(),
            org_id=str(org_id),
        )
        return {**row, **described}

    def _with_audience_handle(self, row: Dict[str, Any]) -> Dict[str, Any]:
        """
        A history row whose ``data.audience`` pair carries THIS reader's handle.

        Publish rows store the audience pair and its display name, never a
        handle (``deployment_backend.audience_display``); a handle an older
        row stored is never shown: every reader sees the one the server
        composes for them (``deployment_backend.audience_handle``), or none
        where the pair names no audience.

        Args:
            row: A history row.

        Returns:
            The row, with ``data.audience.handle`` composed when it has an
            audience pair, and a stored handle dropped when the pair decodes
            to no audience; unchanged when it has no ``data.audience``.
        """
        # Step 1: the stored pair, without any handle an older row stored
        data = row.get('data')
        audience = data.get('audience') if isinstance(data, dict) else None
        if not isinstance(audience, dict):
            return row
        pair = {key: value for key, value in audience.items() if key != 'handle'}
        if not pair.get('type'):
            # No type: no audience to compose a handle for
            return {**row, 'data': {**data, 'audience': pair}}

        # Step 2: this reader's handle for the pair
        org = getattr(self._account_info, 'organization', None) or {}
        org_id = (org.get('id') if isinstance(org, dict) else getattr(org, 'id', None)) or ''
        try:
            handle = audience_handle(pair, str(self._account_info.userId or ''), self._team_names(), str(org_id))
        except ValueError:
            # A pair no audience decodes (a legacy row): shown without a handle
            return {**row, 'data': {**data, 'audience': pair}}
        return {**row, 'data': {**data, 'audience': {**pair, 'handle': handle}}}

    def _audience_arg(self, args: Dict[str, Any]) -> Audience:
        """
        Read the ``teamId`` argument of a deploy verb as the audience it names.

        ``teamId`` takes exactly the targets of plan 2.5: ``@me`` (the
        caller's personal space), ``@public`` (the store), ``@<team>`` (one
        of the caller's teams by name, ignoring case: what a person types,
        passed through by the SDKs), or any audience a row or the
        ConnectResult carried (``=team/<tid>``, ``=user/<uid>``, passed back
        unchanged). A bare team id is refused like every other bare word, as
        are the retired ``@team/<...>`` and ``@user`` (each names its
        replacement). ``@org`` and ``=org/<oid>`` name the caller's ACTIVE
        org only. This is the ONE place the door reads the argument;
        everything after it holds a decoded audience.

        Args:
            args: The verb's arguments.

        Returns:
            The decoded audience (``@me`` and a team name already resolved).

        Raises:
            ValueError: No ``teamId``, a form that is no target (a bare team
                id included), or a retired spelling.
            PermissionError: ``@me`` with no authenticated user, a team name
                that names none (or more than one) of the caller's teams, or
                an org other than the active one.
        """
        value = args.get('teamId')
        if not value:
            raise ValueError('teamId is required')
        target = parse_target(str(value))
        if target.kind == 'me':
            if not self._account_info.userId:
                raise PermissionError('Personal (@me) deployments require an authenticated user')
            return parse_audience(user_audience(self._account_info.userId))
        if target.kind == 'public':
            return parse_audience(PUBLIC_AUDIENCE)
        if target.kind == 'org':
            org_id = self._org_id()
            if not org_id or (target.by_id and target.ref != org_id):
                raise PermissionError('An org target names your active organization only')
            return Audience('org', org_id)
        if not target.by_id:
            # A team by name: the caller's own membership, ignoring case
            team_id = team_id_of_name(self._account_info, target.ref)
            if not team_id:
                raise PermissionError(f'You are not a member of a team named {target.ref!r}')
            return Audience('team', team_id)
        return Audience(target.kind, target.ref)

    def _require_team(self, args: Dict[str, Any], perm: str, *, unattended: bool = False) -> str:
        """Extract the REQUIRED deploy target and verify ``perm`` on it.

        Deploy targets are always explicit — there is deliberately no fallback
        to the caller's development team, so a user changing their profile
        assignment can never silently re-target a deployment.

        The returned value is the target's AUDIENCE (plan 2.5), which rides
        every ``team_id`` slot downstream (deployment records, scheduler
        keys, events) under the wire's name for it, ``teamId``.

        ``@me`` (or the caller's own ``=user/<uid>``) is the CALLER's
        PERSONAL space. No team permission applies to your own space — the
        run's billing/secrets team is the ABSOLUTE stamp written at pointer
        time (``_billing_team_of``), never resolved at fire time. Another
        user's space is never a target.

        ``@public`` targets the store (plan 10.1), the audience the
        resolver's ``@public`` rung reads. Who may act on it is the app
        door's rule for the store (``app_deploy._resolve_target``): an
        organization registered as a developer, on a name in its own
        namespace (``_registry_id``); no team grant applies.

        ``@org`` (or the active org's ``=org/<oid>``) targets the org rung
        (plan 3.2): published, disabled, removed and scheduled by org admins
        only, whatever ``perm`` says.

        A team (``=team/<tid>`` or its id) needs ``perm`` on that team.

        ``unattended`` marks the verbs that start or plan a run with no
        caller (a schedule, a run-now): on ``@public`` those are org admins'
        only too, because such a run is the org's (plan 8.3).
        """
        audience = self._audience_arg(args)
        if audience.kind == 'user':
            if audience.id != self._account_info.userId:
                raise PermissionError("Another user's personal space is not a deploy target")
            return user_audience(audience.id)
        if audience.kind == 'public':
            if not _developer_id_of(self):
                raise ValueError('Public publishing requires the organization to be registered as a developer')
            if unattended and not self._is_org_admin():
                raise PermissionError('Only org admins schedule or run a @public publication')
            return PUBLIC_AUDIENCE
        if audience.kind == 'org':
            if not self._is_org_admin():
                raise PermissionError('The org rung is published, disabled, removed and scheduled by org admins only')
            return org_audience(audience.id)
        if audience.kind != 'team':
            raise ValueError(f'Not a deploy target: {compose_audience(*audience)}')
        self.verify_team_permission(audience.id, perm)
        return team_audience(audience.id)

    async def _require_publish_target(self, args: Dict[str, Any], org_id: str, project_id: str) -> Tuple[str, str]:
        """
        The deploy target of a verb that publishes: ``_require_team`` with the publish permission of the
        artifact's own kind (``PUBLISH_PERMISSIONS``).

        One verb points a rung at a pipeline or at a node, and which it is shows only in the registry: the
        first deploy of a name fixes its kind. A team target needs that kind's permission on the team. A
        node needs it on at least one of the caller's teams whatever the target, the caller's own space
        included, because a node is code that runs inside a run. ``@org`` stays the org admins'.

        Args:
            args: The request's arguments (``teamId`` names the target).
            org_id: The caller's org.
            project_id: The registry name being published.

        Returns:
            ``(audience, kind)``: the target's audience and the registry kind (``'pipe'`` or ``'node'``).

        Raises:
            PermissionError: The caller lacks the kind's publish permission where it is needed.
            ValueError: Not a deploy target.
        """
        entries = await account.deployments_versions(org_id, project_id)
        kind = str((entries[0] if entries else {}).get('kind') or 'pipe')
        permission = PUBLISH_PERMISSIONS.get(kind, PUBLISH_PERMISSIONS['pipe'])
        if kind == 'node' and not self._teams_with(permission):
            raise PermissionError(f"Permission '{permission}' denied")
        return self._require_team(args, permission), kind

    def _is_org_admin(self) -> bool:
        """True for org.admin on the caller's org — and for the sys.admin /
        internal superusers (mirrors ``resolve_team_permissions``' rule).
        """
        sys_perms = getattr(self._account_info, 'sysPermissions', []) or []
        if 'sys.admin' in sys_perms or 'internal' in sys_perms:
            return True
        org = getattr(self._account_info, 'organization', None) or {}
        perms = org.get('permissions') if isinstance(org, dict) else getattr(org, 'permissions', None)
        return 'org.admin' in (perms or [])

    def _member_team_ids(self) -> List[str]:
        """Ids of every team the caller is a MEMBER of, permission-agnostic
        (an org.admin's account record already lists every org team).
        """
        org = getattr(self._account_info, 'organization', None) or {}
        teams = org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)
        out: List[str] = []
        for team in teams or []:
            team_id = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            if team_id:
                out.append(team_id)
        return out

    @staticmethod
    def _require_public_artifact_rules(subject: str, *, kind: Any = None, artifact: Any = None) -> None:
        """Store-gate rules that need no stored version: artifact kind and declared roots.

        The one copy of these rules: the one-step ``add(..., deployTo='@public')``
        check and ``_require_store_publishable`` both call it, so both answer alike.
        """
        if kind is not None and str(kind or 'pipe') not in ('pipe', 'node'):
            raise ValueError(
                f'{subject} is an app: point the store at an app with the app door '
                '(rrext_deploy_app publish), which keeps its manifest'
            )
        if isinstance(artifact, dict):
            roots = artifact.get('roots')
            problem = roots_problem(roots)
            if problem:
                raise ValueError(f'{subject} can never start: {problem}')
            if roots:
                raise ValueError(
                    f'{subject} declares roots ({roots_text(roots)}): '
                    'a pipeline that reaches team or org files cannot be published to @public'
                )

    @classmethod
    def _require_public_add_allowed(cls, project_id: str, artifact: Dict[str, Any]) -> None:
        """Refuse a one-step ``add(..., deployTo='@public')`` before storing a version when the store gate cannot pass.

        Checks every store-gate condition already known before ``deployments_publish``
        runs (artifact kind, declared roots, and the review-ladder gate on the born
        state ``'private'``), so a refused one-step publish never leaves an orphaned
        registry version, withdrawn reviews, or audit rows behind.
        """
        cls._require_public_artifact_rules(project_id, kind=artifact.get('kind') or 'pipe', artifact=artifact)
        refusal = publish_block_of(project_id, None, DEFAULT_REVIEW_STATE, True, bool(account.review_ladder))
        if refusal:
            raise ValueError(refusal)

    async def _require_store_publishable(
        self, org_id: str, project_id: str, version: int, *, added: bool = False
    ) -> None:
        """Refuse pointing the store at ``version`` unless the store gate passes.

        The gate is the app door's (``app_deploy.publish_block_of``), read off
        the version's review state, tightened to what the pipe serving gate
        serves: the store serves a pipe only a 'ready' version on every server
        (``pipe_serving_block_of``). With a review ladder that is the approved
        version; without one the pipe door promotes each version to 'ready' as
        it is stored, so a version in any other state never finished its
        deploy. Only a pipe or node version takes this door: an app reaches the
        store through the app door, which keeps its manifest. Every door that can
        point ``@public`` calls this first (``rrext_deploy_pipe deploy`` and
        ``add``'s ``deployTo``).

        Args:
            org_id: The org the version belongs to.
            project_id: The registry name.
            version: The version to point the store at.
            added: The same request added it (``require_whole_artifact``).

        Raises:
            ValueError: The version is not on the rail, is an app's, declares
                roots, records a build that did not end 'ok', has an artifact
                no start could load, or the gate refuses it.
        """
        entries = await account.deployments_versions(org_id, project_id)
        entry = next((e for e in entries if int(e.get('version', 0)) == version), None)
        if entry is None:
            raise ValueError(f'version {version} is not published for {project_id}')
        subject = f'Version {version} of {project_id}'
        self._require_public_artifact_rules(subject, kind=entry.get('kind') or 'pipe')
        state = str(entry.get('state') or DEFAULT_REVIEW_STATE)
        refusal = publish_block_of(project_id, version, state, True, bool(account.review_ladder))
        if not refusal and state != 'ready':
            refusal = (
                f'{subject} is not ready for the store (state {state!r}): its deploy did not finish, so deploy it again'
            )
        if refusal:
            raise ValueError(refusal)

        # A version the platform seeded is born 'ready' and records in its build whether its files were
        # stored (seed_nodes.seed_node): one whose seed stopped or failed has no package for a run to
        # download. A version uploaded through this door records no build, and its state says the same
        refusal = incomplete_build_refusal(project_id, version, build_status_of(entry))
        if refusal:
            raise ValueError(refusal)

        # A pipeline that declares roots reaches team or org trees of its
        # publisher's org: the store serves callers of every org, so it is
        # refused there (plan 2.5)
        artifact = await require_whole_artifact(account, org_id, project_id, version, added=added)
        self._require_public_artifact_rules(subject, artifact=artifact)

    def _billing_team_of(self, team_id: str) -> str:
        """The ABSOLUTE billing team stamped onto a publish at pointer time (plan 8.3).

        A team audience bills itself — unambiguous by construction. A
        personal (@me) audience bills the PUBLISHER's development team, which
        must be one of their membership teams in the session org; without one
        the @me publish REFUSES — billing never guesses, and runs only ever
        read the stamp (they never resolve). The org rung and the store bill
        no team (their runs are the org's, and every caller of them pays for
        their own calls with no ledger team), so they carry no stamp.

        Args:
            team_id: The target's audience (``_require_team``'s result).

        Returns:
            The stamp; '' for an org or store audience.
        """
        audience = parse_audience(team_id)
        if audience.kind == 'team':
            return audience.id
        if audience.kind in ('org', 'public'):
            return ''
        dev_team = getattr(self._account_info, 'devTeam', '') or ''
        if not dev_team or dev_team not in self._member_team_ids():
            handle = compose_handle(team_id, caller_id=str(self._account_info.userId or ''))
            raise PermissionError(
                f'Publishing to {handle} needs your development team set in this organization — pick one in your profile'
            )
        return dev_team

    def _visible_team_ref(self, args: Dict[str, Any]) -> str:
        """Extract a READ's addressed scope under the VISIBILITY model.

        An org admin can see anything deployed anywhere — any team, any
        user's personal space. A regular user can see their OWN personal
        space (``teamId='@me'`` or their own ``=user/<uid>``), the
        organization's store publications (``teamId='@public'``) and the
        teams they are a MEMBER of — membership alone grants read
        visibility; the task.* grants gate actions, not sight.

        Returns:
            The addressed audience.
        """
        audience = self._audience_arg(args)
        if audience.kind == 'public':
            return PUBLIC_AUDIENCE
        if audience.kind == 'org':
            return org_audience(audience.id)
        if audience.kind == 'user':
            if audience.id == self._account_info.userId or self._is_org_admin():
                return user_audience(audience.id)
            raise PermissionError("Another user's personal deployments are visible to org admins only")
        if audience.kind != 'team':
            raise ValueError(f'Not a deployment scope: {compose_audience(*audience)}')
        if self._is_org_admin() or audience.id in self._member_team_ids():
            return team_audience(audience.id)
        raise PermissionError(f'No membership in team {audience.id!r}')

    async def _notify_deploy_changed(
        self, org_id: str, team_id: str, project_id: str, action: str, kind: str = 'pipe'
    ) -> None:
        """Push an org-scoped invalidation event for a deployment mutation.

        Delegates to the ONE shared builder (``deploy_events``) so the
        event body can never drift from the scheduler's producer. Clients
        treat it as CACHE INVALIDATION, never as data — receivers re-fetch
        the record; this is what replaces the deploy surfaces' polling.
        Best-effort: a failed broadcast never fails the mutation.
        """
        # Disable/remove is the kill switch: every run resolved through the
        # deployment releases its hold before anyone is told
        await release_deployment_holds(self._server, org_id, team_id, project_id, action)
        # Only a node's public binding change can change declared credential types.
        # Pipe mutations on @public never alter node declarations and must not trigger
        # a full-org node scan.
        if kind == 'node' and team_id == PUBLIC_AUDIENCE and action in ('deploy', 'enabled', 'disabled', 'removed'):
            from .. import node_store

            await node_store.public_binding_changed(org_id)
        await broadcast_deploy_changed(self._server, org_id, team_id, project_id, action)

    async def _dispatch_deploy(self, request: Dict[str, Any], handlers: Dict[str, Any], label: str) -> Dict[str, Any]:
        """Route ``arguments.subcommand`` to a handler in ``handlers``.

        Shared by ``on_rrext_deploy`` and ``on_rrext_deploy_pipe``. Permission
        checks live in each handler because they differ per subcommand and per
        addressed team.

        A handler's failure goes back only to the session that asked:
        the session's standing is read before the handler runs, and a failure
        raised after another principal took the connection (a content write,
        the store gate, any registry call) reaches the replacing session as
        ``SessionChanged``, never as the error, whose text names the previous
        session's versions, states and storage. What the handler did before
        it failed stands (a version it marked failed stays so). So does its
        answer: a read that awaited the registry and then described
        its rows with the connection's identity (``_describe``, the audience
        handles) would describe one session's rows with the next session's
        teams; once another principal holds the connection, no answer is
        sent (``session_standing``: a refresh of the same person with the
        same rights still gets it).
        """
        standing = session_standing(getattr(self, '_account_info', None))
        subcommand = None
        try:
            args = request.get('arguments') or {}
            subcommand = args.get('subcommand')
            if not subcommand:
                raise ValueError('Subcommand is required')
            if handler := handlers.get(subcommand):
                reject_lone_surrogates(args)
                response = await handler(request, args)
                # Another principal gets no answer, while a refresh of the same person's session with the
                # same rights still does. Only a read's refusal may say to send it again: a handler that
                # may write can have written before it answered (an error it returned included)
                require_standing(
                    self,
                    standing,
                    _DEPLOY_READ_SESSION_CHANGED if subcommand in _READ_SUBCOMMANDS else _DEPLOY_MAY_HAVE_CHANGED,
                )
                return response
            raise ValueError(f'Unknown subcommand: {subcommand}')
        except SessionChanged:
            self.debug_message(f'{label} operation refused: the session changed')
            raise
        except Exception as e:
            self.debug_message(f'{label} operation failed: {str(e)}')
            if not standing_holds(self, standing):
                # Another principal holds the connection (a refresh of the same person's token is no
                # change: the error stands as it is). Nothing tells how far the handler got before it failed: a read changed nothing, while
                # anything else may have stored what it was writing (a version, its state, its audit)
                read = subcommand in _READ_SUBCOMMANDS
                raise SessionChanged(_DEPLOY_SESSION_CHANGED if read else _DEPLOY_MAY_HAVE_CHANGED) from None
            raise


# =============================================================================
# DEPLOY COMMANDS MIXIN — rrext_deploy (the generic rail door)
# =============================================================================


class DeployCommands(_DeployBase):
    """
    DAP router for the ``rrext_deploy`` command — the GENERIC, kind-agnostic
    rail door.

    ``add`` uploads a deployment (pipe|app|node) as an immutable registry
    version; ``versions``/``artifact``/``history`` read the rail. Every handler
    resolves the caller's org, verifies the team permission the action needs,
    then calls the account module's virtual ``deployments_*`` interface — so
    OSS and SaaS behave identically from here down.
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the generic-rail subcommand handler lookup table."""
        # Only the kind-agnostic rail verbs live here; pipe control is on
        # DeployPipeCommands (cmd_pipe.py). All other state (account info,
        # server, transport) lives on TaskConn via the other mixins.
        self._deploy_subcommand_handlers = {
            'add': self._deploy_add,
            'delete': self._deploy_delete,
            'versions': self._deploy_versions,
            'artifact': self._deploy_artifact,
            'history': self._deploy_history,
            'failures': self._deploy_failures,
            'uses': self._deploy_uses,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_deploy(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Handle DAP ``rrext_deploy`` — the GENERIC, kind-agnostic rail door.

        Subcommands: ``add`` (upload a pipe|app|node deployment), the rail
        reads ``versions``/``artifact``/``history``/``failures``, and ``uses``
        (the check before a publish). Pipe-specific control lives on
        ``rrext_deploy_pipe``; app control on ``rrext_deploy_app``.
        """
        return await self._dispatch_deploy(request, self._deploy_subcommand_handlers, 'Deploy')

    # =========================================================================
    # ADD (deploy code to the server)
    # =========================================================================

    async def _deploy_add(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The ONE rail door: deploy any kind of object onto the server.

        Kind dispatch: ``kind='pipe'`` (default — v0 clients send none) takes
        the pipeline-dict path below; ``kind='app'`` routes to the app branch
        (zip transport, unpacked at receipt) in ``ai.account.app_deploy``.
        """
        kind = str(args.get('kind') or 'pipe')
        if kind == 'app':
            from ai.account.app_deploy import handle_app_add

            return await handle_app_add(self, request)
        if kind == 'node':
            return await self._deploy_add_node(request, args)
        if kind != 'pipe':
            raise ValueError(f"Unknown deploy kind: {kind!r} (use 'pipe', 'app' or 'node')")
        return await self._deploy_add_pipe(request, args)

    async def _deploy_add_pipe(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """Snapshot the pipeline into the org registry; optionally deploy in one step.

        Every version carries a ``store`` block: a pipeline sent without one
        is stored with the default block (``default_store_block``), so its
        version has a listing manifest like any other.

        ``deployTo`` (an optional target, as ``teamId`` takes on ``deploy``:
        ``@me``, ``@<team>``, ``=team/<tid>``, ``@public``) is the
        OSS/two-man convenience: publish and point that target at the new
        version in a single call. The target and every pre-write ``@public``
        store-gate rule (kind, declared roots, review ladder) are checked
        before anything is written, so a refused target leaves the registry
        untouched; ``_require_store_publishable`` still runs as a post-write
        backstop on the stored version's final state.

        The pipeline's components are checked against the nodes it names, as
        the rail serves them to the publisher, read first; a session replaced
        while they were read is refused before anything is written. What the
        version uses is read from those nodes and stored in its metadata
        under ``uses`` (``connection_uses.uses_of``), in place of any the
        caller sent; the reply's ``artifact`` carries it, and with
        ``deployTo`` the reply's ``unavailable`` names the uses the target's
        levels provide no connection for. Every
        write names the org and actor of one session snapshot, taken after
        that read and before the next await. A session replaced on the
        connection while the version was stored is refused
        (``SessionChanged``) after the version's audit row: no one-step
        deploy and no reply.
        """
        # Publishing puts an inert artifact in the org registry — gate it on
        # holding task.control SOMEWHERE (anyone who could deploy it anyway).
        if not self._teams_with('task.control'):
            raise PermissionError("Permission 'task.control' denied")

        # The BUNDLE (plan 9, C.17b): the binary ``data`` frame is the zip of
        # the pipeline folder — the pipe at its root plus the files its store
        # block declares and the readme references. The pipe inside it IS the
        # artifact; a ``pipeline`` dict sent beside it must be the same pipe.
        # Without a zip the dict is the artifact alone (the SDK and CI door).
        bundle = None
        data = args.get('data')
        if data is not None:
            if not isinstance(data, (bytes, bytearray)):
                raise ValueError('data must be the pipeline bundle zip (binary frame), not text')
            pre_bundle_standing = session_standing(getattr(self, '_account_info', None))
            bundle = await asyncio.to_thread(read_pipe_bundle, bytes(data))
            require_standing(self, pre_bundle_standing, _DEPLOY_SESSION_CHANGED)
            reject_lone_surrogates(bundle.pipeline, root='pipeline')
        pipeline = args.get('pipeline')
        if bundle is not None:
            # The packers fill a missing display name (pipe, then stem) with
            # plain truthiness; the server fills the same way BEFORE the
            # comparison so both sides change together
            if not bundle.pipeline.get('name'):
                bundle.pipeline['name'] = bundle.stem
            if pipeline is None:
                pipeline = bundle.pipeline
            elif json.dumps(_canonical_json(pipeline), sort_keys=True) != json.dumps(
                _canonical_json(bundle.pipeline), sort_keys=True
            ):
                raise ValueError("pipeline differs from the bundle's .pipe - deploy the bundle as it is on disk")
        # One file is one version from Python and from JavaScript, which has
        # no 1.0: both 1.0 and 1 are stored as 1, with one sha256. Versions
        # already stored keep theirs
        pipeline = _canonical_json(pipeline)
        # Shape first, then content: a missing/empty pipeline must report
        # itself, not a misleading "name is required".
        if not isinstance(pipeline, dict) or not pipeline:
            raise ValueError('pipeline is required and must be an object')
        # The pipe door only makes PIPES. A pipeline dict carrying kind:'app'
        # would otherwise be stamped as an app artifact by the backend and
        # skip the app-deploy namespace door — refuse the kind confusion at
        # the source (the publish-time namespace guard is the backstop).
        if str(pipeline.get('kind') or 'pipe') != 'pipe':
            raise ValueError("pipeline.kind must be 'pipe' — deploy apps via rrext_deploy add kind='app'")
        # A name is REQUIRED: pipelineName is what every deploy surface
        # (tabs, sidebar, version strip, grids) renders — a nameless
        # artifact would show as a project GUID forever, since artifacts
        # are immutable.
        if not str(pipeline.get('name') or '').strip():
            raise ValueError('pipeline.name is required — the registry renders it on every deploy surface')
        project_id = pipeline.get('project_id')
        if not project_id:
            raise ValueError('pipeline.project_id is required')
        # The file carries only the SHORT id; the registry name is DERIVED
        # from the actor's developer namespace, never read from the file, so
        # no org can produce another's namespace (plan S7). The namespace
        # guarantee is the same one apps pass; the grammar (dot-free short
        # id, dot-free component ids) is the address grammar. Every registry
        # row below is keyed by the full name; the artifact keeps the short id.
        validate_segment(project_id, 'project_id')
        validate_component_ids(pipeline)
        # The store block (plan 9): every pipe version carries one. A pipe
        # sent without it gets the default block here, after the comparison
        # with the bundle's pipe, so the stored artifact, the manifest and
        # the content stage all see one pipeline. An authored block is
        # checked before any registry write so an unknown key or a bad mode
        # refuses the deploy by name.
        if 'store' not in pipeline:
            pipeline = {**pipeline, 'store': default_store_block()}
        store_block = validate_store_block(pipeline)
        project_id = self._registry_id(project_id)

        caller_meta = args.get('metadata') if isinstance(args.get('metadata'), dict) else {}
        # metadata.build is the SERVER's build lifecycle (stamped by the build
        # worker / seeder; it gates serving). The app door overwrites it; a
        # pipe has no build, so a caller-supplied one is dropped, never stored.
        caller_meta = {k: v for k, v in caller_meta.items() if k != 'build'}
        # The listing manifest the publish row snapshots (plan 9): the store
        # block plus the pipe's own root keys; never a publisher or author
        # (derived, plan S7). It replaces a caller-supplied one: the block is
        # the ONE source of a listing, and `is_listed` reads the manifest's
        # `mode`.
        metadata = {**caller_meta, 'manifest': pipe_manifest(pipeline, store_block)}

        async def write_content(org_id: str, user_id: str, entry: Dict[str, Any]) -> None:
            await write_pipe_content(org_id, user_id, entry, bundle, store_block)

        # What its first start would refuse in a component refuses the publish (deployments_publish): its
        # components are checked against the nodes it names, as the rail serves them to the publisher. One
        # not served is left out, and the check names its provider unknown
        from .. import node_store
        from ..pipeline import is_format_marker

        # What the version uses, read from its nodes as the rail serves them, now and never again. The server's
        # key comes after the caller's metadata: a client that sends `uses` never has it stored as sent
        uses: List[Dict[str, Any]] = []
        # An unmarked pipe is refused by the publish on its format marker: its nodes are not read for it, so it
        # records no uses (read without its rail nodes, a rail node's connection would be missing from them)
        if is_format_marker(pipeline.get('schema')):
            standing = session_standing(getattr(self, '_account_info', None))
            node_store.use(await node_store.resolve(self._account_info, pipeline, strict=False))
            require_standing(
                self,
                standing,
                "The session changed while the pipeline's nodes were read: nothing was added; deploy it again",
            )
            uses = connection_uses.uses_of(pipeline)
        metadata[connection_uses.USES_KEY] = uses
        return await self._add_version(
            request,
            args,
            project_id,
            pipeline,
            metadata,
            write_content,
            go_live_refusal=readme_refusal(*bundle_readme(store_block, bundle)),
        )

    async def _deploy_add_node(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Check an uploaded ``.rrnode`` and store it as the next version of ``<developerId>.<name>``.

        Where nodes run in containers of their own, the answer waits for the node's packages to be prepared
        (``node_bundle.build_bundle``, some minutes at most), and its ``box`` says how the node will run.
        """
        from ai.account.node_bundle import build_bundle, has_endpoint, require_no_build, write_bundle
        from ai.account.node_deploy import (
            inspect_package,
            summary_record,
            write_definition_file,
            write_package,
            write_requirement_files,
        )

        # A node is code that runs inside a run, so uploading one needs the node publish permission on at
        # least one team, whatever rung it is then pointed at, the caller's own space included
        permission = PUBLISH_PERMISSIONS['node']
        if not self._teams_with(permission):
            raise PermissionError(f"Permission '{permission}' denied")
        data = args.get('data')
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError('data (the .rrnode) is required as a binary frame')
        data = bytes(data)
        # The session the permission above was checked on, and its developer id, read before the first await.
        # A second `auth` may replace it during any read below: the version would then be stored for the
        # replacing session, which never passed that check, and name it as the publisher. Checked again after
        # the reads
        standing = session_standing(getattr(self, '_account_info', None))
        developer_id = _developer_id_of(self)
        # The package checks compile every Python source in it: on a worker thread, so no other connection waits
        node = await asyncio.to_thread(inspect_package, data, developer_id)
        # The row also holds the node's summary (the list of nodes reads it) and its credential declaration,
        # from its own definition as the engine expands it: one the engine refuses refuses the upload
        node.update(await asyncio.to_thread(summary_record, node))
        artifact = {'kind': 'node', 'nodeId': node['nodeId'], 'module': node['module'], 'sha256': node['sha256']}

        # A node the platform seeds keeps its name: an upload under it would stand beside the seeded
        # versions, and a pipeline that names the node would then run whichever the rail pointed at. On a
        # standalone server every upload is in the platform's namespace, so this is what keeps them apart
        from ai.account.seed_apps import SEED_COMMENT
        from ai.account.seed_nodes import seeded_node_ids

        # Whether the account lets this org publish the node, asked as a run that names it asks. An answer
        # that cannot be read raises, and nothing is added
        from ..custom_node_control import parse_policy

        policy = parse_policy(
            await account.custom_node_policy(
                self._org_id(), str(getattr(self._account_info, 'userId', '') or ''), [node['nodeId']]
            )
        )
        if policy.refusal:
            raise PermissionError(policy.refusal)

        seeded = await account.deployments_versions(self._org_id(), self._registry_id(node['nodeId']))
        # No await from here to the snapshot _add_version takes: it is the session that passed the check
        require_standing(
            self, standing, 'The session changed while the node was checked: nothing was added; upload it again'
        )
        if any(entry.get('comment') == SEED_COMMENT for entry in seeded or []) or node['nodeId'] in seeded_node_ids():
            raise ValueError(
                f'{node["nodeId"]} is a node the platform provides: an upload may not take its name. '
                'Choose another name for the node.'
            )

        def_name = next(iter(sorted(node['services'])))
        definition = node['services'][def_name]
        # Keep meta.json lean (matching seeded nodes): store only the definition
        # filename pointer and the already-computed summary/declaration inline,
        # writing the full services.json under dist/ alongside requirement files.
        stored_node = {k: v for k, v in node.items() if k not in ('services', 'icons')}
        stored_node['definition'] = def_name
        stored_node['uploaded'] = True

        # The build runs the uploader's code in a container, so it is one of the org's starts this hour: uploads
        # without end are not free of the limits a run has. A node with an IEndpoint has no build: nothing starts
        # for it, so it is no start
        launcher = self._node_launcher()
        built = getattr(launcher, 'isolated', None) is True and not has_endpoint(node['module'], data)
        settle_start = None
        if policy.starts_per_hour is not None and built:
            used = self._server._custom_nodes
            await used.read_usage(self._org_id())
            # The start is counted, and the build made, for the organization the policy was read for
            require_standing(
                self, standing, 'The session changed while the node was checked: nothing was added; upload it again'
            )
            if used.starts_in_hour(self._org_id()) >= policy.starts_per_hour:
                raise PermissionError(
                    f'This account starts custom nodes {policy.starts_per_hour} times an hour, uploads included, and '
                    'that is used up. Nothing was added. Try again later.'
                )
            # An upload refused because another is being built starts nothing, and is not counted
            require_no_build(self._org_id())
            # Kept from here, so that nothing else takes its place, and counted as the build's container is asked
            # for: a build that fails before that (no room for its files, no free place to build) started nothing
            settle_start = used.hold_start(self._org_id())

        # The node's packages, before the version exists: one whose packages cannot be prepared adds none
        try:
            box, bundle = await build_bundle(
                launcher, self._org_id(), node['module'], data, settle_start and (lambda: settle_start(True))
            )
        finally:
            if settle_start is not None:
                settle_start(False)
        if box is not None:
            stored_node['box'] = box

        async def write_content(org_id: str, user_id: str, entry: Dict[str, Any]) -> None:
            await write_package(org_id, user_id, entry, data)
            if bundle is not None:
                await write_bundle(org_id, user_id, entry, bundle)
            # Its definition and requirement files apart from the package: read on demand without opening the zip
            await write_definition_file(entry, def_name, definition)
            await write_requirement_files(entry, node['module'], data)

        try:
            require_standing(
                self, standing, "The session changed while the node's packages were prepared: nothing was added"
            )
            answer = await self._add_version(
                request, args, self._registry_id(node['nodeId']), artifact, {'node': stored_node}, write_content
            )
        finally:
            if bundle is not None:
                os.remove(bundle)
        if box is not None:
            answer['body']['box'] = {'route': box['route'], 'reasons': box['reasons']}
        return answer

    def _node_launcher(self) -> Any:
        """The runtime of the boxes of this server's custom nodes; None where it starts none, and an upload is only stored."""
        from ..types import TaskError

        try:
            # Where every task runs in a container, a node runs in its task's: no bundle is ever used
            return self._server.custom_node_launcher() if self._server._starts_boxes() else None
        except TaskError:
            return None

    async def _add_version(
        self,
        request: Dict[str, Any],
        args: Dict[str, Any],
        project_id: str,
        artifact: Dict[str, Any],
        metadata: Dict[str, Any],
        write_content: Callable[[str, str, Dict[str, Any]], Awaitable[None]],
        go_live_refusal: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store ``artifact`` as the next version of ``project_id``, then point ``deployTo`` at it when asked.

        Shared by the pipe and node doors; each passes the content writer for
        its kind, called with the snapshot's org and user id and the new entry.
        ``go_live_refusal`` says why the version may not be pointed at any
        audience (a pipe's README rule): a ``deployTo`` is then refused once
        its target is authorized, before anything is written.
        """
        full_name = project_id

        # The seeders mark the versions they mint with this comment, and the mark is read as "the platform
        # seeded this" (a seeded node keeps its name, a seeder looks for its own versions): no caller writes it
        from ai.account.seed_apps import SEED_COMMENT

        comment = str(args.get('comment') or '')
        if comment == SEED_COMMENT:
            raise ValueError(f'comment may not be {SEED_COMMENT!r}: the platform marks the versions it seeds with it')

        # ONE snapshot of the session, with no await before it or before the
        # registry write: every write below (the registry row, its
        # content, its state, the audit row, the one-step deploy) names this
        # session's org and actor, never the next one's, and once a second
        # `auth` replaced the session the one-step deploy and the reply are
        # refused (the check after the audit row)
        standing, actor = self._session_snapshot()
        user_id = actor['userId']

        # The one-step deploy's target, read and authorized BEFORE the
        # registry write (the same checks as rrext_deploy_pipe deploy, the
        # pointer-time billing stamp included): a retired or foreign target
        # must not leave a new version, withdrawn reviews and a change
        # notification behind. _require_team owns the @me resolution and the
        # check of the kind's publish permission on a team target (it reads
        # teamId off the mapping it is handed)
        deploy_team = billing_team = ''
        if args.get('deployTo'):
            deploy_team = self._require_team(
                {'teamId': str(args['deployTo'])}, PUBLISH_PERMISSIONS[str(artifact.get('kind') or 'pipe')]
            )
            billing_team = self._billing_team_of(deploy_team)
            if go_live_refusal:
                raise ValueError(go_live_refusal)
            if deploy_team == PUBLIC_AUDIENCE:
                self._require_public_add_allowed(project_id, artifact)

        org_id = self._org_id()
        # Born state (plan S8): every version is born 'private' (team and
        # personal rungs serve it; @public needs 'ready' after review). On a
        # server WITHOUT a review ladder the developer IS the admin, so the
        # version is promoted to 'ready' below, once its content is stored:
        # born 'private' first so a failed content write can always land on
        # 'failed' (there is no edge out of 'ready').
        # From here on the version exists, whatever becomes of the rest: every
        # way out tells the org, after its state was marked, so a failed
        # version shows on every open rail as a good one does
        published_version = False
        try:
            async with upload_lease(org_id, account=account):
                entry = await account.deployments_publish(
                    org_id,
                    project_id,
                    artifact,
                    actor,
                    comment=comment,
                    metadata=metadata,
                )
                published_version = True
                # The version as stored, its record of what it uses included: a later state change answers its row alone
                published = entry
                # The content beside the artifact: the files the block declares and
                # the readme references, in their layout. The registry row was
                # allocated first because the version names the content paths; a
                # declared file the zip lacks, or a failed write, flips the row
                # 'failed' (the rail refuses to serve that state) and surfaces the
                # cause by name, as the app door does.
                upload_key = (org_id, project_id, int(entry['version']))
                _UPLOADING_VERSIONS.add(upload_key)
                try:
                    try:
                        await write_content(org_id, user_id, entry)
                    except BaseException as exc:
                        try:
                            await asyncio.shield(
                                account.set_artifact_state(org_id, project_id, entry['version'], 'failed', actor)
                            )
                            marked = 'marked failed'
                        except Exception as flip_exc:
                            debug(f'[DEPLOY] could not flip {project_id} v{entry["version"]} to failed: {flip_exc}')
                            marked = f'could not be marked failed: {flip_exc}'
                        if not isinstance(exc, Exception):
                            raise
                        raise ValueError(
                            f'deploy failed while storing the bundle content (version {entry["version"]} {marked}): {exc}'
                        ) from exc
                    if not account.review_ladder:
                        # No reviewer exists: the deployer's version is approved as it is
                        # stored, the same posture the app door takes on OSS
                        entry = await account.set_artifact_state(org_id, project_id, entry['version'], 'ready', actor)
                finally:
                    _UPLOADING_VERSIONS.discard(upload_key)
            if account.review_ladder:
                await self._withdraw_stale_submissions(org_id, project_id, int(entry['version']), actor)
            await account.audit(
                user_id,
                'deploy',
                'deploy_add',
                request_data={'projectId': project_id, 'version': entry['version']},
                org_id=org_id,
            )
        finally:
            if published_version:
                await self._notify_deploy_changed(org_id, '', project_id, 'add')

        # The resolved org rides every deploy response (B1 transparency):
        # the caller always sees which organization the registry write
        # landed in — cross-org targeting goes through an org switch.
        body: Dict[str, Any] = {
            'artifact': connection_uses.with_uses(entry, published),
            'orgId': org_id,
            'fullName': full_name,
        }

        # The version, its content, its state and its audit row are behind,
        # all under the snapshot's org and actor: the version exists and its
        # audit row says who added it. A second `auth` that replaced the
        # session meanwhile is refused the rest: the one-step deploy
        # is not made on the previous session's authority, and the reply
        # (the artifact, the org) never goes to the next session
        # The refusals say what stands: sending the request again would add another version
        session_changed = (
            'The session changed after the version was added, so it was not deployed and its answer was '
            'not sent: deploy that version from the deployment rail'
        )
        require_standing(self, standing, session_changed)
        if deploy_team:
            # One-step add+deploy onto the target read above. Pre-write checks
            # already refused known @public blocks (roots, kind, review ladder);
            # _require_store_publishable remains as the post-write backstop on
            # the stored version's final state and build status.
            if deploy_team == PUBLIC_AUDIENCE:
                version = int(entry['version'])
                before = await look_at_rung(account, org_id, deploy_team, project_id)
                await self._require_store_publishable(org_id, project_id, version, added=True)
                now = await look_at_rung(account, org_id, deploy_team, project_id)
                require_standing(self, standing, session_changed)
                require_not_overtaken(project_id, version, before, now, added=True)
            dep = await account.deployments_deploy(
                org_id, deploy_team, project_id, entry['version'], actor, billing_team
            )
            self._scheduler.sync(org_id, dep)
            # Told first, and described last: the row is written for the session that asked, which may have ended
            # while the pointer moved, and everyone who watches learns of the move all the same
            kind = str(entry.get('kind') or artifact.get('kind') or 'pipe')
            await self._notify_deploy_changed(org_id, deploy_team, project_id, 'deploy', kind=kind)
            # Which of the connections the version uses the target's people have none of: a warning, never a
            # refusal. Imported here: task_consent imports the task package's modules this one does
            from ..task_consent import publication_subject

            used = await connection_uses.publication_uses(
                published,
                deploy_team,
                org_id=org_id,
                account_info=self._account_info,
                subject=publication_subject(org_id, project_id, int(entry['version'])),
            )
            if 'unavailable' in used:
                body['unavailable'] = used['unavailable']
            self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
            body['deployment'] = self._describe(dep)
        return self.build_response(request, body=body)

    async def _withdraw_stale_submissions(
        self, org_id: str, project_id: str, new_version: int, actor: Dict[str, str]
    ) -> None:
        """Withdraw every OLDER version of the name still in review (submit -> private).

        Deploying supersedes pending reviews (plan S8, the app door's rule):
        a new version makes older submissions stale by definition, and
        leaving them queued spends review effort on code that is already
        replaced, or approves a version the publisher moved past. Best-effort
        per row: the deploy itself already succeeded.

        Args:
            org_id: The deploying session's org.
            project_id: The registry name.
            new_version: The version just added.
            actor: The deploying session's audit identity (``_actor``), read
                with its snapshot: every withdrawal names who deployed, never
                a session that replaced theirs meanwhile.
        """
        try:
            rail = await account.deployments_versions(org_id, project_id)
        except Exception:
            rail = []
        for row in rail:
            row_version = int(row.get('version', 0))
            if row_version >= new_version or str(row.get('state') or '') != 'submit':
                continue
            try:
                await account.set_artifact_state(org_id, project_id, row_version, 'private', actor)
                debug(
                    f'[DEPLOY] withdrew the stale review of {project_id} v{row_version} (superseded by v{new_version})'
                )
                # The stale version left the queue: reviewer badges drop it live
                await broadcast_review_state(self._server, org_id, project_id, row_version, 'private')
            except Exception as exc:
                debug(f'[DEPLOY] could not withdraw {project_id} v{row_version}: {exc}')

    # =========================================================================
    # DELETE (remove one deployed version from the server)
    # =========================================================================

    async def _deploy_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The ONE delete door: remove a deployed version of any kind (plan 2.3).

        Apps and pipes alike address the registry name + version. The
        account layer refuses while anything points at the version (a rung
        pins it, it is in review, its build is queued/running) and
        otherwise removes ALL of its storage — the registry JSON, the whole
        sibling content dir, the registry entry — leaving the history's
        deploy line plus a delete line; the number is never reused.

        Permission: the deploy permission on the artifact's org, i.e. the
        gate ``add`` applies — ``task.control`` on at least one membership
        team (an org admin holds it on every team). Deleting is destructive
        for every rung that could later be pointed at the version, so the
        org-open posture the app add verb takes is deliberately NOT enough
        here.
        """
        project_id = self._registry_id(args.get('projectId'))
        version = args.get('version')
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ValueError('version is required and must be a positive integer')
        if not self._teams_with('task.control'):
            raise PermissionError("Permission 'task.control' denied")
        org_id = self._org_id()
        # The org and the actor of one session: the delete is the first
        # await, so the audit row names who deleted, never a session that
        # replaced theirs meanwhile, and that session gets no reply
        standing, actor = self._session_snapshot()

        body = await account.deployments_delete_version(org_id, project_id, version, actor)
        await account.audit(
            actor['userId'],
            'deploy',
            'deploy_delete',
            request_data={'projectId': project_id, 'version': version},
            org_id=org_id,
        )
        # Registry rails re-fetch on the org-scoped signal (nothing served
        # the version, so there is no hold to release and no scheduler row)
        await self._notify_deploy_changed(org_id, '', project_id, 'delete')
        self._require_same_session(standing, done=_DEPLOY_DONE_SESSION_CHANGED)
        body = {**body, 'orgId': org_id}
        return self.build_response(request, body=body)

    # =========================================================================
    # READS
    # =========================================================================

    async def _deploy_versions(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The org-registry versions of a project (the version strip)."""
        project_id = self._registry_id(args.get('projectId'))

        # Registry reads need org membership only (_org_id raises without
        # one) — any user in the org can see what is deployed.
        versions = await account.deployments_versions(self._org_id(), project_id)
        # Each version with its record of what it uses, when it has one
        versions = [connection_uses.with_uses(entry, entry) for entry in versions]
        # Envelope over the (per-project, bounded) registry list.
        body = paginate_rows(
            versions,
            args,
            searchable_keys=('pipelineName', 'comment'),
            default_sort=('version', 'desc'),
            tiebreak_key='version',
        )
        return self.build_response(request, body=body)

    async def _deploy_uses(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        The check before a publish: what publishing to ``teamId`` would answer of the connections, changing nothing.

        For a version (``projectId`` and ``version``), the version's record of what it uses, as the publish
        (``rrext_deploy_pipe deploy``) answers it. For a pipeline not yet a version (``pipeline``, its body), what
        it uses read from its nodes as the rail serves them to the caller, as the add that publishes it
        (``rrext_deploy add`` with ``deployTo``) records and answers it. Both answer through
        ``connection_uses.audience_uses``, the publish replies' own function.

        The caller is refused as that publish refuses them: for a version, the publish permission of its kind on
        the target (``_require_publish_target``); for a body, ``task.control`` on one of their teams and the pipe
        publish permission on the target (``_require_team``); for a personal target, a development team set
        (``_billing_team_of``).

        Args:
            request: The DAP request.
            args: ``teamId`` (the target, as ``deploy`` takes it) and either ``projectId`` with ``version`` or
                ``pipeline``.

        Returns:
            The response whose body is ``{uses, unavailable}``: ``unavailable`` the entries of ``uses`` no
            connection at the target's levels provides, each with its ``reason``. No ``unavailable`` when nothing
            can be said of it; neither key for a version that records nothing.

        Raises:
            PermissionError: The caller could not publish there.
            ValueError: No target, a version that is not on the rail, or a ``pipeline`` that is not an object.
        """
        # Imported here: task_consent imports the task package's modules this one does
        from ..task_consent import publication_subject

        org_id = self._org_id()
        pipeline = args.get('pipeline')
        # A working copy is no publication yet: no grant names it
        subject = None
        if pipeline is not None:
            # A working copy: the add door's checks of the caller, then its pipeline read as that door reads it
            if not isinstance(pipeline, dict) or not pipeline:
                raise ValueError('pipeline must be an object')
            if not self._teams_with('task.control'):
                raise PermissionError("Permission 'task.control' denied")
            team_id = self._require_team(args, PUBLISH_PERMISSIONS['pipe'])
            self._billing_team_of(team_id)
            from .. import node_store

            node_store.use(await node_store.resolve(self._account_info, pipeline, strict=False))
            uses = connection_uses.uses_of(pipeline)
        else:
            # A version: the deploy door's checks of the caller, then the version's record
            project_id = self._registry_id(args.get('projectId'))
            version = args.get('version')
            if not isinstance(version, int) or isinstance(version, bool):
                raise ValueError('version is required and must be an integer')
            team_id, _kind = await self._require_publish_target(args, org_id, project_id)
            self._billing_team_of(team_id)
            entries = await account.deployments_versions(org_id, project_id)
            entry = next((e for e in entries if int(e.get('version', 0)) == version), None)
            if entry is None:
                raise ValueError(f'version {version} is not published for {project_id}')
            uses = connection_uses.recorded_uses(entry)
            subject = publication_subject(org_id, project_id, version)
        body = await connection_uses.audience_uses(
            uses, team_id, org_id=org_id, account_info=self._account_info, subject=subject
        )
        return self.build_response(request, body=body)

    async def _deploy_artifact(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """One immutable artifact's pipeline JSON, sha256-verified on load.

        The read-only DESIGN render and the file-less deployment tab are
        built from this: the registry is the source of truth for what a
        deployed version IS — never a local file, never a running task.
        """
        project_id = self._registry_id(args.get('projectId'))
        version = args.get('version')
        if not isinstance(version, int) or isinstance(version, bool):
            raise ValueError('version is required and must be an integer')

        # The artifact BODY is the full pipeline JSON: prompts and node configuration that can carry
        # literal sensitive values. Only the readers _may_read_artifact admits see it; anyone else is
        # answered exactly as for a version that does not exist, so a refusal says nothing of the project
        org_id = self._org_id()
        standing, _actor = self._session_snapshot()
        missing = f'{project_id} v{version}: not in the registry'
        if not await self._may_read_artifact(org_id, project_id, version):
            raise StorageError(missing)
        # The gate's answer is the session it read; another principal that took the connection meanwhile is
        # answered as a missing version too, and the body never goes to it
        if not standing_holds(self, standing):
            raise StorageError(missing)
        body = await account.deployments_artifact(org_id, project_id, version)
        if not standing_holds(self, standing):
            raise StorageError(missing)
        return self.build_response(request, body=body)

    async def _may_read_artifact(self, org_id: str, project_id: str, version: int) -> bool:
        """
        Whether the caller may read one deployed version's artifact.

        A version is one immutable copy shared by every audience that points at it, so it has no
        owning team. The gate never admits a caller the earlier rule refused, and narrows from it:

        1. ``task.monitor`` on some team of the organization, or org admin: refused otherwise, as
           before. Nothing below can admit a caller this refuses (a scoped key without the grant
           included).
        2. An org admin reads every version.
        3. The publisher of exactly this version (its ``publishedBy``) reads it: they wrote the bytes.
        4. Otherwise a pointer someone ELSE set admits: a row of the project's history in the
           audience of a team on which the caller holds ``task.monitor``, whose actor is not the
           caller. A pointer the caller set themselves never admits them (any member may point their
           own space, and a team they hold control of, at any project of the organization), and a
           personal, @org or @public row admits no one. Each row is checked here, never by the list
           filter alone, over every page.

        A version that does not exist is decided as any other; the read that follows reports it
        missing.

        Args:
            org_id: The caller's organization.
            project_id: The project's registry id.
            version: The version asked for.

        Returns:
            True when the caller may read it.
        """
        # Step 1: the session read once, before the first await (a second auth may replace it while
        # this is suspended); the earlier rule first: no task.monitor anywhere, not an admin, refused
        is_admin = self._is_org_admin()
        monitored = self._teams_with('task.monitor')
        if not is_admin and not monitored:
            return False

        # Step 2: an org admin reads every version
        if is_admin:
            return True

        # Step 3: the publisher of exactly this version
        user_id = str(getattr(self._account_info, 'userId', '') or '')
        if user_id:
            for entry in await account.deployments_versions(org_id, project_id):
                if entry.get('version') != version:
                    continue
                by = entry.get('publishedBy')
                if isinstance(by, dict) and str(by.get('userId') or '') == user_id:
                    return True
                break

        # Step 4: a pointer someone else set, on a team the caller monitors. The filter narrows the
        # read on both editions (a list is set membership); every row is still checked, since a row
        # without the filtered key, or a backend that skips the filter, must admit nobody
        audiences = {team_audience(team_id) for team_id in monitored}
        page_size = 100
        page = 1
        while True:
            trail = await account.deployments_history(
                org_id,
                project_id,
                None,
                {'filters': {'teamId': sorted(audiences)}, 'page': page, 'page_size': page_size},
            )
            rows = trail.get('rows') if isinstance(trail, dict) else None
            if not isinstance(rows, list) or not rows:
                return False
            for row in rows:
                if not isinstance(row, dict) or row.get('teamId') not in audiences:
                    continue
                # Only a row that SET a pointer (a deploy or a rollback) says who pointed the team here; a state
                # change (disable, enable, remove) by someone else never turns the caller's own pointer into theirs
                if row.get('action') not in _POINTER_SETTING_ACTIONS:
                    continue
                actor = row.get('actor')
                actor_id = str(actor.get('userId') or '') if isinstance(actor, dict) else ''
                # A row with no actor, or the caller's own, admits nobody
                if actor_id and actor_id != user_id:
                    return True
            total = trail.get('total')
            if not isinstance(total, int) or page * page_size >= total:
                return False
            page += 1

    async def _deploy_history(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """The immutable audit trail for a project (optionally one team's)."""
        project_id = self._registry_id(args.get('projectId'))
        # Unscoped history needs org membership only; a team-scoped trail
        # goes through the visibility model (admin: any scope; user: own
        # personal space + member teams).
        team_id = self._visible_team_ref(args) if args.get('teamId') else None

        # Paging happens in the BACKEND (SQL on saas): the trail is
        # append-only and unbounded, so it is never fully materialized here.
        # A failure row's record is not this read's, so nothing of it may decide the answer: a filter or a sort on
        # `data` is left out before the backend matches (_without_data_matching)
        body = await account.deployments_history(self._org_id(), project_id, team_id, _without_data_matching(args))

        # A pointer row names its audience: it carries the reader's rung and
        # handle like a deployment row; an org-wide row ('' teamId) none. A
        # publish row's own audience pair gets this reader's handle too
        if isinstance(body, dict) and isinstance(body.get('rows'), list):
            rows = [self._describe(r) if r.get('teamId') else r for r in body['rows']]
            # A failure row says here that the version failed and when, never why: its record is read through
            # `failures`, under the rule that guards the version's artifact, and the trail needs org membership only
            rows = [_without_unknown_user(_without_failure_data(r)) for r in rows]
            body = {**body, 'rows': [self._with_audience_handle(r) for r in rows]}
        return self.build_response(request, body=body)

    async def _deploy_failures(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        A deployment's failure record (deployment_failures): why its shared engine ended, or its schedule was refused.

        Each row is readable by whoever may read that version's artifact (``_may_read_artifact``: an org admin, the
        version's publisher, a member with task.monitor on a team its pointer serves): the record can carry the
        engine's own text. With a ``version``, a caller who may not read it is answered as for a version that does not
        exist; without one, the rows are those of every version the caller may read. Paged like ``history``.
        """
        project_id = self._registry_id(args.get('projectId'))
        version = args.get('version')
        if version is not None and (not isinstance(version, int) or isinstance(version, bool)):
            raise ValueError('version must be an integer')
        org_id = self._org_id()
        standing, _actor = self._session_snapshot()

        # Step 1: the versions the caller may read
        if version is not None:
            if not await self._may_read_artifact(org_id, project_id, version):
                raise StorageError(f'{project_id} v{version}: not in the registry')
            readable = [version]
        else:
            readable = []
            for entry in await account.deployments_versions(org_id, project_id):
                number = entry.get('version')
                if isinstance(number, int) and await self._may_read_artifact(org_id, project_id, number):
                    readable.append(number)

        # A version filter the caller sent narrows the readable versions; it never widens them, and the readable
        # list never replaces it
        asked = (args.get('filters') or {}).get('version')
        if asked is not None and readable:
            # Matched by the list convention itself (paginate_rows' filter), so it reads the filter as every list
            # does: an empty value ([] or '') is the filter off, and "3" or "3.0" is version 3
            matched = paginate_rows(
                [{'version': number} for number in readable],
                {'filters': {'version': asked}, 'page': 1, 'page_size': len(readable)},
                default_sort=('version', 'asc'),
                tiebreak_key='version',
                max_size=len(readable),
            )
            readable = [row['version'] for row in matched['rows']]

        # Step 2: those versions' failure rows, paged in the backend. A caller who may read none gets an empty page
        filters = {**(args.get('filters') or {}), 'action': FAILURE_ACTION, 'version': readable}
        if readable:
            body = await account.deployments_history(org_id, project_id, None, {**args, 'filters': filters})
        else:
            # The same envelope as any list, paging included (the page and size asked for, or the defaults)
            body = paginate_rows([], args)
        if isinstance(body, dict) and isinstance(body.get('rows'), list):
            body = {**body, 'rows': [_without_unknown_user(r) for r in body['rows']]}
        # The gate's answer is the session it read: a principal that took the connection meanwhile gets nothing
        if not standing_holds(self, standing):
            raise SessionChanged(_DEPLOY_READ_SESSION_CHANGED)
        return self.build_response(request, body=body)


def _without_data_matching(args: Dict[str, Any]) -> Dict[str, Any]:
    """
    The generic trail's list arguments with every filter and sort on ``data`` left out.

    The trail needs org membership only, and a failure row's record (its ``data``) is read through ``failures``
    under the version's own rule. The rows are stripped of it after the backend answers, but the backend matches
    first: a filter or a sort on ``data`` would let the rows, the total or the order say whether a record the caller
    may not read holds what the caller sent. So neither reaches the backend, whatever its suffix (``data__gte``).
    Search reads ``action`` and ``teamId`` only, on both backends, and the hosted backend matches five columns, none
    of them ``data``, so this changes nothing there.

    Args:
        args: The request's list arguments.

    Returns:
        The same arguments without a ``data`` filter or sort.
    """
    filters = args.get('filters')
    sort = args.get('sort')
    kept_filters = (
        {key: value for key, value in filters.items() if split_range_suffix(key)[0] != 'data'}
        if isinstance(filters, dict)
        else filters
    )
    kept_sort = (
        [s for s in sort if not (isinstance(s, dict) and s.get('field') == 'data')] if isinstance(sort, list) else sort
    )
    if kept_filters == filters and kept_sort == sort:
        # Nothing on `data`: the arguments travel to the backend untouched, the same object
        return args
    out = dict(args)
    if isinstance(filters, dict):
        out['filters'] = kept_filters
    if isinstance(sort, list):
        out['sort'] = kept_sort
    return out


def _without_unknown_user(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    A failure row as the reads answer it: its actor with no ``userId`` key when it has none.

    The engine writes a failure row as its own actor, which has no user (``deployment_failures.SYSTEM_ACTOR``), and
    a hosted row may hold NULL there. The clients' type reads the actor's ``userId`` as a string when present, so the
    key is left out rather than answered as null. The stored row is unchanged.
    """
    if not isinstance(row, dict) or row.get('action') != FAILURE_ACTION:
        return row
    actor = row.get('actor')
    if isinstance(actor, dict) and 'userId' in actor and actor['userId'] is None:
        return {**row, 'actor': {key: value for key, value in actor.items() if key != 'userId'}}
    return row


def _without_failure_data(row: Dict[str, Any]) -> Dict[str, Any]:
    """A history row as the generic trail shows it: a failure row without its record (``data``)."""
    if isinstance(row, dict) and row.get('action') == FAILURE_ACTION and 'data' in row:
        return {key: value for key, value in row.items() if key != 'data'}
    return row
