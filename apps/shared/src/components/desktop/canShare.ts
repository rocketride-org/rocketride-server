// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CAN SHARE: whether a Desktop tile offers "Share with..."
// =============================================================================
//
// The lists a person may share with are the shell's (shareTargets, which the
// Settings > Teams panel reads too); this file only decides what the tile
// offers. Pure: no React, no fetch.

import { isAgent, shareTargets, type ShareIdentity } from 'shell';
import type { DesktopApp } from './types';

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
