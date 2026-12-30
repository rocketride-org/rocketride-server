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
# ACCOUNT BASE
# Abstract base class defining the full Account interface.
#
# Both the OSS implementation (account/oss/) and the SaaS implementation
# (account/saas/) inherit from this class. The contract is enforced at
# class-definition time via ABC so a missing authenticate() is a loud
# import-time error rather than a silent runtime AttributeError.
# =============================================================================

import asyncio
import os
from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from rocketlib import debug

from ai.constants import CONST_SPEND_ALLOW_SECONDS

# The answer to every account subcommand that read, wrote or listed a stored
# environment variable (get_env, set_env, update_env, env_keys). Nothing
# reads stored variables; a node takes its secret from its connection.
STORED_ENV_REMOVED = (
    'Stored environment variables have been removed: nothing reads them. '
    'A node takes a secret from its connection (Settings > Agent Connections).'
)


class DbDecision(NamedTuple):
    """Answer of ``AccountBase.authorize_door_target``.

    Same shape as the SaaS ``extension.saas.datacore_access.DbDecision``:
    callers read ``.allowed``, ``.reason`` and ``.owner_id`` and never import
    either class.

    ``owner_id`` names the database an allow approved: the team or user id
    for the team and user scopes, '' for the org database and on every
    denial.

    Truthiness follows ``allowed``. A plain NamedTuple is always truthy, so
    ``if decision:`` would open a door on every denial; here it cannot.
    """

    allowed: bool
    reason: str
    audit: bool = False
    owner_id: str = ''

    def __bool__(self) -> bool:
        return self.allowed


class NoAccountCheck(RuntimeError):
    """A doors hook was asked of an edition that checks nothing: a multi-tenant account with no override.

    Raised by ``AccountBase.credential_limits``'s default off the
    single-tenant edition, and by ``AccountBase.person_teams``'s and
    ``AccountBase.is_org_member``'s defaults on any edition that did not
    override them; the doors refuse the open on it (its type is logged, never
    its text), and a start refuses the run.
    """


class OutOfCreditsError(RuntimeError):
    """The org is out of credit; ``code`` is what clients receive."""

    code = 'OUT_OF_CREDITS'


class SubscriptionRequiredError(RuntimeError):
    """
    The caller has no subscription to a subscription-priced pipe (plan 3.8, 8.4).

    ``code`` is what clients receive. The body of the error rides as
    attributes, the way ``TaskError`` carries its fields.

    Attributes:
        address: The address the caller named.
        plan: The nickname of the listing's first plan ('' when it names none).
        storeUrl: Where the caller subscribes.
    """

    code = 'SUBSCRIPTION_REQUIRED'

    def __init__(self, message: str, *, address: str = '', plan: str = '', store_url: str = ''):
        super().__init__(message)
        self.address = address
        self.plan = plan
        self.storeUrl = store_url


class InventoryUnavailableError(RuntimeError):
    """
    The caller's app inventory could not be assembled (the publish registry
    did not answer). Distinct from a genuinely EMPTY inventory on purpose:
    a desktop is seeded from the inventory on a user's first read, and an
    outage must never be written down as "this user chose no apps". Callers
    that decorate catch it and decorate WITHOUT seeding; sign-in catches it
    and proceeds with no apps.
    """


class UsageRefusedError(ValueError):
    """
    The ledger refuses one usage increment for good (``apply_usage``): its validation would refuse every retry.

    The ONLY failure of ``apply_usage`` its sender treats as permanent: the
    increment is logged, dropped and named on the ops stream
    (``task_metrics.UsageSink``). Every other exception, a plain
    ``ValueError`` included (a JSON or Unicode decode error, a driver's or a
    model's validation error), may come from a transient path and is
    retried, the increment kept. An implementation raises it only for an
    increment no retry can ever write: no org, no resource, a negative
    amount or request count, or zero of both. A ``ValueError`` subclass, so
    a caller that catches ``ValueError`` still catches it.
    """


class AccountBase(ABC):
    """
    Abstract interface for the RocketRide Account facade.

    Two concrete implementations exist:
      - ``account/oss/``  — API-key auth against RR_APIKEY; all
                            account-management methods raise NotImplementedError.
      - ``extension/saas/`` — Zitadel + DB auth; full account management,
                            billing, and marketplace support.

    The OSS ``account/__init__.py`` selects the implementation at import
    time via try/except on the ``saas`` subpackage; callers never branch
    on which edition is active.
    """

    # Server capability tags — subclasses override to declare their mode.
    # OSS sets ['oss']; SaaS sets ['saas']. Used by the infoOnly auth probe
    # and copied into every AccountInfo returned by authenticate().
    capabilities: tuple[str, ...] = ()

    # Whether the @public rung is gated behind the review ladder (submit ->
    # admin approve -> 'ready'). SaaS keeps the ladder; OSS overrides to
    # False so a single-operator server can publish to its own store
    # directly. Consulted by the app_deploy publish gate — the DEFAULT is
    # the safe, gated behavior.
    review_ladder: bool = True

    # =========================================================================
    # ABSTRACT — must be implemented by both OSS and SaaS
    # =========================================================================

    @abstractmethod
    async def authenticate(self, credential: str):
        """
        Authenticate a raw credential string and return an AccountInfo or error tuple.

        Args:
            credential: Raw credential supplied by the connecting client
                        (API key, PKCE code exchange payload, or access token).

        Returns:
            AccountInfo on success, or ``(int, str)`` error tuple on failure.
        """
        ...

    async def authenticate_headless(self, credential: str):
        """Authenticate a credential without assembling UI app/desktop manifests.

        Used by headless HTTP routes (such as ``/webhook``, ``/task/data``, and
        asset/pipeline serving) that never read ``AccountInfo.apps``.
        """
        return await self.authenticate(credential)

    # =========================================================================
    # CONCRETE SHARED — both editions use these; override if needed
    # =========================================================================

    async def get_developer_id(self, org_id: str) -> Optional[str]:
        """
        The developer id (address namespace) of an organization.

        Every task address starts with the owning org's developer id, so the
        trusted deploy-run dispatch — which carries no session — resolves it
        here. SaaS reads the org row; OSS answers its fixed namespace.

        Args:
            org_id: The organization id.

        Returns:
            The developer id, or ``None`` when the org has not claimed one.
        """
        org = await self.get_organization(org_id)
        return (org or {}).get('developerId') or None

    async def get_org_of_developer_id(self, developer_id: str) -> Optional[str]:
        """
        The organization that owns a developer id (the reverse of ``get_developer_id``).

        The pipe resolver (``pipe_deploy.resolve_pins``) needs it for the
        @public rung, where the address names a namespace in ANOTHER org: the
        publication and its artifact live under the publisher's org. A
        caller's own namespace never comes here (its org is on the session).
        OSS has one org, so every address it can resolve is its own; the
        default answers that no other org is known. SaaS overrides it with
        the ``Organization.developer_id`` UNIQUE lookup.

        Args:
            developer_id: The address namespace.

        Returns:
            The owning org id, or ``None`` when no other org claims it.
        """
        return None

    async def org_names(self, org_ids: Iterable[str]) -> Dict[str, str]:
        """
        The display names of organizations, by id: how a person is shown which organization published an agent.

        Read from each org's record (``get_organization``). An org with no record, or no name, is left out.

        Args:
            org_ids: The organization ids.

        Returns:
            ``{org id: name}`` for the orgs that have one.
        """
        names: Dict[str, str] = {}
        for org_id in dict.fromkeys(str(org) for org in org_ids if org):
            org = await self.get_organization(org_id)
            name = (org or {}).get('name')
            if isinstance(name, str) and name.strip():
                names[org_id] = name
        return names

    async def scopes_gone(self, scopes: Iterable[Tuple[str, str]]) -> Set[Tuple[str, str]]:
        """
        Which of these teams and orgs were deleted: the server's re-check after a server bus gap.

        A server process releases the holds of a deleted team's or org's runs
        when another process tells it on the server bus. A message sent while
        the bus was away is lost, so after a gap the process asks here about
        every team and org it holds a run of, and releases those named gone.
        A release needs positive evidence of a deletion: whatever is not named
        gone keeps its runs, so an answer that names too little costs nothing.

        Args:
            scopes: ``(org_id, team_id)`` pairs; ``team_id`` ``''`` names the
                org itself. Order and duplicates do not matter.

        Returns:
            The pairs of ``scopes`` that were deleted. A team whose org was
            deleted is deleted. A pair with an empty ``org_id`` is never gone.
            This edition deletes neither a team nor an org, so: none.

        Raises:
            Exception: The edition could not read whether they exist; the
                caller keeps every hold.
        """
        return set()

    async def credential_scope_refusal(self, conn, scope_kind: str, scope_id: str) -> Optional[str]:
        """
        Why the caller may not add or change a keyring credential at a scope; None when they may.

        ``rrext_credentials`` asks this before a credential is added
        (``create``), changed (``update``) or deleted (``delete``) for the
        caller's own scope, home team or org, and for the ``canEdit`` of each
        credential ``list`` answers: every member's runs may use a team's or
        org's credential, as they use the team's or org's environment, so the
        same roles write both. A person's own credential needs no role.

        This default reads the session's roles: ``org.admin`` for the org
        (``resolve_org_permissions``), ``team.admin`` on the team
        (``resolve_team_permissions``, which an org admin holds on every team).
        The SaaS edition overrides it with the live checks its environment
        writes use, which also refuse a credential that may not act as an
        admin (a delegated OAuth token, a key pinned elsewhere).

        Args:
            conn: The ``TaskConn`` of the request (``_account_info`` is the caller).
            scope_kind: ``user``, ``team`` or ``org``.
            scope_id: The user's, team's or org's id.

        Returns:
            The refusal, a sentence for the caller, or None to allow.
        """
        from .models import resolve_org_permissions, resolve_team_permissions

        info = getattr(conn, '_account_info', None)
        if info is None:
            return 'Not authenticated'
        if scope_kind == 'org':
            return None if resolve_org_permissions(info) else 'Only an org admin adds a credential for the whole org'
        if scope_kind == 'team':
            try:
                permissions = resolve_team_permissions(info, scope_id)
            except PermissionError:
                permissions = []
            return None if 'team.admin' in permissions else 'Only a team admin adds a credential for the team'
        return None

    # =========================================================================
    # CONCRETE DEFAULTS — no-op in OSS; SaaS overrides them
    # =========================================================================

    def get_billing_rates(self) -> dict[str, float]:
        """
        Return billing rates (metric_key -> tokens_per_unit).

        OSS default: empty dict (no billing).
        SaaS override: returns the cached rates loaded from the
        metrics_conversions DB table.
        """
        return {}

    async def reload_billing_rates(self) -> dict[str, float]:
        """
        Reload billing rates from the DB.

        OSS default: no-op, returns empty dict.
        SaaS override: reloads from the metrics_conversions table.
        """
        return {}

    async def init_account(self, server) -> None:
        """
        Register HTTP routes onto the WebServer instance and run async startup work.

        OSS default is a no-op. The SaaS implementation calls
        ``register_routes(server)`` to wire Zitadel, Stripe, and
        Marketplace endpoints, then creates the database schema.

        Args:
            server: ``WebServer`` instance (from ``ai.web``).
        """
        pass

    async def get_public_apps(self) -> list:
        """
        Return apps visible to unauthenticated users.

        Both editions answer from the rail: the versions bound to the public
        audience. OSS reads its file-backed registry, SaaS its database. The
        build's ``seed/apps.json`` is read only by the seed, never here.

        Returns:
            List of app manifest dicts (same shape as apps.json entries).
        """
        return []

    async def get_public_plans(self, app_id: str) -> List[Dict[str, Any]]:
        """
        Return one app's public subscription plans (the ``plans`` page data source).

        Shape (append-only): ``[{id, name, price, currency, period, features[]}]``,
        the prices the app's live pricing page shows, with ``price`` a decimal
        string (``"29"``, ``"29.50"``). OSS has no billing and returns []. The
        SaaS edition serves its plan table and calls
        ``ai.modules.shell.data_sources.invalidate('plans')`` after every
        price change.

        Args:
            app_id: The app whose plans to list.

        Returns:
            The app's plans in the shape above; [] for an app without plans.

        Raises:
            Exception: the plan store could not be read (an override's own
                error, of any type). The page is then served without its data
                and uncached, so the next crawl asks again; an app without
                plans returns [] instead of raising.
        """
        return []

    async def get_apps_for_user(self, user_id: str, organizations: list) -> list:
        """
        Return all apps the authenticated user is entitled to see.

        OSS returns all apps (APIKEY grants full access).
        SaaS queries the DB filtered by ``can_access_app()`` using the
        user's org/team memberships.

        Args:
            user_id:       Internal user ID from the ConnectResult.
            organizations: List containing the user's single org dict with nested teams.

        Returns:
            List of app manifest dicts.
        """
        return []

    async def audit(
        self,
        user_id: str | None,
        source: str,
        reason: str,
        request_data: dict | None = None,
        response_data: dict | None = None,
        org_id: str | None = None,
    ) -> None:
        """
        Write an audit log entry.

        OSS default is a no-op.  The SaaS implementation persists the
        entry to the ``audit_logs`` table.

        Args:
            user_id:       UUID of the acting user, or None for system/webhook events.
            source:        Origin system (e.g. "stripe", "account", "billing").
            reason:        Machine-readable action code (e.g. "create_team", "webhook_invoice_paid").
            request_data:  Optional JSON-serialisable dict of the triggering input.
            response_data: Optional JSON-serialisable dict of the resulting state.
            org_id:        UUID of the organisation this event pertains to, or None.
        """
        pass

    # =========================================================================
    # BILLING — no-op in OSS; SaaS overrides with real ledger writes
    # =========================================================================

    async def apply_credit(
        self,
        org_id: str,
        type: str,
        resource: str,
        amount: float,
        idempotency_key: str,
        user_id: str | None = None,
        team_id: str | None = None,
        context: dict | None = None,
    ) -> bool:
        """
        Add credits to an org's ledger.

        OSS default is a no-op returning False.  The SaaS implementation
        INSERTs a positive-amount row into ``credit_ledger``.

        Args:
            org_id:          Organisation to credit.
            type:            Transaction type (``purchase``, ``credit``, ``refund``, etc.).
            resource:        Resource being credited (``tokens``, ``video``, etc.).
            amount:          Positive amount to credit.
            idempotency_key: Namespaced dedup key (e.g. ``stripe:cs_xxx:tokens``).
            user_id:         Optional actor who initiated the credit.
            team_id:         Optional team context.
            context:         Optional audit metadata.

        Returns:
            True on first apply, False on duplicate or no-op.
        """
        return False

    async def apply_debit(
        self,
        org_id: str,
        user_id: str | None,
        team_id: str | None,
        resource: str,
        amount: float,
        idempotency_key: str,
        context: dict,
        description: str | None = None,
        app_id: str | None = None,
    ) -> bool:
        """
        Debit an org's ledger (UPSERT for task usage).

        OSS default is a no-op returning False.  The SaaS implementation
        UPSERTs a negative-amount row into ``credit_ledger``.

        The caller passes a **positive** amount; the implementation negates
        it internally.

        A private engine's owner is debited through here
        (``TaskMetrics._report_to_billing_system``). When that engine's spec
        run was started for an app (``appId`` on ``use()`` / ``submit()``),
        the debit names it in ``app_id`` and again in ``context``
        (``app_id``), exactly as a usage row does (``apply_usage``).

        Args:
            org_id:          Organisation to debit.
            user_id:         User the burn is attributed to, or None for a run with no user (a team- or org-owned run).
            team_id:         Team the burn is attributed to, or None for a run with no team scope.
            resource:        Billing bucket (e.g. tokens, video, audio).
            amount:          Positive amount to debit (negated internally).
            idempotency_key: Namespaced dedup key (e.g. ``task:abc123:gpu_memory``).
            context:         Human-readable audit context — pipeline name, source, etc.
            description:     Line-item detail (e.g. gpu_memory, cpu_utilization).
            app_id:          The app the run was started for, or None: what
                             the caller's client named, its grammar checked
                             and nothing else. Who is paid from it is this
                             layer's decision.

        Returns:
            True on success, False on duplicate or no-op.
        """
        return False

    async def get_credit_balance(self, org_id: str) -> dict:
        """
        Get the net credit balance for an org, grouped by resource.

        OSS default returns empty balances.  The SaaS implementation
        queries ``SELECT resource, SUM(amount) GROUP BY resource``.

        Args:
            org_id: Organisation to query.

        Returns:
            ``{'balances': {resource: float, ...}}``
        """
        return {'balances': {}}

    async def apply_usage(
        self,
        org_id: str,
        user_id: str | None,
        team_id: str | None,
        resource: str,
        amount: float,
        idempotency_key: str,
        request_count: int,
        context: dict,
        description: str | None = None,
        increment_id: str = '',
        app_id: str | None = None,
    ) -> bool:
        """
        Add one increment of named-pipe usage to its ledger row (plan 8.2, S11).

        Unlike ``apply_debit`` (a REPLACING upsert for an owned run's
        cumulative per-task rows), this is ADDITIVE: the row under
        ``idempotency_key`` gains ``amount`` and ``request_count``, atomically
        in the database, so any number of engines and servers may add into one
        row. The key (``task_metrics.usage_key``) is a hash of the paying
        unit, the publication that answered, the app a spec run was started
        for (when there is one) and the resource, with no day in
        it: one row holds all the usage of that unit through that publication,
        and the ledger's ``modified_at`` says when it was last charged. OSS
        keeps no ledger and returns False.

        A row may carry ``app_id``: the app a spec run was started for
        (``appId`` on ``use()`` / ``submit()``). It is attribution the
        caller's client supplied: the server checks its grammar and nothing
        else, so it may name an app that does not exist or that the caller
        never opened. The payer is unchanged by it: ``org_id``, ``user_id``
        and ``team_id`` are the caller's, exactly as without an app. It is
        None for usage through a named pipe (its publication is in
        ``context``) and for a spec run started for no app. The server
        decides no payout: whether ``app_id`` names a real app, who earns
        from it, and that an organization earns nothing from its own usage,
        belong to the implementation.

        Args:
            org_id:          The paying org (the caller's).
            user_id:         The caller, or None for a run with no caller (a schedule, a run-now, a listener).
            team_id:         The team the usage is attributed to, or None.
            resource:        Billing bucket (``tokens``, or a custom resource).
            amount:          Positive tokens to add (negated internally, like a debit).
            idempotency_key: The row's key (``task_metrics.usage_key``).
            request_count:   Requests this increment covers.
            context:         Audit context: ``address``, ``pipe``, ``rung``,
                             ``team`` (the publication's audience slot),
                             ``version`` and ``app_id``.
            description:     Line-item detail (the metric name).
            increment_id:    This increment's own id: the ledger records it with
                             the addition in one transaction and refuses a
                             second write of it, so the sender may retry an
                             unanswered write without adding twice.
            app_id:          The app the spec run was started for, or None.

        Returns:
            True when a row was added to, False on a no-op (a repeated increment included).

        Raises:
            UsageRefusedError: The increment can never be written (its
                validation): the sender drops it for good. Raise nothing else
                for that: any other exception is taken as a failure to reach
                the ledger, and the increment is retried under its own id.
        """
        return False

    async def check_spend(self, org_id: str) -> 'str | None':
        """Why the org may not open a pipe, or None if it may. OSS has no balance, so it always may."""
        return None

    async def spend_allow_seconds(self, org_id: str) -> float:
        """
        How long an allow ``check_spend`` just gave the org may stand before the server asks about the org again.

        The server keeps one record per paying org (its credit watch) and
        reads the account again when this time has passed. An edition with a
        balance answers with less time the nearer the org is to running out,
        so an org about to be refused is looked at often and one with plenty
        is left alone. The server keeps the answer between
        ``CONST_SPEND_ALLOW_SECONDS`` and ``CONST_SPEND_ALLOW_MAX_SECONDS``
        whatever is returned here.

        Args:
            org_id: The paying org ``check_spend`` just allowed.

        Returns:
            Seconds. An edition that does not say how long an allow may stand
            gets the shortest: the org is asked about again that soon, as it
            was before the server kept a record. OSS has no balance, so there
            the read it costs is ``check_spend`` answering None.
        """
        return CONST_SPEND_ALLOW_SECONDS

    async def concurrency_limit(self, org_id: str) -> Optional[int]:
        """
        How many task controls the org may have active at once.

        The server asks when a new control would be registered for the org
        (``TaskServer.start_task``) and refuses the start when the org's
        registered controls already reach the limit. OSS has no plans, so it
        sets no limit.

        Args:
            org_id: Organisation the controls are billed to.

        Returns:
            The limit, or None for no limit.
        """
        return None

    async def custom_node_policy(self, org_id: str, user_id: str, nodes: List[str]) -> Optional[Dict[str, Any]]:
        """
        What the org may do with the published custom nodes ``nodes``.

        The server asks when a run that names such a node starts or
        restarts, when one is uploaded, and at every cleanup pass for the
        runs that are up. A refusal stops those too. An exception refuses
        the run: a custom node never runs on a policy that could not be
        read. OSS sets no policy.

        Args:
            org_id: The paying org; '' for a run with none.
            user_id: The ledger user of the run, or the person uploading; '' for none.
            nodes: The ids of the published nodes.

        Returns:
            None for no policy, or a dict with any of: ``refusal`` (why
            not, as the caller is told), ``maxRunning`` (containers with
            custom nodes at once, of one node or of a whole pipeline),
            ``alwaysOn`` (false: none in a pipeline
            whose source drives itself), ``startsPerHour``, ``hoursPerDay``
            (both of those containers together) and ``priority`` (false:
            leaves the reserved places free).
        """
        return None

    async def has_subscription(self, org_id: str, registry_name: str) -> bool:
        """
        Whether the org holds a subscription that grants access to a published name (plan 8.4).

        The access gate of a subscription-priced pipe: the server asks it for
        a caller outside the publisher's org before a request is served. OSS
        has no store billing, so every org may call every publication. The
        SaaS implementation reads ``app_subscriptions`` with the registry
        name (``developerId.pipeId``) in ``app_id``.

        Args:
            org_id: The calling org.
            registry_name: The publication's registry name.

        Returns:
            True when the org may call the publication.
        """
        return True

    async def get_transactions(
        self,
        org_id: str,
        scope: str = 'org',
        scope_id: str | None = None,
        page: int = 1,
        page_size: int = 50,
        since: str | None = None,
    ) -> dict:
        """
        Paginated transaction detail for an org, optionally scoped to a team or user.

        OSS default returns empty results.  The SaaS implementation queries
        the ``credit_ledger`` table with pagination and scope filtering.

        Args:
            org_id:    Organisation to query.
            scope:     ``org``, ``team``, or ``user``.
            scope_id:  Team or user ID when scope is not ``org``.
            page:      1-based page number.
            page_size: Rows per page (max 100).
            since:     ISO datetime string — only return rows at or after this time.

        Returns:
            ``{'transactions': [...], 'total': int, 'page': int, 'pageSize': int}``
        """
        return {'transactions': [], 'total': 0, 'page': page, 'pageSize': page_size}

    async def get_usage_by_publication(
        self,
        org_id: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list:
        """
        The org's own named-pipe usage grouped by the publication that served it (plan 8.3, B39).

        OSS keeps no ledger (``apply_usage`` is a no-op), so there is no row
        to group and the answer is an empty list. The SaaS implementation
        reads only ``org_id``'s usage rows (one per paying unit per
        publication, the publication readable in the row's context) and groups
        them by pipe, rung, answering team and version, so a publisher never
        sees other orgs' calls.

        Args:
            org_id: Organisation to query (the viewer's org).
            since:  First UTC day to count, or None.
            until:  First UTC day not counted, or None.

        Returns:
            ``[{pipe, rung, team, teamName, version, requestCount,
            credits: {resource: amount}}, ...]`` ordered by total desc.
        """
        return []

    # NOTE: fire-time billing resolution (resolve_billing_team) is GONE by
    # doctrine — billing is ABSOLUTE, stamped onto every publish at pointer
    # time (deployments_deploy billing_team_id) and only ever read by runs.

    # =========================================================================
    # CLOUD DATABASE — env-gated broker call; raises when unconfigured
    # =========================================================================

    async def resolve_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        """
        Resolve the DSN of one RocketRide cloud database.

        The database, vector and graph doors (R7) take no connection
        configuration. The server's doors service calls this when a handle
        opens, after ``authorize_door_target`` allowed the target, and the DSN
        never leaves the server process: the service connects with it and the
        engine never sees it. One database per tenant backs all three doors.
        A tenant is an org, a team or a user inside an org (datacore isolation
        SDD 4.1).

        Default implementation (both editions): call the data-core provisioner
        configured via server-side environment —

            RR_DB_BROKER_URL    the /provision endpoint URL
            RR_DB_BROKER_TOKEN  its Bearer token (from ASM/k8s; never
                                        hardcoded)

        Org scope sends ``{"tenant_id": client_id}`` (unchanged, so existing
        org databases keep their name and password). Team and user scope send
        ``{"scope", "org_id": client_id, "owner_id"}``, and the provisioner
        builds the key. The response is ``{"database", "role", "dsn",
        "created"}`` (only ``dsn`` is read). The endpoint is idempotent (same
        tenant -> same DSN; the password is derived, not stored); the doors
        service keeps each target's DSN for 5 minutes (``ai.doors.targets``).

        When the environment is not configured (the open-source default), this
        raises; the doors then serve SQLite files instead and never call it.

        Args:
            client_id: The tenant's org id (the resolved scope's org).
            scope: ``'org'``, ``'team'`` or ``'user'``.
            owner_id: The team id or user id for team and user scope. Must be
                empty for org scope.

        Returns:
            A libpq/SQLAlchemy-compatible PostgreSQL DSN for the tenant DB
            (e.g. ``postgresql://role:pass@pooler:5432/t_<slug>?sslmode=require``).

        Raises:
            NotImplementedError: broker environment not configured.
            ValueError: empty id, unknown scope, or a scope/owner mismatch.
            RuntimeError: the broker rejected the request (HTTP 409: the
                database is retired or being deleted) or returned no DSN.
        """
        broker_url, broker_token, body, headers = self._broker_call(client_id, scope, owner_id)

        import asyncio

        return await asyncio.to_thread(self._call_db_broker, broker_url, broker_token, body, extra_headers=headers)

    def _broker_call(self, client_id: str, scope: str, owner_id: str) -> Tuple[str, str, dict, dict]:
        """
        The broker URL, token, body and extra headers of one call naming a tenant (``resolve_db_dsn``'s checks).

        Raises:
            NotImplementedError: broker environment not configured.
            ValueError: empty id, unknown scope, or a scope/owner mismatch.
            RuntimeError: a broker URL that is not https (or http to localhost).
        """
        broker_url = os.environ.get('RR_DB_BROKER_URL', '').strip()
        broker_token = os.environ.get('RR_DB_BROKER_TOKEN', '').strip()
        if not broker_url or not broker_token:
            missing = [
                name
                for name, value in (
                    ('RR_DB_BROKER_URL', broker_url),
                    ('RR_DB_BROKER_TOKEN', broker_token),
                )
                if not value
            ]
            raise NotImplementedError(
                f'no RocketRide cloud database is configured on this server (missing: {", ".join(missing)})'
            )
        if not client_id or not client_id.strip():
            raise ValueError('resolve_db_dsn requires a non-empty client_id')
        owner_id = (owner_id or '').strip()
        if scope == 'org':
            if owner_id:
                raise ValueError('the org database takes no owner_id')
            body = {'tenant_id': client_id.strip()}
        elif scope in ('team', 'user'):
            if not owner_id:
                raise ValueError(f'a {scope} database needs an owner_id')
            body = {'scope': scope, 'org_id': client_id.strip(), 'owner_id': owner_id}
        else:
            raise ValueError(f'unknown database scope: {scope!r}')
        self._check_broker_url(broker_url)
        # Tenant grant (rocketride-saas #975): the bearer token is shared and
        # names no tenant, so the account signs what this call is for. Asked
        # here, after the body is final, so the grant names exactly this body.
        headers = self.db_broker_headers(body)
        return broker_url, broker_token, body, headers

    def db_broker_headers(self, body: dict) -> dict:
        """
        Extra headers for one broker call. Default: none.

        The SaaS edition returns a short-lived tenant grant here
        (``X-Datacore-Grant``), signed by its control plane, naming the one
        tenant ``body`` names; the provisioner then serves that tenant and no
        other. Called by ``resolve_db_dsn`` only after ``authorize_door_target``
        allowed the target. They cannot replace ``Authorization`` or
        ``Content-Type``.

        Args:
            body: The provisioner request body about to be sent.

        Returns:
            Header name -> value.
        """
        return {}

    @staticmethod
    def _check_broker_url(url: str) -> None:
        """Refuse to send the broker token over anything but HTTPS.

        The token can resolve ANY tenant's DSN, so a deployment typo like an
        ``http://`` broker URL must fail loudly, not silently ship the token
        (and every returned DSN) in cleartext. Plain http is allowed only for
        localhost — the local dev/test rig runs the provisioner there.
        """
        from urllib.parse import urlparse

        try:
            parsed = urlparse(url)
            scheme, host = parsed.scheme.lower(), parsed.hostname
        except ValueError:
            scheme, host = '', None
        if scheme == 'https':
            return
        if scheme == 'http' and host in ('localhost', '127.0.0.1', '::1'):
            return
        raise RuntimeError(
            f'RR_DB_BROKER_URL must use https (got {scheme or "no"} scheme): '
            'the broker token must never travel unencrypted; plain http is allowed only for localhost'
        )

    @staticmethod
    def _call_db_broker(url: str, token: str, body: dict, *, extra_headers: dict | None = None) -> str:
        """Blocking POST of ``body`` to the provisioner; runs in a worker thread.

        Stdlib-only on purpose: the account layer has no async-HTTP dependency,
        and one small request per target every 5 minutes does not justify adding one.
        """
        import json
        import urllib.error
        import urllib.request

        # urllib folds header names by case, so a lowercase 'authorization'
        # from the account would otherwise replace the bearer token
        extra = {
            name: value
            for name, value in (extra_headers or {}).items()
            if name.lower() not in ('authorization', 'content-type')
        }
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode('utf-8'),
            headers={
                **extra,
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
            },
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                body = json.loads(response.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            # 4xx = unknown/invalid tenant per the broker contract; 5xx = broker fault.
            code, reason = e.code, e.reason
            if code == 403 and not reason:
                # HTTP/2 or a proxy can drop the reason phrase; aiohttp repeats
                # it in the body ("403: tenant grant refused: <reason>").
                try:
                    reason = e.read(200).decode('utf-8', 'replace').strip()
                except Exception:
                    reason = ''
            e.close()
            if code == 409:
                # The provisioner refuses a retained or dropping tenant: its
                # team was deleted or its user left the org. Only an operator
                # /restore brings it back, so retrying will not help.
                raise RuntimeError(
                    f'this RocketRide cloud database has been retired and cannot be used (HTTP 409: {reason})'
                ) from e
            if code == 403:
                # A tenant grant the provisioner refused (rocketride-saas #975).
                # Its reason is a fixed code (missing, bad_signature, expired,
                # env_mismatch, ...), never the grant, and is what an operator
                # needs to tell a key mismatch from clock skew.
                raise RuntimeError(f'DB broker refused this database (HTTP 403: {reason})') from e
            raise RuntimeError(f'DB broker rejected provision for this account (HTTP {code})') from e
        except Exception as e:
            raise RuntimeError(f'DB broker unreachable: {e}') from e

        dsn = body.get('dsn') if isinstance(body, dict) else None
        if not dsn or not isinstance(dsn, str):
            raise RuntimeError('DB broker response did not include a DSN')
        return AccountBase._pin_dsn_tls(dsn)

    @staticmethod
    def _pin_dsn_tls(dsn: str) -> str:
        """Validate the broker's DSN and guarantee it carries an sslmode.

        The broker contract sends ``sslmode=require``; this pins that
        guarantee client-side so a broker regression cannot silently
        downgrade every tenant connection to cleartext.
        """
        from urllib.parse import parse_qs, urlparse

        parsed = urlparse(dsn)
        if parsed.scheme.lower() not in ('postgres', 'postgresql'):
            raise RuntimeError(f'DB broker returned a non-PostgreSQL DSN (scheme {parsed.scheme!r})')
        if 'sslmode' in parse_qs(parsed.query):
            return dsn
        separator = '&' if parsed.query else '?'
        return f'{dsn}{separator}sslmode=require'

    async def authorize_door_target(self, target: dict) -> DbDecision:
        """
        Decide whether a door handle may open on a target the scope rule already picked (R7 §7.5).

        Called by the server's doors service once per handle open, after
        ``ai.doors.scope.resolve_door_scope`` decided WHICH target, and before any
        database is provisioned or reached. It decides only whether that
        target is still live for the actor (C16): the actor an enabled member
        of the org, the team in the org, for ``named_team`` the actor a member
        of the team, the target not retired. No ``task.control``, no
        ``team.admin``, no admin reach.

        This default allows only on the single-tenant edition (OSS, whose
        ``capabilities`` hold ``'oss'``): one org, nothing to check. On any
        other edition it refuses (``no_account_check``): a multi-tenant
        server whose account never overrode this hook (a saas pointer moved
        ahead of the saas half of the doors) refuses every door instead of
        opening any target the scope rule picks, with no membership or org
        check. The SaaS edition overrides it with the live facts and writes
        every denial and every named-team allow to its access log; an allow
        whose log write fails is refused there.

        Args:
            target: ``{org_id, kind, id, how, actor_user_id, door, control_id,
                rung, limits}``, every key present: ``kind`` is ``user``,
                ``team`` or ``org``; ``how`` is ``own``, ``default_team``,
                ``org``, ``named_team`` or ``deployment``; ``door`` is
                ``database``, ``vector`` or ``graph``; ``limits`` the
                caller's credential limits (C21, ``credential_limits``), ``{}`` for none. Unused here.

        Returns:
            DbDecision(allowed, reason, audit, owner_id). A denial is falsy,
            and its reason is shown to the node.
        """
        if not self._single_tenant():
            return DbDecision(False, 'no_account_check', True)
        return DbDecision(True, 'single_tenant')

    def _single_tenant(self) -> bool:
        """
        Whether this account is the single-tenant edition, where the doors' defaults may allow.

        Read from the edition's own ``capabilities`` tag (OSS sets ``('oss',)``),
        never from the environment: a class attribute cannot leak between
        servers or tests, and a multi-tenant edition that forgot an override
        cannot turn itself single-tenant by a missing variable.

        Returns:
            True only when ``'oss'`` is among the capabilities.
        """
        return 'oss' in tuple(getattr(self, 'capabilities', ()) or ())

    async def credential_limits(self, info: Any, *, deploy: bool) -> dict:
        """
        What the credential a caller presented may reach, for the doors' ``target.limits`` (R7 C21).

        Called by the server's doors service on the server's loop when a
        handle of a binding with a caller opens, before
        ``authorize_door_target``. The doors never see the credential: only
        the limits this returns, which are not secret, travel on.

        This default is for the single-tenant edition (OSS), which has no
        scoped keys: no limits. On any other edition it raises
        :class:`NoAccountCheck`, and the door does not open: a scoped key
        must never read as unlimited on a multi-tenant server whose account
        never overrode this hook. The SaaS edition classifies the key or
        token live (``pipeline_credential_limits``).

        Args:
            info: The binding's caller (``AccountInfo``), its credential in ``auth``. Never
                stored or logged.
            deploy: True when the binding came from the trusted in-process
                deploy dispatch, the one start that holds no credential: the
                only case where an empty ``auth`` is not refused.

        Returns:
            The limits as a plain dict; ``{}`` when the credential is not narrowed.

        Raises:
            NoAccountCheck: A multi-tenant edition with no override; the door does not open.
            Exception: The credential could not be read; the door does not open.
        """
        if not self._single_tenant():
            raise NoAccountCheck("no account check of the caller's credential limits on this server")
        return {}

    async def person_teams(self, org_id: str, user_id: str) -> List[Dict[str, Any]]:
        """
        A person's teams in an org, as their own session would list them.

        Called by the doors (``ai.doors.scope.resolve_door_scope_live``) for a
        person's own run with no caller (a schedule, a listener, a scan) that
        names ``=team/<tid>``: such a run carries none of the person's
        memberships, so the id is judged against this list, by the rule a
        session's teams follow (``pipe_deploy.team_root``): the teams the
        person is a member of, every team of the org for an org admin. Read
        live at each door open, never cached.

        This default checks nothing, so it raises :class:`NoAccountCheck`
        and the door does not open: a multi-tenant server whose account never
        overrode this hook must not let a callerless run reach a team on a
        guess. The OSS edition answers its one synthetic team; the SaaS
        edition reads the person's memberships live.

        Args:
            org_id: The org of the run (the control's ``orgId``).
            user_id: The person whose run it is (the control's owner).

        Returns:
            ``[{'id', 'name', 'permissions'}]``, one per team; ``[]`` for a
            person who is not an active, enabled member of the org.

        Raises:
            NoAccountCheck: An edition with no override; the door does not open.
        """
        raise NoAccountCheck("no account check of a person's team memberships on this server")

    async def is_org_member(self, org_id: str, user_id: str) -> bool:
        """
        Whether a person is an active member of an org, in any role, with or without a team.

        Called by the server for each run of a personal publication with no
        person behind it (a schedule, a webhook, a run-now): such a run is
        refused once its publisher is no longer a member of the org. Read
        live at each start, never cached.

        This default checks nothing, so it raises :class:`NoAccountCheck`
        and the run is refused: a multi-tenant server whose account never
        overrode this hook must not run a departed publisher's pipeline on a
        guess. The OSS edition answers for its one person; the SaaS edition
        reads the org's membership rows.

        Args:
            org_id: The org of the run (the control's ``orgId``).
            user_id: The publisher (the control's owner).

        Returns:
            True for an active member, False for anyone else.

        Raises:
            NoAccountCheck: An edition with no override; the run is refused.
        """
        raise NoAccountCheck("no account check of a person's membership on this server")

    async def member_home_team(self, org_id: str, user_id: str) -> str:
        """
        A member's home team in an org now: the first team of their team order, as their own session reports it.

        Called by the server for each run of a personal publication with no person behind it: such a run looks its
        nodes' connections up at its publisher's own levels, their home team's being the one they have now, never
        the team stamped on the publication when it was published. Read live at each start, never cached.

        This default checks nothing, so it raises :class:`NoAccountCheck` and the run is refused: a multi-tenant
        server whose account never overrode this hook must not read a team's connections on a guess. The OSS
        edition answers its one team; the SaaS edition reads the member's stored team order.

        Args:
            org_id: The org of the run (the control's ``orgId``).
            user_id: The publisher (the control's owner).

        Returns:
            The team id; '' for a member with no team, or a person who is not an enabled, active member.

        Raises:
            NoAccountCheck: An edition with no override; the run is refused.
        """
        raise NoAccountCheck("no account check of a member's home team on this server")

    # =========================================================================
    # DEPLOYMENTS — the teams-as-environments interface.
    #
    # PUBLISH creates an immutable artifact version in the ORG registry;
    # DEPLOY points a TEAM at a version (promotion and rollback are the same
    # pointer move); every action is audited (who/what/when, denormalized so
    # it survives user deletion); removal is soft.
    #
    # The OSS defaults below delegate to the file-backed backend
    # (deployment_backend.py). The SaaS implementation overrides them with
    # DB-backed tables while REUSING the same artifact files — callers
    # (cmd_deploy, the scheduler, UIs) never branch on edition.
    #
    # Permission checks do NOT live here: the command layer verifies team
    # permissions before calling (the same division of labor as the run-log
    # domain API over its system tree).
    # =========================================================================

    # Cache slot for the lazily-created OSS file backend — declared here so
    # the attribute is part of the documented class state.
    _deployments_backend = None

    def _deployment_backend(self):
        """The lazily-created file backend used by the OSS defaults."""
        if self._deployments_backend is None:
            from .deployment_backend import FileDeploymentBackend
            from .store import Store

            self._deployments_backend = FileDeploymentBackend(Store.instance().raw_store())
        return self._deployments_backend

    async def deployments_publish(
        self,
        org_id: str,
        project_id: str,
        pipeline: dict,
        actor: dict,
        comment: str = '',
        metadata: dict = None,
        state: str = None,
    ) -> dict:
        """Snapshot the artifact dict as the next immutable registry version.

        DEPLOY = copy code to the server. Kind rides the artifact dict
        (app records carry kind:'app'; plain pipeline JSON is 'pipe');
        ``metadata`` optionally carries the manifest/build blob. ``state``
        overrides the by-kind born state — the seeder registers
        pre-approved platform artifacts directly as 'ready'.

        Returns the new registry entry (version, sha256, publishedBy, ...).
        """
        return await self._deployment_backend().publish(
            org_id, project_id, pipeline, actor, comment, metadata=metadata, state=state
        )

    # =========================================================================
    # DESKTOP — the per-user desktop list (OSS default; SaaS overrides via
    # ``app_handler`` over its ``app_desktop`` table)
    # =========================================================================

    # Cache slot for the lazily-created OSS desktop backend — declared here so
    # the attribute is part of the documented class state.
    _desktop_backend_instance = None

    def _desktop_backend(self):
        """The lazily-created file backend holding the OSS desktop lists."""
        if self._desktop_backend_instance is None:
            from .desktop import FileDesktopBackend
            from .store import Store

            self._desktop_backend_instance = FileDesktopBackend(Store.instance().raw_store())
        return self._desktop_backend_instance

    def _desktop_lock(self, org_id: str, user_id: str) -> asyncio.Lock:
        """
        The per-(org, user) lock every desktop read-modify-write holds.

        The list is one document rewritten whole, with awaits between its
        read and its write (the seed, the reachability walk, the change), so
        two concurrent requests for one user would lose an update without it.
        Same shape as the deployment backend's per-project ``_meta_locks``.

        Args:
            org_id:  The organization.
            user_id: The user.

        Returns:
            The lock for that desktop (created on first use).
        """
        locks = self.__dict__.setdefault('_desktop_locks', {})
        key = f'{org_id}/{user_id}'
        lock = locks.get(key)
        if lock is None:
            lock = locks[key] = asyncio.Lock()
        return lock

    async def _desktop_ids_unlocked(self, user_id: str, org_id: str, inventory: list) -> list:
        """``desktop_app_ids`` for a caller already holding ``_desktop_lock``."""
        backend = self._desktop_backend()
        ids = await backend.read(org_id, user_id)
        if ids is None:
            ids = [app_id for app_id in inventory if app_id]
            await backend.write(org_id, user_id, ids)
        return ids

    async def desktop_app_ids(self, user_id: str, org_id: str, inventory: list) -> list:
        """
        The user's desktop app ids, seeding the list on the first read.

        A user with no stored desktop gets ``inventory`` — every app the
        caller can reach today — written as their first desktop, so an
        existing user's first sign-in after the upgrade shows the same tiles
        as before (plan 9.1, B41). Later reads return the stored list as is,
        whether or not an id is still reachable; an existing list, an empty
        one included, is never re-seeded, and an unreadable one raises
        ``UnreadableDesktopError`` with nothing written.

        Args:
            user_id:   The user.
            org_id:    The organization.
            inventory: The reachable app ids, used only as the first desktop.

        Returns:
            The desktop app ids in stored order.
        """
        async with self._desktop_lock(org_id, user_id):
            return await self._desktop_ids_unlocked(user_id, org_id, inventory)

    async def desktop_mutate(self, user_id: str, org_id: str, inventory: list, mutate: Callable[[list], list]) -> list:
        """
        Change the user's desktop list atomically.

        Under the desktop lock: read (seeding from ``inventory`` when the
        user has no list yet), apply ``mutate`` to a copy, and write the
        result back when it differs. Callers push the refreshed identity
        AFTER this returns — the push reads the stored list, so it must see
        the write.

        Args:
            user_id:   The user.
            org_id:    The organization.
            inventory: The reachable app ids (the seed for a first write).
            mutate:    The change: takes the current list, returns the new one.

        Returns:
            The desktop after the change.
        """
        async with self._desktop_lock(org_id, user_id):
            current = await self._desktop_ids_unlocked(user_id, org_id, inventory)
            changed = list(dict.fromkeys(mutate(list(current))))
            if changed != current:
                await self._desktop_backend().write(org_id, user_id, changed)
            return changed

    async def desktop_app_ids_stored(self, user_id: str, org_id: str) -> list:
        """
        The user's stored desktop app ids WITHOUT seeding: ``[]`` when none.

        For callers whose inventory assembly failed (``InventoryUnavailableError``):
        they still answer from whatever is stored, but must not write a first
        desktop from an outage.

        Args:
            user_id: The user.
            org_id:  The organization.

        Returns:
            The stored list, or an empty list when the user has none yet.
        """
        async with self._desktop_lock(org_id, user_id):
            return await self._desktop_backend().read(org_id, user_id) or []

    async def _desktop_app_ids_if_stored(self, user_id: str, org_id: str) -> Optional[list]:
        """Return the stored desktop list, or None when the user has not been seeded yet."""
        async with self._desktop_lock(org_id, user_id):
            return await self._desktop_backend().read(org_id, user_id)

    @contextmanager
    def _deployments_read_snapshot(self):
        """Scope a per-request read snapshot on the file deployment backend when available."""
        backend = getattr(self, '_deployments_backend', None)
        if backend is None:
            try:
                backend = self._deployment_backend()
            except Exception:
                yield
                return
        snap = getattr(backend, 'read_snapshot', None)
        if snap is None:
            yield
            return
        with snap():
            yield

    async def decorate_desktop(
        self, user_id: str, org_id: str, apps: list, inventory: Optional[list] = None, seed: bool = True
    ) -> list:
        """
        Stamp ``appStatus`` and the real ``onDesktop`` on manifest entries.

        The ONE decoration every OSS surface uses — the login assembly,
        ``rrext_app`` list/get, ``rrext_public_catalog`` and the account push
        — so the handshake and the catalog can never disagree. There is no
        billing on a standalone server, so everything reachable is ``free``.

        Args:
            user_id:   The user.
            org_id:    The organization.
            apps:      Manifest entries (mutated in place and returned).
            inventory: The ids the FIRST desktop is seeded from when the user
                       has none yet — the caller's whole reachable set. Omitted,
                       ``apps`` is that set; a caller decorating a SUBSET (the
                       public catalog) must pass the full inventory, or the
                       apps outside the subset never reach the seeded desktop.
            seed:      False when the caller's inventory could not be assembled:
                       the stored desktop (or nothing) decides membership and
                       nothing is written.

        Returns:
            ``apps``, decorated. While the stored desktop cannot be read,
            nothing is marked on it and nothing is written.
        """
        from .desktop import UnreadableDesktopError

        try:
            if seed:
                ids = await self.desktop_app_ids(
                    user_id, org_id, inventory if inventory is not None else [a.get('id') for a in apps]
                )
            else:
                ids = await self.desktop_app_ids_stored(user_id, org_id)
        except UnreadableDesktopError:
            # The apps still list, so the user can open them from the Catalog
            ids = []
        desktop = set(ids)
        for entry in apps:
            entry['appStatus'] = 'free'
            entry['onDesktop'] = entry.get('id') in desktop
        return apps

    async def catalog_pipes(self, account_info) -> list:
        """
        The listed pipes the caller reaches, as Catalog entries (plan 9.1, Step 6b.4).

        Both editions' ``rrext_public_catalog`` add these to the apps for a
        signed-in caller, undecorated (``pipe_deploy.catalog_pipe_entries``:
        ``kind: 'pipe'``, the address in ``pipe``, the host in
        ``hostAppId``). A publish table that does not answer is logged and
        lists no agents, so the apps of the Catalog still load.

        Args:
            account_info: The signed-in caller.

        Returns:
            The entries, or an empty list when the walk failed.
        """
        from .pipe_deploy import catalog_pipe_entries

        try:
            return await catalog_pipe_entries(self, account_info)
        except Exception as exc:
            debug(f'[account] the catalog lists no agents: {exc}')
            return []

    async def catalog_costs(self, names: list) -> dict:
        """
        ``costPer1k`` of catalog entries, by registry name, in one batched call.

        What ``pipe_deploy.stamp_costs`` puts on the entries of
        ``rrext_public_catalog``: ``{tokens, cents, period}``, the tokens
        1,000 requests through the name used in the last full month and their
        price at the floor price of a token.

        OSS default: no billing, so no name has a cost.
        SaaS override: the billing tables, withheld below the usage
        thresholds and kept in process for ten minutes.

        Args:
            names: Registry names (``developerId.pipeId`` or an app id).

        Returns:
            ``{name: {'tokens': float, 'cents': int, 'period': int}}`` for the
            names that have a cost; the others are absent.
        """
        return {}

    async def desktop_pipe_tiles(self, account_info, desktop_ids: Optional[list] = None) -> list:
        """
        The agent tiles of the caller's desktop, for the sign-in payload and its pushes.

        The desktop holds pipe addresses beside app ids; this answers the
        pipes as the caller reaches them now (``pipe_deploy.desktop_pipe_tiles``),
        each ``onDesktop`` with the free status an edition overlays. Never
        raises: a sign-in never fails for its agents (logged, no tiles).

        Args:
            account_info: The caller.
            desktop_ids: The desktop as the edition read it (SaaS: its
                ``app_desktop`` rows). Omitted, the stored OSS list is read
                and never seeded: the app assembly seeds it.

        Returns:
            The tiles, in desktop order.
        """
        from .pipe_deploy import desktop_pipe_tiles

        try:
            with self._deployments_read_snapshot():
                if desktop_ids is None:
                    user_id = str(getattr(account_info, 'userId', '') or '')
                    desktop_ids = await self.desktop_app_ids_stored(user_id, self._org_id_of(account_info))
                return await desktop_pipe_tiles(self, account_info, desktop_ids)
        except Exception as exc:
            debug(f'[account] the desktop shows no agents: {exc}')
            return []

    async def deployments_deploy(
        self, org_id: str, team_id: str, project_id: str, version: int, actor: dict, billing_team_id: str = ''
    ) -> dict:
        """Point ``team_id`` at registry ``version`` (promotion/rollback).

        ``billing_team_id`` is the ABSOLUTE billing/secrets stamp the command
        layer decided at pointer time — stored verbatim, never resolved here.
        """
        return await self._deployment_backend().deploy(org_id, team_id, project_id, version, actor, billing_team_id)

    # ── Publishes — audience pointers (PUBLISH = bind a deployment) ──────────

    async def publish_set(
        self,
        org_id: str,
        kind: str,
        app_id: str,
        audience: dict,
        version: int,
        snapshot: dict,
        actor: dict,
        state: str = 'enabled',
    ) -> dict:
        """Create or repoint one audience's binding (pure pointer).

        `state` is the binding state the write lands with: 'enabled' (the
        default; a repoint re-enables) or 'disabled', for a caller that must
        carry a prior disabled state through a version bump in ONE write.
        """
        return await self._deployment_backend().publish_set(
            org_id, kind, app_id, audience, version, snapshot, actor, state=state
        )

    async def deployments_publish_guarded(
        self,
        org_id: str,
        project_id: str,
        pipeline: dict,
        actor: dict,
        guard,
        comment: str = '',
        metadata: dict = None,
        state: str = None,
    ) -> dict:
        """``deployments_publish`` behind ``guard``: awaited with the catalog, it raises to refuse the write.

        On the file registry the guard runs inside the catalog's
        compare-and-swap write. An edition that keeps its registry elsewhere
        (it overrides ``deployments_publish``) gets the guard awaited with
        None right before its own write.
        """
        if type(self).deployments_publish is AccountBase.deployments_publish:
            return await self._deployment_backend().publish(
                org_id, project_id, pipeline, actor, comment, metadata=metadata, state=state, guard=guard
            )
        await guard(None)
        return await self.deployments_publish(
            org_id, project_id, pipeline, actor, comment=comment, metadata=metadata, state=state
        )

    async def deployments_set_build_guarded(
        self, org_id: str, project_id: str, version: int, build: dict, guard
    ) -> dict:
        """``deployments_set_build`` behind ``guard`` (as ``deployments_publish_guarded``)."""
        if type(self).deployments_set_build is AccountBase.deployments_set_build:
            return await self._deployment_backend().set_build(org_id, project_id, version, build, guard=guard)
        await guard(None)
        return await self.deployments_set_build(org_id, project_id, version, build)

    async def publish_set_guarded(
        self,
        org_id: str,
        kind: str,
        app_id: str,
        audience: dict,
        version: int,
        snapshot: dict,
        actor: dict,
        guard,
    ) -> dict | None:
        """``publish_set`` behind ``guard``: given the current binding (or None), it returns the state to write or None to skip.

        On the file registry the guard runs inside the catalog's
        compare-and-swap write, so a binding another writer made after the
        caller's last read is the one the guard sees. An edition that keeps
        its bindings elsewhere (it overrides ``publish_set``) gets the guard
        checked against ``publish_get`` right before its own write.

        Returns:
            The written binding, or None when the guard left it as it is.
        """
        if type(self).publish_set is AccountBase.publish_set:
            return await self._deployment_backend().publish_set(
                org_id, kind, app_id, audience, version, snapshot, actor, guard=guard
            )
        state = await guard(await self.publish_get(org_id, kind, app_id, audience))
        if state is None:
            return None
        return await self.publish_set(org_id, kind, app_id, audience, version, snapshot, actor, state=state)

    async def set_artifact_state(self, org_id: str, project_id: str, version: int, new_state: str, actor: dict) -> dict:
        """Transition one deployment's review state (submit/approve/reject)."""
        return await self._deployment_backend().set_artifact_state(org_id, project_id, version, new_state, actor)

    async def deployments_set_build(
        self, org_id: str, project_id: str, version: int, build: dict, expect: Optional[dict] = None
    ) -> dict:
        """Replace one registry version's metadata.build blob (build worker).

        ``expect`` is the build worker's ownership precondition (``deployment_backend.build_write_refusal``),
        passed to a backend that checks it (``guards_build_writes``); a backend that does not takes the
        write as before.
        """
        backend = self._deployment_backend()
        if expect is not None and getattr(backend, 'guards_build_writes', False):
            return await backend.set_build(org_id, project_id, version, build, expect=expect)
        return await backend.set_build(org_id, project_id, version, build)

    async def deployments_scan_builds(self, statuses: tuple) -> list:
        """Every kind:'app' version whose build status matches (restart requeue)."""
        return await self._deployment_backend().scan_builds(statuses)

    async def deployments_delete_version(self, org_id: str, project_id: str, version: int, actor: dict) -> dict:
        """Delete ONE registry version's storage (``deploy delete``, plan 2.3).

        Refused (ValueError) while any publish row pins the version, while
        it is in review, or while its build is queued/running — the one
        rule ``deployment_backend.delete_block_of`` states for both
        editions. Otherwise the registry JSON, the whole sibling content
        dir and the version's registry entry go; the history keeps the
        deploy line and gains the delete line; the number is never reused.
        The SaaS override deletes the same files plus the
        ``deployment_artifacts`` row.

        Returns ``{'projectId', 'version', 'kind', 'sha256', 'deleted'}``.
        """
        return await self._deployment_backend().delete_version(org_id, project_id, version, actor)

    async def publish_get(self, org_id: str, kind: str, app_id: str, audience: dict) -> dict | None:
        """One audience's publish row of one app, or None."""
        return await self._deployment_backend().publish_get(org_id, kind, app_id, audience)

    async def publish_of_app(self, org_id: str, kind: str, app_id: str) -> list:
        """Every live publish row of one app (the where/reverse index feed)."""
        return await self._deployment_backend().publish_of_app(org_id, kind, app_id)

    async def publish_list(self, org_id: str, kind: str, audiences: list) -> list:
        """Every live publish row matching ANY audience, across apps."""
        return await self._deployment_backend().publish_list(org_id, kind, audiences)

    async def publish_set_state(
        self, org_id: str, kind: str, app_id: str, audience: dict, state: str, actor: dict
    ) -> dict:
        """Flip one publish row's serving state (approve/disable/remove)."""
        return await self._deployment_backend().publish_set_state(org_id, kind, app_id, audience, state, actor)

    # ── Seeding — platform built-ins from apps.json (both editions) ──────────

    async def seed_app(self, org_id: str, entry: dict, actor: dict) -> dict:
        """Mint one apps.json entry as a pre-approved rail version + bundle copy.

        The edition-neutral primitive: registers the seed artifact (born
        'ready') and copies the built bundle into the store beside it.
        Binding the version to an audience is the caller's job — each
        edition records visibility its own way (SaaS: DB rows via the pod
        deploy tool; OSS: the meta file via its init sequence).
        """
        from .seed_apps import seed_app

        return await seed_app(self, org_id, entry, actor)

    async def seed_apps_from_manifest(self, org_id: str, actor: dict, *, force: bool = False, seed_entry=None) -> dict:
        """Walk apps.json and register every absent platform app (idempotent).

        ``seed_entry`` lets an edition wrap the per-entry step (SaaS adds
        billing/fleet-repoint); defaults to the shared seed_manifest_app.
        Returns ``{total, seeded, skipped, failed}`` counts.
        """
        from .seed_apps import seed_apps_from_manifest

        return await seed_apps_from_manifest(self, org_id, actor, force=force, seed_entry=seed_entry)

    def platform_org_id(self) -> str:
        """The org the platform's own seeds are registered under.

        The org ``seed_apps_from_manifest``, ``seed_nodes_from_manifest`` and
        ``seed_pipes_from_manifest`` are run with: where a seeded node's rail
        rows are. A standalone
        server has one org, ``'local'``; the SaaS account names its platform
        org.

        Returns:
            The org id.
        """
        return 'local'

    async def seed_nodes_from_manifest(self, org_id: str, actor: dict) -> dict:
        """Walk nodes.json and seed every seeded node that is absent or changed.

        The nodes' counterpart of ``seed_apps_from_manifest``: each entry
        becomes a pre-approved rail version of kind 'node', with its package
        and served files in the store, bound to the public audience. A node
        whose newest seed version matches the build is left as it is.

        Args:
            org_id: Owning org: the platform org on SaaS, 'local' on OSS.
            actor: Audit actor for the registry rows.

        Returns:
            ``{total, seeded, skipped, failed}`` counts, plus ``error`` when nodes.json is missing.
        """
        from .seed_nodes import seed_nodes_from_manifest

        return await seed_nodes_from_manifest(self, org_id, actor)

    async def seed_pipes_from_manifest(self, org_id: str, actor: dict) -> dict:
        """Walk pipes.json and seed every platform pipeline that is absent or changed.

        The pipelines' counterpart of ``seed_nodes_from_manifest``, run after
        it (a pipe is checked against the nodes it names): each entry becomes
        what a deploy of its folder and a publish to ``@public`` write, a
        pre-approved rail version of kind 'pipe' named ``rocketride.<pipeId>``
        and its public binding, so the name resolves for every org. A pipeline
        whose newest seed version matches the build is left as it is.

        Args:
            org_id: Owning org: the platform org on SaaS, 'local' on OSS.
            actor: Audit actor for the registry rows.

        Returns:
            ``{total, seeded, skipped, failed}`` counts, plus ``error`` when pipes.json is missing.
        """
        from .seed_pipes import seed_pipes_from_manifest

        return await seed_pipes_from_manifest(self, org_id, actor)

    async def deployments_history_append(
        self, org_id: str, project_id: str, action: str, actor: dict, version: int = None, data: dict = None
    ) -> None:
        """Append one bare event to a project's history stream.

        The review/comms thread writer: 'request', 'approved', 'rejected',
        'reply' rows ride the same stream as the machine audit — ``data``
        carries the human payload (message, side, notes).
        """
        await self._deployment_backend().history_append(org_id, project_id, action, actor, version=version, data=data)

    async def deployments_set_state(
        self,
        org_id: str,
        team_id: str,
        project_id: str,
        state: str,
        actor: dict,
        only_version: 'int | None' = None,
    ) -> dict:
        """Enable/disable/error/soft-remove a team deployment.

        ``only_version`` writes only while the deployment still points at that version, and raises
        ``deployment_backend.DeploymentMoved`` otherwise (``DeploymentBackend.set_state``).
        """
        return await self._deployment_backend().set_state(
            org_id, team_id, project_id, state, actor, only_version=only_version
        )

    async def deployments_schedule_set(
        self,
        org_id: str,
        team_id: str,
        project_id: str,
        source_id: str,
        cron: 'str | None',
        actor: dict,
        ttl: 'int | None' = None,
    ) -> dict:
        """Set (or clear with cron=None) one source's schedule.

        The paused flag is untouched (preserved on edit, False on create) —
        ``deployments_schedule_set_paused`` owns it.
        """
        return await self._deployment_backend().schedule_set(org_id, team_id, project_id, source_id, cron, actor, ttl)

    async def deployments_source_config_set(
        self,
        org_id: str,
        team_id: str,
        project_id: str,
        source_id: str,
        trace_level: 'str | None',
        debug_out: bool,
        actor: dict,
    ) -> dict:
        """Set one source's execution settings (trace level + debug output)."""
        return await self._deployment_backend().source_config_set(
            org_id, team_id, project_id, source_id, trace_level, debug_out, actor
        )

    async def deployments_schedule_set_paused(
        self, org_id: str, team_id: str, project_id: str, source_id: str, paused: bool, actor: dict
    ) -> dict:
        """Pause or resume one source's schedule, preserving cron/ttl."""
        return await self._deployment_backend().schedule_set_paused(
            org_id, team_id, project_id, source_id, paused, actor
        )

    async def deployments_mark_run(self, org_id: str, team_id: str, project_id: str, source_id: str) -> None:
        """Stamp lastRunAt after the scheduler fires a source (best-effort)."""
        await self._deployment_backend().mark_run(org_id, team_id, project_id, source_id)

    async def deployments_list(self, org_id: str, team_id: 'str | None' = None) -> list:
        """Non-removed deployments joined with registry info.

        ``team_id`` scopes to one audience (``=team/<tid>``, ``=user/<uid>``, ``@public``);
        None returns the WHOLE org — every team and every personal space.
        Mechanical by design: visibility slicing is the command layer's.
        """
        return await self._deployment_backend().list_team(org_id, team_id)

    async def deployments_get(self, org_id: str, team_id: str, project_id: str) -> 'dict | None':
        """One team deployment (joined with registry info), or None."""
        return await self._deployment_backend().get(org_id, team_id, project_id)

    async def deployments_versions(self, org_id: str, project_id: str) -> list:
        """The registry entries for a project, newest first (version strip)."""
        return await self._deployment_backend().versions(org_id, project_id)

    async def deployments_version_entries(self, wanted: list) -> dict:
        """
        The registry entries of many versions in one read (the Catalog's listing, R16).

        Args:
            wanted: ``(org_id, project_id, version)`` triples, of any orgs.

        Returns:
            ``{(org_id, project_id, version): entry}`` for the versions the
            registry holds; one it does not hold is absent.

        Raises:
            Exception: The registry could not be read (never read as "no such version").
        """
        return await self._deployment_backend().version_entries(list(wanted))

    async def deployments_kinds(self, org_id: str, project_ids: list) -> dict:
        """
        The registry kind of each name that has a name row (plan 9.1, G2).

        A desktop holds apps and pipes alike under their fully qualified
        names, and the kind is never stored beside them: it is the name
        row's (``deployment_projects.kind`` on SaaS, the project meta on
        OSS), fixed at the first deploy (B37). Names without a row are
        absent from the answer; :func:`desktop_kind` reads such a name as an
        app.

        Args:
            org_id: The caller's org (the file edition reads its tree; the DB
                edition reads every org's rows, the developer-id prefix
                belonging to one org).
            project_ids: The names to look up.

        Returns:
            ``{name: kind}`` for the names that have a row.
        """
        return await self._deployment_backend().kinds_of(org_id, list(project_ids))

    async def deployments_history(
        self, org_id: str, project_id: str, team_id: 'str | None' = None, list_args: 'dict | None' = None
    ) -> dict:
        """The audit trail as a list-API envelope, newest (seq) first.

        ``list_args`` is the standard list-API argument set (page/page_size/
        search/filters/sort). Paging lives in the BACKEND because history is
        unbounded by design (append-only enterprise audit): the SaaS backend
        pages in SQL rather than materializing the whole trail.
        """
        return await self._deployment_backend().history(org_id, project_id, team_id, list_args)

    async def deployments_artifact(self, org_id: str, project_id: str, version: int) -> dict:
        """Load one artifact version, sha256-verified against the registry."""
        return await self._deployment_backend().artifact(org_id, project_id, version)

    def deployments_iter_enabled(self):
        """Async-generate every ENABLED team deployment (the scheduler feed)."""
        return self._deployment_backend().iter_enabled()

    # =========================================================================
    # DAP COMMAND DISPATCH — SaaS overrides all of these
    # =========================================================================

    async def handle_account(self, conn, request):
        """
        Dispatch an ``rrext_account_*`` DAP command to the account handler.

        OSS raises NotImplementedError — account management requires SaaS.
        The SaaS implementation delegates to ``account_handler.handle()``.

        Args:
            conn:    ``TaskConn`` instance — provides ``_account_info``,
                     ``build_response()``, ``require_zitadel_auth()``, etc.
            request: Raw DAP request dict.
        """
        raise NotImplementedError('Account management requires SaaS mode')

    async def handle_saas(self, conn, request):
        """
        Dispatch an ``rrext_saas`` platform-admin DAP command.

        OSS raises NotImplementedError — the uniform edition signal, not the
        bare AttributeError a missing method would leak. The SaaS
        implementation delegates to ``saas_handler.handle()``.

        Args:
            conn:    ``TaskConn`` instance.
            request: Raw DAP request dict.
        """
        raise NotImplementedError('SaaS administration requires SaaS mode')

    async def handle_billing_rates(self, conn, request):
        """
        Dispatch an ``rrext_billing_rates`` DAP command (deprecated surface).

        OSS raises NotImplementedError — there is no billing backend
        standalone. The SaaS implementation overrides this method.

        Args:
            conn:    ``TaskConn`` instance.
            request: Raw DAP request dict.
        """
        raise NotImplementedError('Billing rates require SaaS mode')

    async def handle_app(self, conn, request):
        """
        Dispatch an app-family DAP command to the app/catalog handler.

        The catalog READ surface (``rrext_app`` list/get) is served on BOTH
        editions with one shape, so clients never branch per edition: this
        base implementation answers from the same scope walk the login
        assembly uses, decorated by ``decorate_desktop`` exactly as OSS login
        decorates (``appStatus: 'free'``, ``onDesktop`` from the user's
        stored desktop — the catalog and the handshake can never disagree).
        The desktop WRITES (``desktop_add`` / ``desktop_remove``) change the
        per-user desktop list and push the refreshed identity to the user's
        connections, as SaaS does (plan 9.1, B41); either takes an app id or
        a published pipe's address, the add gated by the name's kind (Step
        6b.4). The ``list``/``get`` reads stay apps only. The rest of the catalog
        (``list_mine``/``admin_*``/``pricing_*`` — developer rails, the
        review ladder, Stripe) is genuinely SaaS-only and raises
        NotImplementedError. ``rrext_deploy_app`` is
        app deploy control on the shared deployments registry and works on both
        editions, with two subcommands special on OSS: ``developer_status``
        (answered from the session's org — OSS carries the fixed
        ``rocketride`` namespace) and the remaining ``developer_*`` verbs
        (developer-account / Stripe registration — SaaS only). Dev previews
        are LOCAL-FIRST: the dev server proxies the engine and preview pages
        register the app client-side, so the server holds no dev state.
        The SaaS implementation overrides this method entirely and delegates
        to ``app_handler.handle()``.

        Args:
            conn:    ``TaskConn`` instance.
            request: Raw DAP request dict.
        """
        command = request.get('command')
        sub = (request.get('arguments', {}) or {}).get('subcommand') or ''
        if command == 'rrext_deploy_app':
            # Namespace status is readable on both editions — the session
            # already carries the org's developerId ('rocketride' on OSS), so
            # the App Builder's DEPLOY page can render without a SaaS lookup.
            # Same body shape as the SaaS handler; OSS has no Stripe Connect.
            if sub == 'developer_status':
                org = getattr(conn._account_info, 'organization', None)
                dev = org.get('developerId') if isinstance(org, dict) else getattr(org, 'developerId', None)
                return conn.build_response(
                    request,
                    body={
                        'developerId': dev,
                        'stripeAccountId': None,
                        'stripeAccountStatus': 'none',
                    },
                )
            # Developer-account / Stripe registration is SaaS-only.
            if sub.startswith('developer_'):
                raise NotImplementedError('Developer registration requires SaaS mode')
            # App publish control rides the shared deployments registry.
            from ai.account.app_deploy import handle_deploy_app

            return await handle_deploy_app(conn, request)

        # ── rrext_app: the catalog surface, OSS ──────────────────────────────
        args = request.get('arguments', {}) or {}
        info = getattr(conn, '_account_info', None)
        user_id = getattr(info, 'userId', None) if info else None
        org_id = self._org_id_of(info)

        if sub in ('list', 'get'):
            # The caller's reachable set — the SAME walk the login assembly
            # uses (public + the local team/user rails when authenticated;
            # public only when anonymous), so the picker sees @me/@team rows.
            if user_id:
                # AccountInfo carries ONE org (models.py); the walk wants a
                # list. The OSS override ignores it (registry-only), so this
                # exists for signature fidelity, not behaviour.
                org = getattr(info, 'organization', None)
                orgs = [org if isinstance(org, dict) else {'id': getattr(org, 'id', 'local')}] if org else []
                try:
                    apps = await self.get_apps_for_user(user_id, orgs)
                except InventoryUnavailableError:
                    # The registry did not answer: an empty answer for now,
                    # and NO first desktop written from the outage.
                    apps = []
                # OSS decoration — the login assembly's, so the catalog and
                # the handshake agree by construction.
                await self.decorate_desktop(user_id, org_id, apps, seed=bool(apps))
            else:
                # Anonymous: nothing is on a desktop and every action needs a
                # sign-in first (the SaaS catalog's anonymous shape).
                apps = await self.get_public_apps()
                for entry in apps:
                    entry['appStatus'] = 'auth'
                    entry['onDesktop'] = False
            # Shell-compatibility narrowing, shape parity with SaaS.
            shell = args.get('shell')
            if shell:
                apps = [a for a in apps if a.get('shells') is None or shell in (a.get('shells') or [])]
            if sub == 'get':
                app_id = args.get('appId', '')
                if not app_id:
                    return conn.build_error(request, 'appId is required')
                entry = next((a for a in apps if a.get('id') == app_id), None)
                if entry is None:
                    return conn.build_error(request, 'App not found')
                # No pricing backend on OSS — an empty price list, not an error.
                return conn.build_response(request, body={'app': entry, 'prices': []})
            return conn.build_response(request, body={'apps': apps})

        if sub in ('desktop_add', 'desktop_remove'):
            # The desktop writes: change the user's stored list, then push the
            # refreshed identity to every connection of the user (the SaaS
            # handler's shape — ``push_account_update`` after the row change).
            # ``appId`` is an app id or a pipe's address (plan 9.1): both are
            # fully qualified names on the one list.
            from .desktop import UnreadableDesktopError
            from .manifest_push import push_account
            from .pipe_deploy import desktop_kind, reachable_pipe_entry

            app_id = args.get('appId', '')
            if not app_id:
                return conn.build_error(request, 'appId is required')
            if not user_id:
                return conn.build_error(request, 'Authentication required')
            # The gate: anything the caller's reachable catalog returns is
            # installable (publish visibility IS the access rule). The walk
            # runs OUTSIDE the desktop lock — on OSS it decorates through
            # ``desktop_app_ids``, which takes this same non-reentrant lock.
            # The read, the seed, the change and the write sit under the
            # lock, so two requests for one user cannot lose an update; the
            # identity push follows the write.
            with self._deployments_read_snapshot():
                try:
                    stored = await self._desktop_app_ids_if_stored(user_id, org_id)
                except UnreadableDesktopError as exc:
                    return conn.build_error(request, str(exc))
                reachable: Optional[list] = None
                org = getattr(info, 'organization', None)
                orgs = [org if isinstance(org, dict) else {'id': getattr(org, 'id', 'local')}] if org else []

                async def _ensure_reachable() -> list:
                    nonlocal reachable
                    if reachable is None:
                        reachable = [a.get('id') for a in await self.get_apps_for_user(user_id, orgs)]
                    return reachable

                if sub == 'desktop_add':
                    # The gate by kind, the name row's answer (G2): a pipe must
                    # serve the caller a listed version through the one resolver;
                    # an app must be in the reachable catalog. Removal needs no
                    # gate: any name leaves the list.
                    try:
                        kind = desktop_kind(await self.deployments_kinds(org_id, [app_id]), app_id)
                    except Exception as exc:
                        debug(f'[account] desktop_add: the name rows did not answer: {exc}')
                        return conn.build_error(request, 'The app catalog is unavailable; try again.')
                    if kind == 'pipe':
                        try:
                            entry = await reachable_pipe_entry(self, info, app_id)
                        except Exception as exc:
                            debug(f'[account] desktop_add: {app_id} could not be resolved: {exc}')
                            return conn.build_error(request, 'The app catalog is unavailable; try again.')
                        if entry is None:
                            return conn.build_error(request, 'Agent not found')
                    else:
                        try:
                            if app_id not in await _ensure_reachable():
                                return conn.build_error(request, 'App not found')
                        except InventoryUnavailableError:
                            return conn.build_error(request, 'The app catalog is unavailable; try again.')

                if stored is None:
                    try:
                        await _ensure_reachable()
                    except InventoryUnavailableError:
                        return conn.build_error(request, 'The app catalog is unavailable; try again.')

                async with self._desktop_lock(org_id, user_id):
                    try:
                        desktop = await self._desktop_ids_unlocked(user_id, org_id, reachable or [])
                    except UnreadableDesktopError as exc:
                        return conn.build_error(request, str(exc))
                    changed = [*desktop, app_id] if sub == 'desktop_add' else [a for a in desktop if a != app_id]
                    changed = list(dict.fromkeys(changed))
                    if changed != desktop:
                        await self._desktop_backend().write(org_id, user_id, changed)
                # A removal names what it took off: the push carries a removed
                # pipe, flagged off the desktop, to every session of the user
                await push_account(conn._server, user_id, removed=(app_id,) if sub == 'desktop_remove' else ())
            if sub == 'desktop_add':
                return conn.build_response(request, body={'added': True, 'appId': app_id})
            return conn.build_response(request, body={'removed': True, 'appId': app_id})

        raise NotImplementedError('App catalog administration requires SaaS mode')

    @staticmethod
    def _org_id_of(info) -> str:
        """
        The organization id a session's desktop belongs to.

        Args:
            info: The connection's ``AccountInfo`` (or None when anonymous).

        Returns:
            The org id; ``'local'`` when the session carries none (OSS).
        """
        org = getattr(info, 'organization', None) if info else None
        org_id = org.get('id') if isinstance(org, dict) else getattr(org, 'id', None)
        return str(org_id or 'local')

    @staticmethod
    def catalog_order(entries: list) -> list:
        """
        The Catalog's order: by display name, ascending, whatever the case.

        Both editions' ``rrext_public_catalog`` order the whole list with
        this before they cut a page, so the pages of one catalog follow one
        another and a client that shows the list as sent shows it by name.
        Apps and agents sort as one list. An entry without a name sorts by
        its id; two entries of one name are ordered by id.

        Args:
            entries: The catalog entries (apps and ``kind: 'pipe'`` agents).

        Returns:
            A new list in catalog order; ``entries`` is left as it was.
        """
        return sorted(
            entries,
            key=lambda e: (str(e.get('name') or e.get('id') or '').lower(), str(e.get('id') or '')),
        )

    @staticmethod
    def catalog_filter(entries: list, args: dict) -> list:
        """
        The filters ``rrext_public_catalog`` documents: a category, then a search.

        Both editions' ``rrext_public_catalog`` apply this to the whole list
        before :meth:`catalog_order` and the page cut, so ``total`` counts
        what the filters kept. Both match by Unicode case folding ('STRASSE'
        finds 'Straße'). A blank or absent argument filters nothing.

        Args:
            entries: The catalog entries (apps and ``kind: 'pipe'`` agents).
            args: The command's arguments: ``category`` keeps an entry that
                lists that category; ``search`` keeps an entry whose id,
                name, description or tagline contains the text, inside one
                of those fields (never across the boundary of two).

        Returns:
            A new list of the entries kept, in their order; ``entries`` is
            left as it was.
        """
        kept = list(entries)
        # Step 1: one of the entry's categories
        category = str(args.get('category') or '').strip().casefold()
        if category:
            kept = [e for e in kept if category in [str(c).casefold() for c in e.get('categories') or []]]
        # Step 2: a substring of one field
        search = str(args.get('search') or '').strip().casefold()
        if search:
            fields = ('id', 'name', 'description', 'tagline')
            kept = [e for e in kept if any(search in str(e.get(f) or '').casefold() for f in fields)]
        return kept

    async def handle_public(self, conn, request):
        """
        Dispatch an ``rrext_public_*`` DAP command.

        Available on both authenticated and unauthenticated connections.
        The ``rrext_public_probe`` command is handled directly by
        ``PublicCommands``; this method handles ``rrext_public_catalog``
        and any future public commands that need account-layer logic.

        OSS answers from the public publish rung, decorated for an
        authenticated caller with ``appStatus`` and the real ``onDesktop``
        (``decorate_desktop``) so the catalog picker needs no reconciliation;
        anonymous callers see ``appStatus: 'auth'`` and nothing on a desktop.
        A signed-in caller's page also lists the agents: every listed pipe
        they reach, as a ``kind: 'pipe'`` entry (``catalog_pipes``, plan 9.1),
        decorated the same way. SaaS queries the catalog DB with pagination
        and optional subscription overlay for authenticated callers. Both
        editions answer the list by name, ascending (``catalog_order``),
        sorted before the page is cut.

        Args:
            conn:    ``TaskConn`` instance.
            request: Raw DAP request dict.
        """
        args = request.get('arguments') or {}
        offset = args.get('offset', 0)
        limit = min(args.get('limit', 20), 100)
        info = getattr(conn, '_account_info', None)
        from .desktop import UnreadableDesktopError

        user_id = getattr(info, 'userId', None) if info else None
        with self._deployments_read_snapshot():
            apps = await self.get_public_apps()
            if user_id:
                # The agents beside the apps, signed in only (the pipe feed's
                # rule). They never seed a first desktop: the seed below is the
                # app inventory alone.
                apps = apps + await self.catalog_pipes(info)
                org_id = self._org_id_of(info)
                # Only assemble the full user inventory when the desktop has not
                # been seeded yet; once a stored desktop exists, reading it
                # avoids an extra full-org app scan on every catalog call.
                try:
                    stored = await self._desktop_app_ids_if_stored(user_id, org_id)
                except UnreadableDesktopError:
                    # As decorate_desktop: the apps still list, none marked on the desktop, nothing written
                    stored = []
                if stored is not None:
                    desktop = set(stored)
                    for entry in apps:
                        entry['appStatus'] = 'free'
                        entry['onDesktop'] = entry.get('id') in desktop
                else:
                    # The public rung is a SUBSET of what the caller can reach: a
                    # first desktop seeded from it would leave the team-only apps
                    # off, so the seed is the caller's whole reachable inventory.
                    org = getattr(info, 'organization', None)
                    orgs = [org if isinstance(org, dict) else {'id': getattr(org, 'id', 'local')}] if org else []
                    try:
                        inventory = [a.get('id') for a in await self.get_apps_for_user(user_id, orgs)]
                        await self.decorate_desktop(user_id, org_id, apps, inventory)
                    except InventoryUnavailableError:
                        # The registry did not answer: membership from the stored
                        # desktop (or none), and no first desktop written.
                        await self.decorate_desktop(user_id, org_id, apps, seed=False)
            else:
                for entry in apps:
                    entry['appStatus'] = 'auth'
                    entry['onDesktop'] = False
        # Shell-compatibility narrowing, shape parity with SaaS.
        shell = args.get('shell')
        if shell:
            apps = [a for a in apps if a.get('shells') is None or shell in (a.get('shells') or [])]

        # The filters the command documents (category, search), before the page is cut
        apps = self.catalog_filter(apps, args)

        # By name, then the page: a page is a slice of the sorted catalog
        apps = self.catalog_order(apps)
        total = len(apps)
        page = apps[offset : offset + limit]

        return conn.build_response(
            request,
            body={
                'apps': page,
                'total': total,
                'offset': offset,
                'limit': limit,
            },
        )
