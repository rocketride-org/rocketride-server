// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG ACTION - what an entry's action button says and does in the picker
// =============================================================================
//
// The picker's one button per entry: sign in, open, subscribe (or choose a
// plan), or add to the desktop. The label and the route are decided here,
// pure, so the picker draws and dispatches what these return and a test can
// read the decision without mounting the picker. A RocketRide dev tool the
// server does not serve the org is decided by the sidebar's own rule
// (isModuleUsableOnPlan): the catalog lists it as free whether or not the
// org holds a plan, so its status alone cannot say.
// =============================================================================

import { awaitsSubscription, checkoutAppOf } from 'shell';
import type { AppManifestEntry } from 'shell';
import { isDevToolEntry } from '../../tools/core/devToolCatalog';
import { isModuleUsableOnPlan } from '../../tools/core/moduleAccess';
import type { ModuleAccessAccount } from '../../tools/core/moduleAccess';
import { isAgentEntry } from './agentEntry';

/** Where an entry's action goes: a sign-in, a checkout, nowhere, the entry opened, or onto the desktop. */
export type CatalogRoute = 'signin' | 'checkout' | 'none' | 'open' | 'add';

/**
 * Whether an entry is a RocketRide dev tool the server does not serve the
 * viewer's org: it is sold by the platform plan, so its action is the plan's
 * checkout, never an add. Signed out, nothing is locked (the action is a sign-in).
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer (the sign-in reply); null or undefined while signed out.
 * @returns True when the entry needs the org to choose a plan first.
 */
export function needsPlatformPlan(app: AppManifestEntry, identity: unknown): boolean {
	if (!identity) return false;
	return !isModuleUsableOnPlan({ id: app.id, devTool: isDevToolEntry(app) }, identity as ModuleAccessAccount);
}

/**
 * The label of an entry's action. Signed out, account flags left from an earlier session are ignored.
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer; null or undefined while signed out.
 * @returns The button's label.
 */
export function catalogActionLabel(app: AppManifestEntry, identity: unknown): string {
	if (!identity) return 'Get App';
	// A dev tool the org's missing plan withholds says so, on the desktop or off it (the click checks out the plan)
	if (needsPlatformPlan(app, identity)) return 'Needs a plan';
	if (app.onDesktop) return 'Open';
	const status = app.appStatus ?? 'free';
	// A withheld dev tool is sold by the platform plan, not by itself (checkoutAppOf)
	if (awaitsSubscription(app) && checkoutAppOf(app).id !== app.id) return 'Needs a plan';
	if (status === 'unsubscribed') return 'Subscribe';
	return isAgentEntry(app) ? 'Get Agent' : 'Get App';
}

/**
 * Where an entry's action goes. A checkout is the entry's own, or the
 * platform plan's for a RocketRide dev tool (checkoutAppOf).
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer; null or undefined while signed out.
 * @returns The route the picker dispatches.
 */
export function catalogActionRoute(app: AppManifestEntry, identity: unknown): CatalogRoute {
	// Signed out: the click asks for a sign-in, whatever flags the entry carries
	const status = identity ? (app.appStatus ?? 'free') : 'auth';
	if (status === 'auth') return 'signin';
	// A RocketRide dev tool the server does not serve the org: the plan's checkout, never an add
	if (needsPlatformPlan(app, identity)) return 'checkout';
	// A subscription app whose subscription lapsed or never completed
	// (past due, canceled, first payment not made) is not served: the
	// click goes to checkout exactly as an unsubscribed one does, on the
	// desktop or off it.
	if (status !== 'unsubscribed' && awaitsSubscription(app)) return 'checkout';
	if (status === 'past_due' || status === 'canceled') return 'none';
	// An app opens by its id; an agent opens its host app bound to its address
	if (app.onDesktop) return 'open';
	if (status === 'unsubscribed') return 'checkout';
	// free, subscribed, trialing: onto the desktop
	return 'add';
}
