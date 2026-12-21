// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PARTS: the signed-in Catalog page's body
// =============================================================================
//
// The switch (All, Apps, Agents) and the search field, then Made here, Start
// here, the plain list and the fold of what is already on the Desktop; while
// there is a query, its results in their place. Which entry goes where is
// decided by catalogParts (pure); this draws it with raw elements on the
// picker's palette, as the detail panel does. The search runs in the browser
// over the entries held: the query is never sent.

import React, { useId, useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';
import { checkoutAppOf } from 'shell';
import type { AppManifestEntry } from 'shell';
import { AppListRow } from './AppListRow';
import { catalogActionRoute } from './catalogAction';
import { priceWords } from './catalogPrice';
import { catalogParts, searchResults, START_HERE_MAX, type PartsEntry, type Shelf } from './catalogParts';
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

/** The search field's class, so the browser's own clear button is hidden (the field draws its own). */
const SEARCH_CLASS = 'rr-catalog-search';

/** Hides the browser's own clear button on the search field. */
const SEARCH_STYLE = `.${SEARCH_CLASS}::-webkit-search-cancel-button{-webkit-appearance:none;display:none}`;

/** Visually hidden, still read by assistive technology. */
const SR_ONLY: React.CSSProperties = { position: 'absolute', width: 1, height: 1, padding: 0, margin: -1, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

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
	/** The search as typed; empty shows the parts. */
	query: string;
	/** Called with the search as typed. */
	onQueryChange: (query: string) => void;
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
 * Whether an entry's row shows its price: a paid app the viewer would
 * subscribe to (its own subscription, not a dev tool locked by the plan) or
 * ask the workspace for. The row's button then opens the listing, where the
 * choice is made. Read with no open request, so a member's row never reads
 * "Requested".
 *
 * @param app - The catalog entry.
 * @param identity - The signed-in viewer.
 * @returns True when the row's button is the price.
 */
export function showsPrice(app: AppManifestEntry, identity: unknown): boolean {
	const route = catalogActionRoute(app, identity);
	return route === 'request' || (route === 'checkout' && checkoutAppOf(app).id === app.id);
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

/**
 * The line a screen reader hears as the results change.
 *
 * @param count - How many entries match.
 * @returns "1 result", "<N> results" or "Nothing matches".
 */
export function resultsLine(count: number): string {
	if (count === 0) return 'Nothing matches';
	return count === 1 ? '1 result' : `${count} results`;
}

// =============================================================================
// PIECES
// =============================================================================

/** A part: its heading and the line under it, if any, then its entries. */
const Part: React.FC<{ t: ICatalogPalette; title?: string; line?: string; children: React.ReactNode }> = ({ t, title, line, children }) => (
	<div style={{ margin: '0 0 32px' }}>
		{title && (
			<div style={{ margin: '0 0 12px' }}>
				<h2 style={{ margin: 0, fontSize: 16, fontWeight: 700, color: t.textPri }}>{title}</h2>
				{line && <p style={{ margin: '2px 0 0', fontSize: 13, color: t.textSec }}>{line}</p>}
			</div>
		)}
		{children}
	</div>
);

/** The list rows (AppListRow) in the bordered box the store's list draws. */
const RowBox: React.FC<{
	t: ICatalogPalette;
	entries: readonly AppManifestEntry[];
	onOpen: (app: AppManifestEntry) => void;
	labelOf: (app: AppManifestEntry) => string;
	onCta: (app: AppManifestEntry) => void;
}> = ({ t, entries, onOpen, labelOf, onCta }) => (
	<div style={{ border: `1px solid ${t.border}`, borderRadius: 12, overflow: 'hidden', backgroundColor: t.bgSurface }}>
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
			onClick={() => onOpen(app)}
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
			<button
				type="button"
				aria-label={`Show details for ${app.name}`}
				onClick={(e) => { e.stopPropagation(); onOpen(app); }}
				style={{
					display: 'block', margin: '10px 0 0', padding: 0, maxWidth: '100%', border: 'none', background: 'none', cursor: 'pointer',
					fontFamily: t.font, fontSize: 14, fontWeight: 600, color: t.textPri, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
				}}
			>
				{app.name}
			</button>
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

/** Start here's tiles: up to four columns, one row that scrolls sideways when narrow. */
const TileGrid: React.FC<{
	t: ICatalogPalette;
	isMobile: boolean;
	entries: readonly AppManifestEntry[];
	labelOf: (app: AppManifestEntry) => string;
	onOpen: (app: AppManifestEntry) => void;
	onCta: (app: AppManifestEntry) => void;
}> = ({ t, isMobile, entries, labelOf, onOpen, onCta }) => (
	<div
		style={isMobile
			? { display: 'grid', gridAutoFlow: 'column', gridAutoColumns: '140px', gap: 12, overflowX: 'auto' }
			: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 16 }}
	>
		{entries.map((app) => (
			<StartTile key={app.id} t={t} app={app} label={labelOf(app)} onOpen={onOpen} onCta={onCta} />
		))}
	</div>
);

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The signed-in Catalog page's body: the switch, then Made here, Start here,
 * the plain list and the fold of what is already on the Desktop.
 *
 * @param props - {@link ICatalogPartsProps}.
 */
export const CatalogParts: React.FC<ICatalogPartsProps> = ({ t, entries, identity, isMobile, shelf, onShelfChange, kept, ownDeveloperId, workspaceName, onOpen, getCtaLabel, onCta, query, onQueryChange }) => {
	const baseId = useId();
	const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
	const searchRef = useRef<HTMLInputElement | null>(null);
	// The field's own outline is off, so its box shows keyboard focus instead
	const [searchFocused, setSearchFocused] = useState(false);
	const [ownedOpen, setOwnedOpen] = useState(false);

	const parts = useMemo(
		() => catalogParts(entries as readonly PartsEntry[], { shelf, identity, kept, ownDeveloperId }),
		[entries, shelf, identity, kept, ownDeveloperId],
	);

	const searching = query.trim() !== '';
	const results = useMemo(() => (searching ? searchResults(entries as readonly PartsEntry[], query, kept) : null), [entries, query, searching, kept]);
	const resultCount = results ? results.desk.length + results.cat.length : 0;

	// Clear search keeps the focus in the field
	const clearSearch = () => {
		onQueryChange('');
		searchRef.current?.focus();
	};

	// A paid row's button is its price and opens the listing; any other is the picker's action
	const labelOf = (app: AppManifestEntry) => (showsPrice(app, identity) ? (priceWords(app) ?? 'Paid') : partsLabel(getCtaLabel(app)));
	const ctaOf = (app: AppManifestEntry) => (showsPrice(app, identity) ? onOpen(app) : onCta(app));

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

				{/* The search field: on the right, or under the switch when narrow */}
				<div
					style={{
						display: 'flex', alignItems: 'center',
						width: isMobile ? '100%' : 280, margin: isMobile ? '12px 0 0' : '0 0 0 auto',
						border: `1px solid ${searchFocused ? t.accent : t.border}`, borderRadius: 8, backgroundColor: t.bgSurface,
					}}
				>
					<style>{SEARCH_STYLE}</style>
					<label style={{ display: 'flex', alignItems: 'center', flex: 1, minWidth: 0, padding: '0 0 0 10px', cursor: 'text' }}>
						<Search size={16} aria-hidden="true" color={t.textMuted} style={{ flexShrink: 0 }} />
						<input
							ref={searchRef}
							className={SEARCH_CLASS}
							type="search"
							autoComplete="off"
							spellCheck={false}
							placeholder="Search apps and agents"
							aria-label="Search the Catalog: apps and agents"
							value={query}
							onChange={(e) => onQueryChange(e.target.value)}
							onFocus={() => setSearchFocused(true)}
							onBlur={() => setSearchFocused(false)}
							onKeyDown={(e) => { if (e.key === 'Escape' && query !== '') { e.preventDefault(); onQueryChange(''); } }}
							style={{
								flex: 1, minWidth: 0, margin: '0 0 0 8px', padding: '8px 0', border: 'none', outline: 'none',
								background: 'transparent', fontFamily: t.font, fontSize: 13, color: t.textPri,
							}}
						/>
					</label>
					{query !== '' && (
						<button
							type="button"
							aria-label="Clear search"
							onClick={clearSearch}
							style={{ display: 'flex', alignItems: 'center', padding: '6px 8px', border: 'none', background: 'none', cursor: 'pointer', color: t.textMuted }}
						>
							<X size={14} aria-hidden="true" />
						</button>
					)}
				</div>
			</div>

			{/* What the results are, for a screen reader */}
			<p aria-live="polite" style={SR_ONLY}>{searching ? resultsLine(resultCount) : ''}</p>

			{/* A search covers every shelf, so its results are not named by the selected tab */}
			<div role="tabpanel" id={panelId} {...(searching ? { 'aria-label': 'Search results' } : { 'aria-labelledby': tabId(shelf) })}>
				{results ? (
					resultCount > 0 ? (
						<>
							{results.desk.length > 0 && (
								<Part t={t} title="On your Desktop">
									<RowBox t={t} entries={results.desk} onOpen={onOpen} labelOf={labelOf} onCta={ctaOf} />
								</Part>
							)}
							{results.cat.length > 0 && (
								<Part t={t} title="In the Catalog">
									<RowBox t={t} entries={results.cat} onOpen={onOpen} labelOf={labelOf} onCta={ctaOf} />
								</Part>
							)}
						</>
					) : (
						// Nothing found: say so, and offer a start
						<div style={{ margin: '0 0 32px' }}>
							<p style={{ margin: 0, fontSize: 16, fontWeight: 700, color: t.textPri }}>Nothing matches {'\u201c'}{query.trim()}{'\u201d'}.</p>
							<p style={{ margin: '4px 0 0', fontSize: 13, color: t.textSec }}>Try another word, or start with one of these.</p>
							<button
								type="button"
								onClick={clearSearch}
								style={{ margin: '12px 0 20px', padding: '5px 14px', borderRadius: 4, cursor: 'pointer', fontFamily: t.font, fontSize: 12, fontWeight: 600, border: `1px solid ${t.borderStrong}`, backgroundColor: 'transparent', color: t.textPri }}
							>
								Clear search
							</button>
							<TileGrid
								t={t}
								isMobile={isMobile}
								entries={parts.start.length > 0 ? parts.start : parts.rest.slice(0, START_HERE_MAX)}
								labelOf={labelOf}
								onOpen={onOpen}
								onCta={ctaOf}
							/>
						</div>
					)
				) : (
					<>
					{/* Made here: what the workspace (for an admin) or the viewer published */}
					{parts.made.length > 0 && (
						<Part t={t} title="Made here" line={workspaceName}>
							<RowBox t={t} entries={parts.made} onOpen={onOpen} labelOf={labelOf} onCta={ctaOf} />
						</Part>
					)}

					{/* Start here: a few free apps, ready to use */}
					{parts.start.length > 0 && (
						<Part t={t} title="Start here" line="Ready to use. Nothing to connect.">
							<TileGrid t={t} isMobile={isMobile} entries={parts.start} labelOf={labelOf} onOpen={onOpen} onCta={ctaOf} />
						</Part>
					)}

					{/* The plain list, A to Z as the catalog sends it */}
					{parts.rest.length > 0 && (
						<Part t={t}>
							<RowBox t={t} entries={parts.rest} onOpen={onOpen} labelOf={labelOf} onCta={ctaOf} />
						</Part>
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
							{/* Always there, so the Show button's aria-controls names an element */}
							<div id={ownedId} hidden={!ownedOpen} style={{ margin: '12px 0 0' }}>
								{ownedOpen && <RowBox t={t} entries={parts.owned} onOpen={onOpen} labelOf={labelOf} onCta={ctaOf} />}
							</div>
						</div>
					)}
					</>
				)}
			</div>
		</section>
	);
};
