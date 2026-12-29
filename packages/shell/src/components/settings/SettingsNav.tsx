// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS NAV: the section list of the Settings page
// =============================================================================
//
// The Desktop look's nav: draws what deskNavOf lays out (small uppercase
// labels, rows, and folds that close past a few apps).
// The shared SidebarMenu is not used here: it draws app sidebars elsewhere.
// =============================================================================

import React, { useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { ViewMenu, ViewMenuEntry } from '../../types/viewMenu';
import { deskNavOf } from '../workspace/settingsNav';
import { settingsNavIcon } from './settingsIcons';
import { InputField } from '../input-field/InputField';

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
	// Raw button: SidebarMenu has no grouped list with a find box and fold; the row takes SidebarMenu's tokens (settingsStyles)
	<button type="button" className={`rr-set-nav-row${on ? ' is-on' : ''}`} aria-current={on ? 'page' : undefined} onClick={() => onSelect(entry.id)}>
		<span className="rr-set-nav-ic" aria-hidden="true">
			{settingsNavIcon(entry.id, entry.icon)}
		</span>
		<span className="rr-set-nav-label">{entry.label}</span>
		{entry.count ? <span className={`rr-set-nav-count${entry.severity === 'error' ? ' is-error' : ''}`}>{entry.count}</span> : null}
		<ChevronRight className="rr-set-nav-go" size={14} aria-hidden="true" />
	</button>
);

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
			{/* Raw button: Disclosure's summary is plain text and cannot carry the closed fold's count badge */}
			<button type="button" className="rr-set-nav-fold" aria-expanded={open} aria-controls={listId} onClick={() => setChosen(!open)}>
				<ChevronDown size={14} aria-hidden="true" />
				<span>{label}</span>
				{total > 0 && <span className="rr-set-nav-count is-error">{total}</span>}
			</button>
			<div id={listId} hidden={!open}>
				{entries.length > FIND_AT && <InputField type="search" autoComplete="off" placeholder="Find an app" aria-label="Find an app" value={find} onChange={(e) => setFind(e.target.value)} style={{ display: 'block', width: 'calc(100% - 8px)', margin: '4px 4px 6px' }} />}
				{shown.map((child) => (
					<NavRow key={child.id} entry={child} on={child.id === activeId} onSelect={onSelect} />
				))}
				{q && !shown.length && <p className="rr-set-nav-none">No app matches.</p>}
			</div>
		</>
	);
};

/**
 * The Desktop look's Settings nav.
 *
 * @param props - See {@link ISettingsNavProps}.
 * @returns The list.
 */
export const SettingsNav: React.FC<ISettingsNavProps> = ({ menu, activeId, onSelect }) => (
	<>
		{deskNavOf(menu).map((item) =>
			item.kind === 'label' ? (
				<p key={`label:${item.label}`} className="rr-set-nav-group">
					{item.label}
				</p>
			) : item.kind === 'row' ? (
				<NavRow key={item.entry.id} entry={item.entry} on={item.entry.id === activeId} onSelect={onSelect} />
			) : (
				<NavFold key={`fold:${item.id}`} id={item.id} label={item.label} entries={item.entries} activeId={activeId} onSelect={onSelect} />
			)
		)}
	</>
);
