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
// PREFLIGHT — the tiered readiness checks, ONE implementation for every host
// =============================================================================

/**
 * The App Builder's readiness bar, host-agnostic. 'package' rows are the
 * complete-and-buildable bar (all green = a personal @me/@team publish
 * just works); 'store' rows are the ADDITIONAL public-submission bar the
 * STORE tab gates its Submit button on. Hosts supply only their IO
 * (fileKind over native fs or the store VFS, the dependency probe) —
 * the check semantics live here so the two hosts can never drift. The web
 * Deploy runs checkAppSource itself and refuses what it fails, so
 * Requirements never passes an app Deploy refuses, or the reverse.
 *
 * No dist/ check by design: deployment packs SOURCE and the server builds
 * the bundle itself, so a local build is never read or uploaded.
 */

import type { CompatVerdict } from './compatProbe';
import { appAssetPath, appAssetProblem, appSlugOf, readIncludeEntry } from 'rocketride';
import type { ListingDraft, PreflightCheck } from './types';

// =============================================================================
// TYPES
// =============================================================================

/** The host IO the checks run against. */
export interface PreflightIO {
	/** What stands at an APP-FOLDER-relative path; null for nothing. */
	fileKind: (rel: string) => Promise<'file' | 'dir' | null>;
	/** Whether the host's deploy pack carries an existing app file (omit = not asked). */
	packs?: (rel: string) => Promise<boolean>;
	/** Why the pack would refuse a file it holds (a .env, a credential), naming it; null when it would not (omit = not asked). */
	packRefusal?: () => Promise<string | null>;
	/** Whether a WORKSPACE-relative include entry exists (omit = skip rows). */
	includeExists?: (entry: string) => Promise<boolean>;
	/** The host's deploy packs the app folder only, so an include entry is left out. */
	skipsIncludes?: boolean;
	/** Declared runtime dependencies (package.json), platform names included
	 * (they are filtered here). Omit = skip dependency rows. */
	dependencies?: Record<string, string>;
	/** The browser-compat probe (omit = skip dependency rows). */
	probeDependency?: (name: string, range: string) => Promise<CompatVerdict>;
}

/** Names the platform provides at runtime — never probed. */
const PLATFORM_DEPENDENCIES = new Set(['react', 'react-dom', 'shell', 'rocketride']);

// =============================================================================
// CHECKS
// =============================================================================

/**
 * The icon's or readme's row: a DECLARED path the deploy would not carry is a
 * fail naming the reason (the manifest lies); undeclared is only a warn.
 */
async function assetRow(id: 'icon' | 'readme', label: string, declared: string, undeclared: string, io: PreflightIO): Promise<PreflightCheck> {
	if (!declared) return { id, state: 'warn', label, note: undeclared, tier: 'package' };
	const { rel, why } = appAssetPath(declared);
	let problem = why;
	if (rel !== undefined) {
		problem = appAssetProblem(declared, rel, await io.fileKind(rel));
		if (!problem && io.packs && !(await io.packs(rel))) problem = 'exists but the deploy leaves it out';
	}
	return problem ? { id, state: 'fail', label, note: `${declared} ${problem}.`, tier: 'package' } : { id, state: 'pass', label, note: declared, tier: 'package' };
}

/**
 * The checks on the app's own source: what a deploy needs, read from the
 * manifest and the files alone.
 *
 * @param listing - The listing projection.
 * @param io - The host IO.
 * @returns The package-tier rows; a deploy refuses an app that fails one.
 */
export async function checkAppSource(listing: ListingDraft, io: PreflightIO): Promise<PreflightCheck[]> {
	const checks: PreflightCheck[] = [];
	checks.push(/^[a-zA-Z][a-zA-Z0-9_-]*$/.test(appSlugOf(listing.appId)) ? { id: 'appid', state: 'pass', label: 'App slug', note: appSlugOf(listing.appId), tier: 'package' } : { id: 'appid', state: 'fail', label: 'App slug', note: `"${listing.appId}" is not an app slug: a letter, then letters, digits, _ or - (for example "reports")`, tier: 'package' });
	checks.push(listing.name ? { id: 'name', state: 'pass', label: 'Display name', note: listing.name, tier: 'package' } : { id: 'name', state: 'fail', label: 'Display name', note: 'appManifest.name is required.', tier: 'package' });

	checks.push(await assetRow('icon', 'Icon', listing.icon ?? '', 'No icon declared, so tiles show a generic glyph.', io));
	checks.push(await assetRow('readme', 'README', listing.readme ?? '', 'No README declared. Recommended so users know what the app does.', io));

	// Include paths are WORKSPACE-relative; an unusable or missing one fails
	// the deploy pack, so it fails here first, by name.
	const includeEntries = listing.include ?? [];
	if (includeEntries.length > 0 && io.includeExists) {
		const row = { id: 'include', label: 'Include paths', tier: 'package' } as const;
		const read = includeEntries.map((item) => ({ item, ...readIncludeEntry(item) }));
		const unusable = read.find((r) => r.problem !== null);
		const missing: string[] = [];
		if (!unusable) {
			for (const { item, entry } of read) {
				if (!(await io.includeExists(entry))) missing.push(item);
			}
		}
		if (unusable) checks.push({ ...row, state: 'fail', note: unusable.problem! });
		else if (missing.length > 0) checks.push({ ...row, state: 'fail', note: `Missing in the workspace: ${missing.join(', ')}` });
		else if (io.skipsIncludes) checks.push({ ...row, state: 'warn', note: `Deploy here packs only the app folder and leaves out ${includeEntries.join(', ')}. Deploy from VS Code or with "rocketride app deploy" to include it.` });
		else checks.push({ ...row, state: 'pass', note: `${includeEntries.length} path${includeEntries.length === 1 ? '' : 's'} resolve` });
	}

	const refused = await io.packRefusal?.();
	if (refused) checks.push({ id: 'env-files', state: 'fail', label: 'Secret files', note: refused, tier: 'package' });
	return checks;
}

/**
 * Runs the tiered readiness checks.
 *
 * @param listing - The listing projection (null = no manifest at all).
 * @param io - The host IO.
 * @returns The check rows, package tier first.
 */
export async function runListingPreflight(listing: ListingDraft | null, io: PreflightIO): Promise<PreflightCheck[]> {
	if (!listing) {
		return [{ id: 'manifest', state: 'fail', label: 'App manifest', note: 'No package.json appManifest found for this app.', tier: 'package' }];
	}

	// ── package tier — the personal-publish bar ──────────────────────────
	const checks = await checkAppSource(listing, io);

	// The typecheck waiver is always VISIBLE, never silent — a deploy that
	// skips verification should read as a choice.
	if (listing.typecheck === false) {
		checks.push({ id: 'typecheck', state: 'warn', label: 'Strict type checking', note: 'Off, so the server builds without verifying types.', tier: 'package' });
	}

	// Dependency compat — the hard deploy gate for Node-only packages (a
	// typed Node dep typechecks fine and dies at import time; the probe is
	// what catches it, in BOTH hosts).
	if (io.dependencies && io.probeDependency) {
		const declared = Object.entries(io.dependencies).filter(([name]) => !PLATFORM_DEPENDENCIES.has(name));
		for (const [name, range] of declared) {
			try {
				const verdict = await io.probeDependency(name, range);
				if (verdict.verdict === 'incompatible') {
					checks.push({ id: `dep:${name}`, state: 'fail', label: `Dependency ${name}`, note: verdict.reasons.join(' '), tier: 'package' });
				} else if (verdict.verdict === 'degraded') {
					checks.push({ id: `dep:${name}`, state: 'warn', label: `Dependency ${name}`, note: verdict.reasons.join(' '), tier: 'package' });
				} else {
					checks.push({ id: `dep:${name}`, state: 'pass', label: `Dependency ${name}`, note: range || 'latest', tier: 'package' });
				}
			} catch (err) {
				checks.push({ id: `dep:${name}`, state: 'warn', label: `Dependency ${name}`, note: `Probe unavailable: ${err instanceof Error ? err.message : String(err)}`, tier: 'package' });
			}
		}
	}

	// ── store tier — the additional public-submission bar ────────────────
	checks.push(listing.description ? { id: 'desc', state: 'pass', label: 'Description', tier: 'store' } : { id: 'desc', state: 'fail', label: 'Description', note: 'A store listing needs a description.', tier: 'store' });
	if (listing.mode !== 'free') {
		checks.push(listing.plans.length > 0 ? { id: 'pricing', state: 'pass', label: 'Pricing plans', note: `${listing.plans.length} plan${listing.plans.length === 1 ? '' : 's'}`, tier: 'store' } : { id: 'pricing', state: 'fail', label: 'Pricing plans', note: `Mode "${listing.mode}" needs at least one plan.`, tier: 'store' });
	}

	return checks;
}
