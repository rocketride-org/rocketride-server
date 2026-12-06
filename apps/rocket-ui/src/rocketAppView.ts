// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What Rocket Builder (RocketApp) draws: the developer-id gate, the
 * workspace's "Initialising..." placeholder, or the workspace itself.
 *
 * The gate (useDeveloperIdGate, apps/shared) answers with an element while
 * the connected account is loading or a SaaS organization has no developer
 * id, and null for the product. It comes FIRST: a workspace that finished
 * booting behind it (the bootstrap only reads) still shows the gate. Kept
 * free of React and of the shell so rocketAppView.test.ts proves it
 * without rendering the app.
 */

/** RocketApp's view: the gate, the placeholder while the workspace boots, or the workspace. */
export type RocketAppView = 'gate' | 'initialising' | 'workspace';

/**
 * RocketApp's view.
 *
 * @param gateShown - The gate answered with an element (loading or the gate page).
 * @param ready - The workspace and Documents are built.
 * @returns The gate, the placeholder, or the workspace.
 */
export function rocketAppViewOf(gateShown: boolean, ready: boolean): RocketAppView {
	if (gateShown) return 'gate';
	return ready ? 'workspace' : 'initialising';
}
