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
Account API namespace for the RocketRide Python SDK.

Provides typed methods for managing the authenticated user's profile,
API keys, organization, members, and teams via DAP commands over the
existing WebSocket connection.

Usage:
    profile = await client.account.get_profile()
    await client.account.update_profile(displayName='New Name')
    keys = await client.account.list_keys()
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .core.exceptions import CommandException
from .types.account import (
    AccountProfile,
    ApiKeyRecord,
    AppRequestRecord,
    CreateKeyResult,
    DeleteOrgPrecheck,
    InboxReply,
    InvitedMember,
    MemberRecord,
    OrgDetail,
    SetDesktopResult,
    TeamAssignment,
    TeamDetail,
    TeamRecord,
)
from .types.client import DesktopLayoutUpdate

if TYPE_CHECKING:
    from .client import RocketRideClient

# The refusal of every stored-environment call; the server words it the same way.
STORED_ENV_REMOVED = (
    'Stored environment variables have been removed: nothing reads them. '
    'A node takes a secret from its connection (Settings > Agent Connections).'
)


class AccountApi:
    """
    Account management namespace on RocketRideClient.

    Accessed via ``client.account`` -- not instantiated directly. All methods
    delegate to the parent client's ``call()`` method which handles envelope
    construction, sending, error detection, and tracing.
    """

    def __init__(self, client: RocketRideClient) -> None:
        """
        Bind this namespace to its parent client.

        Args:
            client: The RocketRideClient instance that owns this namespace.
        """
        self._client = client

    # =========================================================================
    # PROFILE
    # =========================================================================

    async def get_profile(self) -> AccountProfile:
        """
        Fetch the current user's profile from the server.

        Returns:
            The user's profile data.
        """
        return await self._client.call('rrext_account_me', subcommand='get')

    async def update_profile(self, **fields: str) -> None:
        """
        Persist updated profile fields.

        Args:
            **fields: Profile fields to update (displayName, givenName, etc.).
                All values are strings; an empty string means no change.
        """
        await self._client.call('rrext_account_me', subcommand='update', **fields)

    async def set_team_order(self, order: list[str]) -> None:
        """
        Set the user's TEAM ORDER in the active organization: the teams ``@team`` resolution walks.

        The first team in the order that publishes a name answers for it; the
        FIRST team overall is the HOME team — runs of pipelines you send bill
        to it. Teams left out of ``order`` follow in membership order.

        Args:
            order: Team IDs, the home team first. The home team must carry
                ``task.control``.
        """
        await self._client.call('rrext_account_me', subcommand='set_team_order', teamOrder=list(order))

    async def set_desktop(self, layout: DesktopLayoutUpdate, rev: int) -> SetDesktopResult:
        """
        Save the person's Desktop groups for the connection's organization.

        Args:
            layout: The groups to store (``version`` and ``groups``; a ``rev``
                or ``push`` inside it is ignored).
            rev: The ``rev`` this layout was built from.

        Returns:
            Dict containing the new ``rev``.

        Raises:
            CommandException: The server refused the save; a stale ``rev`` is
                refused with a message starting ``desktop_stale``.
        """
        body = await self._client.call('rrext_account_me', subcommand='set_desktop', layout=layout, rev=rev)
        return {'rev': body['rev']}

    async def set_dev_team(self, team_id: str) -> None:
        """
        Make a team the user's HOME team: move it to the front of their team order.

        Args:
            team_id: The team ID to put first — the billing of pipelines you send resolves against it.
        """
        await self._client.call('rrext_account_me', subcommand='set_dev_team', teamId=team_id)

    async def set_default_org(self, org_id: str) -> None:
        """
        Switch the user's active organization.

        The server pushes ``apaext_org_changed`` to every connection this
        user has open. It never changes a live connection's org: this
        connection keeps its current org until it reconnects.

        Args:
            org_id: Organisation UUID to switch to.
        """
        await self._client.call('rrext_account_me', subcommand='set_default_org', orgId=org_id)

    async def delete_account(self) -> None:
        """Permanently delete the current user's account."""
        await self._client.call('rrext_account_me', subcommand='delete')

    # =========================================================================
    # ORGANIZATION
    # =========================================================================

    async def get_org(self, org_id: str) -> OrgDetail:
        """
        Fetch the organization detail for the given org.

        Args:
            org_id: Organisation UUID.

        Returns:
            The organization detail (id, name, plan, memberCount, teamCount).
        """
        return await self._client.call('rrext_account_org', subcommand='get', orgId=org_id)

    async def update_org_name(self, org_id: str, name: str, *, timeout: float = None) -> None:
        """
        Update the organization name.

        Args:
            org_id: Organisation UUID.
            name: The new organization name.
            timeout: Optional per-request timeout in ms.
        """
        await self._client.call('rrext_account_org', subcommand='update', orgId=org_id, name=name, timeout=timeout)

    async def create_org(self, name: str) -> None:
        """
        Create a new organization (workspace); the caller becomes its admin.

        On success the server switches the caller's default org to the new one
        and pushes ``apaext_org_changed`` — clients rescope through their
        normal org-switch path.

        Args:
            name: The new organization's name (non-empty; normal org-name rules).
        """
        await self._client.call('rrext_account_org', subcommand='create', name=name)

    async def leave_org(self, org_id: str) -> None:
        """
        Remove the current user from an organization.

        The server refuses — with a user-presentable message — to let the
        organization's last admin leave. Leaving the user's ACTIVE
        organization switches them to another membership and pushes a
        refreshed identity (``apaext_org_changed``) to all of the user's
        connections; leaving a non-active organization pushes nothing, so
        callers that show memberships should re-read the profile afterwards.

        Args:
            org_id: Organisation UUID to leave.
        """
        await self._client.call('rrext_account_org', subcommand='leave', orgId=org_id)

    async def delete_org_precheck(self, org_id: str) -> DeleteOrgPrecheck:
        """
        Dry-run of :meth:`delete_org`: what WOULD deletion involve. Lets the
        confirm dialog name the member count and the billing blocker before
        anything is destroyed.

        Args:
            org_id: Organisation UUID.

        Returns:
            The org's member count and whether a subscription is active.
        """
        return await self._client.call('rrext_account_org', subcommand='delete', orgId=org_id, confirm=False)

    async def delete_org(self, org_id: str) -> None:
        """
        Permanently delete an organization and ALL of its data (pipelines,
        deployments, apps, environment variables, API keys) for every member.
        Admin-gated; the server rejects on the caller's last workspace or an
        active subscription. Deleting the CURRENT org re-points the default
        and pushes ``apaext_org_changed`` (other members are re-pointed on
        their next touch).

        Args:
            org_id: Organisation UUID to delete.
        """
        await self._client.call('rrext_account_org', subcommand='delete', orgId=org_id, confirm=True)

    # =========================================================================
    # API KEYS
    # =========================================================================

    async def list_keys(self) -> list[ApiKeyRecord]:
        """
        Fetch the list of API keys for the current user.

        Returns:
            Array of API key records.
        """
        body = await self._client.call('rrext_account_keys', subcommand='list')
        return body.get('keys', [])

    async def create_key(
        self,
        *,
        name: str,
        permissions: list[str] | None = None,
        expires_at: str | None = None,
        team_id: str | None = None,
        endpoints: list[str] | None = None,
    ) -> CreateKeyResult:
        """
        Create a new API key (PAT) and return the raw key string.

        When team_id is None (default) the key inherits all teams and
        permissions from the user. When team_id is set, the key is scoped
        to that team and permissions must be provided. Effective permissions
        are always intersected with the user's actual permissions at auth time.
        A key created with a scoped key inherits that key's ``endpoints`` and
        team and may only narrow them.

        Args:
            name: Human-readable label for the key.
            permissions: Permission strings. Required when team_id is set;
                None means inherit all from the user.
            expires_at: Optional ISO timestamp for key expiration. None means no expiry.
            team_id: Optional team UUID to scope this key to.
            endpoints: Optional task-address scope: exact
                ``developerId.pipelineId.source`` entries or
                ``developerId.pipelineId.*`` for any source of that pipe. None
                means every address the account may reach.

        Returns:
            Dict containing the raw key string under the ``key`` field.
        """
        kwargs: dict = {
            'subcommand': 'create',
            'name': name,
        }
        if permissions is not None:
            kwargs['permissions'] = permissions
        if expires_at is not None:
            kwargs['expiresAt'] = expires_at
        if team_id is not None:
            kwargs['teamId'] = team_id
        if endpoints is not None:
            kwargs['endpoints'] = list(endpoints)

        body = await self._client.call('rrext_account_keys', **kwargs)
        return {'key': body['key']}

    async def revoke_key(self, key_id: str) -> None:
        """
        Revoke an API key by its ID.

        Args:
            key_id: The key to revoke.
        """
        await self._client.call('rrext_account_keys', subcommand='revoke', keyId=key_id)

    # =========================================================================
    # MEMBERS
    # =========================================================================

    async def list_members(self, org_id: str) -> list[MemberRecord]:
        """
        Fetch the flat list of organization members.

        Args:
            org_id: Organisation UUID.

        Returns:
            Array of member records.
        """
        body = await self._client.call('rrext_account_members', subcommand='list', orgId=org_id)
        return body.get('members', [])

    async def invite(
        self,
        org_id: str,
        *,
        email: str,
        given_name: str,
        family_name: str,
        role: str,
        team_assignments: list[TeamAssignment] | None = None,
        dev_team_id: str | None = None,
    ) -> InvitedMember:
        """
        Invite a person to an organization and return the membership the server created.

        Only org admins can invite.

        Args:
            org_id: Organisation UUID.
            email: Email address of the person to invite.
            given_name: First / given name of the invitee.
            family_name: Last / family name of the invitee.
            role: Organization-level role to assign (e.g. "admin" or "member").
            team_assignments: Optional teams to add the invitee to.
            dev_team_id: Optional HOME team for the invitee (first in their team order). It must be one
                of the ``team_assignments`` teams with ``task.control`` (any org
                team when ``role`` is "admin"). When omitted the server picks one
                if only one team qualifies.

        Returns:
            The invited member, including the development team the server recorded.
        """
        args = {'email': email, 'givenName': given_name, 'familyName': family_name, 'role': role}
        if team_assignments is not None:
            args['teamAssignments'] = team_assignments
        if dev_team_id is not None:
            args['devTeamId'] = dev_team_id
        return await self._client.call('rrext_account_members', subcommand='invite', orgId=org_id, **args)

    async def invite_member(
        self,
        org_id: str,
        *,
        email: str,
        given_name: str,
        family_name: str,
        role: str,
        team_assignments: list[TeamAssignment] | None = None,
        dev_team_id: str | None = None,
    ) -> None:
        """
        Send an invitation to a new organization member.

        .. deprecated::
            Use :meth:`invite`, which returns the invited member.

        Args:
            org_id: Organisation UUID.
            email: Email address of the person to invite.
            given_name: First / given name of the invitee.
            family_name: Last / family name of the invitee.
            role: Organization-level role to assign (e.g. "admin" or "member").
            team_assignments: Optional teams to add the invitee to.
            dev_team_id: Optional development team for the invitee.
        """
        await self.invite(
            org_id,
            email=email,
            given_name=given_name,
            family_name=family_name,
            role=role,
            team_assignments=team_assignments,
            dev_team_id=dev_team_id,
        )

    async def update_member_role(self, org_id: str, user_id: str, role: str) -> None:
        """
        Update an organization member's role.

        Args:
            org_id: Organisation UUID.
            user_id: The member's user ID.
            role: The new role string.
        """
        await self._client.call(
            'rrext_account_members',
            subcommand='update',
            orgId=org_id,
            userId=user_id,
            role=role,
        )

    async def remove_member(self, org_id: str, user_id: str) -> None:
        """
        Remove an organization member.

        Args:
            org_id: Organisation UUID.
            user_id: The member's user ID.
        """
        await self._client.call(
            'rrext_account_members',
            subcommand='delete',
            orgId=org_id,
            userId=user_id,
        )

    async def resend_invite(self, org_id: str, user_id: str) -> None:
        """
        Resend the initialization email for a pending organization member.

        Args:
            org_id: Organisation UUID.
            user_id: The pending member's user ID.
        """
        await self._client.call('rrext_account_members', subcommand='resend_invite', orgId=org_id, userId=user_id)

    # =========================================================================
    # APP REQUESTS
    # =========================================================================

    async def ask_for_app(self, org_id: str, app_id: str) -> AppRequestRecord:
        """
        Ask the workspace for a paid app that does not reach the caller yet.

        Asking again while a request is open returns that request.

        Args:
            org_id: Organisation UUID.
            app_id: The app's id.

        Returns:
            The open request.
        """
        body = await self._client.call('rrext_account_members', subcommand='request_ask', orgId=org_id, appId=app_id)
        return body['request']

    async def cancel_app_request(self, org_id: str, request_id: str) -> None:
        """
        Cancel one of the caller's own open app requests.

        Args:
            org_id: Organisation UUID.
            request_id: The request's id.
        """
        await self._client.call(
            'rrext_account_members',
            subcommand='request_cancel',
            orgId=org_id,
            requestId=request_id,
        )

    async def list_my_app_requests(self, org_id: str) -> list[AppRequestRecord]:
        """
        Fetch the caller's own open app requests in an organization.

        Args:
            org_id: Organisation UUID.

        Returns:
            The caller's open requests (empty when requests are off).
        """
        body = await self._client.call('rrext_account_members', subcommand='request_list_mine', orgId=org_id)
        return body.get('requests', [])

    async def list_app_requests(self, org_id: str) -> list[AppRequestRecord]:
        """
        Fetch every open app request in an organization. Only org admins can list them.

        Args:
            org_id: Organisation UUID.

        Returns:
            The open requests, newest first (empty when requests are off).
        """
        body = await self._client.call('rrext_account_members', subcommand='request_list', orgId=org_id)
        return body.get('requests', [])

    async def decline_app_request(self, org_id: str, request_id: str) -> AppRequestRecord:
        """
        Decline an open app request. Only org admins can decline.

        Args:
            org_id: Organisation UUID.
            request_id: The request's id.

        Returns:
            The closed request.
        """
        body = await self._client.call(
            'rrext_account_members',
            subcommand='request_decline',
            orgId=org_id,
            requestId=request_id,
        )
        return body['request']

    # =========================================================================
    # TEAMS
    # =========================================================================

    async def list_teams(self, org_id: str) -> list[TeamRecord]:
        """
        Fetch the flat list of teams in the organization.

        Args:
            org_id: Organisation UUID.

        Returns:
            Array of team summary records.
        """
        body = await self._client.call('rrext_account_teams', subcommand='list', orgId=org_id)
        return body.get('teams', [])

    async def get_team_detail(self, org_id: str, team_id: str) -> TeamDetail:
        """
        Fetch full detail (including member list) for a specific team.

        Args:
            org_id: Organisation UUID.
            team_id: The team to load.

        Returns:
            The team detail with nested members.
        """
        return await self._client.call(
            'rrext_account_teams',
            subcommand='get',
            orgId=org_id,
            teamId=team_id,
        )

    async def create_team(self, org_id: str, name: str) -> None:
        """
        Create a new team.

        Args:
            org_id: Organisation UUID.
            name: The team name.
        """
        await self._client.call('rrext_account_teams', subcommand='create', orgId=org_id, name=name)

    async def delete_team(self, org_id: str, team_id: str) -> None:
        """
        Delete a team.

        Args:
            org_id: Organisation UUID.
            team_id: The team to delete.
        """
        await self._client.call(
            'rrext_account_teams',
            subcommand='delete',
            orgId=org_id,
            teamId=team_id,
        )

    async def add_team_member(
        self,
        org_id: str,
        *,
        team_id: str,
        user_id: str,
        permissions: list[str],
    ) -> None:
        """
        Add a member to a team with specified permissions.

        Args:
            org_id: Organisation UUID.
            team_id: The team to add the member to.
            user_id: The user ID of the member.
            permissions: Permissions to grant within the team.
        """
        await self._client.call(
            'rrext_account_teams',
            subcommand='add_member',
            orgId=org_id,
            teamId=team_id,
            userId=user_id,
            permissions=permissions,
        )

    async def update_team_member_perms(
        self,
        org_id: str,
        *,
        team_id: str,
        user_id: str,
        permissions: list[str],
    ) -> None:
        """
        Update a team member's permissions.

        Args:
            org_id: Organisation UUID.
            team_id: The team containing the member.
            user_id: The user ID of the member.
            permissions: New permissions to set within the team.
        """
        await self._client.call(
            'rrext_account_teams',
            subcommand='update_member',
            orgId=org_id,
            teamId=team_id,
            userId=user_id,
            permissions=permissions,
        )

    async def remove_team_member(
        self,
        org_id: str,
        *,
        team_id: str,
        user_id: str,
    ) -> None:
        """
        Remove a member from a team.

        Args:
            org_id: Organisation UUID.
            team_id: The team to remove the member from.
            user_id: The user ID of the member.
        """
        await self._client.call(
            'rrext_account_teams',
            subcommand='delete_member',
            orgId=org_id,
            teamId=team_id,
            userId=user_id,
        )

    # =========================================================================
    # STORED ENVIRONMENT VARIABLES (removed)
    # =========================================================================

    async def get_environment_keys(self) -> list[str]:
        """
        Refused: stored environment variables have been removed.

        .. deprecated::
            Stored environment variables have been removed: nothing reads them.
            A node takes a secret from its connection (Settings > Agent Connections).

        Nothing reads stored variables, so there are no names to list.
        Nothing is sent to the server.

        Raises:
            CommandException: Always, carrying ``STORED_ENV_REMOVED``.
        """
        raise CommandException({'message': STORED_ENV_REMOVED})

    async def get_env(
        self,
        scope: str,
        scope_id: str | None = None,
    ) -> dict[str, str]:
        """
        Refused: stored environment variables have been removed.

        .. deprecated::
            Stored environment variables have been removed: nothing reads them.
            A node takes a secret from its connection (Settings > Agent Connections).

        Nothing reads stored variables, so there is nothing to list at any
        scope. Nothing is sent to the server.

        Args:
            scope: One of 'org', 'team', 'user' (unused).
            scope_id: For org: orgId. For team: teamId (unused).

        Raises:
            CommandException: Always, carrying ``STORED_ENV_REMOVED``.
        """
        raise CommandException({'message': STORED_ENV_REMOVED})

    async def set_env(
        self,
        scope: str,
        env: dict[str, str | None],
        scope_id: str | None = None,
    ) -> None:
        """
        Refused: stored environment variables have been removed.

        .. deprecated::
            Stored environment variables have been removed: nothing reads them.
            A node takes a secret from its connection (Settings > Agent Connections).

        Nothing reads stored variables, so nothing is stored at any scope.
        Nothing is sent to the server.

        Args:
            scope: One of 'org', 'team', 'user' (unused).
            env: Names and values (unused).
            scope_id: For org: orgId. For team: teamId (unused).

        Raises:
            CommandException: Always, carrying ``STORED_ENV_REMOVED``.
        """
        raise CommandException({'message': STORED_ENV_REMOVED})

    # =========================================================================
    # INBOX
    # =========================================================================

    async def get_inbox(self, org_id: str) -> InboxReply:
        """
        Read the signed-in person's inbox for one workspace: the lines the bell shows.

        The server builds them when read; nothing is stored.

        Args:
            org_id: The workspace to read lines for.

        Returns:
            The lines, standing ones first, then newest first.
        """
        return await self._client.call('rrext_account_me', subcommand='inbox', orgId=org_id)
