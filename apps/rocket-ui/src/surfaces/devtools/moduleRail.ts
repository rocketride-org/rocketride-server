// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MODULE RAIL — which listed modules Rocket Builder's rail shows
// =============================================================================
//
// The module list (shell workspace/devToolPins) says which modules there are
// and in what order. A module in it can be hidden by a setting: it keeps its
// place in the list while hidden and comes back to the same place when the
// setting allows it again. Today one module is setting-controlled: Source
// Control, shown while the workspace is ACTUALLY in manual-commit mode (the
// commit policy's mode, not the auto-commit setting alone: after "Stay in
// manual" the setting says auto and the workspace is still manual).
// Builder mode does not read the list: its rail is the Agent and Pipelines.
//
// Pure, no shell import, so node:test runs it as it is.
// =============================================================================

/** Source Control's module-list entry (its rail container is `scm`). */
export const SOURCE_CONTROL_MODULE = 'builtin.scm';

/**
 * The prefs key recording that Source Control was offered: added at the end
 * of the list the first time manual-commit mode showed it. A module the
 * person removes after that is not added again.
 */
export const SOURCE_CONTROL_OFFERED_KEY = 'sourceControlOffered';

/** Builder mode's rail, whatever the module list holds: the Agent, and Pipelines to build by hand. */
export const BUILDER_MODULES: readonly string[] = ['builtin.agent', 'builtin.pipelines'];

/** What decides whether a setting-controlled module shows. */
export interface ModuleRailFacts {
	/** True while the workspace's commit policy is in manual mode. */
	manualCommit: boolean;
	/** True in Builder mode, whose rail is {@link BUILDER_MODULES}. */
	builder?: boolean;
}

/**
 * Whether a setting allows a listed module to show now.
 *
 * @param pinId - The module's list entry.
 * @param facts - The settings' current answers.
 * @returns False while a setting hides the module.
 */
export function moduleShown(pinId: string, facts: ModuleRailFacts): boolean {
	return pinId !== SOURCE_CONTROL_MODULE || facts.manualCommit;
}

/**
 * The listed modules the rail shows, in the list's order: every entry a
 * setting does not hide. A hidden entry stays in the list, so it shows again
 * where it was. Builder mode shows {@link BUILDER_MODULES} and reads no list.
 *
 * @param list - The module list, as its reader answers it.
 * @param facts - The settings' current answers.
 * @returns The entries to draw, in order.
 */
export function railModules(list: readonly string[], facts: ModuleRailFacts): string[] {
	if (facts.builder) return [...BUILDER_MODULES];
	return list.filter((pinId) => moduleShown(pinId, facts));
}
