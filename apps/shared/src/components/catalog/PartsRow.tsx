// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PARTS ROW: one Catalog entry, drawn as a Desktop tile lying on its side
// =============================================================================
//
// No box and no divider: the tile's icon, the name, one line of description,
// then whose it is (the viewer's or their workspace's) and at most one status, and one quiet button on the right
// (Add, Open, the price or Requested). Pressing anywhere else on the row
// opens the listing.

import React, { useState } from 'react';
import { Check } from 'lucide-react';
import type { AppManifestEntry } from 'shell';
import { CatalogTileIcon } from './CatalogTileIcon';

/** What a row's button is. */
export type RowAction = 'add' | 'open' | 'price' | 'requested' | 'share' | 'other';

/** A row's status line: plain words, or words with a dot that open the listing to act on them. */
export interface IRowStatus {
	/** The words. */
	words: string;
	/** True when pressing the words leads to something to do. */
	act?: boolean;
}

/** Props for {@link PartsRow}. */
export interface IPartsRowProps {
	/** The entry. */
	app: AppManifestEntry;
	/** The icon's image, if any. */
	icon?: string;
	/** The icon's tone. */
	tone: 'ink' | 'paper';
	/** Whether the entry is an agent. */
	agent: boolean;
	/** "You" or "Your workspace" (`makerWords`), else empty. */
	maker: string;
	/** The one status, if any. */
	status?: IRowStatus | null;
	/** The button's words. */
	label: string;
	/** What the button is. */
	action: RowAction;
	/** The button's accessible name. */
	actionName: string;
	/** True right after the entry was added here (the button pops once). */
	justAdded?: boolean;
	/** Its place on the page, for the entrance's stagger. */
	index: number;
	/** Opens the listing. */
	onOpen: (app: AppManifestEntry) => void;
	/** The button's action: given the button, and whether the keyboard pressed it. */
	onAct: (app: AppManifestEntry, el: HTMLElement, byKey: boolean) => void;
}

/** The most rows the entrance staggers; later ones rise with the last. */
const STAGGER_MAX = 6;

/**
 * One entry as a row.
 *
 * @param props - {@link IPartsRowProps}.
 */
export const PartsRow: React.FC<IPartsRowProps> = ({ app, icon, tone, agent, maker, status, label, action, actionName, justAdded, index, onOpen, onAct }) => {
	// The keyboard ring is on the whole row while its name has focus
	const [nameFocus, setNameFocus] = useState(false);
	// A press on the row (not its button) presses the icon in
	const [pressing, setPressing] = useState(false);
	const stop = () => setPressing(false);

	const cls = ['rr-dk-ct-row', 'rr-dk-ct-rise', nameFocus ? 'is-kbd' : '', pressing ? 'is-press' : ''].filter(Boolean).join(' ');
	const actCls = ['rr-dk-ct-act', action === 'requested' ? 'is-asked' : '', justAdded && action === 'open' ? 'is-new' : ''].filter(Boolean).join(' ');

	return (
		<article
			className={cls}
			style={{ animationDelay: `${Math.min(index, STAGGER_MAX) * 16}ms` }}
			onClick={() => onOpen(app)}
			onMouseDown={(e) => { if (!(e.target as Element).closest('.rr-dk-ct-act, .rr-dk-ct-st')) setPressing(true); }}
			onMouseUp={stop}
			onMouseLeave={stop}
		>
			<CatalogTileIcon src={icon} size={56} tone={tone} agent={agent} />
			<div className="rr-dk-ct-rt">
				<h3>
					<button
						type="button"
						className="rr-dk-ct-name"
						onFocus={() => setNameFocus(true)}
						onBlur={() => setNameFocus(false)}
						onClick={(e) => { e.stopPropagation(); onOpen(app); }}
					>
						{app.name}
					</button>
				</h3>
				<p className="rr-dk-ct-desc">{app.description}</p>
				{(maker || status) && (
					<div className="rr-dk-ct-meta">
						{maker && <span className="rr-dk-ct-maker">{maker}</span>}
						{maker && status && <span className="rr-dk-ct-dot" aria-hidden="true">·</span>}
						{status && (status.act ? (
							<button type="button" className="rr-dk-ct-st is-act" aria-label={`${app.name}: ${status.words}`} onClick={(e) => { e.stopPropagation(); onOpen(app); }}>
								<span>{status.words}</span>
							</button>
						) : (
							<span className="rr-dk-ct-st">{status.words}</span>
						))}
					</div>
				)}
			</div>
			<div className="rr-dk-ct-ra">
				<button type="button" className={actCls} aria-label={actionName} aria-haspopup={action === 'share' ? 'menu' : undefined} onClick={(e) => { e.stopPropagation(); onAct(app, e.currentTarget, e.detail === 0); }}>
					{action === 'requested' && <Check size={14} aria-hidden="true" />}
					{label}
				</button>
			</div>
		</article>
	);
};
