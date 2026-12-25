// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PARTS: the signed-in Catalog page's body
// =============================================================================
//
// The title and its line, the switch (All, Apps, Agents) and the search
// field, then Made here, Start here, the plain list and the fold of what is
// already on the Desktop; while there is a query, its results in their place.
// Which entry goes where is decided by catalogParts (pure); this draws it on
// the Desktop's look (catalogStyles). The search runs in the browser over the
// entries held: the query is never sent.

import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';
import { checkoutAppOf, shareTargets } from 'shell';
import type { AppManifestEntry } from 'shell';
import { isAgentEntry } from './agentEntry';
import { catalogActionRoute } from './catalogAction';
import { CatalogIntro, INTRO } from './CatalogIntro';
import { priceWords } from './catalogPrice';
import { catalogParts, firstGroupName, livesWords, makerWords, planWords, searchResults, START_HERE_MAX, type PartsEntry, type Shelf } from './catalogParts';
import { useCatalogStyles } from './catalogStyles';
import { iconOf, type ICatalogPalette } from './palette';
import { PartsRow, type IRowStatus, type RowAction } from './PartsRow';
import { canShareEntry, ShareWithMenu } from './ShareWithMenu';
import { StartTile } from './StartTile';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The switch's shelves, in order, with their words. */
const SHELVES: { key: Shelf; label: string }[] = [
	{ key: 'all', label: 'All' },
	{ key: 'apps', label: 'Apps' },
	{ key: 'agents', label: 'Agents' },
];

/** Made here shows this many rows until "All N" is pressed. */
export const MADE_HERE_FIRST = 3;

/** Start here's line. */
const START_LINE = 'Ready to use. Nothing to connect.';

/** How long the opening rise is kept on, in ms (the last row's delay plus its run). */
const ENTER_MS = 600;

/** Visually hidden, still read by assistive technology. */
const SR_ONLY: React.CSSProperties = { position: 'absolute', width: 1, height: 1, padding: 0, margin: -1, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link CatalogParts}. */
export interface ICatalogPartsProps {
	/** The colours to draw with (the face only; the page draws on the theme). */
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
	/** The viewer's workspace's name, the line beside Made here. */
	workspaceName?: string;
	/** Opens an entry's listing. */
	onOpen: (app: AppManifestEntry) => void;
	/** The picker's label for an entry's action. */
	getCtaLabel: (app: AppManifestEntry) => string;
	/** The picker's action for an entry (it records an add in `kept`). */
	onCta: (app: AppManifestEntry) => void;
	/** The search as typed; empty shows the parts. */
	query: string;
	/** Called with the search as typed. */
	onQueryChange: (query: string) => void;
	/** Whether the viewer has an open request for an entry. */
	isRequested?: (app: AppManifestEntry) => boolean;
	/** The entry just added here, whose Open pops once. */
	justAddedId?: string | null;
	/** Whether the line under the title is closed. */
	introClosed?: boolean;
	/** Closes or reopens the line under the title. */
	onIntroClosedChange?: (closed: boolean) => void;
	/** Whether Made here shows all its rows. */
	madeHereOpen?: boolean;
	/** Shows all of Made here, or only its first rows. */
	onMadeHereOpenChange?: (open: boolean) => void;
	/** Says one short line to the person (the host's toast). */
	onSay?: (text: string) => void;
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
 * choice is made.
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

/** What {@link rowButtonOf} reads. */
export interface IRowButtonContext {
	/** The signed-in viewer. */
	identity: unknown;
	/** The name of the first Desktop group, where an add lands. */
	group: string;
	/** Whether the viewer has an open request for an entry. */
	isRequested?: (app: AppManifestEntry) => boolean;
	/** The picker's label for an entry's action. */
	getCtaLabel: (app: AppManifestEntry) => string;
	/** Opens an entry's listing. */
	onOpen: (app: AppManifestEntry) => void;
	/** The picker's action for an entry. */
	onCta: (app: AppManifestEntry) => void;
	/** Opens the share list for an entry, under its button; set on Made here rows only. */
	onShareWith?: (app: AppManifestEntry, el: HTMLElement, byKey: boolean) => void;
}

/**
 * The button an entry's row or tile carries: Share with... (a Made here row
 * the person can share), Requested (an open request), the price (a paid app
 * to subscribe to or ask for; it opens the listing), else the picker's own
 * action.
 *
 * @param app - The catalog entry.
 * @param c - The viewer and the picker's actions.
 * @returns The words, the kind, the accessible name and what a press does.
 */
export function rowButtonOf(app: AppManifestEntry, c: IRowButtonContext): { label: string; action: RowAction; name: string; act: (a: AppManifestEntry, el: HTMLElement, byKey: boolean) => void } {
	if (c.onShareWith && canShareEntry(app, c.identity)) return { label: 'Share with...', action: 'share', name: `Share ${app.name} with`, act: c.onShareWith };
	if (c.isRequested?.(app)) return { label: 'Requested', action: 'requested', name: `${app.name}, requested. See the request`, act: c.onOpen };
	if (showsPrice(app, c.identity)) {
		const price = priceWords(app) ?? 'Paid';
		return { label: price, action: 'price', name: `${app.name}, ${price}. See the plan`, act: c.onOpen };
	}
	const label = partsLabel(c.getCtaLabel(app));
	if (label === 'Open') return { label, action: 'open', name: `Open ${app.name}`, act: c.onCta };
	if (label === 'Add') return { label, action: 'add', name: `Add ${app.name} to ${c.group} on your Desktop`, act: c.onCta };
	return { label, action: 'other', name: `${app.name}: ${label}`, act: c.onCta };
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The signed-in Catalog page's body: the title, the switch, then Made here,
 * Start here, the plain list and the fold of what is already on the Desktop.
 *
 * @param props - {@link ICatalogPartsProps}.
 */
export const CatalogParts: React.FC<ICatalogPartsProps> = (props) => {
	const { t, entries, identity, shelf, onShelfChange, kept, ownDeveloperId, workspaceName, onOpen, getCtaLabel, onCta, query, onQueryChange } = props;
	const { isRequested, justAddedId, introClosed = false, onIntroClosedChange, madeHereOpen = false, onMadeHereOpenChange, onSay } = props;
	useCatalogStyles();
	const baseId = useId();
	const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);
	const searchRef = useRef<HTMLInputElement | null>(null);
	// The field's own outline is off, so its box shows focus instead
	const [searchFocused, setSearchFocused] = useState(false);
	const [ownedOpen, setOwnedOpen] = useState(false);
	// The share list a Made here row's "Share with..." opened, under its button
	const [sharing, setSharing] = useState<{ app: AppManifestEntry; el: HTMLElement; byKey: boolean } | null>(null);
	const onShareWith = (app: AppManifestEntry, el: HTMLElement, byKey: boolean): void =>
		setSharing((now) => (now && now.el === el ? null : { app, el, byKey }));
	// The opening rise plays once, when the page opens; a later change repaints in place
	const [entering, setEntering] = useState(true);
	useEffect(() => {
		const id = window.setTimeout(() => setEntering(false), ENTER_MS);
		return () => window.clearTimeout(id);
	}, []);

	const parts = useMemo(
		() => catalogParts(entries as readonly PartsEntry[], { shelf, identity, kept, ownDeveloperId }),
		[entries, shelf, identity, kept, ownDeveloperId],
	);

	const searching = query.trim() !== '';
	const results = useMemo(() => (searching ? searchResults(entries as readonly PartsEntry[], query, kept) : null), [entries, query, searching, kept]);
	const resultCount = results ? results.desk.length + results.cat.length : 0;
	const group = firstGroupName(identity);
	const madeIds = useMemo(() => new Set(parts.made.map((e) => e.id)), [parts.made]);
	// Someone who can share with a team reads that in the line under the title
	const canShareAny = useMemo(() => shareTargets(identity as Parameters<typeof shareTargets>[0]).length > 0, [identity]);

	// Clear search keeps the focus in the field
	const clearSearch = () => {
		onQueryChange('');
		searchRef.current?.focus();
	};

	const buttonOf = (app: AppManifestEntry, made = false) => rowButtonOf(app, { identity, group, isRequested, getCtaLabel, onOpen, onCta, onShareWith: made ? onShareWith : undefined });

	/** The row's one status: the plan words, else where a Made here entry lives. */
	const statusOf = (app: AppManifestEntry, made: boolean): IRowStatus | null => {
		const plan = isRequested?.(app) ? null : planWords(app as PartsEntry);
		if (plan) return { words: plan, act: true };
		if (made) {
			const lives = livesWords(app as PartsEntry, identity);
			if (lives) return { words: lives };
		}
		return null;
	};

	const toneOf = (app: AppManifestEntry): 'ink' | 'paper' => (madeIds.has(app.id) || (app as PartsEntry).rung === 'personal' ? 'ink' : 'paper');

	const rowsOf = (list: readonly AppManifestEntry[], from: number, id?: string, made = false) => (
		<div className="rr-dk-ct-rows" id={id}>
			{list.map((app, i) => {
				const b = buttonOf(app, made);
				return (
					<PartsRow
						key={app.id}
						app={app}
						icon={iconOf(t, app)}
						tone={toneOf(app)}
						agent={isAgentEntry(app)}
						maker={makerWords(app as PartsEntry)}
						status={statusOf(app, made)}
						label={b.label}
						action={b.action}
						actionName={b.name}
						justAdded={justAddedId === app.id}
						index={from + i}
						onOpen={onOpen}
						onAct={b.act}
					/>
				);
			})}
		</div>
	);

	const tilesOf = (list: readonly AppManifestEntry[], from: number) => (
		<ul className="rr-dk-ct-tiles">
			{list.map((app, i) => {
				const b = buttonOf(app);
				return (
					<StartTile
						key={app.id}
						app={app}
						icon={iconOf(t, app)}
						tone={toneOf(app)}
						agent={isAgentEntry(app)}
						label={b.label}
						actionName={b.name}
						justAdded={justAddedId === app.id}
						index={from + i}
						onOpen={onOpen}
						onAct={b.act}
					/>
				);
			})}
		</ul>
	);

	const part = (key: string, title: string | null, sub: string | null, body: React.ReactNode, side?: React.ReactNode) => (
		<section className="rr-dk-ct-part" key={key}>
			{title && (
				<header className="rr-dk-ct-gh">
					<h2>{title}</h2>
					{sub && <span className="rr-dk-ct-gsub">{sub}</span>}
					{side}
				</header>
			)}
			{body}
		</section>
	);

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
	const madeId = `${baseId}-made`;
	const nothingToAdd = parts.start.length === 0 && parts.rest.length === 0;

	// The body: the search's results, or the parts
	let body: React.ReactNode;
	if (results) {
		if (resultCount > 0) {
			body = (
				<>
					{results.desk.length > 0 && part('desk', 'On your Desktop', null, rowsOf(results.desk, 0))}
					{results.cat.length > 0 && part('found', 'In the Catalog', null, rowsOf(results.cat, results.desk.length))}
				</>
			);
		} else {
			// Nothing found: say so, and offer a start
			const pick = parts.start.length > 0 ? parts.start : parts.rest.slice(0, START_HERE_MAX);
			body = (
				<>
					<div className="rr-dk-ct-empty">
						<p className="rr-dk-ct-empty-t" data-rr-private="">Nothing matches {'\u201c'}{query.trim()}{'\u201d'}.</p>
						<p>Try another word, or start with one of these.</p>
						<button type="button" className="rr-dk-ct-btn" onClick={clearSearch}>Clear search</button>
					</div>
					{pick.length > 0 && part('start', 'Start here', START_LINE, tilesOf(pick, 0))}
				</>
			);
		}
	} else {
		let n = 0;
		const pieces: React.ReactNode[] = [];
		// Made here: the first three, then "All N" at the end of the heading opens the rest in place
		if (parts.made.length > 0) {
			const folds = parts.made.length > MADE_HERE_FIRST;
			const shown = folds && !madeHereOpen ? parts.made.slice(0, MADE_HERE_FIRST) : parts.made;
			const side = folds ? (
				<button type="button" className="rr-dk-ct-link is-ink rr-dk-ct-more" aria-expanded={madeHereOpen} aria-controls={madeId} onClick={() => onMadeHereOpenChange?.(!madeHereOpen)}>
					{madeHereOpen ? 'Show fewer' : `All ${parts.made.length}`}
				</button>
			) : null;
			pieces.push(part('made', 'Made here', workspaceName ?? null, rowsOf(shown, n, madeId, true), side));
			n += shown.length;
		}
		// Start here: a few free apps, ready to use, as Desktop tiles
		if (parts.start.length > 0) {
			pieces.push(part('start', 'Start here', START_LINE, tilesOf(parts.start, n)));
			n += parts.start.length;
		}
		// The plain list, A to Z, with no heading
		if (parts.rest.length > 0) {
			pieces.push(part('rest', null, null, rowsOf(parts.rest, n)));
			n += parts.rest.length;
		}
		if (nothingToAdd) {
			pieces.push(
				<div className="rr-dk-ct-empty is-quiet" key="none">
					<p>{nothingToAddLine(shelf, parts.owned.length > 0)}</p>
				</div>,
			);
		}
		// Already on the Desktop, folded under one line
		if (parts.owned.length > 0) {
			pieces.push(
				<section className="rr-dk-ct-owned" key="owned">
					<p className="rr-dk-ct-owned-line">
						<span>{parts.owned.length} already on your Desktop.</span>
						<button type="button" className="rr-dk-ct-link is-ink" aria-expanded={ownedOpen} aria-controls={ownedId} onClick={() => setOwnedOpen((o) => !o)}>
							{ownedOpen ? 'Hide' : 'Show'}
						</button>
					</p>
					{/* Always there, so the Show button's aria-controls names an element */}
					<div id={ownedId} hidden={!ownedOpen}>
						{ownedOpen && rowsOf(parts.owned, 0)}
					</div>
				</section>,
			);
		}
		body = pieces;
	}

	return (
		<section className={`rr-dk-ct${entering ? ' is-enter' : ''}`} style={{ fontFamily: t.font }}>
			<CatalogIntro
				closed={introClosed}
				canShare={canShareAny}
				onClosedChange={(closed) => onIntroClosedChange?.(closed)}
				onHidden={() => {
					searchRef.current?.focus({ preventScroll: true });
					onSay?.(INTRO.hidden);
				}}
			/>

			{/* The switch on the left, the page's own search on the right (above the switch on a phone) */}
			<div className="rr-dk-ct-bar rr-dk-ct-rise">
				<div role="tablist" aria-label="Show" className="rr-dk-ct-seg" onKeyDown={onSwitchKey}>
					{SHELVES.map((s, i) => {
						const selected = s.key === shelf;
						return (
							<button
								key={s.key}
								ref={(el) => { tabRefs.current[i] = el; }}
								type="button"
								role="tab"
								id={tabId(s.key)}
								className={selected ? 'is-on' : undefined}
								aria-selected={selected}
								aria-controls={panelId}
								tabIndex={selected ? 0 : -1}
								onClick={() => onShelfChange(s.key)}
							>
								{s.label}
							</button>
						);
					})}
				</div>

				<label className={`rr-dk-ct-search${searchFocused ? ' is-focus' : ''}`}>
					<Search size={16} aria-hidden="true" />
					<input
						ref={searchRef}
						type="search"
						autoComplete="off"
						spellCheck={false}
						placeholder="Search apps and agents"
						aria-label="Search the Catalog: apps and agents"
						value={query}
						onChange={(e) => onQueryChange(e.target.value)}
						onFocus={() => setSearchFocused(true)}
						onBlur={() => setSearchFocused(false)}
						onKeyDown={(e) => { if (e.key === 'Escape' && query !== '') { e.preventDefault(); e.stopPropagation(); onQueryChange(''); } }}
					/>
					{query !== '' && (
						<button type="button" className="rr-dk-ct-clear" aria-label="Clear search" onClick={(e) => { e.preventDefault(); clearSearch(); }}>
							<X size={14} aria-hidden="true" />
						</button>
					)}
				</label>
			</div>

			{/* What the results are, for a screen reader */}
			<p aria-live="polite" style={SR_ONLY}>{searching ? resultsLine(resultCount) : ''}</p>

			{/* A search covers every shelf, so its results are not named by the selected tab */}
			<div role="tabpanel" id={panelId} {...(searching ? { 'aria-label': 'Search results' } : { 'aria-labelledby': tabId(shelf) })}>
				{body}
			</div>

			{sharing && (
				<ShareWithMenu
					app={sharing.app}
					anchor={sharing.el}
					byKey={sharing.byKey}
					identity={identity}
					icon={iconOf(t, sharing.app)}
					tone={toneOf(sharing.app)}
					onClose={() => setSharing(null)}
				/>
			)}
		</section>
	);
};
