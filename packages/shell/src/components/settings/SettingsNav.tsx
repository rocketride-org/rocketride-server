// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS NAV: the section list of the Settings page
// =============================================================================
//
// Settings' own nav, drawn from the buildSettingsNav tree: Settings' own
// groups (account, workspace, connections) are each a small uppercase label
// over its rows (always open). Everything else is the apps' own and sits
// under one "App settings" label: their plain sections (General, ...), then
// each app's group folded under its name. Agent Connections' rows after
// Connections fold under "Apps & agents".
// The shared SidebarMenu is not used here: it draws app sidebars elsewhere.
// =============================================================================

import React, { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { ViewMenu, ViewMenuEntry } from '../../types/viewMenu';
import { settingsNavIcon } from './settingsIcons';

/** Props for {@link SettingsNav}. */
export interface ISettingsNavProps {
	/** The nav tree (buildSettingsNav). */
	menu: ViewMenu;
	/** The open section's id ('' while searching). */
	activeId: string;
	/** Opens a section. */
	onSelect: (id: string) => void;
}

/**
 * One section row.
 *
 * @param props - The entry, whether it is open, and the select handler.
 * @returns The row.
 */
const NavRow: React.FC<{ entry: ViewMenuEntry; on: boolean; onSelect: (id: string) => void }> = ({ entry, on, onSelect }) => (
	<button type="button" className={`rr-set-nav-row${on ? ' is-on' : ''}`} aria-current={on ? 'page' : undefined} onClick={() => onSelect(entry.id)}>
		<span className="rr-set-nav-ic" aria-hidden="true">
			{settingsNavIcon(entry.id, entry.icon)}
		</span>
		<span className="rr-set-nav-label">{entry.label}</span>
		{entry.count ? <span className={`rr-set-nav-count${entry.severity === 'error' ? ' is-error' : ''}`}>{entry.count}</span> : null}
		<ChevronRight className="rr-set-nav-go" size={14} aria-hidden="true" />
	</button>
);

/** The group whose rows after its first fold under "Apps & agents" (Agent Connections: Connections, then one row per app). */
const FOLD_GROUP = 'group:agent-connections';

/** Settings' own groups; every other entry is an app's, under "App settings". */
const SETTINGS_GROUPS = new Set(['group:account', 'group:workspace', FOLD_GROUP]);

/** Past this many apps the fold starts closed (open when one of them is showing). */
const FOLD_AT = 8;

/** Past this many apps a find box filters them in place. */
const FIND_AT = 10;

/**
 * Folding rows under a heading ("Apps & agents", an app's group): closed past
 * {@link FOLD_AT} unless one is showing; closed, its heading keeps the sum of
 * their counts; past {@link FIND_AT}, a box finds a row by name.
 *
 * @param props - The fold's id and heading, the rows, the open section and the select handler.
 * @returns The fold.
 */
const NavFold: React.FC<{ id: string; label: string; entries: ViewMenuEntry[]; activeId: string; onSelect: (id: string) => void }> = ({ id, label, entries, activeId, onSelect }) => {
	const [chosen, setChosen] = useState<boolean | null>(null);
	const [find, setFind] = useState('');
	const open = chosen ?? (entries.length <= FOLD_AT || entries.some((e) => e.id === activeId));
	const total = entries.reduce((sum, e) => sum + (e.count ?? 0), 0);
	const q = entries.length > FIND_AT ? find.trim().toLowerCase() : '';
	const shown = q ? entries.filter((e) => e.label.toLowerCase().includes(q)) : entries;
	const listId = `rr-set-fold-${id}`;
	return (
		<>
			<button type="button" className="rr-set-nav-fold" aria-expanded={open} aria-controls={listId} onClick={() => setChosen(!open)}>
				<ChevronDown size={14} aria-hidden="true" />
				<span>{label}</span>
				{total > 0 && <span className="rr-set-nav-count is-error">{total}</span>}
			</button>
			<div id={listId} hidden={!open}>
				{entries.length > FIND_AT && <input className="rr-set-nav-find" type="search" autoComplete="off" placeholder="Find an app" aria-label="Find an app" value={find} onChange={(e) => setFind(e.target.value)} />}
				{shown.map((child) => (
					<NavRow key={child.id} entry={child} on={child.id === activeId} onSelect={onSelect} />
				))}
				{q && !shown.length && <p className="rr-set-nav-none">No app matches.</p>}
			</div>
		</>
	);
};

/**
 * The Settings nav: group labels, then their rows.
 *
 * @param props - See {@link ISettingsNavProps}.
 * @returns The list.
 */
export const SettingsNav: React.FC<ISettingsNavProps> = ({ menu, activeId, onSelect }) => {
	const own = menu.entries.filter((entry) => SETTINGS_GROUPS.has(entry.id));
	const apps = menu.entries.filter((entry) => !SETTINGS_GROUPS.has(entry.id));
	// The apps' plain sections come first, so none reads as part of a fold above it
	const appRows = apps.filter((entry) => !entry.children);
	const appGroups = apps.filter((entry) => entry.children);
	const row = (entry: ViewMenuEntry) => <NavRow key={entry.id} entry={entry} on={entry.id === activeId} onSelect={onSelect} />;

	return (
		<>
			{/* Settings' own groups: a label, then each member */}
			{own.map((entry) => {
				const rows = entry.children ?? [];
				const folded = entry.id === FOLD_GROUP ? rows.slice(1) : [];
				return (
					<React.Fragment key={entry.id}>
						<p className="rr-set-nav-group">{entry.label}</p>
						{rows.slice(0, rows.length - folded.length).map(row)}
						{folded.length > 0 && <NavFold id="apps" label="Apps & agents" entries={folded} activeId={activeId} onSelect={onSelect} />}
					</React.Fragment>
				);
			})}
			{/* The apps' own settings, under one label */}
			{apps.length > 0 && <p className="rr-set-nav-group">App settings</p>}
			{appRows.map(row)}
			{appGroups.map((entry) => (
				<NavFold key={entry.id} id={entry.id} label={entry.label} entries={entry.children ?? []} activeId={activeId} onSelect={onSelect} />
			))}
		</>
	);
};
