// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// FIRST-USE APPS — what a desktop starts with, by the first-use answer
// =============================================================================
//
// The answer to "Where do you want to start?" decides only what a desktop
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
	// RocketRide, and Playground, which every plan can open (its manifest's
	// freeOnEveryPlan tag). File Explorer and SQL Explorer need a platform
	// plan, so they are not starter apps.
	builder: ['rocketride.pipeBuilder', 'rocketride.playground'],
	// Stands in until the sample apps exist.
	user: ['rocketride.world'],
};

/**
 * Each start app's name, as its manifest gives it (`appManifest.name` in
 * apps/rocket-ui, apps/playground-ui and apps/world-ui): what the person is
 * told when one cannot be added, since it is not on the desktop to name itself.
 */
export const START_APP_NAMES: Readonly<Record<string, string>> = {
	'rocketride.pipeBuilder': 'RocketRide',
	'rocketride.playground': 'Playground',
	'rocketride.world': 'Hello World',
};

/**
 * A start app's name.
 *
 * @param appId - The app id.
 * @returns Its name, or the id itself for an app this list does not know.
 */
export function startAppName(appId: string): string {
	return START_APP_NAMES[appId] ?? appId;
}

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
