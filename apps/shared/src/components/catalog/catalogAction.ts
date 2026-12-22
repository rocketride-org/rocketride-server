// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG ACTION - what an entry's action button says and does in the picker
// =============================================================================
//
// The picker's one button per entry: sign in, open, subscribe (or choose a
// plan), ask the workspace for a paid app, or add to the desktop. The label and the route are decided here,
// pure, so the picker draws and dispatches what these return and a test can
// read the decision without mounting the picker. A RocketRide dev tool the
// server does not serve the org is decided by the sidebar's own rule
// (isModuleUsableOnPlan): the catalog lists it as free whether or not the
// org holds a plan, so its status alone cannot say. The entry's categories go
// to that rule too: a RocketRide dev tool tagged `freeOnEveryPlan` (Playground)
// needs no plan, and the rule alone reads the tag.
// =============================================================================

import { awaitsSubscription, checkoutAppOf } from 'shell';
import type { AppManifestEntry } from 'shell';
import { isDevToolEntry } from '../../tools/core/devToolCatalog';
import { isModuleUsableOnPlan } from '../../tools/core/moduleAccess';
import type { ModuleAccessAccount } from '../../tools/core/moduleAccess';
import { isAgentEntry } from './agentEntry';

/** Where an entry's action goes: a sign-in, a checkout, a request to the workspace, nowhere, the entry opened, or onto the desktop. */
export type CatalogRoute = 'signin' | 'checkout' | 'request' | 'none' | 'open' | 'add';

// =============================================================================
// REQUEST PERMISSION
// =============================================================================
// Twin of packages/shell/src/modules/requests/requestRule.ts (keep in step).

/** The fields the request rule reads. */
interface IRequestEntry {
	mode?: string;
	appStatus?: string;
	onDesktop?: boolean;
	rung?: string;
}

/** The parts of the sign-in reply the request rule reads. */
interface IRequestIdentity {
	organization?: { permissions?: readonly string[] } | null;
	desktopLayout?: { push?: boolean } | null;
}

/**
 * Whether this server takes app requests.
 *
 * @param identity - The sign-in reply, if any.
 * @returns True only when the reply's `desktopLayout.push` is true.
 */
export function requestsOn(identity: unknown): boolean {
	return (identity as IRequestIdentity | null | undefined)?.desktopLayout?.push === true;
}

/**
 * Whether the signed-in person is an admin of their workspace.
 *
 * @param identity - The sign-in reply, if any.
 * @returns True when their organization grants 'org.admin'.
 */
export function isOrgAdminOf(identity: unknown): boolean {
	return (identity as IRequestIdentity | null | undefined)?.organization?.permissions?.includes('org.admin') ?? false;
}

/**
 * Whether a member must ask the workspace for an app rather than add it: a
 * paid app that is not subscribed, whose plan lapsed, or that is not shared
 * with any of their teams or the whole workspace. Admins subscribe instead.
 *
 * @param app - The catalog entry.
 * @param identity - The sign-in reply, if any.
 * @returns True when the action is Request permission.
 */
export function needsAppRequest(app: IRequestEntry, identity: unknown): boolean {
	if (!identity || !requestsOn(identity) || isOrgAdminOf(identity)) return false;
	if (app.mode !== 'subscription') return false;
	if (awaitsSubscription(app)) return true;
	if (app.onDesktop) return false;
	return app.rung !== 'team' && app.rung !== 'org';
}

/** Short month names, fixed (a locale's own may write "Sept"). */
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/**
 * A day as people read it in a list.
 *
 * @param iso - An ISO 8601 time.
 * @returns Day and short month in the viewer's zone, e.g. "20 Dec".
 */
export function dayOf(iso: string): string {
	const d = new Date(iso);
	return `${d.getDate()} ${MONTHS[d.getMonth()]}`;
}

// =============================================================================
// THE ACTION
// =============================================================================

/**
 * Whether an entry is a RocketRide dev tool the server does not serve the
 * viewer's org: it is sold by the platform plan, so its action is the plan's
 * checkout, never an add. One tagged `freeOnEveryPlan` needs no plan (the
 * sidebar's rule reads the entry's categories). Signed out, nothing is locked
 * (the action is a sign-in).
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer (the sign-in reply); null or undefined while signed out.
 * @returns True when the entry needs the org to choose a plan first.
 */
export function needsPlatformPlan(app: AppManifestEntry, identity: unknown): boolean {
	if (!identity) return false;
	return !isModuleUsableOnPlan({ id: app.id, devTool: isDevToolEntry(app), categories: app.categories }, identity as ModuleAccessAccount);
}

/**
 * The label of an entry's action. Signed out, account flags left from an earlier session are ignored.
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer; null or undefined while signed out.
 * @param requestedAt - When the viewer asked the workspace for this app, if their request is open.
 * @returns The button's label.
 */
export function catalogActionLabel(app: AppManifestEntry, identity: unknown, requestedAt?: string | null): string {
	if (!identity) return 'Get App';
	// A dev tool the org's missing plan withholds says so, on the desktop or off it (the click checks out the plan)
	if (needsPlatformPlan(app, identity)) return 'Needs a plan';
	// A paid app that does not reach a member: they ask the workspace for it
	if (needsAppRequest(app, identity)) return requestedAt ? `Requested · ${dayOf(requestedAt)}` : 'Request permission';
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
 * @param requestedAt - When the viewer asked the workspace for this app, if their request is open.
 * @returns The route the picker dispatches.
 */
export function catalogActionRoute(app: AppManifestEntry, identity: unknown, requestedAt?: string | null): CatalogRoute {
	// Signed out: the click asks for a sign-in, whatever flags the entry carries
	const status = identity ? (app.appStatus ?? 'free') : 'auth';
	if (status === 'auth') return 'signin';
	// A RocketRide dev tool the server does not serve the org: the plan's checkout, never an add
	if (needsPlatformPlan(app, identity)) return 'checkout';
	// A paid app that does not reach a member: a request, or nothing while one is open
	if (needsAppRequest(app, identity)) return requestedAt ? 'none' : 'request';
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
