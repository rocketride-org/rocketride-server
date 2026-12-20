// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PARTS: the signed-in Catalog page's body
// =============================================================================
//
// The switch (All, Apps, Agents), Made here, Start here, the plain list and
// the fold of what is already on the Desktop. Which entry goes where is
// decided by catalogParts (pure); this draws it with raw elements on the
// picker's palette, as the detail panel does.

import React, { useCallback, useId, useMemo, useRef, useState } from 'react';
import type { AppManifestEntry } from 'shell';
import { AppListRow } from './AppListRow';
import { catalogParts, type PartsEntry, type Shelf } from './catalogParts';
import { iconOf, type ICatalogPalette } from './palette';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The switch's shelves, in order, with their words. */
const SHELVES: { key: Shelf; label: string }[] = [
	{ key: 'all', label: 'All' },
	{ key: 'apps', label: 'Apps' },
	{ key: 'agents', label: 'Agents' },
];

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link CatalogParts}. */
export interface ICatalogPartsProps {
	/** The colours to draw with. */
	t: ICatalogPalette;
	/** The catalog entries shown, in catalog order. */
	entries: readonly AppManifestEntry[];
	/** The signed-in viewer (the sign-in reply). */
	identity: unknown;
	/** True on a narrow screen. */
	isMobile: boolean;
	/** The shelf the switch shows. */
	shelf: Shelf;
	/** Called with the shelf chosen on the switch. */
	onShelfChange: (shelf: Shelf) => void;
	/** Ids added on this visit, which stay where they were pressed. */
	kept: ReadonlySet<string>;
	/** The viewer's workspace's developer id, for Made here. */
	ownDeveloperId?: string;
	/** The viewer's workspace's name, the line under Made here. */
	workspaceName?: string;
	/** Opens an entry's detail. */
	onOpen: (app: AppManifestEntry) => void;
	/** The picker's label for an entry's action. */
	getCtaLabel: (app: AppManifestEntry) => string;
	/** The picker's action for an entry (it records an add in `kept`). */
	onCta: (app: AppManifestEntry) => void;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The action's word on this page: the store's "Get App" and "Get Agent" read "Add".
 *
 * @param label - The label the picker gives.
 * @returns The label shown.
 */
export function partsLabel(label: string): string {
	return label === 'Get App' || label === 'Get Agent' ? 'Add' : label;
}

/**
 * The line shown when there is nothing to add on the shelf.
 *
 * @param shelf - The shelf the switch shows.
 * @param anyOwned - Whether something on the shelf is already on the Desktop.
 * @returns The line.
 */
export function nothingToAddLine(shelf: Shelf, anyOwned: boolean): string {
	const on = shelf === 'apps' ? ' on Apps' : shelf === 'agents' ? ' on Agents' : '';
	if (anyOwned) return `Everything${on} is already on your Desktop.`;
	return `Nothing${on} to add right now.`;
}

// =============================================================================
// PIECES
// =============================================================================

/** A part's heading and the line under it. */
const PartHeading: React.FC<{ t: ICatalogPalette; title: string; line?: string }> = ({ t, title, line }) => (
	<div style={{ margin: '0 0 12px' }}>
		<h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: t.textPri }}>{title}</h2>
		{line && <p style={{ margin: '2px 0 0', fontSize: 13, color: t.textSec }}>{line}</p>}
	</div>
);

/** The list rows (AppListRow) in the bordered box the store's list draws. */
const RowBox: React.FC<{
	t: ICatalogPalette;
	id?: string;
	entries: readonly AppManifestEntry[];
	onOpen: (app: AppManifestEntry) => void;
	labelOf: (app: AppManifestEntry) => string;
	onCta: (app: AppManifestEntry) => void;
}> = ({ t, id, entries, onOpen, labelOf, onCta }) => (
	<div id={id} style={{ border: `1px solid ${t.border}`, borderRadius: 12, overflow: 'hidden', backgroundColor: t.bgSurface }}>
		{entries.map((app) => (
			<AppListRow key={app.id} app={app} t={t} onClick={onOpen} ctaLabel={labelOf(app)} onCta={onCta} />
		))}
	</div>
);

/** One Start here tile: the icon, the name and a small action button. */
const StartTile: React.FC<{
	t: ICatalogPalette;
	app: AppManifestEntry;
	label: string;
	onOpen: (app: AppManifestEntry) => void;
	onCta: (app: AppManifestEntry) => void;
}> = ({ t, app, label, onOpen, onCta }) => {
	const [hover, setHover] = useState(false);
	const icon = iconOf(t, app);
	const isOpen = label === 'Open';
	return (
		<div
			role="button"
			tabIndex={0}
			aria-label={`Show details for ${app.name}`}
			onClick={() => onOpen(app)}
			onKeyDown={(e) => { if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); onOpen(app); } }}
			onMouseEnter={() => setHover(true)}
			onMouseLeave={() => setHover(false)}
			style={{
				display: 'flex', flexDirection: 'column', alignItems: 'center', textAlign: 'center',
				padding: '16px 12px', borderRadius: 12, cursor: 'pointer', minWidth: 0,
				border: `1px solid ${t.border}`,
				backgroundColor: hover ? t.bgSurfaceHover : t.bgSurface,
				transition: 'background-color 0.1s ease',
			}}
		>
			<div style={{
				width: 64, height: 64, borderRadius: 12, overflow: 'hidden', flexShrink: 0,
				display: 'flex', alignItems: 'center', justifyContent: 'center',
				border: `1px solid ${t.border}`, backgroundColor: t.bg,
				color: t.accent, fontSize: 26, fontWeight: 800,
			}}>
				{icon ? <img src={icon} alt="" style={{ width: 64, height: 64, objectFit: 'cover' }} /> : app.name[0]}
			</div>
			<div style={{ margin: '10px 0 0', maxWidth: '100%', fontSize: 14, fontWeight: 600, color: t.textPri, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
				{app.name}
			</div>
			<button
				type="button"
				onClick={(e) => { e.stopPropagation(); onCta(app); }}
				style={{
					margin: '10px 0 0', padding: '5px 18px', borderRadius: 4, cursor: 'pointer',
					fontFamily: t.font, fontSize: 12, fontWeight: 600,
					border: `1px solid ${t.accent}`,
					backgroundColor: isOpen ? t.accent : 'transparent',
					color: isOpen ? t.accentText : t.accent,
				}}
			>
				{label}
			</button>
		</div>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The signed-in Catalog page's body: the switch, then Made here, Start here,
 * the plain list and the fold of what is already on the Desktop.
 *
 * @param props - {@link ICatalogPartsProps}.
 */
export const CatalogParts: React.FC<ICatalogPartsProps> = ({ t, entries, identity, isMobile, shelf, onShelfChange, kept, ownDeveloperId, workspaceName, onOpen, getCtaLabel, onCta }) => {
	const baseId = useId();
	const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
	const [ownedOpen, setOwnedOpen] = useState(false);

	const parts = useMemo(
		() => catalogParts(entries as readonly PartsEntry[], { shelf, identity, kept, ownDeveloperId }),
		[entries, shelf, identity, kept, ownDeveloperId],
	);

	const labelOf = useCallback((app: AppManifestEntry) => partsLabel(getCtaLabel(app)), [getCtaLabel]);

	// Left and Right move along the switch, as a tab list does
	const onSwitchKey = (e: React.KeyboardEvent) => {
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
		e.preventDefault();
		const at = SHELVES.findIndex((s) => s.key === shelf);
		const next = (at + (e.key === 'ArrowRight' ? 1 : SHELVES.length - 1)) % SHELVES.length;
		onShelfChange(SHELVES[next].key);
		tabRefs.current[next]?.focus();
	};

	const tabId = (key: Shelf) => `${baseId}-tab-${key}`;
	const panelId = `${baseId}-panel`;
	const ownedId = `${baseId}-owned`;
	const nothingToAdd = parts.start.length === 0 && parts.rest.length === 0;

	return (
		<section style={{ marginTop: 8, fontFamily: t.font }}>
			{/* The switch */}
			<div style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', margin: '0 0 24px' }}>
				<div role="tablist" aria-label="Show" onKeyDown={onSwitchKey} style={{ display: 'flex' }}>
					{SHELVES.map((s, i) => {
						const selected = s.key === shelf;
						return (
							<button
								key={s.key}
								ref={(el) => { tabRefs.current[i] = el; }}
								type="button"
								role="tab"
								id={tabId(s.key)}
								aria-selected={selected}
								aria-controls={panelId}
								tabIndex={selected ? 0 : -1}
								onClick={() => onShelfChange(s.key)}
								style={{
									margin: i === 0 ? 0 : '0 0 0 4px', padding: '6px 14px', borderRadius: 999, cursor: 'pointer',
									fontFamily: t.font, fontSize: 13, fontWeight: 600, whiteSpace: 'nowrap',
									border: `1px solid ${selected ? t.borderStrong : 'transparent'}`,
									backgroundColor: selected ? t.bgSurface : 'transparent',
									color: selected ? t.textPri : t.textSec,
								}}
							>
								{s.label}
							</button>
						);
					})}
				</div>
			</div>

			<div role="tabpanel" id={panelId} aria-labelledby={tabId(shelf)}>
				{/* Made here: what the workspace (for an admin) or the viewer published */}
				{parts.made.length > 0 && (
					<div style={{ margin: '0 0 32px' }}>
						<PartHeading t={t} title="Made here" line={workspaceName} />
						<RowBox t={t} entries={parts.made} onOpen={onOpen} labelOf={labelOf} onCta={onCta} />
					</div>
				)}

				{/* Start here: a few free apps, ready to use */}
				{parts.start.length > 0 && (
					<div style={{ margin: '0 0 32px' }}>
						<PartHeading t={t} title="Start here" line="Ready to use. Nothing to connect." />
						<div
							style={isMobile
								? { display: 'grid', gridAutoFlow: 'column', gridAutoColumns: '140px', gap: 12, overflowX: 'auto' }
								: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 16 }}
						>
							{parts.start.map((app) => (
								<StartTile key={app.id} t={t} app={app} label={labelOf(app)} onOpen={onOpen} onCta={onCta} />
							))}
						</div>
					</div>
				)}

				{/* The plain list, A to Z as the catalog sends it */}
				{parts.rest.length > 0 && (
					<div style={{ margin: '0 0 32px' }}>
						<RowBox t={t} entries={parts.rest} onOpen={onOpen} labelOf={labelOf} onCta={onCta} />
					</div>
				)}

				{nothingToAdd && (
					<p style={{ margin: '0 0 32px', padding: '24px 0', fontSize: 14, color: t.textMuted, textAlign: 'center' }}>
						{nothingToAddLine(shelf, parts.owned.length > 0)}
					</p>
				)}

				{/* Already on the Desktop, folded */}
				{parts.owned.length > 0 && (
					<div style={{ margin: '0 0 32px' }}>
						<p style={{ margin: 0, fontSize: 13, color: t.textSec }}>
							{parts.owned.length} already on your Desktop.{' '}
							<button
								type="button"
								aria-expanded={ownedOpen}
								aria-controls={ownedId}
								onClick={() => setOwnedOpen((o) => !o)}
								style={{ padding: 0, border: 'none', background: 'none', cursor: 'pointer', fontFamily: t.font, fontSize: 13, fontWeight: 600, color: t.accent }}
							>
								{ownedOpen ? 'Hide' : 'Show'}
							</button>
						</p>
						{ownedOpen && (
							<div style={{ margin: '12px 0 0' }}>
								<RowBox t={t} id={ownedId} entries={parts.owned} onOpen={onOpen} labelOf={labelOf} onCta={onCta} />
							</div>
						)}
					</div>
				)}
			</div>
		</section>
	);
};
