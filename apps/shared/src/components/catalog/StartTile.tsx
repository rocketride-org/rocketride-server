// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// START TILE: one Start here entry, drawn as a Desktop tile
// =============================================================================
//
// The 64px icon with the name under it (pressing it opens the listing), and
// a small "+ Add" under that; once added it reads Open.

import React from 'react';
import { Plus } from 'lucide-react';
import type { AppManifestEntry } from 'shell';
import { CatalogTileIcon } from './CatalogTileIcon';

/** Props for {@link StartTile}. */
export interface IStartTileProps {
	/** The entry. */
	app: AppManifestEntry;
	/** The icon's image, if any. */
	icon?: string;
	/** The icon's tone. */
	tone: 'ink' | 'paper';
	/** Whether the entry is an agent. */
	agent: boolean;
	/** The button's words: "Add", "Open" or another action. */
	label: string;
	/** The button's accessible name. */
	actionName: string;
	/** True right after the entry was added here (Open pops once). */
	justAdded?: boolean;
	/** Its place on the page, for the entrance's stagger. */
	index: number;
	/** Opens the listing. */
	onOpen: (app: AppManifestEntry) => void;
	/** The button's action. */
	onAct: (app: AppManifestEntry, el: HTMLElement, byKey: boolean) => void;
}

/**
 * One Start here tile.
 *
 * @param props - {@link IStartTileProps}.
 */
export const StartTile: React.FC<IStartTileProps> = ({ app, icon, tone, agent, label, actionName, justAdded, index, onOpen, onAct }) => {
	const open = label === 'Open';
	const actCls = ['rr-dk-ct-tact', open ? 'is-on' : '', open && justAdded ? 'is-new' : ''].filter(Boolean).join(' ');
	return (
		<li className="rr-dk-ct-tile rr-dk-ct-rise" style={{ animationDelay: `${Math.min(index, 6) * 16}ms` }}>
			<button type="button" className="rr-dk-ct-tmain" aria-label={`${app.name}: ${app.description ?? ''}`} title={app.description} onClick={() => onOpen(app)}>
				<CatalogTileIcon src={icon} size={64} tone={tone} agent={agent} />
				<span className="rr-dk-ct-tname">{app.name}</span>
			</button>
			<button type="button" className={actCls} aria-label={actionName} onClick={(e) => onAct(app, e.currentTarget, e.detail === 0)}>
				{label === 'Add' && <Plus size={14} aria-hidden="true" />}
				{label}
			</button>
		</li>
	);
};
