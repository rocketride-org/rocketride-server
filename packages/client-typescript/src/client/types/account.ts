/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Account type definitions for the RocketRide TypeScript SDK.
 *
 * Data shapes for user profiles, API keys, organizations, teams, and members.
 * These mirror the server's DAP response shapes without importing any
 * platform-specific modules.
 */

// =============================================================================
// API KEYS
// =============================================================================

/** A single API key record returned from the server. */
export interface ApiKeyRecord {
	/** Unique identifier for the key. */
	id: string;

	/** Human-readable label given to the key at creation time. */
	name: string;

	/** Team this key is scoped to, or null for all teams. */
	teamId: string | null;

	/** Display name of the scoped team, or null. */
	teamName: string | null;

	/** Array of permission strings granted to this key. */
	permissions: string[];

	/**
	 * The key's task-address scope: patterns (`developerId.pipelineId.source`
	 * or `developerId.pipelineId.*`) the key may send to; null or absent for
	 * an unscoped key. Frozen at mint, like the team.
	 */
	endpoints?: string[] | null;

	/** ISO timestamp of when the key was created, or null. */
	createdAt: string | null;

	/** ISO timestamp of when the key expires, or null for no expiry. */
	expiresAt: string | null;

	/** ISO timestamp of when the key was last used, or null if never used. */
	lastUsedAt: string | null;

	/** ISO timestamp of when the key was revoked, or null if still active. */
	revokedAt: string | null;

	/** Whether the key is currently active (not expired and not revoked). */
	active: boolean;

	/** Whether this is an auto-managed session key for reconnect persistence. */
	isSession: boolean;
}

// =============================================================================
// ORGANIZATION
// =============================================================================

/** Summary information about the current user's organization. */
export interface OrgDetail {
	/** Unique identifier for the organization. */
	id: string;

	/** Display name of the organization. */
	name: string;

	/** The billing / feature plan the organization is on. */
	plan: string;

	/** Total number of members in the organization. */
	memberCount: number;

	/** Total number of teams within the organization. */
	teamCount: number;
}

/** The `deleteOrgPrecheck` dry-run result: what deleting the org involves —
 *  the confirm dialog names the member count and the billing blocker before
 *  anything is destroyed. */
export interface DeleteOrgPrecheck {
	/** How many members lose the workspace (and all of its data). */
	members: number;

	/** True when an active subscription blocks deletion (cancel billing first). */
	subscriptionActive: boolean;
}

// =============================================================================
// MEMBERS
// =============================================================================

/** A single organization member record returned from the server. */
export interface MemberRecord {
	/** Unique identifier of the user. */
	userId: string;

	/** The user's display name. */
	displayName: string;

	/** The user's email address. */
	email: string;

	/** The user's organization-level role (e.g. "admin" or "member"). */
	role: string;

	/** Membership status (e.g. "active" or "pending"). */
	status: string;

	/** ISO timestamp of when the membership was created, or null. */
	createdAt?: string | null;

	/** Teams the member belongs to (id + display name pairs). */
	teams?: Array<{ id: string; name: string }>;
}

// =============================================================================
// TEAMS
// =============================================================================

/** Summary of a team, used in the teams list view. */
export interface TeamRecord {
	/** Unique identifier for the team. */
	id: string;

	/** Display name of the team. */
	name: string;

	/** Optional brand color as a CSS hex string, or null to use the generated avatar color. */
	color: string | null;

	/** Number of members currently in the team. */
	memberCount: number;
}

/** Full detail for a single team including its member list. */
export interface TeamDetail {
	/** Unique identifier for the team. */
	id: string;

	/** Display name of the team. */
	name: string;

	/** Optional brand color as a CSS hex string, or null to use the generated avatar color. */
	color: string | null;

	/** Full list of members belonging to this team. */
	members: TeamMemberRecord[];
}

/** A member record scoped to a specific team, including that team's permissions. */
export interface TeamMemberRecord {
	/** Unique identifier of the user. */
	userId: string;

	/** The user's display name. */
	displayName: string;

	/** The user's email address. */
	email: string;

	/** Array of permission strings this user holds within the team. */
	permissions: string[];

	/** ISO timestamp of when the user joined the team, or null. */
	createdAt?: string | null;
}

// =============================================================================
// NAVIGATION
// =============================================================================

/**
 * Union type for the five navigable sections within AccountView.
 * Controls which tab panel is active and which data is fetched.
 */
export type AccountSection = 'profile' | 'billing' | 'api-keys' | 'organization' | 'teams' | 'members';

// =============================================================================
// INBOX
// =============================================================================

/** An app named on an inbox line. */
export interface InboxApp {
	/** The app's project id. */
	id: string;

	/** The app's display name. */
	name: string;
}

/** A team named on an inbox line; `whole` means the whole workspace, and `name` is then the workspace's name. */
export interface InboxTeam {
	/** The team's id. */
	id: string;

	/** The team's name, or the workspace's name when `whole` is true. */
	name: string;

	/** True when the line is about the whole workspace rather than one team. */
	whole: boolean;
}

/**
 * One line of the signed-in person's inbox in the active workspace.
 * `key` is stable across reads; `at` is epoch seconds (server time).
 * `tokens` (admins only) is the workspace out of tokens or running low;
 * `payment_failed` (admins only) is a subscription of the workspace past due;
 * `team_added`, `team_version` and `team_removed` are a team (or the whole
 * workspace) adding an app, moving an app on the reader's Desktop to a newer
 * `version`, and taking an app off; `team_joined` is the reader added to a
 * team; `asked` is a member's open request for an app (admins only; `who` is
 * the asker's display name, `givenName` their first name when the server
 * sends it); `request` is the asker's own request once answered. A newer
 * server may send kinds not listed here; a reader skips a kind it does not know.
 */
export type InboxLine = { key: string; kind: 'tokens'; at: number; state: 'out' | 'low'; paid: boolean; workspace: string } | { key: string; kind: 'payment_failed'; at: number } | { key: string; kind: 'team_added'; at: number; app: InboxApp; team: InboxTeam } | { key: string; kind: 'team_joined'; at: number; team: InboxTeam } | { key: string; kind: 'team_version'; at: number; app: InboxApp; team: InboxTeam; version: number } | { key: string; kind: 'team_removed'; at: number; app: InboxApp; team: InboxTeam } | { key: string; kind: 'asked'; at: number; who: string; givenName?: string | null; app: InboxApp; status: 'open' } | { key: string; kind: 'request'; at: number; status: 'granted' | 'declined'; app: InboxApp };

/** The reply of `getInbox`: the lines, standing ones first, then newest first. */
export interface InboxReply {
	lines: InboxLine[];
}

// =============================================================================
// PROFILE UPDATE
// =============================================================================

/**
 * The set of mutable profile fields submitted when saving profile edits.
 * All fields are strings; an empty string means no change.
 */
export interface ProfileUpdate {
	/** Display name (nickname). */
	displayName: string;

	/** Preferred login / username. */
	preferredUsername: string;

	/** First / given name. */
	givenName: string;

	/** Last / family name. */
	familyName: string;

	/** Primary email address. */
	email: string;

	/** Phone number in E.164 format. */
	phoneNumber: string;

	/** Locale / language preference. */
	locale: string;
}

// =============================================================================
// PARAM TYPES
// =============================================================================

/** Parameters for creating a new API key. */
export interface CreateKeyParams {
	/** Human-readable label for the key. */
	name: string;

	/** Array of permission strings to grant to this key. Empty for full PAT. */
	permissions: string[];

	/** Optional ISO timestamp for key expiration. Omit for no expiry. */
	expiresAt?: string;

	/** Optional team UUID to scope this key to. Omit for all teams. */
	teamId?: string;

	/**
	 * Optional task-address scope: exact `developerId.pipelineId.source` entries or
	 * `developerId.pipelineId.*` for any source of that pipe. Omit for every address
	 * the account may reach. A key created with a scoped key inherits that key's
	 * scope and may only narrow it.
	 */
	endpoints?: string[];
}

/** Parameters for inviting a new member to an organization. */
export interface InviteMemberParams {
	/** Email address of the person to invite. */
	email: string;

	/** First / given name of the invitee. */
	givenName: string;

	/** Last / family name of the invitee. */
	familyName: string;

	/** Organization-level role to assign (e.g. "admin" or "member"). */
	role: string;

	/**
	 * Optional team assignments to create when the invite is accepted.
	 * Each entry specifies a team ID and the permissions to grant.
	 */
	teamAssignments?: Array<{ teamId: string; permissions: string[] }>;

	/**
	 * Optional HOME team for the invitee (first in their team order). It must be
	 * one of the `teamAssignments` teams with `task.control` (any org team when
	 * `role` is "admin"). When omitted the server picks one if only one team qualifies.
	 */
	devTeamId?: string;
}

/** The membership the server created for an invite. */
export interface InvitedMember {
	/** Unique identifier of the invited user. */
	userId: string;

	/** The invitee's display name. */
	displayName: string;

	/** The invitee's email address. */
	email: string;

	/** The organization-level role assigned. */
	role: string;

	/** "pending" until the invitee sets a password, "active" if their account already existed. */
	status: string;

	/** The invitee's HOME team (first in their team order), or null when they were assigned no team. */
	devTeamId: string | null;

	/** The invitee's team order as recorded. */
	teamOrder: string[];
}

/** Parameters for adding or updating a team member. */
export interface TeamMemberParams {
	/** The team to add the member to or update within. */
	teamId: string;

	/** The user ID of the member. */
	userId: string;

	/** Permissions to grant within the team. */
	permissions: string[];
}

/** One member's request for a paid app, as the workspace's admins and the asker see it. */
export interface AppRequestRecord {
	/** The request's id. */
	id: string;

	/** The organization the request was made in. */
	orgId: string;

	/** The asker's user ID. */
	userId: string;

	/** The asker's display name. */
	displayName: string;

	/** The asker's first name, when the account has one. */
	givenName?: string | null;

	/** The requested app's id. */
	appId: string;

	/** The app's public listing name, else its id. */
	appName: string;

	/** The asker's team at ask time, or null when they were on no team. */
	teamId: string | null;

	/** That team's name, or null when the team is gone. */
	teamName: string | null;

	/** "open" until it is granted (the app reaches the asker) or declined. */
	status: 'open' | 'granted' | 'declined';

	/** Whether the workspace has an active subscription to the app. */
	subscribed: boolean;

	/** When the request was made (ISO 8601, UTC). */
	createdAt: string;

	/** When it was granted or declined (ISO 8601, UTC), else null. */
	answeredAt: string | null;
}
