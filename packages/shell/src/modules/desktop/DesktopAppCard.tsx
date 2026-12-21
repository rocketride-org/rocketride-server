// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP APP CARD — one launchable app tile on the shared desktop
// =============================================================================
//
// The tile says what the app is and nothing else: a 52px icon chip beside the
// name, then one line of description. Everything a user does TO a tile
// (switch its version, remove it, cancel its subscription) lives in a small
// card that opens under the tile on hover or keyboard focus, so the grid
// stays quiet until a tile is pointed at. Past_due badge, dev-served accent
// tint and staggered-entrance support are unchanged.
//
// Accessibility: the CARD is not the control — a role="button" card would
// make the version chip an interactive descendant of a button, which
// assistive technologies expose incorrectly. A transparent launch-overlay
// BUTTON covers the card instead (hello-ui's proven pattern); the hover
// card's controls stay SIBLING controls raised above it.

import React, { useState, useRef, useEffect, type CSSProperties } from 'react';
import { Button } from '../../components/button/Button';
import { showToast } from '../../components/toast/Toast';
import { ConnectionManager } from '../../connection/connection';
import { useAuthUser } from '../../hooks/useAuthUser';
import { AGENT_LABEL, isAgent } from './launch';
import { formatCategory } from './formatCategory';
import { MoveToMenu } from './MoveToMenu';
import { ShareMenu } from './ShareMenu';
import { SHARE_COPY, canShare, shareTeams, type ShareTeam } from './teamShare';
import { tileActions } from './tileActions';
import type { Day1TileSize } from './day1Layout';
import type { TileStyle } from './tileStyle';
import { fromLine, removeSticks } from './tileFrom';
import { readLayout } from './groups';
import type { DesktopApp, DesktopAdapter, DesktopVersionRow, DesktopVersionOverride } from './types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Honor the OS "reduce motion" setting. */
const REDUCE_MOTION =
	typeof window !== 'undefined' &&
	window.matchMedia('(prefers-reduced-motion: reduce)').matches;

/** Tallest the version drop list gets before it scrolls (about ten rows). */
const VERSION_LIST_MAX_HEIGHT = 360;
/** Shortest cap worth showing; below this the list scrolls in a tiny box. */
const VERSION_LIST_MIN_HEIGHT = 140;
/** Breathing room kept between the list's edge and the sticky nav or viewport. */
const VERSION_LIST_GAP = 12;

/** Where the version drop list opens and how tall it may get. */
interface VersionListPlacement {
	/** 'above' grows upward from the chip (the default); 'below' hangs under it. */
	side: 'above' | 'below';
	/** Pixel height the list may use before it scrolls. */
	maxHeight: number;
}

/**
 * Placement for the version drop list. The list grows UPWARD from the chip,
 * and with no cap a long rail climbs under the host's sticky header (higher
 * z-index, clicks never reach it) and past the top of the page's scroll area,
 * where no scrolling can bring it back: the newest rows become unclickable.
 * Cap the list to the room between the header's bottom edge and the chip so
 * it scrolls inside its box instead. When the card sits right under the
 * header and that room is too small to be usable, open downward.
 *
 * @param chip - The version chip the list anchors to (null before mount).
 * @param boundarySelector - CSS selector of the host's sticky header; absent
 *   → the viewport top is the boundary.
 * @returns Side to open on and the height cap.
 */
function measureVersionList(chip: HTMLElement | null, boundarySelector?: string): VersionListPlacement {
	if (!chip) return { side: 'above', maxHeight: VERSION_LIST_MAX_HEIGHT };
	const rect = chip.getBoundingClientRect();
	const nav = boundarySelector ? document.querySelector(boundarySelector) : null;
	const navBottom = nav ? nav.getBoundingClientRect().bottom : 0;
	const roomAbove = rect.top - navBottom - VERSION_LIST_GAP;
	if (roomAbove >= VERSION_LIST_MIN_HEIGHT) {
		return { side: 'above', maxHeight: Math.min(VERSION_LIST_MAX_HEIGHT, roomAbove) };
	}
	const roomBelow = window.innerHeight - rect.bottom - VERSION_LIST_GAP;
	return { side: 'below', maxHeight: Math.max(VERSION_LIST_MIN_HEIGHT, Math.min(VERSION_LIST_MAX_HEIGHT, roomBelow)) };
}

// =============================================================================
// TYPES
// =============================================================================

/** Props for one desktop app card. */
export interface DesktopAppCardProps {
	/** App facts to render; `public` is the manifest entry's audience flag (false on a tile listed by pin). */
	app: DesktopApp & { public?: boolean };
	/** Called when the user activates the card. */
	onLaunch: (appId: string) => void;
	/** Server adapter (the view always supplies one). */
	adapter: DesktopAdapter;
	/** Subscription status (e.g. "subscribed", "free", "past_due"). */
	status?: string;
	/** Allow the hover X + remove/unsubscribe popover. */
	allowRemove: boolean;
	/** Theme-adaptive icon override; default is the manifest icon. */
	resolveIcon?: (app: DesktopApp) => string | undefined;
	/** CSS selector of the host's sticky header for drop-list placement. */
	popoverBoundarySelector?: string;
	/** Staggered entrance style from useStaggerReveal — spread onto the root. */
	animStyle?: CSSProperties;
	/** Hold the hover card open (the guided tour points at it). */
	menuOpen?: boolean;
	/** The tile's look: 'cards' (Details: the icon beside the name, a line of description; the default) or 'icons' (a big icon, the name under it). */
	look?: TileStyle;
	/** "Move to" in the hover card: the person's groups, the one the tile is in, and what a pick does. Absent: no Move to. */
	moveTo?: {
		groups: { id: string; name: string }[];
		current: string;
		onMove: (gid: string) => void;
		onNew: () => void;
	};
	/** The tile's part in a drag between groups. Absent: the tile cannot be dragged. */
	drag?: {
		onDragStart: (e: React.DragEvent) => void;
		onDragEnd: () => void;
		onDragOver: (e: React.DragEvent) => void;
		onDrop: (e: React.DragEvent) => void;
		/** Whether this tile is the one being dragged. */
		dragging: boolean;
		/** Whether a drop now would land before this tile. */
		dropBefore: boolean;
	};
	/** The Desktop is being edited: pressing the tile opens Move to instead of the app. */
	editing?: boolean;
	/** The Day 1 size: a big card or a big icon, sized to the window. Absent: the tile's own size. */
	day1?: Day1TileSize;
}

// =============================================================================
// STYLES
// =============================================================================

const S = {
	/** One line, however long the description: the full text is the element's title. */
	description: {
		fontSize: 14,
		lineHeight: 1.45,
		color: 'var(--rr-text-secondary)',
		whiteSpace: 'nowrap',
		overflow: 'hidden',
		textOverflow: 'ellipsis',
	} as CSSProperties,
	/**
	 * The hover card's slot: under the tile, a step to the right of its left
	 * edge. Its top padding is the gap the pointer crosses on the way down,
	 * so the card does not close under it.
	 */
	menuSlot: { position: 'absolute', top: '100%', left: 25, width: '100%', paddingTop: 8, zIndex: 2, boxSizing: 'border-box' } as CSSProperties,
	menu: {
		position: 'relative',
		padding: '8px 10px 8px 14px',
		borderRadius: 10,
		backgroundColor: 'var(--rr-bg-paper)',
		border: '1px solid var(--rr-border)',
		boxShadow: '0 10px 28px rgba(0,0,0,0.16)',
	} as CSSProperties,
	menuRow: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, minHeight: 26 } as CSSProperties,
	menuLabel: { fontSize: 11, fontWeight: 500, color: 'var(--rr-text-secondary)', whiteSpace: 'nowrap' } as CSSProperties,
	/** The "From" line: the hover card's first line, plain text that wraps. */
	menuFrom: { display: 'block', fontSize: 11, fontWeight: 500, color: 'var(--rr-text-secondary)', marginBottom: 6 } as CSSProperties,
	menuRemove: { marginLeft: 'auto' } as CSSProperties,
	/** Icons: the tile's root, centred (margins, not flexbox gap). */
	iconsRoot: { alignItems: 'center', padding: '12px 4px 6px', textAlign: 'center' } as CSSProperties,
	/** Icons: the icon, then the name and the badge under it. */
	iconsTop: { display: 'flex', flexDirection: 'column', alignItems: 'center', width: '100%' } as CSSProperties,
	/** Icons: the name, up to two lines. */
	iconsName: {
		marginTop: 8,
		fontSize: 13,
		fontWeight: 600,
		lineHeight: 1.25,
		color: 'var(--rr-text-primary)',
		wordBreak: 'break-word',
		display: '-webkit-box',
		WebkitLineClamp: 2,
		WebkitBoxOrient: 'vertical',
		overflow: 'hidden',
	} as CSSProperties,
	/** With Move to: it takes the row's free space, so Move to, Share and Remove sit together at the right. */
	menuMove: { marginLeft: 'auto' } as CSSProperties,
	/** Takes the row's free space so Share sits at the right, beside Remove. */
	menuShare: { flex: '1 1 auto', display: 'flex', justifyContent: 'flex-end' } as CSSProperties,
	/** Day 1 Details: the big icon and the words beside it, from the top. */
	day1Top: { display: 'flex', flexDirection: 'row', alignItems: 'flex-start' } as CSSProperties,
	/** Day 1 Details: the words column (margins, not flexbox gap). */
	day1Words: { flex: 1, minWidth: 0, paddingTop: 4 } as CSSProperties,
	/** Day 1 Details: the name at the heading size, never cut short. */
	day1Heading: { fontSize: 18, fontWeight: 700, lineHeight: 1.3, letterSpacing: -0.3, color: 'var(--rr-text-primary)', whiteSpace: 'normal', wordBreak: 'break-word' } as CSSProperties,
	/** Day 1 Details: the name at the title size, on a big screen. */
	day1Title: { fontSize: 24, fontWeight: 800, lineHeight: 1.2, letterSpacing: -0.4, color: 'var(--rr-text-primary)', whiteSpace: 'normal', wordBreak: 'break-word' } as CSSProperties,
	/** Day 1 Details: the description under the name, up to three lines. */
	day1Description: {
		marginTop: 4,
		fontSize: 14,
		lineHeight: 1.45,
		color: 'var(--rr-text-secondary)',
		display: '-webkit-box',
		WebkitLineClamp: 3,
		WebkitBoxOrient: 'vertical',
		overflow: 'hidden',
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * One desktop app card: click to launch; hover (or focus) for the card that
 * holds its version chip (BUTTON-shaped for the app's developer org — the
 * chip is their rail door) and Remove, which opens the remove/unsubscribe
 * confirmation.
 */
export const DesktopAppCard: React.FC<DesktopAppCardProps> = ({
	app, onLaunch, adapter, status, allowRemove, resolveIcon, popoverBoundarySelector, animStyle, menuOpen, look = 'cards', moveTo, drag, editing = false, day1,
}) => {
	const icon = resolveIcon ? resolveIcon(app) : app.icon;
	const [hover, setHover] = useState(false);
	// Keyboard users reach the hover card too: it opens while focus is inside the tile.
	const [focusWithin, setFocusWithin] = useState(false);
	const [confirmOpen, setConfirmOpen] = useState(false);
	const [iconLoaded, setIconLoaded] = useState(false);
	// Version drop list — rows load lazily on first open
	const [versionsOpen, setVersionsOpen] = useState(false);
	const [versionRows, setVersionRows] = useState<DesktopVersionRow[] | null>(null);
	// A failed version pick renders inline in the popover — a silent close
	// reads as "the click did nothing".
	const [versionError, setVersionError] = useState<string | null>(null);
	// Measured on each open: the room around the chip changes with scrolling
	const [versionList, setVersionList] = useState<VersionListPlacement>({ side: 'above', maxHeight: VERSION_LIST_MAX_HEIGHT });
	// Bumped after select/reset so the chip re-reads the session override
	const [overrideSeq, setOverrideSeq] = useState(0);
	const popoverRef = useRef<HTMLDivElement>(null);
	const versionPopoverRef = useRef<HTMLDivElement>(null);
	const versionTriggerRef = useRef<HTMLButtonElement>(null);
	const iconRef = useRef<HTMLImageElement | null>(null);

	// Both or neither: reading an override we could never clear would strand
	// the user — without the pair the version is a plain label. An agent's
	// version is always a plain label: the switcher repoints an app's bundle,
	// and an agent has none of its own (it opens its host).
	const versionOverridesSupported =
		!isAgent(app) && typeof adapter.getVersionOverride === 'function' && typeof adapter.applyVersionOverride === 'function';

	// Browser-cached images may not fire onLoad; mark loaded if already complete.
	useEffect(() => {
		const el = iconRef.current;
		if (el && el.complete && el.naturalWidth > 0) setIconLoaded(true);
	}, []);

	// Close the confirm popover on outside click
	useEffect(() => {
		if (!confirmOpen) return;
		const handler = (e: MouseEvent) => {
			if (popoverRef.current && !popoverRef.current.contains(e.target as Node)) {
				setConfirmOpen(false);
			}
		};
		document.addEventListener('mousedown', handler);
		return () => document.removeEventListener('mousedown', handler);
	}, [confirmOpen]);

	// Close the version drop list on outside click
	useEffect(() => {
		if (!versionsOpen) return;
		const handler = (e: MouseEvent) => {
			const target = e.target as Node;
			// The chip is part of the widget: closing on its mousedown would
			// fight the click toggle and immediately re-open the list —
			// making the chip unable to close it.
			if (versionTriggerRef.current && versionTriggerRef.current.contains(target)) return;
			if (versionPopoverRef.current && !versionPopoverRef.current.contains(target)) {
				setVersionsOpen(false);
			}
		};
		document.addEventListener('mousedown', handler);
		return () => document.removeEventListener('mousedown', handler);
	}, [versionsOpen]);

	// Keep the placement honest while the list is open: a page scroll or a
	// window resize moves the chip relative to the header and the viewport.
	useEffect(() => {
		if (!versionsOpen) return;
		const remeasure = (e?: Event) => {
			// The list scrolling inside its own box does not move the chip.
			const target = e?.target;
			if (target instanceof Node && versionPopoverRef.current && versionPopoverRef.current.contains(target)) return;
			const next = measureVersionList(versionTriggerRef.current, popoverBoundarySelector);
			// Same placement as before: keep the old object so React skips the render.
			setVersionList((prev) => (prev.side === next.side && prev.maxHeight === next.maxHeight ? prev : next));
		};
		window.addEventListener('resize', remeasure);
		// Scroll events do not bubble; capture catches the page container's.
		document.addEventListener('scroll', remeasure, true);
		return () => {
			window.removeEventListener('resize', remeasure);
			document.removeEventListener('scroll', remeasure, true);
		};
	}, [versionsOpen, popoverBoundarySelector]);

	// Who put the tile here (its marks in the stored layout) and whether a Remove sticks. The marks
	// travel with the app when it moves, so the server's layout from the sign-in reply has them.
	const identity = useAuthUser();
	const rawLayout = identity?.desktopLayout;
	const layout = React.useMemo(() => readLayout(rawLayout), [rawLayout]);
	const by = React.useMemo(
		() => layout?.groups.flatMap((group) => group.apps).find((entry) => entry.id === app.id)?.by ?? [],
		[layout, app.id],
	);
	const org = identity?.organization;
	const from = fromLine(by, (id) => org?.teams?.find((team) => team.id === id)?.name, org?.name ?? '');

	// Subscription state
	const blocked = status === 'past_due';
	const isPastDue = status === 'past_due';
	// What the ✕ offers: Remove only where the desktop row governs the tile (not a tile listed by pin, an
	// @me/@team deploy or a local dev registration) or a team or workspace tile whose Remove sticks,
	// Cancel on a held subscription; the ✕ shows while one remains
	const actions = tileActions(
		app,
		status,
		{ remove: typeof adapter.removeApp === 'function', unsubscribe: typeof adapter.unsubscribeApp === 'function' },
		allowRemove,
		removeSticks(layout, by),
	);
	const canRemove = actions.any;

	// An agent (a published pipeline) reads as one, whatever its categories
	// say: the external naming rule (plan 9.1).
	const category = isAgent(app) ? AGENT_LABEL : app.categories?.[0] ? formatCategory(app.categories[0]) : null;

	// Effective source — an explicit session override outranks the dev
	// overlay (matching resolveServerEntry's precedence): the user picked a
	// SERVER version, so the tile presents as a normal published tile even
	// while an editor keeps a live dev registration. Only an un-overridden
	// dev registration renders the dev treatment (chip + tinted card).
	// An override shows the OVERRIDDEN version's semver plus its registry
	// number ("0.1.0 v6"); the published default shows bare semver.
	// eslint-disable-next-line react-hooks/exhaustive-deps -- overrideSeq forces the re-read after select/reset
	const override = React.useMemo<DesktopVersionOverride | null>(
		() => (versionOverridesSupported ? adapter.getVersionOverride!(app.id) : null),
		[app.id, overrideSeq],
	);
	const devServed = !!app.dev && !override;
	const versionLabel = devServed
		? 'dev'
		: override
			? `${override.appVersion ? `${override.appVersion} ` : ''}v${override.version}`
			: (app.version ?? '');

	// Developer affordance: when the app id lives inside the caller org's
	// developer namespace, the chip renders as a button and the drop list is
	// the org's rail door (the server answers the rail verb by role).
	const [developerId, setDeveloperId] = useState('');
	useEffect(() => {
		if (typeof adapter.getDeveloperId !== 'function') return;
		let alive = true;
		const resolve = () => {
			void adapter.getDeveloperId!().then((id) => { if (alive) setDeveloperId(id); });
		};
		resolve();
		const off = adapter.onDeveloperIdChanged?.(resolve);
		return () => {
			alive = false;
			off?.();
		};
		// eslint-disable-next-line react-hooks/exhaustive-deps -- the adapter is stable for the view's lifetime
	}, []);
	const isDeveloper = !!developerId && app.id.startsWith(`${developerId}.`);

	/** Toggle the drop list; fetch the servable versions on first open. The
	 * rail verb answers by role — the developer org sees its FULL rail
	 * (published or not), everyone else their caller-visible versions. */
	const toggleVersions = async (e: React.SyntheticEvent) => {
		e.stopPropagation();
		if (!versionsOpen) setVersionList(measureVersionList(versionTriggerRef.current, popoverBoundarySelector));
		setVersionsOpen((v) => !v);
		setVersionError(null);
		if (versionRows !== null) return;
		try {
			const rows = adapter.listVersions ? await adapter.listVersions(app.id) : [];
			setVersionRows(rows);
		} catch {
			// No registry data (e.g. built-in app) — chip still shows the current version
			setVersionRows([]);
		}
	};

	/** Launch a specific version: apply the session override (numbers only —
	 * the load URL is constructed client-side; entitlement is enforced by
	 * the serve route at fetch time, so there is nothing to mint or await). */
	const selectVersion = (e: React.SyntheticEvent, row: DesktopVersionRow) => {
		e.stopPropagation();
		if (!adapter.applyVersionOverride) return;
		let result: string | void;
		try {
			result = adapter.applyVersionOverride(app.id, app.moduleId, {
				version: row.registryVersion,
				appVersion: row.appVersion,
			});
		} catch (err) {
			setVersionError(err instanceof Error ? err.message : 'Could not switch version');
			return;
		}
		setVersionsOpen(false);
		setOverrideSeq((n) => n + 1);
		// A loaded container cannot be repointed — reboot registers the
		// override before anything loads; otherwise launch right away.
		if (result === 'reload-required') { window.location.reload(); return; }
		if (!blocked) onLaunch(app.id);
	};

	/** Drop the session override — back to the server's default resolution. */
	const resetVersion = (e: React.SyntheticEvent) => {
		e.stopPropagation();
		if (!adapter.applyVersionOverride) return;
		const result = adapter.applyVersionOverride(app.id, app.moduleId, null);
		setVersionError(null);
		setVersionsOpen(false);
		setOverrideSeq((n) => n + 1);
		if (result === 'reload-required') window.location.reload();
	};

	// Surface colors — dev-SERVED tiles (live editor registration, no
	// override) wear an accent tint so local-dev cards are unmistakable at a
	// glance; overridden/published tiles keep the plain surface.
	const restSurface = 'var(--rr-bg-paper)';
	const hoverSurface = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))';
	const surface = devServed
		? `color-mix(in srgb, var(--rr-brand) ${hover ? 12 : 8}%, ${hover ? hoverSurface : restSurface})`
		: (hover ? hoverSurface : restSurface);

	// Share with a team: the person's own teams they may publish to, for a
	// published app the workspace holds. A pick shares at once.
	const shareable = canShare(app, status, identity);
	const [shareOpen, setShareOpen] = useState(false);
	const shareRef = useRef<HTMLSpanElement | null>(null);
	// The stock Button takes no ref or aria-haspopup: the span is the menu's
	// anchor, and its button says it opens a menu.
	const setShareAnchor = React.useCallback((el: HTMLSpanElement | null) => {
		shareRef.current = el;
		el?.querySelector('button')?.setAttribute('aria-haspopup', 'menu');
	}, []);
	/**
	 * Shares the app with one team: one publish, then a toast either way. A team
	 * that already has the app is left as it is: a publish would move what the
	 * whole team runs to this person's version, and switch on a binding the maker turned off.
	 */
	const shareWith = async (team: ShareTeam) => {
		setShareOpen(false);
		const client = ConnectionManager.getInstance().getClient();
		try {
			if (!client || typeof app.registryVersion !== 'number') throw new Error('Not connected');
			if ((await client.whereApp(app.id)).some((pin) => pin.audience === team.audience)) {
				showToast(SHARE_COPY.already(app.name, team.name));
				return;
			}
			await client.publishApp(app.id, app.registryVersion, team.audience);
			showToast(SHARE_COPY.shared(app.name, team.name));
		} catch {
			showToast(SHARE_COPY.failed(app.name, team.name));
		}
	};

	// Move to: the person's groups. While editing, pressing the tile opens it too (the way to move on touch).
	const [moveOpen, setMoveOpen] = useState(false);
	const moveRef = useRef<HTMLSpanElement | null>(null);
	const setMoveAnchor = React.useCallback((el: HTMLSpanElement | null) => {
		moveRef.current = el;
		el?.querySelector('button')?.setAttribute('aria-haspopup', 'menu');
	}, []);
	const moving = !!moveTo && editing;

	// The hover card: open while the tile is pointed at or focused, kept open
	// by its own popups and by the tour. A tile with nothing to put in it has none.
	const hasMenu = !!from || !!category || !!versionLabel || canRemove || shareable || !!moveTo;
	const showMenu = hasMenu && (hover || focusWithin || versionsOpen || confirmOpen || shareOpen || moveOpen || !!menuOpen);

	// Icons: a big icon with the name under it, centred, no description.
	// Day 1: the same two looks, bigger, at the sizes the window gives.
	const icons = day1 ? day1.look === 'icons' : look === 'icons';
	const day1Cards = day1?.look === 'cards' ? day1 : null;
	const radius = day1 ? (day1Cards ? 20 : 16) : 12;
	const chip = day1 ? day1.icon : icons ? 64 : 52;
	const day1Root: CSSProperties | null = day1Cards
		? { padding: `${day1Cards.pad}px 48px ${day1Cards.pad}px ${day1Cards.pad}px` }
		: day1
			? { padding: '14px 4px 10px' }
			: null;

	return (
		<div
			data-rr-desktop-tile={app.id}
			data-flip-key={`tile:${app.id}`}
			data-flip-kind="box"
			draggable={drag ? true : undefined}
			onDragStart={drag?.onDragStart}
			onDragEnd={drag?.onDragEnd}
			onDragOver={drag?.onDragOver}
			onDrop={drag?.onDrop}
			onMouseEnter={() => setHover(true)}
			onMouseLeave={() => setHover(false)}
			onFocus={() => setFocusWithin(true)}
			onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocusWithin(false); }}
			style={{
				position: 'relative',
				display: 'flex', flexDirection: 'column', gap: icons ? undefined : 14,
				padding: 20, borderRadius: radius, boxSizing: 'border-box',
				...(icons ? S.iconsRoot : null),
				...day1Root,
				backgroundColor: surface,
				fontFamily: 'var(--rr-font-family)',
				transform: hover && !blocked && !REDUCE_MOTION ? 'translateY(-2px)' : 'none',
				transition: REDUCE_MOTION
					? 'none'
					: 'transform 0.12s ease, background-color 0.12s ease',
				...animStyle,
				// The hover transform makes the card a stacking context, so the
				// hover card's own zIndex cannot clear the cards in the next
				// grid row. Lift the card itself while it is open.
				zIndex: showMenu ? 20 : undefined,
				// In a drag: the dragged tile fades, and a line at the left of the tile it would land before
				...(drag?.dragging ? { opacity: 0.4 } : null),
				...(drag?.dropBefore ? { boxShadow: 'inset 3px 0 0 var(--rr-text-primary)' } : null),
			}}
		>
			{/* Launch control — a sibling of the chip/X, not their ancestor: the
			    card itself is inert, this overlay carries the activation over
			    the card's whole area. */}
			<button
				type="button"
				aria-label={moving ? `Move ${app.name}` : `Open ${app.name}`}
				aria-haspopup={moving ? 'menu' : undefined}
				aria-expanded={moving ? moveOpen : undefined}
				disabled={blocked && !moving}
				onClick={() => {
					// Opens only: a press while the menu is open closes it first (outside the menu), so a toggle would reopen it
					if (moving) setMoveOpen(true);
					else if (!blocked && !confirmOpen) onLaunch(app.id);
				}}
				style={{
					position: 'absolute', top: 0, right: 0, bottom: 0, left: 0, zIndex: 0,
					margin: 0, padding: 0, border: 'none', borderRadius: radius,
					backgroundColor: 'transparent',
					cursor: blocked && !moving ? 'default' : 'pointer',
				}}
			/>

			{/* Top row — icon chip + name. Borderless icon chip — the
			    surface tint alone frames the icon. */}
			<div style={icons ? S.iconsTop : day1Cards ? S.day1Top : { display: 'flex', flexDirection: 'row', alignItems: 'center', gap: 14 }}>
				<div style={{
					width: chip, height: chip, flexShrink: 0, borderRadius: day1Cards ? Math.round(chip * 0.23) : icons ? 14 : 12, overflow: 'hidden',
					backgroundColor: 'var(--rr-bg-surface-alt)',
					display: 'flex', alignItems: 'center', justifyContent: 'center',
					color: 'var(--rr-brand)', fontSize: 22, fontWeight: 800,
				}}>
					{icon
						? <img
							ref={iconRef}
							src={icon}
							alt=""
							loading="lazy"
							decoding="async"
							onLoad={() => setIconLoaded(true)}
							onError={() => setIconLoaded(true)}
							style={{
								width: '100%', height: '100%', objectFit: 'cover',
								opacity: iconLoaded ? 1 : 0,
								transition: REDUCE_MOTION ? 'none' : 'opacity 0.3s ease',
							}}
						/>
						: app.name[0]}
				</div>

				{/* Name */}
				<div style={icons ? { maxWidth: '100%' } : day1Cards ? { ...S.day1Words, marginLeft: day1Cards.pad + 4 } : { flex: 1, minWidth: 0 }}>
					<div style={icons ? (day1 ? { ...S.iconsName, marginTop: 10 } : S.iconsName) : day1Cards ? (day1Cards.name === 'title' ? S.day1Title : S.day1Heading) : {
						fontSize: 16, fontWeight: 700, color: 'var(--rr-text-primary)',
						whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis',
					}}>
						{app.name}
					</div>
					{/* Day 1 Details: the description under the name, up to three lines; a blank one shows nothing */}
					{day1Cards && app.description?.trim() && (
						<div style={S.day1Description} title={app.description}>
							{app.description}
						</div>
					)}
				</div>

				{/* Payment blocked badge */}
				{isPastDue && (
					<span style={{
						flexShrink: 0, marginTop: icons ? 4 : undefined,
						padding: '4px 10px', borderRadius: 4,
						fontSize: 12, fontWeight: 600,
						backgroundColor: 'rgba(234,179,8,0.15)', color: '#eab308',
					}}>
						Payment Required
					</span>
				)}
			</div>

			{/* Description — one full-width line; a blank one shows nothing */}
			{!icons && !day1Cards && app.description?.trim() && (
				<div style={S.description} title={app.description}>
					{app.description}
				</div>
			)}

			{/* Hover card — what a user does TO the tile. Raised above the launch
			    overlay so its controls take their own clicks. */}
			{showMenu && (
				<div style={S.menuSlot}>
					<div data-rr-desktop-tile-menu="" style={S.menu}>
						{from && <div style={S.menuFrom}>{from}</div>}
						<div style={S.menuRow}>
							{category && <span style={S.menuLabel}>{category}</span>}
							{category && versionLabel && <span style={S.menuLabel} aria-hidden="true">&middot;</span>}
							{versionLabel && (
								<>
									{!versionOverridesSupported ? (
										// No override API: the version is a plain label, and the
										// drop list it would open cannot do anything.
										<span style={{
											fontSize: 11, fontWeight: 500,
											color: 'var(--rr-text-secondary)', opacity: 0.65,
										}}>
											{versionLabel}
										</span>
									) : (
										<button
											type="button"
											ref={versionTriggerRef}
											title="Switch version"
											aria-haspopup="listbox"
											aria-expanded={versionsOpen}
											style={{
												display: 'inline-flex', alignItems: 'center', gap: 4,
												fontSize: 11, fontWeight: 500, fontFamily: 'inherit', cursor: 'pointer',
												// Developers get a BUTTON-shaped chip: the version line is
												// their rail door, not just a label.
												...(isDeveloper
													? {
														padding: '3px 9px', borderRadius: 6,
														border: '1px solid var(--rr-border)',
														backgroundColor: 'transparent', color: 'var(--rr-text-secondary)', opacity: 1,
													}
													: {
														padding: 0, border: 'none',
														backgroundColor: 'transparent', color: 'var(--rr-text-secondary)', opacity: 0.65,
													}),
											}}
											onClick={toggleVersions}
											onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation(); }}
										>
											{versionLabel}
										</button>
									)}
								</>
							)}
							{moveTo && (
								<span ref={setMoveAnchor} style={S.menuMove}>
									<Button variant="ghost" small ariaExpanded={moveOpen} onClick={() => setMoveOpen((v) => !v)}>
										Move to
									</Button>
									<MoveToMenu
										anchorRef={moveRef}
										open={moveOpen}
										onClose={() => setMoveOpen(false)}
										appName={app.name}
										groups={moveTo.groups}
										current={moveTo.current}
										onMove={moveTo.onMove}
										onNew={moveTo.onNew}
									/>
								</span>
							)}
							{shareable && (
								<span ref={setShareAnchor} style={moveTo ? undefined : S.menuShare}>
									<Button variant="ghost" small ariaExpanded={shareOpen} onClick={() => setShareOpen((v) => !v)}>
										{SHARE_COPY.button}
									</Button>
									<ShareMenu
										anchorRef={shareRef}
										open={shareOpen}
										onClose={() => setShareOpen(false)}
										appName={app.name}
										teams={shareTeams(identity)}
										onShare={(team) => { void shareWith(team); }}
									/>
								</span>
							)}
							{canRemove && (
								<span style={moveTo ? undefined : S.menuRemove}>
									<Button variant="ghost" small onClick={() => setConfirmOpen(true)} title="Remove from desktop">
										Remove
									</Button>
								</span>
							)}
						</div>

						{/* Version drop list */}
						{versionsOpen && (
							<div
								ref={versionPopoverRef}
								role="listbox"
								style={{
									position: 'absolute', left: 0, zIndex: 10,
									// Over the hover card by default; under it when the card sits
									// right below the host's header.
									...(versionList.side === 'above' ? { bottom: 'calc(100% + 4px)' } : { top: 'calc(100% + 4px)' }),
									minWidth: 230, padding: '6px 0', borderRadius: 10,
									// Long rails scroll inside the box instead of climbing
									// under the header; see measureVersionList. Reaching the end
									// of the list must not scroll the page out from under it.
									maxHeight: versionList.maxHeight, overflowY: 'auto', overscrollBehavior: 'contain',
									backgroundColor: 'var(--rr-bg-paper)',
									border: '1px solid var(--rr-border)',
									boxShadow: '0 8px 24px rgba(0,0,0,0.18)',
								}}
								onClick={(e) => e.stopPropagation()}
							>
								{versionError && (
									<div style={{ padding: '7px 14px 4px', fontSize: 11, color: 'var(--rr-color-error)' }}>{versionError}</div>
								)}
								{versionRows === null && (
									<div style={{ padding: '7px 14px 4px', fontSize: 11, color: 'var(--rr-text-secondary)' }}>Loading versions…</div>
								)}
								{versionRows !== null && versionRows.length === 0 && (
									<div style={{ padding: '7px 14px 4px', fontSize: 11, color: 'var(--rr-text-secondary)' }}>No other versions available</div>
								)}
								{versionRows !== null && versionRows.map((row) => {
									// Match on the registry version (the wire identity), never
									// the display semver — two registry records can share one
									// appVersion, which would light both rows as current. The
									// manifest carries the resolved default's registry number,
									// so the current row is knowable with or without an override.
									const isCurrent = row.registryVersion === (override?.version ?? app.registryVersion);
									return (
										<button
											key={row.registryVersion}
											type="button"
											role="option"
											aria-selected={isCurrent}
											style={{
												display: 'flex', alignItems: 'baseline', gap: 8, width: '100%',
												padding: '7px 14px', border: 'none', backgroundColor: 'transparent',
												color: 'var(--rr-text-primary)', fontSize: 12.5, fontWeight: 600, fontFamily: 'inherit',
												textAlign: 'left', cursor: 'pointer', boxSizing: 'border-box',
											}}
											onMouseEnter={(e) => { e.currentTarget.style.backgroundColor = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))'; }}
											onMouseLeave={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
											onClick={(e) => selectVersion(e, row)}
										>
											{row.appVersion ? `${row.appVersion} ` : ''}v{row.registryVersion}
											<span style={{ fontSize: 11, fontWeight: 400, color: 'var(--rr-text-secondary)' }}>{row.handles.join(' · ')}</span>
											{isCurrent && (
												<span style={{ marginLeft: 'auto', fontSize: 10, fontWeight: 600, textTransform: 'uppercase', letterSpacing: 0.5, color: 'var(--rr-brand)' }}>
													current
												</span>
											)}
										</button>
									);
								})}
								{override && (
									<button
										type="button"
										style={{
											display: 'flex', width: '100%', padding: '7px 14px', border: 'none',
											backgroundColor: 'transparent', color: 'var(--rr-text-primary)', fontSize: 12.5,
											fontWeight: 600, fontFamily: 'inherit', textAlign: 'left', cursor: 'pointer',
											boxSizing: 'border-box',
										}}
										onMouseEnter={(e) => { e.currentTarget.style.backgroundColor = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))'; }}
										onMouseLeave={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
										onClick={resetVersion}
									>
										Reset to default
									</button>
								)}
								{versionRows !== null && versionRows.length > 0 && (
									<div style={{ padding: '7px 14px 4px', fontSize: 11, color: 'var(--rr-text-secondary)' }}>
										Session only — clears when this tab closes
									</div>
								)}
							</div>
						)}

						{/* Confirmation popover */}
						{confirmOpen && (
							<div
								ref={popoverRef}
								style={{
									position: 'absolute', top: 'calc(100% + 4px)', right: 0,
									zIndex: 10,
									backgroundColor: 'var(--rr-bg-paper)',
									border: '1px solid var(--rr-border)',
									borderRadius: 8,
									boxShadow: '0 8px 24px rgba(0,0,0,0.18)',
									padding: '10px 4px',
									display: 'flex', flexDirection: 'column', gap: 2,
									minWidth: 170,
								}}
								onClick={(e) => e.stopPropagation()}
							>
								{/* Remove from desktop — hidden for past_due (must cancel instead) */}
								{actions.remove && (
									<button
										style={{
											display: 'block', width: '100%', textAlign: 'left',
											padding: '7px 14px', border: 'none', borderRadius: 4,
											backgroundColor: 'transparent', color: 'var(--rr-text-primary)',
											fontSize: 13, fontWeight: 500, cursor: 'pointer', fontFamily: 'inherit',
										}}
										onMouseEnter={(e) => { e.currentTarget.style.backgroundColor = 'var(--rr-bg-list-hover, var(--rr-bg-surface-alt))'; }}
										onMouseLeave={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
										onClick={() => { setConfirmOpen(false); adapter.removeApp!(app.id); }}
									>
										Remove from Desktop
									</button>
								)}

								{/* Cancel subscription — for subscribed, trialing, or past_due */}
								{actions.unsubscribe && (
									<button
										style={{
											display: 'block', width: '100%', textAlign: 'left',
											padding: '7px 14px', border: 'none', borderRadius: 4,
											backgroundColor: 'transparent', color: '#ef4444',
											fontSize: 13, fontWeight: 500, cursor: 'pointer', fontFamily: 'inherit',
										}}
										onMouseEnter={(e) => { e.currentTarget.style.backgroundColor = 'rgba(239,68,68,0.08)'; }}
										onMouseLeave={(e) => { e.currentTarget.style.backgroundColor = 'transparent'; }}
										onClick={() => { setConfirmOpen(false); adapter.unsubscribeApp!(app.id); }}
									>
										Cancel Subscription
									</button>
								)}
							</div>
						)}
					</div>
				</div>
			)}
		</div>
	);
};
