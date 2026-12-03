// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FIRST-USE APPS — what a desktop starts with, by the first-use answer
// =============================================================================
//
// The answer to "How will you use RocketRide?" decides only what a desktop
// STARTS with; after that the two kinds of desktop are the same page.
//
// The server fills a new account's desktop before the question is ever asked
// (SIGNUP_DESKTOP). An answer whose start set leaves those apps out takes them
// off again, but only while the desktop is still exactly what sign-up put
// there: once the user has added or removed a tile, the desktop is theirs and
// an answer only adds to it.

import type { FirstUseMode } from '../../components/workspace/firstUse';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The apps each answer starts a desktop with, in tile order. */
export const START_APPS: Record<FirstUseMode, readonly string[]> = {
	// The builder, and the monitor as the builder's dashboard.
	builder: ['rocketride.pipeBuilder', 'rocketride.monitor'],
	// Stands in until the sample apps exist.
	user: ['rocketride.world'],
};

/** What the SaaS server puts on every new account's desktop (account_service `_seed_default_desktop`). */
export const SIGNUP_DESKTOP: readonly string[] = ['rocketride.pipeBuilder'];

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The desktop writes one first-use answer makes.
 *
 * @param mode - The answer.
 * @param desktop - The ids on the desktop when the answer is given.
 * @returns The apps to add (those of the start set not there yet) and the
 *   apps to take off (sign-up's, when the desktop is still untouched and the
 *   start set leaves them out).
 */
export function startChanges(mode: FirstUseMode, desktop: readonly string[]): { add: string[]; remove: string[] } {
	const start = START_APPS[mode];
	const add = start.filter((id) => !desktop.includes(id));
	const untouched = desktop.length === SIGNUP_DESKTOP.length && SIGNUP_DESKTOP.every((id) => desktop.includes(id));
	const remove = untouched ? desktop.filter((id) => !start.includes(id)) : [];
	return { add, remove };
}
