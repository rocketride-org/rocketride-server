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
// LISTING PROJECTION — package.json appManifest <-> ListingDraft
// =============================================================================

/**
 * The store listing IS the app's package.json appManifest — these pure
 * projections read the draft out of a parsed package.json object and write
 * it back in, so every host (VSCode over native files, web over the store
 * VFS) shares one round-trip contract. The caller owns the read/parse and
 * serialize/write halves. The form helpers at the end let a form that stays
 * mounted save only what it changed and pick up a file changed under it.
 */

import type { BillingPlan, ListingDraft, ListingPatch } from './types';

/** A parsed package.json object carrying an appManifest block. */
export interface PackageJsonLike {
	/** npm package name (display-name fallback). */
	name?: string;
	/** Top-level semver — the control-plane version of a deploy. */
	version?: string;
	/** The appManifest block (created empty when absent). */
	appManifest?: Record<string, unknown>;
	/** Everything else rides along untouched. */
	[key: string]: unknown;
}

/**
 * Projects the listing draft out of a parsed package.json.
 *
 * @param pkg - The parsed package.json object.
 * @returns The listing projection (mode defaults to 'free').
 */
export function projectListing(pkg: PackageJsonLike): ListingDraft {
	const m = (pkg.appManifest ?? {}) as Record<string, unknown>;
	const mode = m.mode === 'subscription' || m.mode === 'paywall' ? m.mode : 'free';
	const billing = (m.billing ?? {}) as Record<string, unknown>;
	return {
		appId: typeof m.id === 'string' ? m.id : '',
		mode,
		name: typeof m.name === 'string' ? m.name : (pkg.name ?? ''),
		description: typeof m.description === 'string' ? m.description : '',
		plans: Array.isArray(billing.plans) ? (billing.plans as BillingPlan[]) : [],
		icon: typeof m.icon === 'string' ? m.icon : '',
		readme: typeof m.readme === 'string' ? m.readme : '',
		include: Array.isArray(m.include) ? m.include.filter((p): p is string => typeof p === 'string' && p.length > 0) : [],
		// Normalized: only an explicit false disables the gate.
		typecheck: m.typecheck !== false,
	};
}

/**
 * Writes the fields a save CARRIES back into the parsed package.json's
 * appManifest — name, description, mode, billing.plans, and the packaging
 * fields (icon, readme, include, typecheck). A field absent from the patch
 * is left as it is, so each pane persists only what it owns (the STORE tab:
 * mode + plans; the PACKAGE tab: the rest) and a Store save can never write
 * a stale name over a Package save. Plan metadata rides along verbatim;
 * other billing keys are preserved. Empty values DELETE their key (an empty
 * plan list removes billing.plans and an emptied billing block entirely; ''
 * icon or readme and an empty include list drop the manifest key) so the
 * manifest never accumulates dead fields. The twin of the SDK's
 * saveAppListing, which the VS Code host uses on the same manifest.
 *
 * @param pkg - The parsed package.json object (mutated in place).
 * @param listing - The fields to persist.
 */
export function applyListing(pkg: PackageJsonLike, listing: ListingPatch): void {
	if (!pkg.appManifest) pkg.appManifest = {};
	const manifest = pkg.appManifest as Record<string, unknown>;
	if (listing.name !== undefined) manifest.name = listing.name;
	if (listing.description !== undefined) manifest.description = listing.description;
	if (listing.mode !== undefined) manifest.mode = listing.mode;
	if (listing.plans !== undefined) {
		const billing = manifest.billing as Record<string, unknown> | undefined;
		if (listing.plans.length > 0) {
			manifest.billing = { ...(billing ?? {}), plans: listing.plans };
		} else if (billing) {
			delete billing.plans;
			if (Object.keys(billing).length === 0) delete manifest.billing;
		}
	}
	if (listing.icon !== undefined) {
		if (listing.icon) manifest.icon = listing.icon;
		else delete manifest.icon;
	}
	if (listing.readme !== undefined) {
		if (listing.readme) manifest.readme = listing.readme;
		else delete manifest.readme;
	}
	if (listing.include !== undefined) {
		const entries = listing.include.map((p) => p.trim()).filter(Boolean);
		if (entries.length > 0) manifest.include = entries;
		else delete manifest.include;
	}
	if (listing.typecheck !== undefined) {
		// Only the non-default is stored: absent = strict (true).
		if (listing.typecheck) delete manifest.typecheck;
		else manifest.typecheck = false;
	}
}

// =============================================================================
// FORM DRAFTS — what a form changed, and a draft carried onto a fresh read
// =============================================================================

/** A listing field a form edits and saves (every field a patch may carry). */
export type ListingField = keyof ListingPatch;

/**
 * The compare form of one field, defaults applied, so an absent value and its
 * default (no include list and [], no typecheck flag and true) read as equal.
 *
 * @param d - The listing.
 * @param field - The field to read.
 * @returns A stable JSON string for equality comparison.
 */
function fieldValue(d: ListingDraft, field: ListingField): string {
	switch (field) {
		case 'mode':
			return JSON.stringify(d.mode ?? 'free');
		case 'plans':
			return JSON.stringify(d.plans ?? []);
		case 'include':
			return JSON.stringify(d.include ?? []);
		case 'typecheck':
			return JSON.stringify(d.typecheck !== false);
		default:
			return JSON.stringify(d[field] ?? '');
	}
}

/**
 * The fields of `fields` whose draft value differs from the value the draft
 * started from, carrying the draft's values: the patch a form saves. A field
 * the user did not touch is absent, so the writer leaves it as it is on disk,
 * even when the file changed after the form loaded it.
 *
 * @param base - The saved listing the draft started from.
 * @param draft - The form's draft.
 * @param fields - The fields the form owns.
 * @returns The changed fields only (empty when the form is clean).
 */
export function changedListingFields(base: ListingDraft, draft: ListingDraft, fields: readonly ListingField[]): ListingPatch {
	const patch: Record<string, unknown> = {};
	for (const field of fields) {
		if (fieldValue(draft, field) !== fieldValue(base, field)) patch[field] = draft[field];
	}
	return patch as ListingPatch;
}

/**
 * Carries a form's edits onto a fresh read of the listing: every field the
 * user changed (of `fields`) keeps the draft's value, and every other field
 * takes the fresh value. A clean draft therefore comes back as the fresh read
 * itself, exactly what a new load would show. A fresh read of another app (a
 * different appId), or no draft yet, is taken as it is.
 *
 * @param base - The saved listing the draft started from, or null before the first load.
 * @param draft - The form's draft, or null before the first load.
 * @param fresh - The listing just read from disk.
 * @param fields - The fields the form owns.
 * @returns The draft to show over the fresh baseline.
 */
export function rebaseListingDraft(base: ListingDraft | null, draft: ListingDraft | null, fresh: ListingDraft, fields: readonly ListingField[]): ListingDraft {
	if (!base || !draft || base.appId !== fresh.appId) return fresh;
	return { ...fresh, ...changedListingFields(base, draft, fields) };
}
