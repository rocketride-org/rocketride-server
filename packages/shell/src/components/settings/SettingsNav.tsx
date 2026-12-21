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
// after the last group (each app's own settings) sit under "App settings".
// The shared SidebarMenu is not used here: it draws app sidebars elsewhere.
// =============================================================================

import React from 'react';
import { ChevronRight } from 'lucide-react';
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

/**
 * The Settings nav: group labels, then their rows.
 *
 * @param props - See {@link ISettingsNavProps}.
 * @returns The list.
 */
export const SettingsNav: React.FC<ISettingsNavProps> = ({ menu, activeId, onSelect }) => {
	// Plain sections after the last group are the apps' own settings
	const lastGroup = menu.entries.reduce((last, entry, i) => (entry.children ? i : last), -1);
	const out: React.ReactNode[] = [];
	let appLabelShown = false;

	menu.entries.forEach((entry, i) => {
		// A group: its label, then each member
		if (entry.children) {
			out.push(
				<React.Fragment key={entry.id}>
					<p className="rr-set-nav-group">{entry.label}</p>
					{entry.children.map((child) => (
						<NavRow key={child.id} entry={child} on={child.id === activeId} onSelect={onSelect} />
					))}
				</React.Fragment>,
			);
			return;
		}
		// A plain section: the apps' label once, before the first after the last group
		if (i > lastGroup && !appLabelShown) {
			appLabelShown = true;
			out.push(
				<p key="label:apps" className="rr-set-nav-group">
					App settings
				</p>,
			);
		} else if (i > 0 && menu.entries[i - 1].children) {
			out.push(<div key={`gap:${entry.id}`} className="rr-set-nav-gap" />);
		}
		out.push(<NavRow key={entry.id} entry={entry} on={entry.id === activeId} onSelect={onSelect} />);
	});

	return <>{out}</>;
};
