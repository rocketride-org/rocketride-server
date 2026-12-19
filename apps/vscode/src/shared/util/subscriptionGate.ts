// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Whether the org holds a RocketRide platform plan, for the VS Code extension.
 *
 * It decides only whether a plan is offered (the Settings Account section and
 * the sidebar footer's Subscribe item). Nothing is gated on it: a run needs
 * tokens only, and the server refuses a run when the org has none.
 */

import type { RocketRideClient } from 'rocketride';

/** The subscription statuses under which an org holds its platform plan. */
const HELD = new Set(['active', 'trialing', 'past_due']);

/** The part of an account snapshot the plan check reads. */
export interface PlatformPlanAccountLike {
	platformPlan?: { status?: string } | null;
}

/**
 * Whether there is a plan to offer the account: false only when the server
 * sells plans and the org holds none.
 *
 * The sign-in reply carries `platformPlan` on a server that sells plans, with
 * the subscription's status ('' when the org has no plan). A server that sells
 * none (open source) sends no `platformPlan`, and there is nothing to offer.
 *
 * @param info - The account snapshot (undefined or null when disconnected).
 * @returns True when the org holds a plan, or no plan is on sale.
 */
export function holdsPlatformPlan(info: PlatformPlanAccountLike | null | undefined): boolean {
	const plan = info?.platformPlan;
	if (!plan) return true;
	return HELD.has(plan.status ?? '');
}

/**
 * The same answer for the extension host, which asks its client.
 *
 * @param client - The RocketRide client instance (may be undefined if disconnected).
 * @returns True when the org holds a plan, or no plan is on sale.
 */
export function clientHoldsPlatformPlan(client: RocketRideClient | undefined): boolean {
	if (!client) return true;
	return holdsPlatformPlan(client.getAccountInfo() as PlatformPlanAccountLike | undefined);
}
