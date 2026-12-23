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
# OPEN-SOURCE ACCOUNT
# Used when the `account/auth/` SaaS subpackage is not present.
# Single shared secret from RR_APIKEY — no database, no OAuth.
# =============================================================================

"""
OSS (open-source) Account implementation.

This module provides a minimal ``Account`` class used when the proprietary
``account/auth/`` subpackage has not been overlaid by a SaaS build.

Authentication is performed against the ``RR_APIKEY`` environment variable,
the server's own setting (``ROCKETRIDE_APIKEY`` is the key a CLIENT sends;
see ``ai.common.server_env``).  All
account-management methods (user profile, API keys, organisations, teams,
billing) raise ``NotImplementedError`` because they require the SaaS backend.

The single authenticated identity is a local "Developer" user who belongs to
a synthetic ``local`` organisation and team with full admin permissions.
"""

import asyncio
import hmac
import os
import time
from depends import depends as _depends

# Install any OSS-specific Python dependencies declared in the sibling
# requirements.txt before importing anything else from this module.
_depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

import ipaddress
from typing import Any, Dict, List, Optional, Tuple, Union

from rocketlib import debug

from ai.common.server_env import server_api_key

from ..base import STORED_ENV_REMOVED, AccountBase, InventoryUnavailableError

# The web server's bind address when none is configured (ai.constants
# CONST_DEFAULT_WEB_HOST); kept literal so this module imports nothing more
_DEFAULT_BIND_HOST = 'localhost'


def _is_loopback(host: str) -> bool:
    """
    Whether a bind address only accepts connections from this machine.

    ``localhost`` and loopback IPs (127.0.0.0/8, ::1) do. Anything else,
    including an empty host, 0.0.0.0, :: and other hostnames, is treated as
    reachable from the network.
    """
    host = (host or '').strip().strip('[]')
    if host.lower() == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


# The account commands and subcommands that read, wrote or listed stored
# environment variables; each is refused with STORED_ENV_REMOVED
_STORED_ENV_COMMANDS = ('rrext_account_me', 'rrext_account_teams', 'rrext_account_org')
_STORED_ENV_SUBCOMMANDS = ('get_env', 'set_env', 'update_env', 'env_keys')


# The ONE developer id (address namespace) of a standalone server: every
# task address and every published artifact on this install lives under it.
CONST_DEVELOPER_ID = 'rocketride'

# The ONE org of a standalone server, the synthetic org every sign-in belongs to.
LOCAL_ORG_ID = 'local'

# The ONE person of a standalone server: every sign-in is this person, a member of LOCAL_ORG_ID.
LOCAL_USER_ID = 'local'

# The permissions the standalone org's one team grants: all of them.
_LOCAL_TEAM_PERMISSIONS = (
    'team.admin',
    'task.control',
    'task.data',
    'task.monitor',
    'task.debug',
    'task.store',
    'app.publish',
    'pipeline.publish',
    'node.publish',
)


def _local_teams() -> List[Dict[str, Any]]:
    """
    The teams of the standalone org, a fresh copy each call: its one team, ``local``.

    The sign-in's session and ``Account.person_teams`` both list these, so the
    teams a session names and the teams a callerless run may name are one list.

    Returns:
        ``[{'id', 'name', 'permissions'}]``.
    """
    return [{'id': 'local', 'name': 'Development', 'permissions': list(_LOCAL_TEAM_PERMISSIONS)}]


# The later incomplete-deploy pass runs this many seconds after the row it waits for is due, and a pass that
# failed outright is tried again after _RECOVERY_RECHECK_RETRY
_RECOVERY_RECHECK_MARGIN = 1.0
_RECOVERY_RECHECK_RETRY = 60.0

# A server with the client's key name and not its own: configured for a key,
# so it neither starts nor accepts a login until the operator names the key.
_CLIENT_KEY_ONLY = (
    'This server reads its API key from RR_APIKEY. ROCKETRIDE_APIKEY is the key a client '
    'sends; set RR_APIKEY to the key this server requires (or unset both for an open local server).'
)


class Account(AccountBase):
    """
    Open-source authentication and account management.

    Authentication:   RR_APIKEY environment variable.
    Account mgmt:     Not available — all methods raise NotImplementedError.
    """

    capabilities = ('oss',)

    # No review ladder on a single-operator server: the developer IS the
    # admin, so @public publishes directly (app_deploy skips the 'ready'
    # gate; the 'failed'/built gates still apply).
    review_ladder = False

    # The pending later pass of the incomplete-deploy recovery (``_recheck_incomplete_deploys``), or None
    _recovery_recheck_task: Optional[asyncio.Task] = None

    # =========================================================================
    # AUTH
    # =========================================================================

    async def authenticate(self, credential: str) -> Union[Any, Tuple[int, str]]:
        """
        Authenticate a credential against the ``RR_APIKEY`` environment variable.

        Uses ``hmac.compare_digest`` for a constant-time comparison that avoids
        leaking the secret key length or content via timing side-channels.

        Args:
            credential (str): The raw API key supplied by the connecting client.

        Returns:
            AccountInfo: A fully-populated AccountInfo for the local developer
                identity if the credential matches.
            Tuple[int, str]: A ``(401, message)`` error tuple if authentication
                fails, or when only the client's ``ROCKETRIDE_APIKEY`` is set
                (``init_account`` refuses that start; this refuses it again).
        """
        # Import AccountInfo here (not at module level) to avoid a circular
        # import because ai.account.__init__ imports this module.
        from ai.account.models import AccountInfo

        # Step 1: the server's key, without the whitespace around it (a line
        # break from a .env or a secret file is never part of what a client
        # sends); empty means authentication is not configured and every
        # credential is accepted. Never fall open on the client's spelling: a
        # server that has only ROCKETRIDE_APIKEY was configured for a key and
        # must not start accepting anyone
        oss_key = server_api_key()
        if not oss_key and os.environ.get('ROCKETRIDE_APIKEY'):
            return (401, _CLIENT_KEY_ONLY)

        # Step 2: a configured key must match, compared in constant time.
        # RR_APIKEY, trimmed, is the key; rotation is the operator's
        if oss_key and not hmac.compare_digest(oss_key.encode('utf-8'), (credential or '').encode('utf-8')):
            return (401, 'Invalid API key')

        # The app list: a registry that cannot answer must never block
        # sign-in — the connect proceeds with no apps (the shell has nothing
        # to register), and the desktop is NOT seeded from the outage.
        try:
            apps = await self._assemble_apps()
        except InventoryUnavailableError:
            apps = []

        # Credential matched — synthesise a local AccountInfo that grants the
        # connecting developer full admin access to the single 'local' team.
        info = AccountInfo(
            auth=credential,
            userToken=credential,
            userId=LOCAL_USER_ID,
            displayName='RocketRide Developer',
            givenName='',
            familyName='',
            preferredUsername='developer',
            email='',
            emailVerified=False,
            phoneNumber='',
            phoneNumberVerified=False,
            locale='',
            devTeam='local',
            teamOrder=['local'],
            # Single synthetic organisation with org.admin so that
            # resolve_team_permissions expands to the full permission set.
            organization={
                'id': LOCAL_ORG_ID,
                'name': 'Local',
                # Standalone publishes under the shared platform namespace:
                # anyone running the OSS server can deploy modified
                # rocketride.* apps to any of their own server's rungs —
                # including @public, which publishes directly here
                # (review_ladder=False above; no review on a
                # single-operator server). Upstreaming a change to the
                # common apps still happens via PR, and every rung is local
                # to this install, so the namespace grant never leaves it.
                'developerId': CONST_DEVELOPER_ID,
                'permissions': ['org.admin'],
                'teams': _local_teams(),
            },
            # OSS: full manifest entries, free, with the user's real desktop
            # membership (seeded with the whole inventory on the first
            # sign-in) — so the shell can register MF remotes after auth. The
            # scope walk resolves EVERY app (built-ins are seeded registry
            # rows) so the INITIAL connect sees them, not just refreshes.
            apps=apps,
            capabilities=self.capabilities,
        )
        # The desktop's agents (plan 9.1, Step 6b.4): the pipe addresses on
        # the stored list, each as this identity reaches it now. Resolved
        # with the identity itself (the one resolver needs the caller), so
        # appended once it exists; never fails the sign-in.
        tiles = await self.desktop_pipe_tiles(info)
        if tiles:
            info.apps = [*info.apps, *tiles]
        return info

    async def _assemble_apps(self, *, coalesce: bool = True) -> List[Dict]:
        """The full OSS app list — registry-only (single source of truth).

        Built-ins are seeded into the deployment registry at init
        (``_seed_builtin_apps``), so runtime assembly never consults
        apps.json: every app — seeded or user-published — resolves through
        the ONE scope walk over the publish bindings. Dev previews are
        LOCAL-FIRST (client-side registration in the preview page) — no
        server-side overlay exists. OSS decoration (``decorate_desktop``):
        everything is free; ``onDesktop`` is the local user's stored desktop,
        seeded with this whole inventory on the first sign-in.

        Concurrent callers on the same event loop coalesce onto one in-flight
        assembly when ``coalesce`` is True so bursts of HTTP/WebSocket connects
        do not stack full registry scans behind each other. Explicit post-mutation
        refreshes pass ``coalesce=False`` to start a fresh scan and replace the
        in-flight slot.

        Raises:
            InventoryUnavailableError: The registry did not answer. Distinct
                from an empty inventory so no caller seeds a desktop from an
                outage; the first successful assembly seeds.
        """
        loop = asyncio.get_running_loop()
        if coalesce:
            inflight = getattr(self, '_assemble_apps_inflight', None)
            if inflight is not None and inflight[0] is loop and not inflight[1].done():
                return [dict(entry) for entry in await asyncio.shield(inflight[1])]

        task: asyncio.Task[List[Dict]]

        async def _run() -> List[Dict]:
            try:
                return await self._assemble_apps_fresh()
            finally:
                if getattr(self, '_assemble_apps_inflight', None) == (loop, task):
                    self._assemble_apps_inflight = None

        task = loop.create_task(_run())
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        self._assemble_apps_inflight = (loop, task)
        return [dict(entry) for entry in await asyncio.shield(task)]

    async def _assemble_apps_fresh(self) -> List[Dict]:
        """Run one uncoalesced OSS app assembly from the publish registry and desktop."""
        from ai.account.app_deploy import resolve_app_pins

        try:
            # strict: the resolver's own publish_list guard answers [] to
            # every other caller; here an outage must stay distinguishable
            # from an empty inventory (the desktop seeds from this list).
            entries = await resolve_app_pins('local', 'local', ['local'], strict=True)
        except InventoryUnavailableError:
            raise
        except Exception as exc:
            # A broken publish store must never block sign-in — but say so,
            # and say it as a failure, never as "no apps".
            debug(f'[oss] app pin resolution failed: {exc}')
            raise InventoryUnavailableError(str(exc)) from exc
        # Skip ONE malformed pin, not the whole set. A genuinely empty
        # inventory still seeds (an empty desktop is a real answer).
        apps: List[Dict] = [entry for entry in entries if entry.get('id')]
        try:
            return await self.decorate_desktop('local', 'local', apps)
        except Exception as exc:
            # A desktop store that cannot be read must not block sign-in
            # either: the inventory is shown, nothing is marked on the
            # desktop, and the next read seeds again.
            debug(f'[oss] desktop read failed: {exc}')
            for entry in apps:
                entry['appStatus'] = 'free'
                entry['onDesktop'] = False
            return apps

    # =========================================================================
    # INIT — seed built-ins into the registry (apps.json is the seed)
    # =========================================================================

    async def init_account(self, server) -> None:
        """
        OSS startup: refuse a keyless start that is not safe, then seed the built-in apps.

        Without ``RR_APIKEY``, ``authenticate`` accepts any credential as the
        full-admin local developer. That is only safe when nothing but this
        machine can connect, so an engine bound to any other address
        (``--host=0.0.0.0``, as the Docker image does) refuses to start until
        a key is set. The SaaS account refuses to start without Zitadel in the
        same way.

        Single process, so seeding rides the init sequence directly (SaaS
        runs the shared seeder from its pod-deploy tool instead — many pods
        must not race at boot). Seeding failures never block startup: the
        engine is useful without the app rail.

        Args:
            server: ``WebServer`` instance; its ``config['host']`` is the bind address.

        Raises:
            SystemExit: ``ROCKETRIDE_APIKEY`` is set and ``RR_APIKEY`` is not,
                or the bind address is not loopback and ``RR_APIKEY`` is unset;
                either way the server would accept every credential. Like the
                other startup refusals in eaas.py, it exits with code 1 and the
                message, without a traceback.
        """
        # Step 1: a key configured under the client's name is the one start
        # this server refuses; serving would accept everyone. A key of
        # whitespace alone is no key, as authenticate reads it
        if not server_api_key() and os.environ.get('ROCKETRIDE_APIKEY'):
            raise SystemExit(_CLIENT_KEY_ONLY)

        # Step 2: no key is the local developer mode, for loopback only
        # the same default as WebServer.run; an empty host binds every interface
        host = (getattr(server, 'config', None) or {}).get('host', _DEFAULT_BIND_HOST)
        if not server_api_key() and not _is_loopback(host):
            raise SystemExit(
                f'Refusing to listen on {host!r} without RR_APIKEY: without a key the engine '
                'accepts any credential as an admin. Set RR_APIKEY, or bind to 127.0.0.1.'
            )

        # Step 3: fail any pipe/node/app version left 'private' by a killed deploy
        try:
            await self._recover_incomplete_deploys()
        except Exception as exc:
            debug(f'[oss] incomplete deploy recovery failed: {exc}')

        # Step 4: the built-in apps
        try:
            await self._seed_builtin_apps()
        except Exception as exc:
            debug(f'[oss] built-in app seeding failed: {exc}')

        # Step 5: the seeded nodes
        try:
            await self._seed_nodes()
        except Exception as exc:
            debug(f'[oss] seeded node seeding failed: {exc}')

        # Step 6: the platform's pipelines, checked against the nodes just seeded
        try:
            await self._seed_pipes()
        except Exception as exc:
            debug(f'[oss] platform pipeline seeding failed: {exc}')

    async def _recover_incomplete_deploys(self) -> None:
        """Fail pipe/node/app versions left ``'private'`` by a killed deploy (OSS promotes every finished one to ``'ready'``)."""
        from ai.account.seed_apps import SYSTEM_ACTOR

        backend = self._deployment_backend()
        recovered = await backend.fail_incomplete_deploys(LOCAL_ORG_ID, SYSTEM_ACTOR)
        if recovered:
            debug(f'[oss] marked {recovered} interrupted deploy version(s) failed')
        # A row left for later (a peer's live upload lease, a recent leaseless row, a cleanup that failed)
        # gets another pass once it is due, so an upload whose process died inside its lease is still failed
        if backend.recovery_recheck_at is not None and self._recovery_recheck_task is None:
            self._recovery_recheck_task = asyncio.create_task(self._recheck_incomplete_deploys())

    async def _recheck_incomplete_deploys(self) -> None:
        """Run the incomplete-deploy recovery again each time the previous pass said a row is due."""
        from ai.account.seed_apps import SYSTEM_ACTOR

        backend = self._deployment_backend()
        try:
            while backend.recovery_recheck_at is not None:
                await asyncio.sleep(max(0.0, backend.recovery_recheck_at - time.time()) + _RECOVERY_RECHECK_MARGIN)
                try:
                    recovered = await backend.fail_incomplete_deploys(LOCAL_ORG_ID, SYSTEM_ACTOR)
                except Exception as exc:
                    debug(f'[oss] incomplete deploy recheck failed: {exc}')
                    backend.recovery_recheck_at = time.time() + _RECOVERY_RECHECK_RETRY
                    continue
                if recovered:
                    debug(f'[oss] marked {recovered} interrupted deploy version(s) failed on a later pass')
        finally:
            self._recovery_recheck_task = None

    async def _seed_nodes(self) -> None:
        """
        Seed the seeded nodes that are absent, and version-march the changed ones.

        The shared seeder decides per node (``seed_nodes.seed_manifest_node``):
        no seed version gives version 1 with its public binding, a version that
        matches the build is left alone, and a changed definition or folder
        gives the next version with the public binding moved to it. A build
        with no ``seed/nodes.json`` seeds nothing.
        """
        from ai.account.seed_apps import SYSTEM_ACTOR

        summary = await self.seed_nodes_from_manifest('local', SYSTEM_ACTOR)
        if summary.get('error'):
            debug(f'[oss] node seed skipped: {summary["error"]}')
        elif summary.get('seeded') or summary.get('failed'):
            debug(f'[oss] seeded/updated {summary.get("seeded", 0)} seeded node(s), {summary.get("failed", 0)} failed')

    async def _seed_pipes(self) -> None:
        """
        Seed the platform's pipelines that are absent, and version-march the changed ones.

        The shared seeder decides per pipeline (``seed_pipes.seed_manifest_pipe``),
        under the org ``local``, whose developer id ``rocketride`` names them:
        no seed version gives one with its public binding, a version that
        matches the build is left alone, and a changed folder gives the next
        version with the public binding moved to it. A build with no
        ``seed/pipes.json`` seeds nothing.
        """
        from ai.account.seed_apps import SYSTEM_ACTOR

        summary = await self.seed_pipes_from_manifest('local', SYSTEM_ACTOR)
        if summary.get('error'):
            debug(f'[oss] pipeline seed skipped: {summary["error"]}')
        elif summary.get('seeded') or summary.get('failed'):
            debug(f'[oss] seeded/updated {summary.get("seeded", 0)} pipeline(s), {summary.get("failed", 0)} failed')

    async def _seed_builtin_apps(self) -> None:
        """
        Seed absent built-ins and version-march changed ones.

        The OSS orchestration around the shared seeder:
        - no rail rows for an id     -> fresh seed (v1 + public binding)
        - seed rows current          -> no-op (binding self-heal only)
        - seed rows behind apps.json -> force: mint the NEXT version and
          repoint the public binding (append-only — older versions and any
          session pins on them survive). "Behind" is EITHER the manifest
          version string moving OR the built bundle's digest differing from
          the newest seed's recorded bundleSha256 — version strings lie when
          an upgrade ships a rebuilt bundle without a bump, and the digest is
          the truth. A seed row predating the digest field reads as changed
          (one re-seed records it). Neither trigger fires while the public
          rung serves a user's direct deploy: a release never repoints that.
        - rail rows but NO seed rows (a user deployed the id first) ->
          force: bind the public rung to a fresh SEED version, never to a
          user row
        """
        from ai.account.seed_apps import (
            PUBLIC_AUDIENCE,
            SEED_COMMENT,
            SYSTEM_ACTOR,
            bundle_digest,
            load_manifest_entries,
            manifest_changed,
            public_serves_user_deploy,
            seed_manifest_app,
        )

        try:
            entries = load_manifest_entries()
        except FileNotFoundError as exc:
            debug(f'[oss] app seed skipped: {exc}')
            return
        seeded = 0
        for entry in entries:
            app_id = entry.get('id')
            if not app_id:
                continue
            try:
                # Step 1: decide the per-app policy (see docstring).
                force = False
                rows = await self.deployments_versions('local', str(app_id))
                if rows:
                    # Rows are newest-first; the newest SEED row carries the
                    # manifest this install last seeded for the app.
                    seeds = [r for r in rows if r.get('comment') == SEED_COMMENT]
                    if not seeds:
                        force = True
                    else:
                        metadata = seeds[0].get('metadata') if isinstance(seeds[0].get('metadata'), dict) else {}
                        # The manifest trigger: the build wrote a manifest that
                        # differs from the seeded one (a version bump, and also an
                        # app turned free, repriced or renamed, which changes no
                        # bundle file)
                        manifest_moved = manifest_changed(metadata, entry)
                        # The digest trigger: an upgrade that rebuilt the
                        # bundle without bumping the manifest version must
                        # still march. No local bundle = nothing to compare
                        # (never force); a seed row without a digest reads
                        # as changed, so one re-seed records it.
                        build = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
                        local = bundle_digest(str(app_id))
                        digest_changed = local is not None and build.get('bundleSha256') != local
                        if manifest_moved or digest_changed:
                            # Neither trigger may repoint a public rung that
                            # serves someone's deliberate deploy (the same
                            # guard bundle_changed honors).
                            public = await self.publish_get('local', 'app', str(app_id), PUBLIC_AUDIENCE)
                            force = not public_serves_user_deploy(rows, public)
                # Step 2: run the shared seeder with that policy.
                if await seed_manifest_app(self, 'local', entry, SYSTEM_ACTOR, force=force):
                    seeded += 1
            except Exception as exc:
                debug(f'[oss] seed failed for {app_id}: {exc}')
        if seeded:
            debug(f'[oss] seeded/updated {seeded} built-in app(s)')

    # =========================================================================
    # DOORS — a person's teams for a run with no caller
    # =========================================================================

    async def person_teams(self, org_id: str, user_id: str) -> List[Dict[str, Any]]:
        """
        A person's teams in an org, as their session lists them: the standalone org's one team.

        Overrides ``AccountBase.person_teams`` (which raises ``NoAccountCheck``).
        A standalone server has one person, an org admin of its one org, so a
        person's run with no caller may name that org's team, the same list
        a sign-in's session carries (``_local_teams``).

        Args:
            org_id: The org of the run; only the standalone org has teams.
            user_id: The person whose run it is (unused: there is one).

        Returns:
            The standalone org's teams for its own org id, ``[]`` for any other.
        """
        if org_id != LOCAL_ORG_ID:
            return []
        return _local_teams()

    async def is_org_member(self, org_id: str, user_id: str) -> bool:
        """
        Whether a person is a member of an org: the standalone server's one person of its one org, nobody else.

        Overrides ``AccountBase.is_org_member`` (which raises ``NoAccountCheck``).

        Args:
            org_id: The org of the run.
            user_id: The publisher.

        Returns:
            True for :data:`LOCAL_USER_ID` in :data:`LOCAL_ORG_ID`, False for any other pair.
        """
        return org_id == LOCAL_ORG_ID and user_id == LOCAL_USER_ID

    async def member_home_team(self, org_id: str, user_id: str) -> str:
        """
        A member's home team in an org now: the standalone org's one team, for its one person.

        Overrides ``AccountBase.member_home_team`` (which raises ``NoAccountCheck``). The same team a sign-in's
        session carries first in its team order (``_local_teams``).

        Args:
            org_id: The org of the run.
            user_id: The publisher.

        Returns:
            The standalone team's id for :data:`LOCAL_USER_ID` in :data:`LOCAL_ORG_ID`, '' for any other pair.
        """
        if not (org_id == LOCAL_ORG_ID and user_id == LOCAL_USER_ID):
            return ''
        teams = _local_teams()
        return str(teams[0]['id']) if teams else ''

    # =========================================================================
    # ACCOUNT MANAGEMENT  (not available in OSS)
    # =========================================================================

    def _saas_only(self) -> None:
        """
        Raise NotImplementedError to signal that the called method requires the SaaS build.

        Every account-management stub delegates here so that the error message
        is consistent and the stubs themselves remain one-liners.

        Raises:
            NotImplementedError: Always.
        """
        raise NotImplementedError('Account management requires SaaS mode')

    # The following methods are intentionally stub implementations.  Each
    # delegates immediately to _saas_only() which raises NotImplementedError.
    # They are declared so that type-checkers and callers can reference them
    # without needing to guard on which Account implementation is active.

    async def get_user_profile(self, user_id: str) -> Dict:
        self._saas_only()

    async def update_user(self, user_id: str, display_name: str):
        self._saas_only()

    async def set_team_order(self, user_id: str, order: List[str]):
        self._saas_only()

    async def set_home_team(self, user_id: str, team_id: str):
        self._saas_only()

    async def list_keys(self, user_id: str) -> List:
        self._saas_only()

    async def create_key(self, **kw):
        self._saas_only()

    async def revoke_key(self, key_id: str, user_id: str):
        self._saas_only()

    async def get_organization(self, org_id: str) -> Optional[Dict]:
        self._saas_only()

    async def get_developer_id(self, org_id: str) -> Optional[str]:
        """The fixed standalone namespace — there is one org and it is this one."""
        return CONST_DEVELOPER_ID

    async def update_organization(self, org_id: str, name: str):
        self._saas_only()

    async def create_organization(self, **kw):
        self._saas_only()

    async def delete_org_precheck(self, org_id: str):
        self._saas_only()

    async def delete_organization(self, **kw):
        self._saas_only()

    async def list_org_members(self, org_id: str) -> List:
        self._saas_only()

    async def invite_org_member(self, **kw):
        self._saas_only()

    async def update_org_member(self, **kw):
        self._saas_only()

    async def remove_org_member(self, **kw):
        self._saas_only()

    async def is_org_admin(self, **kw) -> bool:
        self._saas_only()

    async def list_teams(self, org_id: str) -> List:
        self._saas_only()

    async def create_team(self, **kw):
        self._saas_only()

    async def delete_team(self, team_id: str):
        self._saas_only()

    async def get_team(self, team_id: str) -> Dict:
        self._saas_only()

    async def get_team_member(self, team_id: str, user_id: str):
        self._saas_only()

    async def add_team_member(self, **kw):
        self._saas_only()

    async def update_team_member(self, **kw):
        self._saas_only()

    async def remove_team_member(self, **kw):
        self._saas_only()

    # audit() is inherited from AccountBase as a no-op — OSS has no database.

    # resolve_db_dsn is inherited from AccountBase: env-gated broker call
    # (RR_DB_BROKER_URL/_TOKEN); raises NotImplementedError when
    # the environment is not configured — the open-source default.

    # =========================================================================
    # APP MANIFEST — registry-only resolution (apps.json is only the seed)
    # =========================================================================

    async def get_public_apps(self) -> list:
        """
        Return apps visible to unauthenticated users.

        Registry-only: walks the public publish rung and hides entries whose
        seeded manifest declared ``public: false`` (the binding snapshot
        carries the flag on the file backend). Dev previews are LOCAL-FIRST
        (the preview page registers the app client-side) — nothing applies
        on top here.

        Returns:
            List of app manifest dicts.
        """
        from ai.account.app_deploy import resolve_app_pins

        try:
            # Snapshot 'public' flags live on the binding rows; the walk
            # output does not carry them, so read both and subtract.
            rows = await self.publish_list('local', 'app', [{'type': 'public', 'id': ''}])
            hidden = {r.get('appId') for r in rows if (r.get('snapshot') or {}).get('public', True) is False}
            entries = [e for e in await resolve_app_pins('local', None, []) if e.get('id') not in hidden]
        except Exception as exc:
            debug(f'[oss] public app resolution failed: {exc}')
            entries = []
        return entries

    async def get_apps_for_user(self, user_id: str, organizations: list) -> list:
        """
        Return all apps for an authenticated OSS user.

        Registry-only: the SAME single scope walk as the login assembly —
        built-ins are seeded rows, so there is no static merge and the two
        paths can never disagree. Raises ``InventoryUnavailableError`` when
        the registry did not answer (callers decorate without seeding).

        Args:
            user_id:       Internal user ID (always 'local' in OSS).
            organizations: List of org dicts (single 'local' org in OSS).

        Returns:
            List of all app manifest dicts.
        """
        return await self._assemble_apps(coalesce=False)

    # =========================================================================
    # HANDLE ACCOUNT — the commands OSS answers
    # =========================================================================

    async def handle_account(self, conn, request):
        """
        Refuse the stored-environment subcommands and answer the empty publication breakdown.

        ``get_env``, ``set_env``, ``update_env`` and ``env_keys`` on
        ``rrext_account_me``, ``rrext_account_teams`` and ``rrext_account_org``
        answer an error carrying ``STORED_ENV_REMOVED``: nothing reads stored
        variables, so none is read, written or listed.
        ``rrext_account_billing`` ``usage_by_publication`` answers the base's
        empty breakdown (no ledger standalone). All other account commands
        raise NotImplementedError.

        Args:
            conn:    TaskConn instance.
            request: DAP request dict.
        """
        command = request.get('command', '')
        args = request.get('arguments', {})
        sub = args.get('subcommand', '')

        if command in _STORED_ENV_COMMANDS and sub in _STORED_ENV_SUBCOMMANDS:
            return conn.build_error(request, STORED_ENV_REMOVED)

        # Served by publication answers its local shape: OSS keeps no ledger,
        # so the breakdown is the base's empty list, never an edition error
        if command == 'rrext_account_billing' and sub == 'usage_by_publication':
            rows = await self.get_usage_by_publication(args.get('orgId', ''))
            return conn.build_response(request, body={'usage': rows})

        raise NotImplementedError('Account management requires SaaS mode')
