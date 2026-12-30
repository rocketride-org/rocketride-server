// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MODULE ACCESS — whether the server serves a listed module to this org
// =============================================================================
//
// A dev tool stays in the sidebar's module list, in its place, whether or not
// the organization may use it. When the server does not serve it, it is not
// shown as usable: its panel says so in place of the tool's own sidebar, and
// its bundle is never loaded. The catalog picker asks the same question before
// it offers to add one. Every surface asks this one function.
// =============================================================================

import { awaitsSubscription, holdsPlatformPlan, isPlatformAppId } from 'shell';
import type { PlatformPlan } from 'shell';

/**
 * The manifest category that frees one of RocketRide's own dev tools from the
 * platform plan (the server's `app_rows.CATEGORY_FREE_ON_EVERY_PLAN`). Matched
 * exactly, case included; another publisher's tag changes nothing. Meant for
 * free-mode tools: the server still gates a subscription-mode one.
 */
export const FREE_ON_EVERY_PLAN = 'freeOnEveryPlan';

/** The fields of an app entry the lock reads: a sign-in reply's app (`AppManifestEntry`) has them all. */
export interface ModuleAccessEntry {
	/** The app's id; its first part is its publisher's developer id. */
	id: string;
	/** The app's monetization model. */
	mode?: string;
	/** This account's relationship to the app, as the server stated it. */
	appStatus?: string;
}

/**
 * The account facts the lock reads, as the sign-in reply (`ConnectResult`)
 * carries them. Every field is optional: a server that sells no plans sends
 * no `platformPlan`, and an org that publishes nothing has no developer id.
 */
export interface ModuleAccessAccount {
	/** The org's platform plan; absent on a server that sells no plans. */
	platformPlan?: PlatformPlan | null;
	/** The caller's org: its developer id names the apps it publishes, and the caller's permissions in it say whether they may choose its plan. */
	organization?: { developerId?: string | null; permissions?: readonly string[] } | null;
	/** The apps the sign-in reply carries, each with the status the server serves it under. */
	apps?: readonly ModuleAccessEntry[] | null;
}

/** The module asked about. */
export interface ModuleAccessTarget {
	/** The module's app id. */
	id: string;
	/** True when the module is a dev tool (manifest category `devTool`, or a tool pinned from the Modules list). */
	devTool: boolean;
	/** The module's manifest categories, when the caller has them: the exact tag `freeOnEveryPlan` frees a RocketRide dev tool from the plan when the server has not stated its status. */
	categories?: readonly string[];
}

/**
 * Whether the server serves a listed module to the caller's organization.
 *
 * It follows the server's serving rule (`app_rows.needs_subscription`): one
 * of RocketRide's own developer tools (a dev tool published under RocketRide's
 * developer id) is served only to an org that holds a RocketRide platform
 * plan, except to the publisher itself, which is always served its own tools.
 * Every other module is usable: one that is not a dev tool, another
 * publisher's module (it follows its own terms), a built-in, and any module on
 * a server that sells no plans (open source: `platformPlan` is absent and
 * nothing is locked).
 *
 * The server's own answer comes first: when the sign-in reply lists the app,
 * its `appStatus` is the status the server serves it under (computed with the
 * plan and the publisher exemption), and it decides. Otherwise the rule is
 * read from the reply's plan and the org's developer id. The catalog and the
 * app list are not asked: they list a public dev tool as free whether or not
 * the org holds a plan. A RocketRide dev tool whose categories carry the exact
 * tag `freeOnEveryPlan` (Playground) needs no plan, as on the server; the tag
 * is read only here, never over a status the server stated.
 *
 * @param module - The module's id, whether it is a dev tool, and its categories when known.
 * @param account - The sign-in reply (or its mirror); null or undefined when there is none.
 * @returns True when the module may be used.
 */
export function isModuleUsableOnPlan(module: ModuleAccessTarget, account: ModuleAccessAccount | null | undefined): boolean {
	// A server that sells no plans locks nothing; only RocketRide's own dev tools need its plan
	const plan = account?.platformPlan;
	if (!plan || !module.devTool || !isPlatformAppId(module.id)) return true;

	// The server's own answer, when the sign-in reply lists the app: its status, read by the shell's serving rule
	const served = account?.apps?.find((app) => app.id === module.id);
	if (served?.appStatus) return !awaitsSubscription({ id: module.id, mode: served.mode, appStatus: served.appStatus, categories: ['devTool'] });

	// A RocketRide dev tool tagged free on every plan needs no plan (exact tag, as the server reads it)
	if (module.categories?.includes(FREE_ON_EVERY_PLAN)) return true;

	// The publisher is always served its own tools (nobody subscribes to their own app)
	const developerId = account?.organization?.developerId;
	if (developerId && module.id.startsWith(`${developerId}.`)) return true;

	// Any other org: served while it holds the plan
	return holdsPlatformPlan(plan);
}

/**
 * Whether the caller may choose their organization's plan: an admin of it. A
 * module that needs a plan offers the plan only to them; anyone else is told
 * to ask an admin.
 *
 * @param account - The sign-in reply (or its mirror); null or undefined when there is none.
 * @returns True for an organization admin.
 */
export function mayChoosePlan(account: ModuleAccessAccount | null | undefined): boolean {
	return account?.organization?.permissions?.includes('org.admin') ?? false;
}
