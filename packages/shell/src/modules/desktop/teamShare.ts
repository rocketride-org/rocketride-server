// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TEAM SHARE: who may share a Desktop app, and with which lists
// =============================================================================
//
// A person shares an app from its tile with the whole workspace (org admins)
// or with one of their own teams. The server decides (`rrext_deploy_app`
// publish): the workspace target needs an org admin, a team needs
// 'app.publish' there, which an org admin holds on every team she is on, and
// a team she is not on is refused. This file only decides what the tile
// offers, from the sign-in reply. Pure: no React, no fetch.

import { isOrgAdminOf } from '../requests/requestRule';
import { isAgent } from './launch';
import type { DesktopApp } from './types';

// =============================================================================
// TYPES
// =============================================================================

/** The parts of the sign-in reply the rules read (structural: the reply assigns unchanged). */
export interface ShareIdentity {
	organization?: {
		id?: string;
		name?: string;
		permissions?: readonly string[];
		audience?: string;
		defaultDevTeamId?: string | null;
		teams?: ReadonlyArray<{ id: string; name: string; permissions?: readonly string[]; audience?: string }>;
	} | null;
}

/** One list an app can be shared with: the whole workspace, or a team. */
export interface ShareTarget {
	/** The team's id, or 'org' for the whole workspace. */
	id: string;
	/** The team's name, or the workspace's. */
	name: string;
	/** The publish target, passed to `publishApp` unchanged. */
	audience: string;
	/** The whole workspace. */
	everyone: boolean;
	/** The workspace's default team. */
	isDefault: boolean;
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * The lists the person may share an app with: for an org admin first the
 * whole workspace, then every one of her teams; for anyone else their teams
 * where they hold 'app.publish'. Teams in the workspace's order.
 *
 * @param identity - The sign-in reply, if any.
 * @returns The lists, each with its publish target (the server's audience, else `=team/<id>` or `=org/<id>`).
 */
export function shareTargets(identity: ShareIdentity | null | undefined): ShareTarget[] {
	const org = identity?.organization;
	if (!org) return [];
	const admin = isOrgAdminOf(identity);
	const out: ShareTarget[] = [];
	const orgAudience = org.audience || (org.id ? `=org/${org.id}` : '');
	if (admin && orgAudience) out.push({ id: 'org', name: org.name || 'Your workspace', audience: orgAudience, everyone: true, isDefault: false });
	for (const team of org.teams ?? []) {
		if (!admin && !(team.permissions?.includes('app.publish') ?? false)) continue;
		out.push({ id: team.id, name: team.name, audience: team.audience || `=team/${team.id}`, everyone: false, isDefault: !!org.defaultDevTeamId && team.id === org.defaultDevTeamId });
	}
	return out;
}

/**
 * Whether the tile offers "Share with...": a signed-in person, a published
 * app (it has a registry version and is not a dev overlay), and a list to
 * share it with. Agents are not shared (no server verb binds an agent's
 * version to a team). A paid app the workspace does not hold is offered: the
 * team's tile stays locked until the workspace subscribes.
 *
 * @param app - The tile's app.
 * @param identity - The sign-in reply, if any.
 * @returns True when the share row shows.
 */
export function canShare(app: DesktopApp, identity: ShareIdentity | null | undefined): boolean {
	if (typeof app.registryVersion !== 'number' || app.dev || isAgent(app)) return false;
	return shareTargets(identity).length > 0;
}
