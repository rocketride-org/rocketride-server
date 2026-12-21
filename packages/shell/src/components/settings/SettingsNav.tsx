// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS NAV: the section list of the Settings page
// =============================================================================
//
// Settings' own nav, drawn from the buildSettingsNav tree: each group is a
// small uppercase label over its rows (always open), and the plain sections
// (General and each app's own settings, after the account, workspace and
// connection groups) sit under one "App settings" label. Agent Connections'
// rows after Connections fold under "Apps & agents".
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
const FOLD_GROUP = 'agent-connections';

/** Past this many apps the fold starts closed (open when one of them is showing). */
const FOLD_AT = 8;

/** Past this many apps a find box filters them in place. */
const FIND_AT = 10;

/**
 * The folding "Apps & agents" rows: closed past {@link FOLD_AT} unless one is
 * showing; closed, its heading keeps the sum of their counts; past
 * {@link FIND_AT}, a box finds an app by name.
 *
 * @param props - The rows, the open section and the select handler.
 * @returns The fold.
 */
const NavFold: React.FC<{ entries: ViewMenuEntry[]; activeId: string; onSelect: (id: string) => void }> = ({ entries, activeId, onSelect }) => {
	const [chosen, setChosen] = useState<boolean | null>(null);
	const [find, setFind] = useState('');
	const open = chosen ?? (entries.length <= FOLD_AT || entries.some((e) => e.id === activeId));
	const total = entries.reduce((sum, e) => sum + (e.count ?? 0), 0);
	const q = entries.length > FIND_AT ? find.trim().toLowerCase() : '';
	const shown = q ? entries.filter((e) => e.label.toLowerCase().includes(q)) : entries;
	const listId = `rr-set-fold-${FOLD_GROUP}`;
	return (
		<>
			<button type="button" className="rr-set-nav-fold" aria-expanded={open} aria-controls={listId} onClick={() => setChosen(!open)}>
				<ChevronDown size={14} aria-hidden="true" />
				<span>Apps &amp; agents</span>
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
	const out: React.ReactNode[] = [];
	let afterGroup = false;
	let appLabelShown = false;

	menu.entries.forEach((entry) => {
		// A group: its label, then each member
		if (entry.children) {
			afterGroup = true;
			out.push(
				<React.Fragment key={entry.id}>
					<p className="rr-set-nav-group">{entry.label}</p>
					{(entry.id === FOLD_GROUP ? entry.children.slice(0, 1) : entry.children).map((child) => (
						<NavRow key={child.id} entry={child} on={child.id === activeId} onSelect={onSelect} />
					))}
					{entry.id === FOLD_GROUP && entry.children.length > 1 && <NavFold entries={entry.children.slice(1)} activeId={activeId} onSelect={onSelect} />}
				</React.Fragment>,
			);
			return;
		}
		// A plain section (the apps' own settings): one label before the first after a group
		if (afterGroup && !appLabelShown) {
			appLabelShown = true;
			out.push(
				<p key="label:apps" className="rr-set-nav-group">
					App settings
				</p>,
			);
		}
		out.push(<NavRow key={entry.id} entry={entry} on={entry.id === activeId} onSelect={onSelect} />);
	});

	return <>{out}</>;
};
