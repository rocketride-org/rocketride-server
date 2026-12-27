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
Account Type Definitions for the RocketRide Python SDK.

Data shapes for user profiles, API keys, organizations, teams, and members.
These mirror the server's DAP response shapes and the TypeScript SDK's
``types/account.ts`` definitions.

Types Defined:
    AccountProfile: The authenticated user's profile data.
    AccountOrganization: An organization entry nested inside AccountProfile.
    AccountOrgTeam: A team entry nested inside AccountOrganization.
    ApiKeyRecord: A single API key record returned from the server.
    OrgDetail: Summary information about an organization.
    MemberRecord: A single organization member record.
    TeamRecord: Summary of a team, used in the teams list view.
    TeamDetail: Full detail for a single team including its member list.
    TeamMemberRecord: A member record scoped to a specific team.
    ProfileUpdate: Mutable profile fields submitted when saving edits.
    CreateKeyParams: Parameters for creating a new API key.
    CreateKeyResult: Result containing the raw key string.
    TeamAssignment: A team and the permissions to grant an invitee there.
    InviteMemberParams: Parameters for inviting a new member.
    InvitedMember: The membership the server created for an invite.
    TeamMemberParams: Parameters for adding or updating a team member.
    SetDesktopResult: Result of saving the Desktop groups, containing the new rev.
    AppRequestRecord: One member's request for a paid app.
    InboxApp: An app named on an inbox line.
    InboxTeam: A team (or the whole workspace) named on an inbox line.
    InboxLine: One line of the signed-in person's inbox.
    InboxReply: The reply of ``get_inbox``.
"""

from typing import Literal

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict


# =============================================================================
# PROFILE
# =============================================================================


class AccountOrgTeam(TypedDict):
    """
    A team entry nested inside an AccountOrganization.

    Represents the user's membership within one team.

    Attributes:
        id: Unique identifier for the team.
        name: Display name of the team.
        permissions: Permissions the user holds within this team.
    """

    id: str
    name: str
    permissions: list[str]


class AccountOrganization(TypedDict, total=False):
    """
    An organization entry nested inside AccountProfile.

    Mirrors the shape of the server's ``organization`` field.

    Attributes:
        id: Unique identifier for the organization.
        name: Display name of the organization.
        developerId: Public developer slug — the org's app publisher identity.
            None/absent until the org registers as a marketplace developer.
        permissions: Permissions the user holds at the organization level.
        teams: Teams the user belongs to within this organization.
    """

    id: str
    name: str
    developerId: str | None
    permissions: list[str]
    teams: list[AccountOrgTeam]


class AccountProfile(TypedDict, total=False):
    """
    The authenticated user's profile data returned by the account endpoint.

    Matches the ConnectResult identity fields but is SDK-agnostic -- callers
    that only need profile information can depend on this lighter type.

    Attributes:
        userId: Unique identifier of the user.
        displayName: The user's display name (nickname).
        givenName: The user's first / given name.
        familyName: The user's last / family name.
        preferredUsername: The user's preferred login name.
        email: Primary email address.
        emailVerified: Whether the email has been verified.
        phoneNumber: Primary phone number in E.164 format.
        phoneNumberVerified: Whether the phone number has been verified.
        locale: Locale / language preference (e.g. "en").
        devTeam: The ID of the user's HOME team (the first of teamOrder).
        teamOrder: The user's team order in the active org, home team first.
        organization: The organization the user belongs to, or None.
    """

    userId: str
    displayName: str
    givenName: str
    familyName: str
    preferredUsername: str
    email: str
    emailVerified: bool
    phoneNumber: str
    phoneNumberVerified: bool
    locale: str
    devTeam: str
    teamOrder: list[str]
    organization: AccountOrganization


# =============================================================================
# API KEYS
# =============================================================================


class ApiKeyRecord(TypedDict, total=False):
    """
    A single API key record returned from the server.

    Attributes:
        id: Unique identifier for the key.
        name: Human-readable label given to the key at creation time.
        teamId: The team this key is scoped to.
        teamName: Display name of the team, or None if unavailable.
        permissions: Array of permission strings granted to this key.
        createdAt: ISO timestamp of when the key was created, or None.
        expiresAt: ISO timestamp of when the key expires, or None for no expiry.
        lastUsedAt: ISO timestamp of when the key was last used, or None.
        revokedAt: ISO timestamp of when the key was revoked, or None if active.
        active: Whether the key is currently active (not expired, not revoked).
    """

    id: str
    name: str
    teamId: str
    teamName: str | None
    permissions: list[str]
    createdAt: str | None
    expiresAt: str | None
    lastUsedAt: str | None
    revokedAt: str | None
    active: bool


# =============================================================================
# ORGANIZATION
# =============================================================================


class OrgDetail(TypedDict):
    """
    Summary information about the current user's organization.

    Attributes:
        id: Unique identifier for the organization.
        name: Display name of the organization.
        plan: The billing / feature plan the organization is on.
        memberCount: Total number of members in the organization.
        teamCount: Total number of teams within the organization.
    """

    id: str
    name: str
    plan: str
    memberCount: int
    teamCount: int


class DeleteOrgPrecheck(TypedDict):
    """
    Dry-run answer for an organization delete: what WOULD deletion involve.

    Attributes:
        members: Total number of members (active and pending) in the org.
        subscriptionActive: True when an active/trialing/past-due app
            subscription blocks the delete — cancel it first.
    """

    members: int
    subscriptionActive: bool


# =============================================================================
# MEMBERS
# =============================================================================


class MemberRecord(TypedDict):
    """
    A single organization member record returned from the server.

    Attributes:
        userId: Unique identifier of the user.
        displayName: The user's display name.
        email: The user's email address.
        role: The user's organization-level role (e.g. "admin" or "member").
        status: Membership status (e.g. "active" or "pending").
    """

    userId: str
    displayName: str
    email: str
    role: str
    status: str


# =============================================================================
# TEAMS
# =============================================================================


class TeamRecord(TypedDict):
    """
    Summary of a team, used in the teams list view.

    Attributes:
        id: Unique identifier for the team.
        name: Display name of the team.
        color: Optional brand color as a CSS hex string, or None.
        memberCount: Number of members currently in the team.
    """

    id: str
    name: str
    color: str | None
    memberCount: int


class TeamMemberRecord(TypedDict):
    """
    A member record scoped to a specific team, including that team's permissions.

    Attributes:
        userId: Unique identifier of the user.
        displayName: The user's display name.
        email: The user's email address.
        permissions: Permission strings this user holds within the team.
    """

    userId: str
    displayName: str
    email: str
    permissions: list[str]


class TeamDetail(TypedDict):
    """
    Full detail for a single team including its member list.

    Attributes:
        id: Unique identifier for the team.
        name: Display name of the team.
        color: Optional brand color as a CSS hex string, or None.
        members: Full list of members belonging to this team.
    """

    id: str
    name: str
    color: str | None
    members: list[TeamMemberRecord]


# =============================================================================
# PARAM TYPES
# =============================================================================


class ProfileUpdate(TypedDict):
    """
    The set of mutable profile fields submitted when saving profile edits.

    All fields are strings; an empty string means no change.

    Attributes:
        displayName: Display name (nickname).
        preferredUsername: Preferred login / username.
        givenName: First / given name.
        familyName: Last / family name.
        email: Primary email address.
        phoneNumber: Phone number in E.164 format.
        locale: Locale / language preference.
    """

    displayName: str
    preferredUsername: str
    givenName: str
    familyName: str
    email: str
    phoneNumber: str
    locale: str


class CreateKeyParams(TypedDict, total=False):
    """
    Parameters for creating a new API key.

    Attributes:
        name: Human-readable label for the key.
        teamId: The team this key is scoped to.
        permissions: Array of permission strings to grant to this key.
        expiresAt: Optional ISO timestamp for key expiration. Omit for no expiry.
        endpoints: Optional task-address scope (``developerId.pipelineId.source``
            or ``developerId.pipelineId.*`` entries). Omit for every address.
    """

    name: str
    teamId: str
    permissions: list[str]
    expiresAt: str
    endpoints: list[str]


CreateKeyResult = TypedDict('CreateKeyResult', {'key': str})
"""Result of creating a new API key, containing the raw key string."""


class TeamAssignment(TypedDict):
    """
    A team to add an invitee to, with the permissions to grant there.

    Attributes:
        teamId: The team to add the invitee to.
        permissions: Permissions to grant within the team.
    """

    teamId: str
    permissions: list[str]


class InviteMemberParams(TypedDict):
    """
    Parameters for inviting a new member to an organization.

    Attributes:
        email: Email address of the person to invite.
        givenName: First / given name of the invitee.
        familyName: Last / family name of the invitee.
        role: Organization-level role to assign (e.g. "admin" or "member").
        teamAssignments: Optional teams to add the invitee to.
        devTeamId: Optional HOME team for the invitee (first in their team order). It must be one of
            the ``teamAssignments`` teams with ``task.control`` (any org team
            when ``role`` is "admin"). When omitted the server picks one if only
            one team qualifies.
    """

    email: str
    givenName: str
    familyName: str
    role: str
    teamAssignments: NotRequired[list[TeamAssignment]]
    devTeamId: NotRequired[str]


class InvitedMember(TypedDict):
    """
    The membership the server created for an invite.

    Attributes:
        userId: Unique identifier of the invited user.
        displayName: The invitee's display name.
        email: The invitee's email address.
        role: The organization-level role assigned.
        status: "pending" until the invitee sets a password, "active" if their
            account already existed.
        devTeamId: The invitee's HOME team (first in their team order), or
            None when they were assigned no team.
        teamOrder: The invitee's team order as recorded.
    """

    userId: str
    displayName: str
    email: str
    role: str
    status: str
    devTeamId: str | None
    teamOrder: list[str]


class TeamMemberParams(TypedDict):
    """
    Parameters for adding or updating a team member.

    Attributes:
        teamId: The team to add the member to or update within.
        userId: The user ID of the member.
        permissions: Permissions to grant within the team.
    """

    teamId: str
    userId: str
    permissions: list[str]


SetDesktopResult = TypedDict('SetDesktopResult', {'rev': int})
"""Result of saving the Desktop groups, containing the new ``rev``."""


# =============================================================================
# APP REQUESTS
# =============================================================================


class AppRequestRecord(TypedDict):
    """
    One member's request for a paid app, as the workspace's admins and the asker see it.

    Attributes:
        id: The request's id.
        orgId: The organization the request was made in.
        userId: The asker's user ID.
        displayName: The asker's display name.
        givenName: The asker's first name, or None when the account has none.
        appId: The requested app's id.
        appName: The app's public listing name, else its id.
        teamId: The asker's team at ask time, or None when they were on no team.
        teamName: That team's name, or None when the team is gone.
        status: "open" until it is granted (the app reaches the asker) or declined.
        subscribed: Whether the workspace has an active subscription to the app.
        createdAt: When the request was made (ISO 8601, UTC).
        answeredAt: When it was granted or declined (ISO 8601, UTC), else None.
    """

    id: str
    orgId: str
    userId: str
    displayName: str
    givenName: NotRequired[str | None]
    appId: str
    appName: str
    teamId: str | None
    teamName: str | None
    status: Literal['open', 'granted', 'declined']
    subscribed: bool
    createdAt: str
    answeredAt: str | None


# =============================================================================
# INBOX
# =============================================================================


class InboxApp(TypedDict):
    """
    An app named on an inbox line.

    Attributes:
        id: The app's project id.
        name: The app's display name.
    """

    id: str
    name: str


class InboxTeam(TypedDict):
    """
    A team named on an inbox line.

    Attributes:
        id: The team's id.
        name: The team's name, or the workspace's name when ``whole`` is True.
        whole: True when the line is about the whole workspace rather than one team.
    """

    id: str
    name: str
    whole: bool


class InboxLine(TypedDict):
    """
    One line of the signed-in person's inbox in one workspace.

    ``key`` is stable across reads; ``at`` is epoch seconds (server time). Which
    other members a line carries depends on its ``kind``:

    - ``tokens`` (admins): the workspace is out of tokens or running low:
      ``state``, ``paid``, ``workspace``.
    - ``payment_failed`` (admins): a subscription of the workspace is past due.
    - ``team_added``: a team (or the workspace) added an app: ``app``, ``team``.
    - ``team_joined``: someone added the reader to a team: ``team``.
    - ``team_version``: a team (or the workspace) moved an app on the reader's
      Desktop to a newer version: ``app``, ``team``, ``version``.
    - ``team_removed``: a team (or the workspace) took an app off: ``app``, ``team``.
    - ``asked`` (admins): a member's open request for an app: ``who`` (the
      asker's display name), ``givenName``, ``app``, ``status`` ("open").
    - ``request``: the reader's own request once answered: ``status``
      ("granted" or "declined"), ``app``.

    A newer server may send kinds not listed here; a reader skips a kind it does not know.

    Attributes:
        key: Stable id of the line.
        kind: What the line is about (see above).
        at: When, in epoch seconds.
        state: ``tokens``: "out" or "low".
        paid: ``tokens``: whether the workspace has a paid plan.
        workspace: ``tokens``: the workspace's name.
        app: The app the line names.
        team: The team (or workspace) the line names.
        version: ``team_version``: the version the app moved to.
        who: ``asked``: the asker's display name.
        givenName: ``asked``: the asker's first name, or None.
        status: ``asked``: "open"; ``request``: "granted" or "declined".
    """

    key: str
    kind: Literal[
        'tokens', 'payment_failed', 'team_added', 'team_joined', 'team_version', 'team_removed', 'asked', 'request'
    ]
    at: float
    state: NotRequired[Literal['out', 'low']]
    paid: NotRequired[bool]
    workspace: NotRequired[str]
    app: NotRequired[InboxApp]
    team: NotRequired[InboxTeam]
    version: NotRequired[int]
    who: NotRequired[str]
    givenName: NotRequired[str | None]
    status: NotRequired[Literal['open', 'granted', 'declined']]


class InboxReply(TypedDict):
    """
    The reply of ``get_inbox``.

    Attributes:
        lines: The lines, standing ones first, then newest first.
    """

    lines: list[InboxLine]
