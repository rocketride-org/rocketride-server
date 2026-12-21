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


/**
 * The app that sells RocketRide's own plans and token packs. Only billing staff
 * (sys.billing) can open it; customers buy its plans by id.
 */
export const PLATFORM_APP_ID = 'rocketride.platform';

/** The name a checkout of the platform's plans shows. */
export const PLATFORM_APP_NAME = 'RocketRide';

/** The developer id RocketRide publishes its own apps under: the first part of their ids. */
const PLATFORM_DEVELOPER_ID = 'rocketride';

/**
 * Whether an app is one RocketRide publishes itself. An app's id is
 * `<developer id>.<name>`, and the server gives an org its developer id, so
 * the id's first part says who published it.
 *
 * @param appId - The app's id.
 * @returns True when the id is under RocketRide's developer id.
 */
export function isPlatformAppId(appId: string | undefined | null): boolean {
	return !!appId && appId.startsWith(`${PLATFORM_DEVELOPER_ID}.`);
}

/** What the ring measures against; absent where the server does not send it. */
export interface PlanAllowance {
	/** The tokens the plan gives each period. */
	tokens: number;
	/** When the current period started (ISO), or null when no grant is on record. */
	periodStart: string | null;
	/** The period's length in days. */
	periodDays: number;
	/** How often a held plan's tokens come: 'month' or 'year'; absent for the Free plan, whose period is {@link periodDays}. */
	interval?: 'month' | 'year' | null;
}

/** The org's platform plan as the sign-in reply carries it; undefined on a server that sells no plans. */
export interface PlatformPlan {
	/** The app that sells the plans. */
	appId: string;
	/** The subscription's status, or '' when the org has no plan. */
	status: string;
	/** The plan's name, or null. */
	plan: string | null;
	/** What the plan gives each period, where the server sends it. */
	allowance?: PlanAllowance | null;
}

/** The status a reply gives the plan when the server could not read it; the org is then treated as holding none. */
export const PLAN_UNREAD = 'unknown';

/**
 * The plan the Desktop's plan box shows: none on a server that sells no
 * plans, and none while the server could not read the org's plan (a guess
 * would offer a paying org the Free plan's checkout).
 *
 * @param plan - The sign-in reply's platformPlan.
 * @returns The plan, or undefined.
 */
export function shownPlan(plan: PlatformPlan | undefined | null): PlatformPlan | undefined {
	return plan && plan.status !== PLAN_UNREAD ? plan : undefined;
}

/** The subscription statuses under which an org holds its plan. */
const HELD = new Set(['active', 'trialing', 'past_due']);

/**
 * Whether an org holds a platform plan.
 *
 * @param plan - The sign-in reply's platformPlan.
 * @returns True when the plan's subscription is active, trialing or past due.
 */
export function holdsPlatformPlan(plan: PlatformPlan | undefined | null): boolean {
	return !!plan && HELD.has(plan.status);
}
