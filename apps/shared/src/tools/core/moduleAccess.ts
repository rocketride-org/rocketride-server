// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MODULE ACCESS — whether the org's plan lets a listed module be used
// =============================================================================
//
// A dev tool stays in the sidebar's module list, in its place, whether or not
// the organization holds a platform plan. Without one it is not shown as
// usable: its panel says so in place of the tool's own sidebar, and its bundle
// is never loaded. Every host asks this one function.
// =============================================================================

import { holdsPlatformPlan } from 'shell';
import type { PlatformPlan } from 'shell';

/**
 * Whether the organization may use a module listed in the sidebar.
 *
 * RocketRide's developer tools (its own apps whose manifest carries the
 * category `devTool`) are included with every RocketRide plan, so one is not
 * usable only when the server sells plans (the sign-in reply carries `platformPlan`) and
 * the org does not hold one (its status is not active, trialing or past_due).
 * Every other module is usable: one that is not a dev tool, another
 * publisher's module (it follows its own terms), a built-in, any
 * module on a server that sells no plans (open source: `platformPlan` is
 * absent and nothing is locked), and a dev tool while the org holds its plan.
 *
 * The decision is read from the sign-in reply's plan, not from the app list:
 * the app list cannot tell a locked dev tool, since a public dev tool is
 * listed there as free or is left out.
 *
 * @param isPlatformDevTool - True when the module is one of RocketRide's own dev tools; false for a built-in or another publisher's module.
 * @param plan - The sign-in reply's `platformPlan`; undefined or null when the server sells no plans.
 * @returns True when the module may be used.
 */
export function isModuleUsableOnPlan(isPlatformDevTool: boolean, plan: PlatformPlan | undefined | null): boolean {
	if (!isPlatformDevTool || !plan) return true;
	return holdsPlatformPlan(plan);
}
