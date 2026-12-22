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
 * Account API namespace for the RocketRide TypeScript SDK.
 *
 * Provides typed methods for managing the authenticated user's profile,
 * API keys, organization, members, and teams via DAP commands over the
 * existing WebSocket connection.
 */

import type { RocketRideClient } from './client.js';
import type { ConnectResult, DesktopLayout } from './types/client.js';
import type { OrgDetail, DeleteOrgPrecheck, ApiKeyRecord, MemberRecord, TeamRecord, TeamDetail, ProfileUpdate, CreateKeyParams, InviteMemberParams, InvitedMember, TeamMemberParams, AppRequestRecord, InboxReply } from './types/account.js';
import { CommandException } from './exceptions/index.js';

/** The refusal of every stored-environment call; the server words it the same way. */
const STORED_ENV_REMOVED = 'Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).';

// =============================================================================
// ACCOUNT API CLASS
// =============================================================================

/**
 * Typed wrapper around the `rrext_account_*` DAP commands.
 *
 * Accessed via `client.account` — not instantiated directly. All methods
 * delegate to {@link RocketRideClient.dap} which handles envelope
 * unwrapping and error propagation.
 */
export class AccountApi {
	/** @param client - The parent RocketRideClient that owns this namespace. */
	constructor(private client: RocketRideClient) {}

	// =========================================================================
	// PROFILE
	// =========================================================================

	/**
	 * Fetches the current user's profile from the server.
	 *
	 * @returns The user's profile data.
	 */
	async getProfile(): Promise<ConnectResult> {
		return this.client.call<ConnectResult>('rrext_account_me', { subcommand: 'get' });
	}

	/**
	 * Persists updated profile fields.
	 *
	 * @param fields - The profile fields to update.
	 */
	async updateProfile(fields: ProfileUpdate): Promise<void> {
		await this.client.call('rrext_account_me', { subcommand: 'update', ...fields });
	}

	/**
	 * Sets the user's TEAM ORDER in the active organization: the teams `@team` resolution walks.
	 * The first team that publishes a name answers for it; the first team overall is the HOME
	 * team — runs of pipelines you send bill to it. Teams left out follow in membership order.
	 *
	 * @param order - Team IDs, the home team first (it must carry `task.control`).
	 */
	async setTeamOrder(order: string[]): Promise<void> {
		await this.client.call('rrext_account_me', { subcommand: 'set_team_order', teamOrder: [...order] });
	}

	/**
	 * Saves the person's Desktop groups for the active organization.
	 *
	 * @param layout - The groups to store (`rev` inside it is ignored).
	 * @param rev - The `rev` this layout was built from; a stale one is refused with an error starting `desktop_stale`.
	 * @returns The new `rev`.
	 */
	async setDesktop(layout: Pick<DesktopLayout, 'version' | 'groups'>, rev: number): Promise<{ rev: number }> {
		const body = await this.client.call<{ updated: boolean; rev: number }>('rrext_account_me', { subcommand: 'set_desktop', layout, rev });
		return { rev: body.rev };
	}

	/**
	 * Makes a team the user's HOME team: moves it to the front of their team order.
	 *
	 * @param teamId - The team ID to put first.
	 */
	async setDevTeam(teamId: string): Promise<void> {
		await this.client.call('rrext_account_me', { subcommand: 'set_dev_team', teamId });
	}

	/**
	 * Switches the user's active organization.
	 *
	 * The server updates the user's default_org_id and resets the default
	 * team to the first team in the new org. All connections for this user
	 * receive a refreshed AccountInfo via shell:accountUpdate.
	 *
	 * @param orgId - The org ID to switch to.
	 */
	async setDefaultOrg(orgId: string): Promise<void> {
		await this.client.call('rrext_account_me', { subcommand: 'set_default_org', orgId });
	}

	/**
	 * Permanently deletes the current user's account.
	 */
	async deleteAccount(): Promise<void> {
		await this.client.call('rrext_account_me', { subcommand: 'delete' });
	}

	// =========================================================================
	// ORGANIZATION
	// =========================================================================

	/**
	 * Fetches the organization detail for the given org.
	 *
	 * @param orgId - Organisation UUID. The server may infer the org if omitted.
	 * @returns The organization detail (id, name, plan, memberCount, teamCount).
	 */
	async getOrg(orgId?: string): Promise<OrgDetail> {
		return this.client.call<OrgDetail>('rrext_account_org', { subcommand: 'get', ...(orgId ? { orgId } : {}) });
	}

	/**
	 * Updates the organization name.
	 *
	 * @param orgId - Organisation UUID.
	 * @param name  - The new organization name.
	 * @param options - Optional request settings.
	 * @param options.timeout - Per-request timeout in ms; on expiry the request
	 *   rejects and is dropped from the pending table (the rename may still land
	 *   on the server, so callers should re-read the organization).
	 */
	async updateOrgName(orgId: string, name: string, options?: { timeout?: number }): Promise<void> {
		await this.client.call('rrext_account_org', { subcommand: 'update', orgId, name }, options);
	}

	/**
	 * Creates a new organization (workspace); the caller becomes its admin.
	 *
	 * On success the server switches the caller's default org to the new one
	 * and pushes `apaext_org_changed` — clients rescope through their normal
	 * org-switch path.
	 *
	 * @param name - The new organization's name (non-empty; normal org-name rules).
	 */
	async createOrg(name: string): Promise<void> {
		await this.client.call('rrext_account_org', { subcommand: 'create', name });
	}

	/**
	 * Removes the current user from an organization.
	 *
	 * The server refuses — with a user-presentable message — to let the
	 * organization's last admin leave. Leaving the user's ACTIVE organization
	 * switches them to another membership and pushes a refreshed identity
	 * (`apaext_org_changed`) to all of the user's connections; leaving a
	 * non-active organization pushes nothing, so callers that show
	 * memberships should re-read the profile afterwards.
	 *
	 * @param orgId - Organisation UUID to leave.
	 */
	async leaveOrg(orgId: string): Promise<void> {
		await this.client.call('rrext_account_org', { subcommand: 'leave', orgId });
	}

	/**
	 * Dry-run of {@link deleteOrg}: what WOULD deletion involve. Lets the
	 * confirm dialog name the member count and the billing blocker before
	 * anything is destroyed.
	 *
	 * @param orgId - Organisation UUID.
	 * @returns The org's member count and whether a subscription is active.
	 */
	async deleteOrgPrecheck(orgId: string): Promise<DeleteOrgPrecheck> {
		return this.client.call<DeleteOrgPrecheck>('rrext_account_org', { subcommand: 'delete', orgId, confirm: false });
	}

	/**
	 * Permanently deletes an organization and ALL of its data (pipelines,
	 * deployments, apps, environment variables, API keys) for every member.
	 * Admin-gated; the server rejects on the caller's last workspace or an
	 * active subscription. Deleting the CURRENT org re-points the default and
	 * pushes `apaext_org_changed` (other members are re-pointed on their next
	 * touch).
	 *
	 * @param orgId - Organisation UUID to delete.
	 */
	async deleteOrg(orgId: string): Promise<void> {
		await this.client.call('rrext_account_org', { subcommand: 'delete', orgId, confirm: true });
	}

	// =========================================================================
	// API KEYS
	// =========================================================================

	/**
	 * Fetches the list of API keys for the current user.
	 *
	 * @returns Array of API key records.
	 */
	async listKeys(): Promise<ApiKeyRecord[]> {
		const body = await this.client.call('rrext_account_keys', { subcommand: 'list' });
		return body.keys ?? [];
	}

	/**
	 * Creates a new API key and returns the raw key string.
	 *
	 * @param params - Key creation parameters (name, permissions, expiresAt, teamId, endpoints).
	 * @returns Object containing the raw key string.
	 */
	async createKey(params: CreateKeyParams): Promise<{ key: string }> {
		const body = await this.client.call('rrext_account_keys', { subcommand: 'create', ...params });
		return { key: body.key };
	}

	/**
	 * Revokes an API key by its ID.
	 *
	 * @param keyId - The key to revoke.
	 */
	async revokeKey(keyId: string): Promise<void> {
		await this.client.call('rrext_account_keys', { subcommand: 'revoke', keyId });
	}

	// =========================================================================
	// MEMBERS
	// =========================================================================

	/**
	 * Fetches the flat list of organization members.
	 *
	 * @param orgId - Organisation UUID.
	 * @returns Array of member records.
	 */
	async listMembers(orgId: string): Promise<MemberRecord[]> {
		const body = await this.client.call('rrext_account_members', { subcommand: 'list', orgId });
		return body.members ?? [];
	}

	/**
	 * Invites a person to an organization and returns the membership the
	 * server created. Only org admins can invite.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param params - Invitation parameters (email, givenName, familyName, role,
	 *                 optional teamAssignments and devTeamId).
	 * @returns The invited member, including the development team the server recorded.
	 */
	async invite(orgId: string, params: InviteMemberParams): Promise<InvitedMember> {
		return this.client.call<InvitedMember>('rrext_account_members', { subcommand: 'invite', orgId, ...params });
	}

	/**
	 * Sends an invitation to a new organization member.
	 *
	 * @deprecated Use {@link invite}, which returns the invited member.
	 * @param orgId  - Organisation UUID.
	 * @param params - Invitation parameters (email, givenName, familyName, role,
	 *                 optional teamAssignments and devTeamId).
	 */
	async inviteMember(orgId: string, params: InviteMemberParams): Promise<void> {
		await this.invite(orgId, params);
	}

	/**
	 * Updates an organization member's role.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param userId - The member's user ID.
	 * @param role   - The new role string.
	 */
	async updateMemberRole(orgId: string, userId: string, role: string): Promise<void> {
		await this.client.call('rrext_account_members', { subcommand: 'update', orgId, userId, role });
	}

	/**
	 * Removes an organization member.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param userId - The member's user ID.
	 */
	async removeMember(orgId: string, userId: string): Promise<void> {
		await this.client.call('rrext_account_members', { subcommand: 'delete', orgId, userId });
	}

	/**
	 * Resends the initialization email for a pending org member.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param userId - The pending member's user ID.
	 */
	async resendInvite(orgId: string, userId: string): Promise<void> {
		await this.client.call('rrext_account_members', { subcommand: 'resend_invite', orgId, userId });
	}

	// =========================================================================
	// APP REQUESTS
	// =========================================================================

	/**
	 * Asks the workspace for a paid app that does not reach the caller yet.
	 * Asking again while a request is open returns that request.
	 *
	 * @param orgId - Organisation UUID.
	 * @param appId - The app's id.
	 * @returns The open request.
	 */
	async askForApp(orgId: string, appId: string): Promise<AppRequestRecord> {
		const body = await this.client.call('rrext_account_members', { subcommand: 'request_ask', orgId, appId });
		return body.request;
	}

	/**
	 * Cancels one of the caller's own open app requests.
	 *
	 * @param orgId     - Organisation UUID.
	 * @param requestId - The request's id.
	 */
	async cancelAppRequest(orgId: string, requestId: string): Promise<void> {
		await this.client.call('rrext_account_members', { subcommand: 'request_cancel', orgId, requestId });
	}

	/**
	 * Fetches the caller's own open app requests in an organization.
	 *
	 * @param orgId - Organisation UUID.
	 * @returns The caller's open requests (empty when requests are off).
	 */
	async listMyAppRequests(orgId: string): Promise<AppRequestRecord[]> {
		const body = await this.client.call('rrext_account_members', { subcommand: 'request_list_mine', orgId });
		return body.requests ?? [];
	}

	/**
	 * Fetches every open app request in an organization. Only org admins can list them.
	 *
	 * @param orgId - Organisation UUID.
	 * @returns The open requests, newest first (empty when requests are off).
	 */
	async listAppRequests(orgId: string): Promise<AppRequestRecord[]> {
		const body = await this.client.call('rrext_account_members', { subcommand: 'request_list', orgId });
		return body.requests ?? [];
	}

	/**
	 * Declines an open app request. Only org admins can decline.
	 *
	 * @param orgId     - Organisation UUID.
	 * @param requestId - The request's id.
	 * @returns The closed request.
	 */
	async declineAppRequest(orgId: string, requestId: string): Promise<AppRequestRecord> {
		const body = await this.client.call('rrext_account_members', { subcommand: 'request_decline', orgId, requestId });
		return body.request;
	}

	// =========================================================================
	// TEAMS
	// =========================================================================

	/**
	 * Fetches the flat list of teams in the organization.
	 *
	 * @param orgId - Organisation UUID.
	 * @returns Array of team summary records.
	 */
	async listTeams(orgId: string): Promise<TeamRecord[]> {
		const body = await this.client.call('rrext_account_teams', { subcommand: 'list', orgId });
		return body.teams ?? [];
	}

	/**
	 * Fetches full detail (including member list) for a specific team.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param teamId - The team to load.
	 * @returns The team detail with nested members.
	 */
	async getTeamDetail(orgId: string, teamId: string): Promise<TeamDetail> {
		return this.client.call<TeamDetail>('rrext_account_teams', { subcommand: 'get', orgId, teamId });
	}

	/**
	 * Creates a new team.
	 *
	 * @param orgId - Organisation UUID.
	 * @param name  - The team name.
	 */
	async createTeam(orgId: string, name: string): Promise<void> {
		await this.client.call('rrext_account_teams', { subcommand: 'create', orgId, name });
	}

	/**
	 * Deletes a team.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param teamId - The team to delete.
	 */
	async deleteTeam(orgId: string, teamId: string): Promise<void> {
		await this.client.call('rrext_account_teams', { subcommand: 'delete', orgId, teamId });
	}

	/**
	 * Adds a member to a team with specified permissions.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param params - Parameters (teamId, userId, permissions).
	 */
	async addTeamMember(orgId: string, params: TeamMemberParams): Promise<void> {
		await this.client.call('rrext_account_teams', { subcommand: 'add_member', orgId, ...params });
	}

	/**
	 * Updates a team member's permissions.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param params - Parameters (teamId, userId, permissions).
	 */
	async updateTeamMemberPerms(orgId: string, params: TeamMemberParams): Promise<void> {
		await this.client.call('rrext_account_teams', { subcommand: 'update_member', orgId, ...params });
	}

	/**
	 * Removes a member from a team.
	 *
	 * @param orgId  - Organisation UUID.
	 * @param params - Parameters (teamId, userId).
	 */
	async removeTeamMember(orgId: string, params: { teamId: string; userId: string }): Promise<void> {
		await this.client.call('rrext_account_teams', { subcommand: 'delete_member', orgId, ...params });
	}

	// =========================================================================
	// STORED ENVIRONMENT VARIABLES (removed)
	// =========================================================================

	/**
	 * Refused: stored environment variables have been removed.
	 *
	 * Nothing reads stored variables, so there are no names to list. Rejects
	 * with a {@link CommandException} carrying that sentence, without sending
	 * anything to the server.
	 *
	 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
	 * @returns Never resolves; always rejects.
	 */
	async getEnvironmentKeys(): Promise<string[]> {
		throw new CommandException({ message: STORED_ENV_REMOVED });
	}

	/**
	 * Refused: stored environment variables have been removed.
	 *
	 * Nothing reads stored variables, so there is nothing to list at any
	 * scope. Rejects with a {@link CommandException} carrying that sentence,
	 * without sending anything to the server.
	 *
	 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
	 * @param scope   - One of 'org', 'team', 'user' (unused).
	 * @param scopeId - For org: orgId. For team: teamId (unused).
	 * @returns Never resolves; always rejects.
	 */
	async getEnv(scope: 'org' | 'team' | 'user', scopeId?: string): Promise<Record<string, string>> {
		throw new CommandException({ message: STORED_ENV_REMOVED });
	}

	/**
	 * Refused: stored environment variables have been removed.
	 *
	 * Nothing reads stored variables, so nothing is stored at any scope.
	 * Rejects with a {@link CommandException} carrying that sentence,
	 * without sending anything to the server.
	 *
	 * @deprecated Stored environment variables have been removed: nothing reads them. A node takes a secret from its connection (Settings > Agent Connections).
	 * @param scope   - One of 'org', 'team', 'user' (unused).
	 * @param env     - Names and values (unused).
	 * @param scopeId - For org: orgId. For team: teamId (unused).
	 */
	async setEnv(scope: 'org' | 'team' | 'user', env: Record<string, string | null>, scopeId?: string): Promise<void> {
		throw new CommandException({ message: STORED_ENV_REMOVED });
	}

	// =========================================================================
	// INBOX
	// =========================================================================

	/**
	 * Read the signed-in person's inbox for one workspace: the lines the
	 * bell shows. The server builds them when read; nothing is stored.
	 *
	 * @param orgId - The workspace to read lines for.
	 * @returns The lines, standing ones first, then newest first.
	 */
	async getInbox(orgId: string): Promise<InboxReply> {
		return this.client.call<InboxReply>('rrext_account_me', { subcommand: 'inbox', orgId });
	}
}
