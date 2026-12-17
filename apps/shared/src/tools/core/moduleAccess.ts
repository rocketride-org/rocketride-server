// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MODULE ACCESS — whether the org's plan lets a listed module be used
// =============================================================================
//
// A dev tool the organization's plan does not include stays in the sidebar's
// module list, in its place, and is not shown as usable: its panel says so
// in place of the tool's own sidebar, and its bundle is never loaded. Which
// dev tools a plan includes is the server's answer (the plan's `pipelines`
// feature, app access plan Part 1), still being defined; it plugs in here,
// and every host asks this one function.
// =============================================================================

/**
 * Whether the organization's plan lets this catalog module be used.
 *
 * Today it answers true for every module: the server's answer for a dev tool
 * the plan does not include is not defined yet. When it is, it is read here
 * (from the connected account) and every host's module panel follows it.
 *
 * @param _appId - The catalog module's app id, as the module list holds it.
 * @returns True while the module is usable.
 */
export function isModuleUsableOnPlan(_appId: string): boolean {
	return true;
}
