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
# ACCOUNT MODELS
# Shared internal types used by both the account layer and the task layer.
# Placed here to avoid circular imports between account/auth and modules/task.
# =============================================================================

from dataclasses import dataclass
import sys
from typing import Any, Optional

if sys.version_info >= (3, 12):
    from typing import NotRequired, TypedDict
else:
    # The repo floor is 3.10 (AGENTS.md): NotRequired lands in typing on
    # 3.11, and pydantic refuses typing.TypedDict before 3.12 — both names
    # come from typing_extensions on older interpreters.
    from typing_extensions import NotRequired, TypedDict

from pydantic import BaseModel, TypeAdapter, ValidationError, field_validator
from rocketlib import warning

from rocketride.types.client import AppManifestEntry

from .audience import AudienceError, org_audience, team_audience
from .roots import team_name_key, team_name_new_key

#: One app entry as the SDK's ``AppManifestEntry`` declares it: what
#: ``AccountInfo.apps`` validates each entry against at sign-in, and what the
#: app deploy door holds a manifest's fields to (``app_deploy.manifest_errors``).
APP_ENTRY_ADAPTER = TypeAdapter(AppManifestEntry)


def entry_error_fields(exc: ValidationError) -> list[str]:
    """
    The fields a failed ``AppManifestEntry`` validation names, as dotted paths.

    Args:
        exc: The validation failure.

    Returns:
        Each failing location once (``shells``, ``categories.0``), sorted;
        ``(entry)`` for a failure of the entry as a whole.
    """
    # One dotted path per error location, the entry itself named when it has none
    return sorted({'.'.join(str(part) for part in error['loc']) or '(entry)' for error in exc.errors()})


# =============================================================================
# NESTED SHAPES
# Lightweight TypedDicts documenting the shape of AccountInfo's
# ``organization`` and ``apps`` fields. Mirrors the public
# ``OrgInfo`` / ``TeamInfo`` defined in ``rocketride.types.client`` but kept
# local to avoid a server→client cross-package import.
# =============================================================================


class TeamInfo(TypedDict):
    """Shape of an entry inside ``OrgInfo['teams']``."""

    id: str
    name: str
    permissions: list[str]
    # The team's audience (plan 2.5, '=team/<tid>'), composed by
    # to_connect_result: a client passes it back unchanged and parses none.
    audience: NotRequired[str]


class OrgInfo(TypedDict):
    """Shape of the ``AccountInfo.organization`` field (single org per user)."""

    id: str
    name: str
    permissions: list[str]
    teams: list[TeamInfo]
    # Public developer slug — the address namespace every task and artifact
    # of this org lives under (``{developerId}.{pipeId}[.source]``). Fixed on
    # OSS; on SaaS absent/None until an org admin claims one, and nothing
    # that needs an address runs until then.
    developerId: NotRequired[Optional[str]]
    # The org's default DEVELOPMENT team (a team id): the one an invite records
    # for an admin, or among several eligible teams, and the one the shell
    # pre-checks in the invite form. Absent/None on OSS and on the deploy
    # dispatch's synthetic orgs, and on orgs that have no teams (or whose
    # default team was deleted).
    defaultDevTeamId: NotRequired[Optional[str]]
    # True when this user is the org's only active admin — leaving is refused
    # until another member is promoted. Absent on OSS and synthetic orgs.
    isLastAdmin: NotRequired[bool]


# =============================================================================
# ACCOUNT INFO
# =============================================================================


class AccountInfo(BaseModel):
    """Internal representation of an authenticated session."""

    # Raw credential that was used to authenticate (an rr_ key or the
    # session's bearer) — the ONLY kind of credential; tasks are addressed by
    # name and authorized by this account on every request.
    auth: str = ''

    # When ``auth`` stops being valid (epoch seconds), or None for a credential
    # with no end the server should watch. A connection opened before it is
    # signed out then (``TaskConn``). Server-side only: never sent to a client.
    credentialExpiresAt: Optional[float] = None

    # The team the presented API key is pinned to, or None for a credential
    # pinned to none. ``teams`` is narrowed to it already; this says so, for the
    # one rule that goes by who the person is (``run_view``). Server-side only.
    credentialTeamId: Optional[str] = None

    # Persistent per-user credential (rr_<user_token>)
    userToken: str = ''

    # Stable user identifier
    userId: str = ''

    # Human-readable identity
    displayName: str = ''
    givenName: str = ''
    familyName: str = ''
    preferredUsername: str = ''
    email: str = ''
    emailVerified: bool = False
    phoneNumber: str = ''
    phoneNumberVerified: bool = False
    locale: str = ''

    # The session's HOME team (the first of ``teamOrder``, pre-resolved
    # server-side): the team a dev-mode run is billed to and whose environment
    # layer applies. Carries NO authorization meaning — permission checks
    # resolve the union of memberships (has_permission) or the addressed team
    # (verify_team_permission), never this field.
    devTeam: str = ''
    #: The caller's TEAM ORDER in the selected org (``org_members.team_order``,
    #: B39): the teams ``@team`` resolution walks, first to last; the first is
    #: the HOME team. Empty when the backend carries no stored order (the
    #: order is then derived from the membership list, ``team_order``).
    teamOrder: list[str] = []

    # Single org/team/permissions structure — all permission checks resolve through this.
    # None when the user has no org membership (e.g. freshly invited, not yet provisioned).
    organization: Optional[OrgInfo] = None

    # The API key's ``endpoints`` scope: address patterns this credential may
    # send to (``developerId.pipelineId.source`` or ``developerId.pipelineId.*``).
    # None = unscoped (every address the account may reach). Loaded at
    # hydration; ENFORCED where the task address is resolved (the shared
    # resolver and the HTTP door). A scoped key reaches its user's own runs,
    # a pipeline they sent included, within those addresses.
    endpoints: Optional[list[str]] = None

    # Apps on the user's desktop — full manifest entries with appStatus + onDesktop.
    # OSS: every reachable app with appStatus="free"; onDesktop from the user's
    # stored desktop list (account/desktop.py), seeded with the inventory.
    # SaaS: populated from app_users table, enriched with full manifest + billing info.
    # An entry whose stored values the type cannot carry is left out
    # (``_leave_out_malformed_apps``), never the reason a sign-in fails.
    apps: list[AppManifestEntry] = []

    # Server capability tags — 'oss' or 'saas' depending on the account provider
    capabilities: list[str] = []

    # Platform-level permission strings (e.g. ['sys.admin', 'sys.view']).
    # Set manually in the database, never via API.
    sysPermissions: list[str] = []

    # Credit wallet balance snapshot — dict of resource→balance pairs.
    # Populated from the credit_wallets table for the user's primary org.
    credits: dict = {}

    # The org's platform plan: {'appId', 'status', 'plan'} (the app that sells
    # the plans; the subscription's status or '' when the org has none; the
    # plan's name or None). None on a server that sells no plans (open source):
    # nothing is gated on a plan there, and the field is left out of the reply.
    platformPlan: Optional[dict] = None

    # The person's Desktop groups for the active org: {'version': 1, 'rev': int, 'groups': [...]},
    # plus 'push': True where the server places team and workspace apps itself (the client's request gate reads it).
    # Set by a server that stores groups; None elsewhere (open source), and then left out of the reply.
    desktopLayout: Optional[dict] = None

    # True when the user is authenticated but not yet granted app access
    # (email did not match any allowed pattern in the user_grants table)
    waitlisted: bool = False
    # Whether this authentication CREATED the user row: True or False when the
    # account provider knows (its upsert reported it), None when it does not
    # (this engine's own providers do not set it). Lets the shell distinguish a
    # sign-up from a sign-in on the OAuth callback without mistaking "unknown"
    # for "existing user"; never persisted.
    isNewUser: Optional[bool] = None

    @field_validator('apps', mode='before')
    @classmethod
    def _leave_out_malformed_apps(cls, apps: Any) -> Any:
        """
        Leave out of the account any app entry the ``AppManifestEntry`` type cannot carry, with a logged warning.

        Every entry comes from a published manifest, so one malformed value
        already stored (a ``shells`` that is a string, a category that is a
        number) would otherwise fail the whole account's validation, and with
        it the sign-in of every user that app reaches. The deploy door refuses
        such values now (``app_deploy.manifest_errors``); this keeps a value
        stored before it from costing anyone more than that one app. The
        entry is dropped whole rather than repaired: a field taken out of it
        could change what it means (a ``mode`` gone reads free, a
        ``requiredPermissions`` gone reads none).

        Args:
            apps: The ``apps`` value as given.

        Returns:
            The list without the malformed entries; anything but a list as
            given, for the field's own validation to answer.
        """
        # Step 1: only a list is filtered; the field's validation answers anything else
        if not isinstance(apps, list):
            return apps

        # Step 2: each entry on its own, as the field will validate it
        kept = []
        for entry in apps:
            try:
                APP_ENTRY_ADAPTER.validate_python(entry)
            except ValidationError as exc:
                # Step 3: a malformed entry is named in the log and left out
                app_id = entry.get('id') if isinstance(entry, dict) else None
                warning(
                    f'App {app_id!r} was left out of the account: its entry has values the app entry type '
                    f'cannot carry ({", ".join(entry_error_fields(exc))}); publish a corrected version'
                )
                continue
            kept.append(entry)
        return kept

    def to_connect_result(self) -> dict:
        """
        Serialize to ConnectResult dict sent to the client (excludes auth).

        The ``auth`` field is intentionally excluded so that the raw credential
        is never echoed back over the wire to a connecting client.

        Each team entry carries its ``audience`` (plan 2.5): the string a
        client passes back unchanged wherever a deploy verb takes ``teamId``,
        so no client composes or parses one; the organization carries its
        own (``=org/<oid>``, the org rung's audience, C.35).

        Returns:
            dict: All AccountInfo fields except ``auth`` and its expiry, suitable for sending
                  as the body of a DAP connect response.
        """
        # Use pydantic's model_dump with an explicit exclusion set so that the
        # raw authentication credential is never returned to the client.
        data = self.model_dump(exclude={'auth', 'credentialExpiresAt', 'credentialTeamId'})

        # A server that sells no plans says nothing about one: the client reads
        # an absent platformPlan as "no plan gates anything here".
        if data.get('platformPlan') is None:
            data.pop('platformPlan', None)

        # A server that stores no Desktop groups says nothing about them: the
        # client then draws its plain grid.
        if data.get('desktopLayout') is None:
            data.pop('desktopLayout', None)

        # Stamp each team's audience, composed by the one composer. A team id
        # the grammar cannot carry gets none: it is addressable by no client.
        org = data.get('organization')
        if isinstance(org, dict):
            try:
                if org.get('id'):
                    org['audience'] = org_audience(str(org['id']))
            except AudienceError:
                org.pop('audience', None)
            for team in org.get('teams') or []:
                if isinstance(team, dict) and team.get('id'):
                    try:
                        team['audience'] = team_audience(str(team['id']))
                    except AudienceError:
                        team.pop('audience', None)
        return data

    def to_push_result(self) -> dict:
        """
        Serialize for a PUSHED ``apaext_account`` update — excludes ``auth`` AND
        blanks ``userToken``.

        A pushed account update fans out to every open connection of a user,
        matched by userId only. Unlike the connect/auth response, it must NOT
        carry the user's real ``rr_`` session credential: a connection authed
        with a narrower key (a scoped PAT) matched by userId would otherwise
        ADOPT it client-side, escalating a deliberately minimal identity into
        the full user. ``userToken`` is kept as an EMPTY STRING rather than
        removed so the shell's ``isConnectResult`` guard (which requires
        ``userToken`` to be a string) still accepts the body and re-emits the
        update.

        Returns:
            dict: ``to_connect_result()`` with ``userToken`` blanked.
        """
        data = self.to_connect_result()
        data['userToken'] = ''
        return data


# =============================================================================
# REQUEST CONTEXT
# Per-request identity passed through the handler chain.  In OSS standalone
# mode ctx is built from the connection's _account_info.  In pod mode ctx
# is deserialized from the _ctx field injected by the Orchestrator into the
# forwarded request arguments.
#
# MERGE NOTE (feat/alb): the class below — fields, defaults, and docstring —
# is copied VERBATIM from the feat/alb branch, which introduces it and passes
# a ctx into every on_* handler. When feat/alb merges/rebases with this
# branch:
#   * Keep ONE RequestContext: alb's core is identical; PRESERVE this
#     branch's additions below it — the 'engine' source value and the
#     internal()/engine() factories (the storage layer binds FileStore
#     instances to a ctx and depends on them).
#   * The 'internal'/'sys.admin' short-circuits in resolve_task_permissions
#     and resolve_team_permissions exist identically on both branches —
#     dedupe to one copy.
#   * TaskConn.request_context() on this branch is the pre-alb local
#     builder; once handlers receive ctx from alb's _build_request_context,
#     replace request_context() call sites with the handler's ctx parameter
#     and delete the helper.
# =============================================================================


@dataclass
class RequestContext:
    """
    Per-request caller identity for DAP command handlers.

    Every ``on_*`` handler receives a ``ctx`` parameter built by ``on_receive``
    before dispatch.  Handlers use ``ctx.account_info`` for user identity and
    ``ctx.conn_id`` for resource-scoping (file handles, profiler sessions).

    Attributes:
        account_info: The authenticated user's AccountInfo.  None only for
                      pre-auth commands (``on_auth``) and for engine contexts
                      (``RequestContext.engine()``, a node's ``self.files`` —
                      no account exists for a node; the storage layer
                      sandboxes it instead).
        conn_id:      Stable identifier for the originating client connection,
                      e.g. ``"orch-1:4527"`` (pod mode) or ``"conn-5"`` (OSS).
                      Used to scope and clean up per-connection resources.
        source:       ``'local'`` for OSS standalone connections or
                      ``'orchestrator'`` for commands forwarded by the
                      Orchestrator via an internal pod connection.
    """

    account_info: Optional[AccountInfo] = None
    conn_id: str = ''
    source: str = 'local'

    # ── Additions on this branch (see MERGE NOTE above) ──────────────────────
    # source == 'engine' marks an ENGINE context (a node's self.files, built
    # by the server for a binding): no account exists for a node and its
    # paths originate from LLM tool calls, so the storage layer sandboxes it
    # to plain paths under the binding owner's anchor.

    @classmethod
    def internal(cls, subsystem: str) -> 'RequestContext':
        """Identity for a trusted server-internal subsystem.

        Follows the pod-service convention: an AccountInfo carrying the
        ``internal`` sysPermission, which the permission resolvers expand to
        the full team set and the storage policy accepts for internal-only
        rules (e.g. writing run-log content). Greppable: every trusted caller
        is a ``RequestContext.internal(...)`` call site.

        Args:
            subsystem: Short name of the calling subsystem (e.g. 'run-log',
                       'scheduler', 'fetch') — lands in conn_id for tracing.
        """
        return cls(
            account_info=AccountInfo(
                userId=f'internal:{subsystem}',
                displayName=f'internal:{subsystem}',
                sysPermissions=['internal'],
            ),
            conn_id=f'internal:{subsystem}',
            source='local',
        )

    @classmethod
    def engine(cls, client_id: str, conn_id: Optional[str] = None) -> 'RequestContext':
        """Identity for a node's ``self.files``, built by the server for a binding (most restricted).

        No account exists for a node and its paths come from LLM tool calls:
        the storage layer allows plain user-scope paths only — every ``@``
        scope and reserved subtree is rejected.

        Args:
            client_id: The binding owner's client id (path scoping only).
            conn_id: Whose file handles these are (the engine they were
                opened from, so they close with it); ``engine:<client_id>``
                when not given.
        """
        return cls(account_info=None, conn_id=conn_id or f'engine:{client_id}', source='engine')


# =============================================================================
# PERMISSION HELPERS
# =============================================================================

# The complete set of permissions that an org admin implicitly possesses for
# every team within their organisation.  Used to expand the 'org.admin' role
# without storing redundant data in the database.
_FULL_TEAM_PERMISSIONS = [
    'team.admin',
    'task.control',
    'task.data',
    'task.monitor',
    'task.debug',
    'task.store',
    'app.publish',
    'pipeline.publish',
    'node.publish',
]

# The team permission that lets a member publish each kind of artifact on the
# rail, by the kind a registry version carries. Publishing is uploading a
# version and pointing a rung at it; starting and controlling runs is
# ``task.control``.
PUBLISH_PERMISSIONS = {
    'app': 'app.publish',
    'pipe': 'pipeline.publish',
    'node': 'node.publish',
}


def resolve_task_permissions(account_info: AccountInfo, task_team_id: str) -> list[str]:
    """
    Return the caller's effective permissions for a task owned by the given team.

    CONTRACT — RETURNS ``[]`` on no membership (never raises). Its sibling
    ``resolve_team_permissions`` RAISES for the same condition; the two sit one
    line apart with opposite failure modes, so read the name at each call site.
    A rename to carry the difference (e.g. ``get_*`` vs ``require_*``) is
    deferred to the feat/alb dedupe, where both branches touch these functions.

    Unlike ``resolve_team_permissions`` this does **not** raise when the caller
    has no relationship to the team — it returns an empty list instead,
    signalling "no access".

    Resolution order:
      1. Check ``account_info.organization``.
      2. Walk its teams looking for *task_team_id*.
      3. If found and org has ``org.admin`` → full permissions.
      4. If found → that team's stored permissions.
      5. Not found → ``[]`` (no access).

    Args:
        account_info: The authenticated caller's session.
        task_team_id: The ``teamId`` from the task's TaskControl.

    Returns:
        Effective permission list, or empty list if the caller has no
        membership in the task's team.
    """
    # sys.admin and internal (pod service) credentials have full access to
    # all tasks — identical lines exist on feat/alb; dedupe on merge.
    sys_perms = getattr(account_info, 'sysPermissions', []) or []
    if 'sys.admin' in sys_perms or 'internal' in sys_perms:
        return list(_FULL_TEAM_PERMISSIONS)

    org = account_info.organization
    if not org:
        return []
    for team in org.get('teams', []):
        if team['id'] == task_team_id:
            if 'org.admin' in org.get('permissions', []):
                return list(_FULL_TEAM_PERMISSIONS)
            return list(team.get('permissions', []))
    return []


def resolve_run_permissions(account_info: AccountInfo, control: Any) -> list[str]:
    """
    Return the caller's effective permissions for one RUN (a TaskControl).

    CONTRACT — RETURNS ``[]`` on no access (never raises), like
    ``resolve_task_permissions``.

    The watchers of plan 8.3 follow the run's OWNER:

    - USER-owned runs (a pipeline the caller sent, personal @me deploys, a
      caller's own @public control) are PRIVATE: the owner holds full permissions,
      everyone else none — the run's billing ``teamId`` NEVER grants
      visibility into a personal run. When the caller authenticates with an
      ``endpoints``-scoped key, its permissions on a user-owned run are capped
      to the key's own grants (``org.admin`` when ``teams`` is non-empty, or
      the union of its team permissions), so a ``task.data``-only endpoint key
      cannot act beyond ``task.data``.
    - TEAM-owned runs resolve through team membership: members with
      ``task.monitor`` on the team watch every caller's control of it.
    - ORG-owned runs (@org, an unattended @public run) are watched by the
      org's admins (full permissions); the caller a control runs for holds
      ``task.data`` on it and nothing more, so a member calls an org
      publication without watching anyone else's run of it.

    sys.admin and internal (pod service) credentials keep full access to
    every kind (resolved here for user- and org-owned runs, inside
    ``resolve_task_permissions`` for team-owned ones).

    The key's ``endpoints`` scope is NOT applied here — it binds a
    credential to ADDRESSES, which the resolver checks once the address is
    known (``address.check_endpoint_scope``), and which every path that
    walks many runs at once (task listings, the dashboard snapshot, monitor
    event delivery) applies beside this call (``address.in_endpoint_scope``).

    Args:
        account_info: The authenticated caller's session.
        control: The run's TaskControl (or any object carrying
            ``owner_kind``/``owner_id``/``teamId``, and ``caller_id`` for an
            org-owned run).

    Returns:
        Effective permission list, or empty list if the caller may not
        reach the run.
    """
    # Every control carries its owner (plan 1): the kind decides the rule
    owner_kind = control.owner_kind
    owner_id = control.owner_id
    if owner_kind not in ('user', 'org'):
        return resolve_task_permissions(account_info, getattr(control, 'teamId', ''))
    sys_perms = getattr(account_info, 'sysPermissions', []) or []
    if 'sys.admin' in sys_perms or 'internal' in sys_perms:
        return list(_FULL_TEAM_PERMISSIONS)
    user_id = getattr(account_info, 'userId', None)
    org = getattr(account_info, 'organization', None) or {}
    if owner_kind == 'user':
        if owner_id != user_id:
            return []
        if getattr(account_info, 'endpoints', None) is not None:
            teams = org.get('teams') or []
            if teams and 'org.admin' in (org.get('permissions') or []):
                return list(_FULL_TEAM_PERMISSIONS)
            held = {perm for team in teams for perm in (team.get('permissions') or ())}
            return [perm for perm in _FULL_TEAM_PERMISSIONS if perm in held]
        return list(_FULL_TEAM_PERMISSIONS)

    # An org-owned run: the active org's admins watch it, its caller uses it
    if not owner_id or str(org.get('id') or '') != owner_id:
        return []
    if 'org.admin' in (org.get('permissions') or []):
        return list(_FULL_TEAM_PERMISSIONS)
    caller_id = getattr(control, 'caller_id', '')
    return ['task.data'] if caller_id and caller_id == user_id else []


#: The views of a run ``run_view`` answers, in precedence order
RUN_VIEW_OWN = 'own'
RUN_VIEW_ORG = 'org'
RUN_VIEW_TEAM = 'team'


def run_view(account_info: Optional[AccountInfo], control: Any) -> Optional[str]:
    """
    What this person sees of one RUN (a TaskControl): THE one rule every surface asks.

    Live event delivery, the catch-up and running snapshot, the task lists,
    the task status, the dashboard and the run-log reader all ask this, and
    nothing else, whether a person sees a run:

    - ``'own'``: the run is theirs. It runs for them (``caller_id`` is their
      user id), or it has no caller and they own it (their unattended
      ``@me`` run). A key pinned to one team does not see its owner's runs
      of another team's publication this way.
    - ``'org'``: they are an admin (``org.admin``) of their active org and the
      run is that org's: an org admin sees every run of the org, a member's
      sent pipelines and ``@me`` runs included, and never a run of another
      org. sys.admin and internal (pod service) credentials see every run, as
      this view.
    - ``'team'``: they hold ``team.admin`` or ``task.monitor`` on the run's
      team (its ledger team, the owning team of a team-owned run). Never for a
      member's personal (user-owned) run: a personal run belongs to the
      person, who may sit in several teams.
    - ``None``: they see nothing of it.

    When several apply the first in that order answers (own, org, team).
    Every view receives the run's events in full; the order matters where a
    reader is served only their own lines (the run-log reader).

    This decides SEEING only. Acting on a run (stop, restart, data) still
    asks ``resolve_run_permissions``, and a key's ``endpoints`` scope is
    applied beside this call, as it is beside that one.

    Args:
        account_info: The authenticated session (None sees nothing).
        control: The run's TaskControl (or any object carrying
            ``owner_kind``/``owner_id``/``teamId``/``orgId``/``caller_id``).

    Returns:
        ``'own'``, ``'org'``, ``'team'`` or None.
    """
    if account_info is None or control is None:
        return None
    user_id = str(getattr(account_info, 'userId', '') or '')
    caller_id = str(getattr(control, 'caller_id', '') or '')
    # Every start stamps its owner kind; an unstamped one is a user's (TaskControl.owner_type)
    owner_kind = getattr(control, 'owner_kind', '') or 'user'
    owner_id = str(getattr(control, 'owner_id', '') or '')

    # Step 1: their own run: it runs for them, or it has no caller and is theirs
    team_id = str(getattr(control, 'teamId', '') or '')
    pinned = getattr(account_info, 'credentialTeamId', None)
    elsewhere = bool(pinned) and owner_kind == 'team' and team_id != pinned
    own = caller_id == user_id or (not caller_id and owner_kind == 'user' and owner_id == user_id)
    if user_id and own and not elsewhere:
        return RUN_VIEW_OWN

    # Step 2: the platform's operators see every run; an org admin every run of their active org
    sys_perms = getattr(account_info, 'sysPermissions', []) or []
    if 'sys.admin' in sys_perms or 'internal' in sys_perms:
        return RUN_VIEW_ORG
    org = getattr(account_info, 'organization', None) or {}
    org_id = str(org.get('id') or '')
    run_org = str(getattr(control, 'orgId', '') or '') or (owner_id if owner_kind == 'org' else '')
    if org_id and run_org == org_id and 'org.admin' in (org.get('permissions') or []):
        return RUN_VIEW_ORG

    # Step 3: the team view of a run on a team; a personal run is never a team's
    if owner_kind != 'user' and team_id:
        perms = resolve_task_permissions(account_info, team_id)
        if 'team.admin' in perms or 'task.monitor' in perms:
            return RUN_VIEW_TEAM
    return None


def resolve_org_permissions(account_info: AccountInfo) -> list[str]:
    """
    Return the caller's permissions on the ORG rung of their active org (plan 3.2, 8.3).

    CONTRACT — RETURNS ``[]`` when the caller is no org admin (never raises).
    The org rung is published, disabled, removed, scheduled and run-now'd by
    org admins only, and a version other than its published one needs
    ``task.control`` there: an org admin (and sys.admin, internal) holds the
    full set, every other member none. Calling an org publication needs no
    permission beyond membership, so the data path does not ask this.

    Args:
        account_info: The authenticated caller's session.

    Returns:
        Effective permission list, or empty list.
    """
    sys_perms = getattr(account_info, 'sysPermissions', []) or []
    if 'sys.admin' in sys_perms or 'internal' in sys_perms:
        return list(_FULL_TEAM_PERMISSIONS)
    org = getattr(account_info, 'organization', None) or {}
    if org.get('id') and 'org.admin' in (org.get('permissions') or []):
        return list(_FULL_TEAM_PERMISSIONS)
    return []


def resolve_team_permissions(account_info: AccountInfo, team_id: str) -> list[str]:
    """
    Return caller's permissions for a specific team.
    Expands org.admin to the full permission set.

    CONTRACT — RAISES ``PermissionError`` on no membership. Its sibling
    ``resolve_task_permissions`` RETURNS ``[]`` for the same condition; the two
    sit one line apart with opposite failure modes, so read the name at each
    call site. A rename to carry the difference (e.g. ``get_*`` vs
    ``require_*``) is deferred to the feat/alb dedupe.

    Raises PermissionError if the user has no membership in the given team.

    Args:
        account_info (AccountInfo): The authenticated session whose
            ``organization`` field is inspected.
        team_id (str): The team whose permission list should be resolved.

    Returns:
        list[str]: The effective permission strings for the caller within
            the given team.  If the caller has ``org.admin`` on the
            containing organisation, all permissions in
            ``_FULL_TEAM_PERMISSIONS`` are returned regardless of the
            per-team record.

    Raises:
        PermissionError: If ``team_id`` is not found in the user's org.
    """
    # sys.admin and internal (pod service) credentials get full access
    # regardless of team membership — mirrors resolve_task_permissions so the
    # team-scoped and run-scoped permission surfaces agree for these callers.
    # Identical lines exist on feat/alb; dedupe on merge.
    sys_perms = getattr(account_info, 'sysPermissions', []) or []
    if 'sys.admin' in sys_perms or 'internal' in sys_perms:
        return list(_FULL_TEAM_PERMISSIONS)

    org = account_info.organization
    if org:
        for team in org.get('teams', []):
            if team['id'] == team_id:
                # Org admins get the full permission set regardless of what is
                # stored against the individual team record.
                if 'org.admin' in org.get('permissions', []):
                    return list(_FULL_TEAM_PERMISSIONS)
                # Otherwise return the permissions explicitly stored on the team.
                return list(team.get('permissions', []))
    raise PermissionError(f'No membership in team {team_id!r}')


# =============================================================================
# TEAM ORDER (plan 3.2, 6.2, 8.3)
# =============================================================================


def team_order(account_info: AccountInfo) -> list[str]:
    """
    The caller's TEAM ORDER: the teams ``@team`` resolution walks, first to last.

    The first team in the order that holds a name answers for it; teams that
    hold nothing are skipped; the order is total, so there is no tie rule. The
    first entry is the caller's HOME team (``home_team``): the team layer of
    the caller's environment on every rung, and the ledger team of a
    pipeline the caller sends (plan 8.3; a publication's run bills the team
    whose publication served).

    Source of the order: the STORED order on the membership
    (``org_members.team_order``, carried as ``AccountInfo.teamOrder``), with
    the teams the caller joined since appended in membership order. Every
    backend carries one (the saas account stores it per membership, the OSS
    account's is the single ``local`` team, a team-owned deploy identity's is
    its one team); an empty stored order falls back to membership order.

    A key with an ``endpoints`` scope resolves through its FROZEN team only
    (plan 2.4): hydration narrows the session's teams to the key's pinned
    team, so its order is that one team; a scoped key that is not pinned to
    exactly one team resolves no team at all (fail closed), never through the
    owner's order.

    Args:
        account_info: The request's account.

    Returns:
        Team ids, the home team first; empty when the caller has no team.
    """
    org = getattr(account_info, 'organization', None) or {}
    teams = [str(team.get('id')) for team in org.get('teams') or [] if team.get('id')]

    # A scoped key: its frozen team, or nothing
    if getattr(account_info, 'endpoints', None) is not None:
        return teams if len(teams) == 1 else []

    # The STORED order (org_members.team_order, B39): the teams of it the
    # caller still belongs to, in that order, then any team joined since
    stored = [str(t) for t in (getattr(account_info, 'teamOrder', None) or []) if str(t) in teams]
    return stored + [t for t in teams if t not in stored]


def home_team(account_info: AccountInfo) -> str:
    """
    The caller's HOME team: the first team in their team order ('' when none).

    Args:
        account_info: The request's account.

    Returns:
        The home team id.
    """
    order = team_order(account_info)
    return order[0] if order else ''


def team_id_of_name(account_info: AccountInfo, name: str) -> str:
    """
    The id of the caller's team called ``name``, matched ignoring case (plan 2.5).

    Names compare by ``roots.team_name_key``, the key the teams table is
    unique on, so ``@development`` and ``@Development`` are one team. A name
    that matches none that way is read by ``roots.team_name_new_key``, the key
    a new team's name is compared by, so a name typed with a decomposed ``é``
    (as macOS writes file names) finds the team stored with a composed one. Only the
    caller's own membership is consulted, so another org's names are
    inexpressible by construction.

    Args:
        account_info: The request's account.
        name: A team name as typed (the ``<team>`` of ``@<team>``).

    Returns:
        The team id, or ``''`` when no team, or more than one, carries the
        name (two teams whose names differ only by case predate the rule;
        they stay reachable by id).
    """
    org = getattr(account_info, 'organization', None) or {}
    teams = org.get('teams') if isinstance(org, dict) else getattr(org, 'teams', None)
    # The stored key first: a team it finds is found as before, whatever other encodings of its name exist
    for key_of in (team_name_key, team_name_new_key):
        key = key_of(name)
        matches = []
        for team in teams or []:
            team_id = team.get('id') if isinstance(team, dict) else getattr(team, 'id', None)
            team_name = team.get('name') if isinstance(team, dict) else getattr(team, 'name', None)
            if team_id and key_of(team_name or '') == key:
                matches.append(str(team_id))
        if matches:
            return matches[0] if len(matches) == 1 else ''
    return ''
