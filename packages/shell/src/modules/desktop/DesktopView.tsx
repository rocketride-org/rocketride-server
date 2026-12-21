// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP VIEW — the shared desktop page (greeting + app-card grid)
// =============================================================================
//
// The one desktop implementation consumed by every launcher host: the OSS
// hello app, the SaaS home app, and rocket-ui's Desktop document page. It
// renders ONLY the desktop content — the greeting with its edit pencil, and
// the person's groups of tiles below.
// Hosts own all chrome (nav, footer, background, padding) and pass the app
// list; launch, versions, overrides, remove, unsubscribe, and subscription
// status are handled internally (see adapter.ts) unless overridden.
//
// A host that passes `firstUse` also gets the first-run experience: the
// "How will you use RocketRide?" question (when it asks for it), then a
// guided tour of the page. Both are remembered in the workspace's first-use
// record, so each shows once per account. A starter app the answer could not
// add is named in a dismissible banner above the grid, with the Catalog as
// the way to add it; the question itself does not come back.

import React, { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { Check, Pencil, Plus } from 'lucide-react';
import { useSubscriptions } from '../../hooks/useSubscriptions';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { InputField } from '../../components/input-field/InputField';
import { GuidedTour } from '../../components/guided-tour/GuidedTour';
import { ToastHost } from '../../components/toast/Toast';
import { useAppTour, useFirstUse, type FirstUseMode } from '../../components/workspace/firstUse';
import { useOptionalWorkspace } from '../../components/workspace/WorkspaceContext';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import type { GroupAct } from './GroupMenu';
import { FindOffDesktop } from './FindOffDesktop';
import { findTiles, offDesktopRows, type FindGroup } from './findDesktop';
import { FirstUseDialog } from './FirstUseDialog';
import { ADD_ATTR, HEADER_ATTR, TILE_MENU_STOP, desktopTour, tourMenuApp } from './desktopTour';
import { startAppName, startChanges } from './firstUseApps';
import { COPY, canMoveGroup, createGroup, deleteGroup, drawnGroups, dropResult, moveApp, moveGroup, newGroupId, readLayout, renameGroup, setCollapsed, showGroups, type DropTarget, type EditResult, type LayoutDoc } from './groups';
import { useDesktopLayout } from './useDesktopLayout';
import { useStaggerReveal } from './useStaggerReveal';
import { APP_TRACK_MIN, DESK_COLUMN_MAX, tileGridStyle } from './tileStyle';
import { useTileStyle } from './useTileStyle';
import { createShellDesktopAdapter, defaultLaunch, launchAgent } from './adapter';
import { isAgent } from './launch';
import { dayPart } from './greeting';
import { EDIT_BUTTON, EDIT_TIP, EDIT_TIP_SIDE, EDIT_WAITING, EDIT_WRAP, HEAD_ENTER, NAME_IN, injectHeaderStyles } from './headerStyles';
import { installKeyboardMode } from '../../util/keyboardMode';
import { ComposedGrid, ComposedHeader } from './ComposedDesktop';
import { useComposed } from './useComposed';
import { useFlip } from './useFlip';
import type { Day1TileSize } from './day1Layout';
import { PlanTokensCard } from '../billing/components/PlanTokensCard';
import { usePlanBoxMinimised } from '../billing/usePlanBoxMinimised';
import { isMinimised, MINIMISED_BELOW, railOn } from '../billing/planBox';
import { PlanRail, useRailReserve } from './PlanRail';
import { useViewportSize } from '../../hooks/useViewportSize';
import { useAuthUser } from '../../hooks/useAuthUser';
import type { DesktopAdapter, DesktopApp, DesktopViewProps } from './types';

// =============================================================================
// STYLES
// =============================================================================

/** The plan box's column width beside the desktop. */
const PLAN_COLUMN_WIDTH = 260;

/** The gap between the desktop and the plan box (and between them when stacked). */
const DESKTOP_GAP = 32;

const S = {
	/** Root column — centred content; the HOST supplies padding/background. A one-column grid, so the row gap works in every browser. */
	root: {
		display: 'grid',
		gridAutoColumns: 'minmax(0, 1fr)',
		justifyItems: 'center',
		rowGap: 32,
		width: '100%',
		boxSizing: 'border-box' as const,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	/** The header: the greeting and its pencil, then Find when the host has no place of its own for it. */
	head: {
		position: 'relative',
		display: 'flex',
		alignItems: 'center',
		minHeight: 40,
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
	} as CSSProperties,

	/** On a phone the header wraps, and sits 24px above the groups (the root's row gap is 32). */
	headPhone: {
		flexWrap: 'wrap' as const,
		marginBottom: -8,
	} as CSSProperties,

	/** The greeting and the pencil right after it, on one line. */
	hello: {
		flex: 1,
		minWidth: 0,
		display: 'flex',
		alignItems: 'center',
	} as CSSProperties,

	/** The greeting: one line, page-title type. */
	greeting: {
		flex: '0 1 auto',
		minWidth: 0,
		margin: 0,
		fontSize: 28,
		fontWeight: 800,
		lineHeight: 1.15,
		letterSpacing: -0.5,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** The greeting on a phone. */
	greetingPhone: {
		fontSize: 24,
		lineHeight: 1.2,
		letterSpacing: -0.4,
	} as CSSProperties,

	/** Find at the right of the header (margins, not flexbox gap). */
	tools: {
		flex: '0 1 320px',
		minWidth: 0,
		marginLeft: 16,
	} as CSSProperties,

	/** Find on a phone: a line of its own under the greeting. */
	toolsPhone: {
		flexBasis: '100%',
		marginLeft: 0,
		marginTop: 12,
	} as CSSProperties,

	/** The minimised plan box's ring at the right of the greeting row, where the window has no room for its rail. */
	ring: {
		position: 'absolute',
		top: -2,
		right: 0,
		width: 44,
		zIndex: 3,
	} as CSSProperties,

	/** The open plan box on its own line under the greeting (16px under it; the root's row gap is 32). */
	planLine: {
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
		marginTop: -16,
	} as CSSProperties,

	/**
	 * With the plan box: the desktop on the left, the box in a column of its own on the right.
	 * Narrower than the two columns' least widths (one grid track, the gap and the box: 612px), the box wraps onto
	 * a line of its own: by the view's own width, not the window's, as hosts embed it at any
	 * width. wrap-reverse stacks that line ABOVE the desktop, so the plan and its buttons are
	 * not pushed below a long grid; it also swaps the cross axis, so 'flex-end' is the top,
	 * keeping the box level with the greeting when the two sit side by side.
	 */
	withSide: {
		display: 'flex',
		flexWrap: 'wrap-reverse' as const,
		alignItems: 'flex-end',
		// The space between the two columns, and between them stacked: half on each column, taken back at the edges
		margin: -DESKTOP_GAP / 2,
		width: `calc(100% + ${DESKTOP_GAP}px)`,
		maxWidth: DESK_COLUMN_MAX + 2 * DESKTOP_GAP + PLAN_COLUMN_WIDTH,
	} as CSSProperties,

	/** The desktop's own column beside the plan box: the greeting, then the cards. Its basis is the grid's least track, so the row wraps before the grid would spill into the box. */
	main: {
		display: 'grid',
		gridAutoColumns: 'minmax(0, 1fr)',
		justifyItems: 'center',
		rowGap: 32,
		flex: `1 1 ${APP_TRACK_MIN}px`,
		minWidth: 0,
		margin: DESKTOP_GAP / 2,
	} as CSSProperties,

	/** The plan box's column: its top is level with the greeting; stacked, it keeps its width, at the left as the greeting is. */
	side: {
		flex: `0 0 ${PLAN_COLUMN_WIDTH}px`,
		margin: DESKTOP_GAP / 2,
		textAlign: 'left' as const,
	} as CSSProperties,

	/** The line on a Desktop with nothing on it and nothing to add from. */
	empty: {
		margin: 0,
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** The person's groups, one under the other, where the single grid would be. */
	groups: {
		display: 'flex',
		flexDirection: 'column' as const,
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
	} as CSSProperties,

	/** Each group after the first, spaced from the one above (margins, not flexbox gap). */
	groupAfter: {
		marginTop: 32,
	} as CSSProperties,

	/** The "New group" well after the last group while editing. */
	newGroup: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		width: '100%',
		minHeight: 48,
		marginTop: 32,
		padding: '0 16px',
		borderRadius: 12,
		boxSizing: 'border-box',
		border: '1.5px dashed var(--rr-border)',
		backgroundColor: 'transparent',
		color: 'var(--rr-text-secondary)',
		fontFamily: 'inherit',
		fontSize: 13,
		fontWeight: 600,
		cursor: 'pointer',
	} as CSSProperties,

	/** The well's icon, spaced from its words (margins, not flexbox gap). */
	newGroupIcon: {
		marginRight: 8,
	} as CSSProperties,

	/** The add tile's icon, spaced from its words (margins, not flexbox gap). */
	addTileIcon: {
		marginRight: 8,
		flex: 'none',
	} as CSSProperties,

	/** The "Add apps and agents" tile — a dashed outline the size of its neighbours. */
	addTile: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		minHeight: 96,
		padding: 20,
		borderRadius: 12,
		boxSizing: 'border-box',
		border: '1.5px dashed var(--rr-border)',
		backgroundColor: 'transparent',
		color: 'var(--rr-text-secondary)',
		fontFamily: 'inherit',
		fontSize: 15,
		fontWeight: 600,
		cursor: 'pointer',
	} as CSSProperties,

	/** The failed-starter-adds notice — as wide as the grid it sits above. */
	notice: {
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
	} as CSSProperties,

	/** The notice's message and its Dismiss, on one row. */
	noticeRow: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
	} as CSSProperties,

	/** The message, spaced from Dismiss (margins, not flexbox gap). */
	noticeText: {
		flex: 1,
		minWidth: 0,
		marginRight: 12,
	} as CSSProperties,

	/** The host's content above the cards — the grid's width, so a card passed in lines up with the cards below. */
	aboveApps: {
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
	} as CSSProperties,
};

/** Icons: the add tile keeps its look and spans two cells, so its words fit. */
const ADD_TILE_WIDE: CSSProperties = { ...S.addTile, gridColumn: 'span 2' };
/** Find's own styles: the field in the header row, and the line when no tile matches. */
const FIND_S = {
	field: {
		width: '100%',
		maxWidth: 320,
		boxSizing: 'border-box' as const,
	} as CSSProperties,

	/** "Nothing here called ..." and its Search the Catalog, on one line. */
	none: {
		display: 'flex',
		flexWrap: 'wrap' as const,
		alignItems: 'center',
		width: '100%',
		maxWidth: DESK_COLUMN_MAX,
	} as CSSProperties,

	noneText: {
		margin: '0 12px 0 0',
		fontSize: 14,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

/** The drag data type of a Desktop tile (scoped, so a drag from elsewhere is ignored). */
const TILE_DND_MIME = 'application/x-rr-desktop-app';

/** Visually hidden: the line a screen reader hears after a move. */
const SR_ONLY: CSSProperties = { position: 'absolute', width: 1, height: 1, margin: -1, padding: 0, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

/**
 * Whether a drag carries a Desktop tile.
 *
 * @param e - The drag event.
 * @returns True for our own tile drags.
 */
const isTileDrag = (e: React.DragEvent): boolean => Array.from(e.dataTransfer.types).indexOf(TILE_DND_MIME) >= 0;

/**
 * Whether two drop targets are the same place.
 *
 * @param a - One.
 * @param b - The other.
 * @returns True when they match.
 */
const sameTarget = (a: DropTarget | null, b: DropTarget): boolean =>
	!!a && ('well' in a ? 'well' in b : !('well' in b) && a.gid === b.gid && a.before === b.before);

/** A host that passes no tour stops of its own (a stable reference, so the tour is not rebuilt each render). */
const NO_STOPS: readonly never[] = [];

// =============================================================================
// FIRST-USE ANSWER
// =============================================================================

/**
 * One desktop write as a promise: a returned promise is adopted, a plain
 * return resolves, and a synchronous throw rejects (a host adapter may be
 * either kind). An absent member resolves: the host chose not to write.
 *
 * @param write - The adapter member, bound, or undefined.
 * @param appId - The app it writes.
 * @returns The settled-able write.
 */
function settleWrite(write: ((appId: string) => void | Promise<void>) | undefined, appId: string): Promise<void> {
	return new Promise<void>((resolve) => resolve(write?.(appId)));
}

/**
 * Starts a desktop from the first-use answer.
 *
 * The answer is recorded FIRST, before any write is sent, so the question
 * never comes back, whatever the writes do: a refused add is not a reason to
 * ask again. The adds and removes then run together and are all waited for.
 *
 * @param mode - The answer.
 * @param desktop - The ids on the desktop when the answer is given.
 * @param adapter - Where the adds and removes go.
 * @param remember - Records the answer (the first-use record's setMode).
 * @returns The starter apps whose add failed, in start order ([] when all landed).
 */
export function startDesktop(mode: FirstUseMode, desktop: readonly string[], adapter: DesktopAdapter, remember: (mode: FirstUseMode) => void): Promise<string[]> {
	const { add, remove } = startChanges(mode, desktop);
	remember(mode);
	const removeApp = adapter.removeApp?.bind(adapter);
	const addApp = adapter.addApp?.bind(adapter);
	const removals = Promise.allSettled(remove.map((id) => settleWrite(removeApp, id)));
	const adds = Promise.allSettled(add.map((id) => settleWrite(addApp, id)));
	return Promise.all([removals, adds]).then(([removed, added]) => {
		// A failed removal leaves a sign-up tile in place, which the person can
		// remove themselves; it is logged, not shown
		removed.forEach((r, i) => {
			if (r.status === 'rejected') console.log(`[desktop] first-use remove ${remove[i]} failed:`, r.reason);
		});
		const failed: string[] = [];
		added.forEach((r, i) => {
			if (r.status !== 'rejected') return;
			console.log(`[desktop] first-use add ${add[i]} failed:`, r.reason);
			failed.push(add[i]);
		});
		return failed;
	});
}

/**
 * The sentence naming the starter apps that could not be added, by the
 * names the person knows them by.
 *
 * @param failed - Their ids (at least one).
 * @returns The message.
 */
export function starterAddsMessage(failed: readonly string[]): string {
	const named = failed.map(startAppName);
	const names = named.length === 1 ? named[0] : `${named.slice(0, -1).join(', ')} and ${named[named.length - 1]}`;
	const them = failed.length === 1 ? 'it' : 'them';
	return `${names} could not be added to your desktop. You can add ${them} from the Catalog.`;
}

/** Props for {@link StarterAddsNotice}. */
export interface IStarterAddsNoticeProps {
	/** The starter apps whose add failed; none draws nothing. */
	failed: readonly string[];
	/** Hides the notice. */
	onDismiss: () => void;
}

/**
 * The notice a failed first-use add leaves on the desktop: which starter
 * apps did not land, and where to add them.
 *
 * @param props - {@link IStarterAddsNoticeProps}.
 * @returns The banner, or null when every add landed.
 */
export function StarterAddsNotice({ failed, onDismiss }: IStarterAddsNoticeProps): React.ReactElement | null {
	if (failed.length === 0) return null;
	return (
		<div style={S.notice}>
			<Banner variant="warning">
				<div style={S.noticeRow}>
					<span style={S.noticeText}>{starterAddsMessage(failed)}</span>
					<Button variant="secondary" small onClick={onDismiss}>
						Dismiss
					</Button>
				</div>
			</Banner>
		</div>
	);
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The shared desktop page content: greeting, rotating quote, app-card grid.
 *
 * @param props - {@link DesktopViewProps}.
 */
export const DesktopView: React.FC<DesktopViewProps> = ({
	apps,
	onLaunch,
	greetingName,
	greetingOverride,
	nameWaiting = false,
	showHeader = true,
	allowRemove = true,
	resolveIcon,
	adapter: adapterProp,
	greetingAttrs,
	emptyMessage = 'No apps installed. Build and deploy an app to see it here.',
	onAddApps,
	firstUse,
	style,
	aboveApps,
	planRail,
	find = false,
	onSearchCatalog,
	findTarget,
	onEditingChange,
	composed = false,
}) => {
	// The adapter is built once — all server affordances flow through it.
	const adapter = useMemo(() => adapterProp ?? createShellDesktopAdapter(), [adapterProp]);
	const launch = onLaunch ?? defaultLaunch;

	// An agent tile (a published pipeline, plan 9.1) opens its host app bound
	// to its address (launchAgent; an app id alone cannot carry the binding).
	// It keeps remove and unsubscribe — both take its address — but never the
	// version rail or session overrides: those repoint a Module Federation
	// container, and an agent's module is its HOST app's.
	const agentAdapter = useMemo(() => ({
		removeApp: adapter.removeApp?.bind(adapter),
		unsubscribeApp: adapter.unsubscribeApp?.bind(adapter),
		getStatus: adapter.getStatus?.bind(adapter),
	}), [adapter]);

	// Subscription status — the shell's live view of identity.apps; an
	// adapter override wins when the host supplies one.
	const { getStatus, desktopApps: reachable } = useSubscriptions();
	const statusOf = adapter.getStatus ?? getStatus;

	// Greeting — picked once per mount so it stays stable through re-renders.
	// The plan box has a column of its own only where there is one to draw
	const authUser = useAuthUser();
	const hasPlanBox = showHeader && !!authUser?.platformPlan;
	// With the host's anchor and room for it, the box hangs at the window's right edge under the account
	// button and the content keeps clear of the open card; with the anchor but too narrow a window, it takes
	// its own line under the greeting. Without an anchor (older hosts, or a host whose account button is hidden
	// on a narrow window) it keeps its column beside the desktop on a wide window, else its own line too.
	const viewport = useViewportSize();
	const windowWidth = viewport.w;
	const rail = hasPlanBox && railOn(planRail, windowWidth);
	const inFlow = hasPlanBox && !rail && (!!planRail || windowWidth < MINIMISED_BELOW);
	const sideColumn = hasPlanBox && !rail && !inFlow;
	const [minPref] = usePlanBoxMinimised();
	const open = !isMinimised(minPref, windowWidth);
	const rootRef = useRef<HTMLDivElement>(null);
	const reserve = useRailReserve(rootRef, rail ? planRail : undefined, open, windowWidth);

	// The person's groups, where the sign-in reply carries them (read
	// structurally). Without them the Desktop is the one grid. Memoised so the
	// document keeps its identity between renders.
	const rawLayout = (authUser as { desktopLayout?: unknown } | null)?.desktopLayout;
	const layout = useMemo(() => (showHeader ? readLayout(rawLayout) : null), [showHeader, rawLayout]);
	// The groups on screen: the server's, or the person's own copy while a change of theirs is saved
	const { doc, apply } = useDesktopLayout(layout);
	// Editing (the pencil): every group drawn, headings always, the "New group" well; and the group being renamed
	const [editing, setEditing] = useState(false);
	const [renaming, setRenaming] = useState<string | null>(null);
	// The one tile whose menu is open
	const [menuFor, setMenuFor] = useState<string | null>(null);
	// A tile drag between groups: the app, and where a drop would land now
	const [drag, setDrag] = useState<{ appId: string; over: DropTarget | null } | null>(null);
	// The line a screen reader hears after a move
	const [moved, setMoved] = useState('');
	// Tell the host when edit mode starts and ends, and that it ended if the Desktop goes mid-edit
	const editingRef = useRef(false);
	const onEditingChangeRef = useRef(onEditingChange);
	onEditingChangeRef.current = onEditingChange;
	useEffect(() => {
		if (editingRef.current === editing) return;
		editingRef.current = editing;
		onEditingChangeRef.current?.(editing);
	}, [editing]);
	useEffect(() => () => {
		if (editingRef.current) onEditingChangeRef.current?.(false);
	}, []);

	// Find: names only, over every group (a collapsed one opens for the search
	// only; nothing is saved). On only with the header row; off, the text is
	// never read, so the Desktop draws as it always has.
	const findOn = find && showHeader;
	// The host has a place of its own for the field (given, even while still null): then it is not drawn in the header
	const findElsewhere = findTarget !== undefined;
	const findInHeader = findOn && !findElsewhere;
	const [findText, setFindText] = useState('');
	const query = findOn ? findText : '';
	// The groups as the person placed them (no edit-only groups), shared by Find, Day 1 and the drawn groups
	const ownGroups = useMemo(() => (doc ? showGroups(doc, apps) : null), [doc, apps]);
	const findGroups = useMemo<FindGroup[]>(
		() =>
			ownGroups
				? drawnGroups(ownGroups, { editing: false, dragging: null }).map((group) => ({ id: group.id, collapsed: group.collapsed, appIds: group.apps.map((app) => app.id) }))
				: [{ id: 'all', appIds: apps.map((app) => app.id) }],
		[ownGroups, apps],
	);
	const nameOf = useMemo(() => {
		const names = new Map(apps.map((app) => [app.id, app.name] as const));
		return (id: string) => names.get(id);
	}, [apps]);
	const found = useMemo(() => findTiles(findGroups, nameOf, query), [findGroups, nameOf, query]);
	const shownTile = (app: DesktopApp): boolean => found.visibleIds.has(app.id);

	// The header's rules (the pencil's hover and tip, the fades), and focus rings for keyboard use only
	injectHeaderStyles();
	useEffect(() => installKeyboardMode(), []);

	// The greeting: the part of the day, then the first name. While the host's name step is open the
	// name is left out and the pencil hidden; when the person gives it, both fade in.
	const waiting = nameWaiting && greetingOverride === undefined;
	const firstName = waiting ? undefined : greetingName || undefined;
	const wasWaiting = useRef(nameWaiting);
	const [nameIn, setNameIn] = useState(false);
	useEffect(() => {
		if (wasWaiting.current && !nameWaiting) setNameIn(true);
		wasWaiting.current = nameWaiting;
	}, [nameWaiting]);
	const greeting: React.ReactNode =
		greetingOverride ??
		(firstName ? (
			<>
				{dayPart()}
				<span className={nameIn ? NAME_IN : undefined}>{`, ${firstName}`}</span>
			</>
		) : (
			dayPart()
		));
	// The header fades in as the Desktop enters (not when it changes look later)
	const [entering, setEntering] = useState(true);
	useEffect(() => {
		const timer = setTimeout(() => setEntering(false), 700);
		return () => clearTimeout(timer);
	}, []);

	// Staggered entrance cascade. Reset only on the empty→populated
	// transition so the batch cascades in once on load; later add/remove lets
	// individual cards animate on their own mount without re-cascading.
	const reveal = useStaggerReveal(apps.length > 0 ? 'apps' : 'empty');

	// --- First use: the question, then the tour ------------------------------------
	// Both wait for the workspace file: until it is read the record is unknown,
	// and a returning user must not see either flash. The tour is remembered
	// under the id of the app hosting this desktop, as any app's would be, and
	// that app's account menu offers it again ("Tour").
	const record = useFirstUse();
	// Tile style: Details (cards) or Icons, the person's choice in Settings > Appearance
	const [tileStyle] = useTileStyle();
	const phoneGrid = windowWidth <= 600;
	const gridStyle = useMemo(() => tileGridStyle(tileStyle, phoneGrid), [tileStyle, phoneGrid]);

	// Day 1: one group of up to six apps draws centred, the greeting sized to
	// the window. Derived, never stored: it holds while the Desktop is searched
	// or dragged in, and ends for the session once it no longer fits (a move to
	// another group while editing ends it, so the moved tile stays on screen).
	const day1Groups = useMemo(() => (ownGroups ? ownGroups.map((group) => group.apps.length) : [apps.length]), [ownGroups, apps.length]);
	// Its tiles: the one group that has apps (the Desktop's own order without groups)
	const day1Group = ownGroups?.find((group) => group.apps.length > 0);
	const planOpen = rail && open;
	const day1 = useComposed({
		workspaceId: authUser?.defaultOrgId ?? '',
		live: viewport,
		groups: day1Groups,
		// Sized from the tiles drawn, before Find filters them (so typing never reflows)
		n: day1Group ? day1Group.apps.length : apps.length,
		frozen: query.trim() !== '' || drag !== null,
		// Day 1 is sized to the window, so never inside the side column, which takes part of it
		enabled: composed && showHeader && !sideColumn,
		planOpen,
		style: tileStyle,
	});

	// Motion: the Day 1 look ending, a tile style swap and the plan box opening or minimising glide; reduced motion is instant
	useFlip(rootRef, { composed: day1.composed, style: tileStyle, planOpen });
	const hostAppId = useOptionalWorkspace()?.activeAppId ?? '';
	const asking = !!firstUse?.askMode && record.ready && !!hostAppId && !record.mode;
	const appTour = useAppTour(firstUse ? hostAppId : '', asking);
	const touring = appTour.open;
	// The stop the tour is on: the tile-menu stop shows one tile's dots.
	const [tourStop, setTourStop] = useState<string | null>(null);

	// The starter apps the first-use answer could not add: shown until dismissed,
	// since a refused add does not bring the question back
	const [failedAdds, setFailedAdds] = useState<string[]>([]);
	const dismissFailedAdds = useCallback(() => setFailedAdds([]), []);

	/** The first-use answer: remember it, then start the desktop from it. */
	const answer = useCallback(
		(mode: FirstUseMode) => {
			const desktop = apps.map((a) => a.id);
			void startDesktop(mode, desktop, adapter, record.setMode).then(setFailedAdds);
		},
		[apps, adapter, record],
	);

	const menuAppId = tourMenuApp(record.mode, apps);
	const hostStops = firstUse?.tourStops ?? NO_STOPS;
	// Day 1 has no add tile, so its tour has no stop for one
	const canAdd = !!onAddApps && !day1.composed;
	const tour = useMemo(
		() => (touring ? desktopTour({ mode: record.mode, apps, menuAppId, canAdd, name: greetingName, hostStops }) : null),
		// eslint-disable-next-line react-hooks/exhaustive-deps -- the tiles' NAMES are read once, when the tour starts: rebuilding it as tiles arrive would restart the stop it is on
		[touring, record.mode, menuAppId, canAdd, greetingName, hostStops],
	);
	const closeTour = appTour.close;
	const endTour = useCallback(() => {
		setTourStop(null);
		closeTour();
	}, [closeTour]);

	/**
	 * One app's tile.
	 *
	 * @param app - The app.
	 * @param i - Its place in the entrance cascade, counted across the whole Desktop.
	 * @param gid - The group it is in, when the Desktop has groups (Move to and drag).
	 * @param day1Size - Its Day 1 size, in the Day 1 look (which has no entrance cascade).
	 * @returns The card.
	 */
	const renderCard = (app: DesktopApp, i: number, gid?: string, day1Size?: Day1TileSize): React.ReactElement => (
		<DesktopAppCard
			key={app.id}
			app={app}
			onLaunch={isAgent(app) ? () => launchAgent(app) : launch}
			adapter={isAgent(app) ? agentAdapter : adapter}
			status={statusOf(app.id)}
			allowRemove={allowRemove}
			resolveIcon={resolveIcon}
			animStyle={day1Size ? undefined : reveal.getItemStyle(i)}
			tourDots={tourStop === TILE_MENU_STOP && app.id === menuAppId}
			menuOpen={menuFor === app.id}
			onMenu={(on) => setMenuFor(on ? app.id : null)}
			look={tileStyle}
			day1={day1Size}
			first={found.active && found.firstId === app.id}
			phone={phoneGrid}
			editing={editing}
			onEdit={doc ? () => setEditing((on) => !on) : undefined}
			{...(doc && gid !== undefined ? moveProps(doc, app, gid) : null)}
		/>
	);

	// The "Add apps and agents" tile: with a Catalog to open, the last cell of the grid (of My apps, with groups).
	// Hidden while a search is on, so only matches show.
	const addTile = onAddApps && !found.active && (
		// Raw button: the shell has no tile control (a dashed, tile-sized
		// drop-in for the grid); Button is a text button.
		<button type="button" style={tileStyle === 'icons' ? ADD_TILE_WIDE : S.addTile} onClick={onAddApps} title="Browse the Catalog and add apps and agents to your desktop" {...{ [ADD_ATTR]: '' }}>
			<Plus size={18} style={S.addTileIcon} />
			Add apps and agents
		</button>
	);

	/**
	 * Ends a rename: a new name is saved; none, or the same one, changes nothing.
	 *
	 * @param gid - The group.
	 * @param name - The name typed, or null when cancelled.
	 * @param current - Its name now.
	 */
	const finishRename = (gid: string, name: string | null, current: string): void => {
		setRenaming(null);
		if (name === null || name.trim() === current) return;
		apply((d) => renameGroup(d, gid, name));
	};

	/**
	 * Runs one move and says it for a screen reader: "Moved <app> to <group>."
	 *
	 * @param app - The app moved.
	 * @param move - The edit, giving the new layout (and a new group to name, if one was made).
	 */
	const runMove = (app: DesktopApp, move: (d: LayoutDoc) => { doc: LayoutDoc; renaming?: string } | { error: string }): void => {
		let to = '';
		let renamingId: string | undefined;
		const result = apply((d): EditResult => {
			const next = move(d);
			if ('doc' in next && next.doc !== d) {
				to = next.doc.groups.find((group) => group.apps.some((entry) => entry.id === app.id))?.name ?? '';
				renamingId = next.renaming;
			}
			return next;
		});
		if (!result || !('doc' in result) || !to) return;
		setMoved(`Moved ${app.name} to ${to}.`);
		if (renamingId) setRenaming(renamingId);
	};

	/**
	 * A tile's Move to and drag, on a Desktop with groups.
	 *
	 * @param layoutDoc - The layout on screen.
	 * @param app - The tile's app.
	 * @param gid - The group it is in.
	 * @returns The card's moveTo, drag and editing props.
	 */
	const moveProps = (layoutDoc: LayoutDoc, app: DesktopApp, gid: string) => {
		const here: DropTarget = { gid, before: app.id };
		return {
			editing,
			moveTo: {
				groups: layoutDoc.groups.map((group) => ({ id: group.id, name: group.name })),
				current: gid,
				onMove: (to: string) => runMove(app, (d) => moveApp(d, app.id, to)),
				onNew: () => runMove(app, (d) => dropResult(d, app.id, { well: true })),
			},
			drag: {
				onDragStart: (e: React.DragEvent) => {
					e.dataTransfer.setData(TILE_DND_MIME, app.id);
					// Some browsers start no drag without plain text
					e.dataTransfer.setData('text/plain', app.id);
					e.dataTransfer.effectAllowed = 'move';
					setDrag({ appId: app.id, over: null });
				},
				onDragEnd: () => setDrag(null),
				// Over a tile: the drop lands before it (and not also at the end of its group)
				onDragOver: (e: React.DragEvent) => dragOver(e, here),
				onDrop: (e: React.DragEvent) => dropOn(e, here),
				dragging: drag?.appId === app.id,
				dropBefore: !!drag && drag.appId !== app.id && sameTarget(drag.over, here),
			},
		};
	};

	/**
	 * A tile drag over a place it can land.
	 *
	 * @param e - The drag event.
	 * @param target - Where a drop would land.
	 */
	const dragOver = (e: React.DragEvent, target: DropTarget): void => {
		if (!drag || !isTileDrag(e)) return;
		e.preventDefault();
		e.stopPropagation();
		e.dataTransfer.dropEffect = 'move';
		if (!sameTarget(drag.over, target)) setDrag({ ...drag, over: target });
	};

	/**
	 * A tile dropped: one move, as the drop rules say.
	 *
	 * @param e - The drop event.
	 * @param target - Where it landed.
	 */
	const dropOn = (e: React.DragEvent, target: DropTarget): void => {
		if (!drag || !isTileDrag(e)) return;
		e.preventDefault();
		e.stopPropagation();
		const app = apps.find((a) => a.id === drag.appId);
		setDrag(null);
		if (app) runMove(app, (d) => dropResult(d, app.id, target));
	};

	/** Makes a new group at the end and opens its name for typing. */
	const newGroup = (): void => {
		const id = newGroupId();
		const made = apply((d) => createGroup(d, id));
		if (made && 'doc' in made) setRenaming(id);
	};

	/**
	 * The person's groups, one grid each, in their order: My apps first,
	 * headings once more than one group is drawn, or while editing. A lone
	 * group is never folded away, as it has no heading to open it from.
	 *
	 * @param layoutDoc - The tidy layout.
	 * @returns The groups' column.
	 */
	const renderGroups = (layoutDoc: LayoutDoc): React.ReactElement => {
		const dragging = drag?.appId ?? null;
		const drawn = drawnGroups(ownGroups ?? showGroups(layoutDoc, apps), { editing, dragging });
		const well: DropTarget = { well: true };
		const heading = drawn.length > 1 || editing;
		// Move up and down step over the groups on screen, so not over one a search hides
		const shown = drawn.filter((group) => !found.hiddenGroupIds.has(group.id));
		const drawnIds = shown.map((group) => group.id);
		let index = 0;
		return (
			<div key={reveal.revealKey} style={S.groups}>
				{shown.map((group, g) => {
					// A search opens a folded group with a match for the search only; it offers no fold meanwhile
					const heldOpen = heading && group.collapsed && found.openGroupIds.has(group.id);
					const collapsed = heading && group.collapsed && !heldOpen;
					const end: DropTarget = { gid: group.id, before: null };
					/** One item of the group's menu. */
					const onMenu = (act: GroupAct): void => {
						if (act === 'rename') setRenaming(group.id);
						else if (act === 'collapse') apply((d) => setCollapsed(d, group.id, !collapsed));
						else if (act === 'up' || act === 'down') apply((d) => moveGroup(d, group.id, act === 'up' ? -1 : 1, drawnIds));
						else apply((d) => deleteGroup(d, group.id));
					};
					const controls = {
						editing,
						renaming: renaming === group.id,
						moves: canMoveGroup(layoutDoc, group.id, drawnIds),
						onToggle: heldOpen ? undefined : () => apply((d) => setCollapsed(d, group.id, !collapsed)),
						onRename: (name: string | null) => finishRename(group.id, name, group.name),
						onMenu,
						drop: dragging
							? {
									onDragOver: (e: React.DragEvent) => dragOver(e, end),
									onDrop: (e: React.DragEvent) => dropOn(e, end),
									over: sameTarget(drag?.over ?? null, end),
								}
							: undefined,
					};
					return (
						<DesktopGroup key={group.id} group={group} heading={heading} collapsed={collapsed} gridStyle={gridStyle} style={g > 0 ? S.groupAfter : undefined} controls={controls}>
							{group.apps.filter(shownTile).map((app) => renderCard(app, index++, group.id))}
							{group.mine && addTile}
						</DesktopGroup>
					);
				})}
				{(editing || dragging) && (
					<button
						type="button"
						style={sameTarget(drag?.over ?? null, well) ? { ...S.newGroup, borderColor: 'var(--rr-text-primary)' } : S.newGroup}
						onClick={newGroup}
						onDragOver={(e) => dragOver(e, well)}
						onDrop={(e) => dropOn(e, well)}
					>
						<Plus size={16} style={S.newGroupIcon} aria-hidden="true" />
						{dragging ? COPY.dropNew : COPY.newGroup}
					</button>
				)}
			</div>
		);
	};

	/**
	 * Escape on the Desktop ends editing; not while a name is being typed, and
	 * not from a field or a menu (theirs closes them).
	 *
	 * @param e - The key event.
	 */
	const onRootKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
		if (e.key !== 'Escape' || !editing || renaming !== null) return;
		const target = e.target as Element | null;
		if (target?.closest?.('input, textarea, [role="menu"], [role="dialog"]')) return;
		setEditing(false);
	};

	/**
	 * While editing, a press on the Desktop's empty background ends it (not on a tile, a control, a menu or a sheet).
	 *
	 * @param e - The press.
	 */
	const onRootClick = (e: React.MouseEvent<HTMLDivElement>): void => {
		if (!editing || renaming !== null) return;
		const target = e.target as Element | null;
		if (target?.closest?.('button, input, textarea, a, label, h2, [role="menu"], [role="dialog"], [data-rr-desktop-tile]')) return;
		setEditing(false);
	};

	// Find: Enter opens the first match as its tile would; Esc clears the text, or leaves the field when it is empty
	const onFindKey = (e: React.KeyboardEvent<HTMLInputElement>): void => {
		if (e.key === 'Enter') {
			if (e.nativeEvent.isComposing) return;
			e.preventDefault();
			const app = found.firstId === null ? undefined : apps.find((a) => a.id === found.firstId);
			if (!app) return;
			if (isAgent(app)) launchAgent(app);
			else launch(app.id);
		} else if (e.key === 'Escape') {
			if (findText) setFindText('');
			else e.currentTarget.blur();
		}
	};

	// Find: "Search the Catalog" carries the text when the host can take it; else it just opens the Catalog
	const searchCatalog = onSearchCatalog ? () => onSearchCatalog(findText.trim()) : onAddApps;

	// The pencil and the Find field: one element each, in the header row or in the Day 1 header.
	// The pencil turns into a check while editing (a press ends it); the tip says what a press does.
	const isPhone = windowWidth <= 600;
	// Without room for the plan box's rail, its minimised ring sits at the right of the greeting row
	const ringInHead = inFlow && !open && !day1.layout;
	const editIconPx = isPhone ? 18 : 16;
	const editWords = editing ? COPY.doneEditing : COPY.editDesktop;
	const pencil = doc && (
		<span className={nameIn ? `${EDIT_WRAP} ${NAME_IN}` : EDIT_WRAP}>
			<button
				type="button"
				className={waiting ? `${EDIT_BUTTON} ${EDIT_WAITING}` : EDIT_BUTTON}
				aria-pressed={editing}
				aria-label={editWords}
				onClick={() => setEditing((on) => !on)}
			>
				{editing ? <Check size={editIconPx} aria-hidden="true" /> : <Pencil size={editIconPx} aria-hidden="true" />}
			</button>
			<span className={day1.layout ? `${EDIT_TIP} ${EDIT_TIP_SIDE}` : EDIT_TIP} aria-hidden="true">
				{editWords}
			</span>
		</span>
	);
	const findField = findOn && (
		<InputField
			type="search"
			aria-label="Search Desktop"
			placeholder="Search Desktop"
			autoComplete="off"
			spellCheck={false}
			value={findText}
			onChange={(e) => setFindText(e.target.value)}
			onKeyDown={onFindKey}
			style={FIND_S.field}
		/>
	);

	// The desktop itself: the greeting row, the notice, the host's slot and the cards
	const content = (
		<>
			{/* Day 1: the centred greeting, the pencil after it, Find under it */}
			{day1.layout && (
				<ComposedHeader
					className={entering ? HEAD_ENTER : undefined}
					greeting={greeting}
					greetingAttrs={greetingAttrs}
					afterGreeting={pencil}
					headerEnd={findElsewhere ? undefined : findField}
					layout={day1.layout}
				/>
			)}

			{/* The header: the greeting on one line, the pencil after it, Find at the right */}
			{showHeader && !day1.layout && (
				<div className={entering ? HEAD_ENTER : undefined} style={isPhone ? { ...S.head, ...S.headPhone } : S.head} {...{ [HEADER_ATTR]: '' }}>
					<div style={{ ...S.hello, ...(isPhone ? { flexBasis: '100%' } : null), ...(ringInHead ? { paddingRight: 56 } : null) }}>
						{/* data-rr-private: the greeting carries the user's real first name —
						    session replay masks it and click capture ignores it (home-ui
						    telemetry selectors; see replay.ts maskTextSelector). Hosts add
						    their own masking markers via greetingAttrs; the built-in marker
						    is spread last so it can never be overridden away. */}
						<h1 {...greetingAttrs} data-rr-private="" style={isPhone ? { ...S.greeting, ...S.greetingPhone } : S.greeting}>
							{greeting}
						</h1>
						{pencil}
					</div>
					{findInHeader && <div style={isPhone ? { ...S.tools, ...S.toolsPhone } : S.tools}>{findField}</div>}
					{ringInHead && (
						<div style={S.ring}>
							<PlanTokensCard minimisable windowWidth={windowWidth} />
						</div>
					)}
				</div>
			)}

			{/* The open plan box on its own line under the greeting, when the window is too narrow to hang it */}
			{inFlow && !ringInHead && (
				<div style={day1.layout ? { display: 'flex', justifyContent: 'flex-end', width: '100%' } : S.planLine}>
					<PlanTokensCard minimisable windowWidth={windowWidth} />
				</div>
			)}

			{/* Starter apps the first-use answer could not add, and where to add them */}
			<StarterAddsNotice failed={failedAdds} onDismiss={dismissFailedAdds} />

			{/* The host's content above the cards (its plan, its balance): shown with or without the header, and on an empty desktop */}
			{aboveApps != null && aboveApps !== false && <div style={S.aboveApps}>{aboveApps}</div>}

			{/* Empty state: without the header row (picker/compact surfaces), or with nothing to draw and no way to add */}
			{apps.length === 0 && (!showHeader || (!doc && !onAddApps)) && <p style={S.empty}>{emptyMessage}</p>}

			{/* App grid: with a Catalog to open, it is there even when empty; the add tile is the way to fill it.
			    With the person's groups, one grid per group, My apps first, drawn even on an empty Desktop;
			    the add tile is the last cell of My apps. */}
			{day1.layout ? (
				// Day 1: the one group's tiles as one centred block, no add tile
				<ComposedGrid
					layout={day1.layout}
					apps={(day1Group ? day1Group.apps : apps).filter(shownTile)}
					renderTile={(app, size) => renderCard(app, 0, day1Group?.id, size)}
				/>
			) : (apps.length > 0 || onAddApps || doc) && (
				doc ? (
					renderGroups(doc)
				) : (
					<div key={reveal.revealKey} style={gridStyle}>
						{apps.filter(shownTile).map((app, i) => renderCard(app, i))}
						{addTile}
					</div>
				)
			)}

			{/* Find: when no tile matches, the way to the Catalog with the text; then the team and workspace apps that match but sit in no group */}
			{found.active && found.firstId === null && (
				<div style={FIND_S.none}>
					<p style={FIND_S.noneText}>{`Nothing here called “${findText.trim()}”.`}</p>
					{searchCatalog && (
						<Button variant="ghost" small onClick={searchCatalog}>
							Search the Catalog
						</Button>
					)}
				</div>
			)}
			{found.active && (
				<FindOffDesktop
					rows={offDesktopRows(reachable, findGroups, query, authUser)}
					workspaceName={authUser?.organization?.name}
					resolveIcon={resolveIcon}
					onAdd={(id) => adapter.addApp?.(id)}
				/>
			)}

			{/* Find in the host's own place for it */}
			{findOn && findTarget && createPortal(findField, findTarget)}

			{/* The Desktop's one toast host: drawn into the page body, so where it sits here does not matter */}
			<ToastHost />
			{/* After a move, what moved where, for a screen reader */}
			{doc && (
				<div role="status" style={SR_ONLY}>
					{moved}
				</div>
			)}
		</>
	);

	return (
		<div ref={rootRef} onKeyDown={onRootKey} onClick={onRootClick} style={rail && !day1.composed ? { ...S.root, ...style, paddingRight: reserve } : { ...S.root, ...style }}>
			{/* The org's plan and tokens (subscribe, manage, top up), the same on every host's desktop. Only where
			    the server sells plans (the sign-in reply carries one) and the greeting row is shown. Hung at the
			    window's right edge when the host says where its account button is; else a column of its own at
			    the right, its top level with the greeting, the cards beside it. */}
			{rail && planRail ? (
				<>
					{/* First in the page, so the keyboard reaches it where it shows, at the top; it is fixed, so where it sits here does not move it */}
					<PlanRail anchor={planRail} open={open}>
						<PlanTokensCard minimisable windowWidth={windowWidth} />
					</PlanRail>
					{content}
				</>
			) : inFlow ? (
				content
			) : sideColumn ? (
				<div style={S.withSide}>
					<div style={S.main}>{content}</div>
					<div style={S.side}>
						<PlanTokensCard />
					</div>
				</div>
			) : (
				content
			)}

			{/* First use — the question first; the tour once it is answered */}
			{asking && <FirstUseDialog onAnswer={answer} />}
			{tour && <GuidedTour stops={tour.stops} welcome={tour.welcome} finish={tour.finish} onStop={setTourStop} onClose={endTour} />}
		</div>
	);
};

export default DesktopView;
