// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TEAM SHARE: who may share a Desktop app with a team, and with which teams
// =============================================================================
//
// A person shares an app from its tile with one of their own teams. The
// server decides (`rrext_deploy_app` publish): the caller needs
// 'app.publish' on the team, which an org admin holds on every team she is
// on, and a team she is not on is refused. This file only decides what the
// tile offers, from the sign-in reply. Pure: no React, no fetch.

import { isAgent } from './launch';
import type { DesktopApp } from './types';

// =============================================================================
// TYPES AND WORDS
// =============================================================================

/** The parts of the sign-in reply the rules read (structural: the reply assigns unchanged). */
export interface ShareIdentity {
	organization?: {
		permissions?: readonly string[];
		teams?: ReadonlyArray<{ id: string; name: string; permissions?: readonly string[]; audience?: string }>;
	} | null;
}

/** One team an app can be shared with. */
export interface ShareTeam {
	/** The team's id. */
	id: string;
	/** The team's name, as people read it. */
	name: string;
	/** The publish target for the team, passed to `publishApp` unchanged. */
	audience: string;
}

/** The words the share menu and its toasts show. */
export const SHARE_COPY = {
	button: 'Share with a team',
	header: (app: string): string => `Share ${app} with`,
	shared: (app: string, team: string): string => `Shared ${app} with ${team}.`,
	failed: (app: string, team: string): string => `Couldn't share ${app} with ${team}.`,
	already: (app: string, team: string): string => `${app} is already shared with ${team}.`,
} as const;

/** Statuses of a paid app the workspace does not hold: nothing to share. */
const NOT_HELD = new Set(['unsubscribed', 'canceled', 'past_due']);

// =============================================================================
// THE RULES
// =============================================================================

/**
 * The teams the person may share an app with: their own teams where they
 * hold 'app.publish', or all their teams when they are an org admin.
 * Sorted by name.
 *
 * @param identity - The sign-in reply, if any.
 * @returns The teams, each with its publish target (`audience`, else `=team/<id>`).
 */
export function shareTeams(identity: ShareIdentity | null | undefined): ShareTeam[] {
	const org = identity?.organization;
	if (!org) return [];
	const admin = org.permissions?.includes('org.admin') ?? false;
	return (org.teams ?? [])
		.filter((team) => admin || (team.permissions?.includes('app.publish') ?? false))
		.map((team) => ({ id: team.id, name: team.name, audience: team.audience || `=team/${team.id}` }))
		.sort((a, b) => a.name.localeCompare(b.name));
}

/**
 * Whether the tile offers "Share with a team": a signed-in person, a
 * published app (it has a registry version, is not a dev overlay and is not
 * an agent), held by the workspace, and at least one team to share it with.
 *
 * @param app - The tile's app.
 * @param status - The app's subscription status, if any.
 * @param identity - The sign-in reply, if any.
 * @returns True when the share item shows.
 */
export function canShare(app: DesktopApp, status: string | undefined, identity: ShareIdentity | null | undefined): boolean {
	if (typeof app.registryVersion !== 'number' || app.dev || isAgent(app)) return false;
	if (status && NOT_HELD.has(status)) return false;
	return shareTeams(identity).length > 0;
}
