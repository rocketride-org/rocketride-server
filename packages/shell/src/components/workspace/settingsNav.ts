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
// SETTINGS NAV — the settings page's nav menu, built from its sections
// =============================================================================
//
// Pure, so the page's ordering and grouping rules are testable without
// rendering the page. Entries sharing a group.id fold as children under one
// expandable parent (SidebarMenu's one-level accordion); everything else is a
// flat entry. Top-level position follows the declared `order` (default 100; a
// group sits at its lowest member's order), ties ALPHABETICAL by label — the
// product rule is Account, Agent Connections, Integrations, Connections,
// then every other category A→Z. A rich section's count, severity and icon
// ride onto its entry; a group's header totals its members' counts (shown
// while the group is closed) and takes the error severity when any member has
// it. The Desktop look draws the same menu its own way (deskNavOf).
// =============================================================================

import type { ReactNode } from 'react';
import type { ViewMenu, ViewMenuEntry } from '../../types/viewMenu';

// =============================================================================
// TYPES
// =============================================================================

/** What the nav needs of one section, schema or rich. */
export interface ISettingsNavSection {
	/** Stable nav id. */
	id: string;
	/** Nav label. */
	title: string;
	/** Nav grouping: members fold under one expandable parent. */
	group?: { id: string; label: string };
	/** Top-level position (default 100; lower = higher). */
	order?: number;
	/** Count badge (rich sections only). */
	count?: number;
	/** 'error' draws the count in the error colour. */
	severity?: 'error';
	/** Leading icon. */
	icon?: ReactNode;
}

// =============================================================================
// BUILDER
// =============================================================================

/**
 * Builds the settings page's nav menu from its sections, in the given order
 * (schema sections first, then rich ones; ties sort by label).
 *
 * @param sections - Every section the nav lists.
 * @returns The ordered, group-folded menu.
 */
export function buildSettingsNav(sections: readonly ISettingsNavSection[]): ViewMenu {
	const ranked: Array<{ entry: ViewMenuEntry; order: number }> = [];
	const groupParents = new Map<string, { entry: ViewMenuEntry; order: number }>();

	for (const section of sections) {
		// Step 1: the entry, with only the badge and icon fields the section declared
		const order = section.order ?? 100;
		const entry: ViewMenuEntry = { id: section.id, label: section.title };
		if (section.count !== undefined) entry.count = section.count;
		if (section.severity !== undefined) entry.severity = section.severity;
		if (section.icon !== undefined) entry.icon = section.icon;

		// Step 2: an ungrouped section is a flat top-level entry
		if (!section.group) {
			ranked.push({ entry, order });
			continue;
		}

		// Step 3: a grouped one joins (or founds) its group's parent, which sits at its lowest member's order
		let parent = groupParents.get(section.group.id);
		if (!parent) {
			parent = { entry: { id: `group:${section.group.id}`, label: section.group.label, children: [] }, order };
			groupParents.set(section.group.id, parent);
			ranked.push(parent);
		}
		parent.order = Math.min(parent.order, order);
		parent.entry.children!.push(entry);

		// Step 4: the parent totals its members' counts and inherits their error severity
		if (entry.count !== undefined) parent.entry.count = (parent.entry.count ?? 0) + entry.count;
		if (entry.severity === 'error') parent.entry.severity = 'error';
	}

	// Step 5: by order, ties alphabetical (a stable sort keeps declaration order within one label)
	ranked.sort((a, b) => a.order - b.order || a.entry.label.localeCompare(b.entry.label));
	return { entries: ranked.map((r) => r.entry) };
}

// =============================================================================
// THE DESKTOP LOOK'S NAV
// =============================================================================

/** One thing the Desktop look's nav draws, top to bottom. */
export type DeskNavItem = { kind: 'label'; label: string } | { kind: 'row'; entry: ViewMenuEntry } | { kind: 'fold'; id: string; label: string; entries: ViewMenuEntry[] };

/** The group whose rows after its first fold under "Apps & agents" (Agent Connections: Connections, then one row per app). */
const FOLD_GROUP = 'group:agent-connections';

/** Settings' own groups; every other entry is an app's, under "App settings". */
const SETTINGS_GROUPS = new Set(['group:account', 'group:workspace', FOLD_GROUP]);

/**
 * Lays out the Desktop look's nav: each of Settings' own groups is a label
 * over its rows, with Agent Connections' rows after its first folded under
 * "Apps & agents". Everything else is the apps' own, under one "App
 * settings" label: their plain sections first, so none reads as part of a
 * fold above it, then each app's group folded under its name.
 *
 * @param menu - The nav menu (buildSettingsNav).
 * @returns What to draw, in order.
 */
export function deskNavOf(menu: ViewMenu): DeskNavItem[] {
	const out: DeskNavItem[] = [];
	const apps = menu.entries.filter((entry) => !SETTINGS_GROUPS.has(entry.id));
	for (const group of menu.entries.filter((entry) => SETTINGS_GROUPS.has(entry.id))) {
		const rows = group.children ?? [];
		const folded = group.id === FOLD_GROUP ? rows.slice(1) : [];
		out.push({ kind: 'label', label: group.label });
		for (const entry of rows.slice(0, rows.length - folded.length)) out.push({ kind: 'row', entry });
		if (folded.length) out.push({ kind: 'fold', id: 'apps', label: 'Apps & agents', entries: folded });
	}
	if (apps.length) out.push({ kind: 'label', label: 'App settings' });
	for (const entry of apps) if (!entry.children) out.push({ kind: 'row', entry });
	for (const entry of apps) if (entry.children) out.push({ kind: 'fold', id: entry.id, label: entry.label, entries: entry.children });
	return out;
}
