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
// "Where do you want to start?" question (when it asks for it), then a
// guided tour of the page. Both are remembered in the workspace's first-use
// record, so each shows once per account. A starter app the answer could not
// add is named in a dismissible banner above the grid, with the Catalog as
// the way to add it; the question itself does not come back.

import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { Check, FolderPlus, Pencil, Plus } from 'lucide-react';
import { useSubscriptions, Banner, Button, ToastHost, showToast, forgetFirstUse, useAppTour, useFirstUse, type FirstUseMode, useOptionalWorkspace, isOrgAdminOf, ConnectionManager, isAgent, installKeyboardMode, PlanBox, shownPlan, useViewportSize, useAuthUser, SHELL_PARTITION, realmPrefsHub, typedPrefs, usePref, type ShellPrefsMap } from 'shell';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup, type IDesktopGroupControls } from './DesktopGroup';
import type { GroupAct } from './GroupMenu';
import { FIND_LINK, FindField } from './FindField';
import { FindOffDesktop } from './FindOffDesktop';
import { findTiles, offDesktopRows, type FindGroup } from './findDesktop';
import { FirstUseDialog, type FirstUseStep, type IFirstUseSetup } from './FirstUseDialog';
import { onOpenAppInfo } from './openAppInfo';
import { MascotGuide } from '../guide';
import { ADD_ATTR, GREETING_ATTR, HEADER_ATTR, TILE_MENU_STOP, desktopTour, firstVisit, tourMenuApp, tourSeen, tourSeenKey, type IDesktopTour } from './desktopTour';
import { StarterLanding, StarterSlot, firstPerch, setTileDown } from './StarterLanding';
import { START_APPS, startAppName, startChanges } from './firstUseApps';
import { COPY, canMoveGroup, createGroup, day1Groups, deleteGroup, drawnGroups, dropResult, moveApp, moveGroup, newGroupId, onShownApps, readLayout, renameGroup, setCollapsed, showGroups, withShownApps, type EditResult, type LayoutDoc, type ShownGroup } from './groups';
import { useDesktopLayout } from './useDesktopLayout';
import { useDeskDrag } from './useDeskDrag';
import { EditBar } from './EditBar';
import { DesktopWallpaper } from './DesktopWallpaper';
import { useWallpaper } from './useWallpaper';
import { PLAIN } from './wallpapers';
import { GROUP, GROUP_IS, injectEditStyles } from './editStyles';
import { EDIT_IN, TILE } from './tileStyles';
import { LAND_MS, LAND_STYLE, injectTileMotion, prefersReducedMotion, useStaggerReveal } from './useStaggerReveal';
import { APP_TRACK_MIN, DESK_CONTENT_MAX, DESK_ROW_GAP, tileGridStyle } from './tileStyle';
import { useTileStyle } from './useTileStyle';
import { createShellDesktopAdapter, defaultLaunch, launchAgent, settleWrite } from './adapter';
import { dayPart } from './greeting';
import { EDIT_BUTTON, EDIT_TIP, EDIT_TIP_SIDE, EDIT_WAITING, EDIT_WRAP, HEAD_ENTER, NAME_IN, PLAN_LINE, PLAN_LINE_CENTRE, PLAN_LINE_PHONE, injectHeaderStyles } from './headerStyles';
import { ComposedGrid, ComposedHeader, day1GridStyle } from './ComposedDesktop';
import { endsDay1, markFirstDay, useArrivals, useComposed } from './useComposed';
import { useFlip } from './useFlip';
import type { Day1Layout, Day1TileSize } from './day1Layout';
import { usePlanBox } from './usePlanBox';
import { MINIMISED_BELOW, PLAN_COLUMN_WIDTH, railOn } from './planLayout';
import { PlanRail, useRailRoom } from './PlanRail';
import type { DesktopAdapter, DesktopApp, DesktopViewProps } from './types';

// =============================================================================
// STYLES
// =============================================================================

/** The gap between the desktop and the plan box (and between them when stacked). */
const DESKTOP_GAP = 32;

/** From this window width (px) the open plan box hangs beside a Day 1 Desktop; narrower, it takes a line under the greeting. */
const DAY1_RAIL_MIN = 1024;

const S = {
	/** Root column — centred content; the HOST supplies padding/background. A one-column grid, so the row gap works in every browser. */
	root: {
		position: 'relative',
		display: 'grid',
		gridAutoColumns: 'minmax(0, 1fr)',
		justifyItems: 'center',
		rowGap: DESK_ROW_GAP,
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
		maxWidth: DESK_CONTENT_MAX,
		boxSizing: 'border-box' as const,
	} as CSSProperties,

	/** On a phone the header wraps, and sits 24px above the groups (the root's row gap is 32). */
	headPhone: {
		flexWrap: 'wrap' as const,
		marginBottom: -8,
	} as CSSProperties,

	/** On a phone with more under the greeting (the open plan box): the greeting sits at the header's top. */
	headPhoneTop: {
		alignItems: 'flex-start',
	} as CSSProperties,

	/** On a phone while editing: the header keeps a line under the greeting for its tools, so it is 4px taller and the greeting sits at its top. */
	headPhoneEditing: {
		minHeight: 44,
		alignItems: 'flex-start',
	} as CSSProperties,

	/** The greeting and the pencil right after it, on one line. */
	hello: {
		flex: 1,
		minWidth: 0,
		display: 'flex',
		alignItems: 'center',
	} as CSSProperties,

	/** The greeting and its pencil, hugged. */
	words: { display: 'flex', alignItems: 'center', minWidth: 0, flex: '0 1 auto' } as CSSProperties,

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
		// A long name with no space breaks instead of running off a narrow window
		overflowWrap: 'anywhere',
	} as CSSProperties,

	/** The greeting on a phone. */
	greetingPhone: {
		fontSize: 24,
		lineHeight: 1.2,
		letterSpacing: -0.4,
	} as CSSProperties,

	/** Find at the right of the header (margins, not flexbox gap). */
	tools: {
		flex: 'none',
		marginLeft: 16,
	} as CSSProperties,

	/** Find on a phone: its icon at the right of the greeting. */
	toolsPhone: {
		marginLeft: 8,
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
		maxWidth: DESK_CONTENT_MAX,
		marginTop: -16,
	} as CSSProperties,

	/** On a phone: 12px under the greeting's line (the header sits 24px above what follows it), 24px above the apps. */
	planLinePhone: {
		marginTop: -20,
		marginBottom: -8,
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
		maxWidth: DESK_CONTENT_MAX + 2 * DESKTOP_GAP + PLAN_COLUMN_WIDTH,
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
		maxWidth: DESK_CONTENT_MAX,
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
		maxWidth: DESK_CONTENT_MAX,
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
		maxWidth: DESK_CONTENT_MAX,
	} as CSSProperties,
};

/** Icons: the add tile keeps its look and spans two cells, so its words fit. */
const ADD_TILE_WIDE: CSSProperties = { ...S.addTile, gridColumn: 'span 2' };
/** Find's line when no tile matches: one sentence, with Search the Catalog as a link in it. */
const FIND_S = {
	none: {
		width: '100%',
		maxWidth: DESK_CONTENT_MAX,
		margin: 0,
		padding: '0 8px',
		boxSizing: 'border-box' as const,
		fontSize: 13,
		lineHeight: 1.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
};

/** Visually hidden: the line a screen reader hears after a move. */
const SR_ONLY: CSSProperties = { position: 'absolute', width: 1, height: 1, margin: -1, padding: 0, overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap', border: 0 };

/** No tile removed here yet. */
const NONE_REMOVED: ReadonlySet<string> = new Set();

/** How long a removed tile stays away after its removal settles while the server still lists it, in ms. */
const REMOVE_GRACE_MS = 4000;

/** How long the tour waits at most for the first-use answer's starter tiles to arrive. */
const START_WAIT_MS = 8000;

/** A to Z by name, then by id: the order of a Desktop nobody has arranged (the server's, and the host's). */
function byName(a: { id: string; name?: string }, b: { id: string; name?: string }): number {
	const x = (a.name ?? '').toLowerCase();
	const y = (b.name ?? '').toLowerCase();
	return x < y ? -1 : x > y ? 1 : a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
}

/**
 * The tiles with the places kept for apps on their way, each where its tile
 * will land: A to Z among the others on a Desktop nobody has arranged (the
 * order the server gives it), at the end once the person has arranged it.
 *
 * @param apps - The tiles on the Desktop, in the host's order.
 * @param kept - The places to keep.
 * @param unarranged - True when no arrangement of the person's is stored.
 * @returns The tiles and the places, in drawing order.
 */
export function withKeptPlaces<A extends { id: string; name?: string }>(apps: readonly A[], kept: readonly A[], unarranged: boolean): A[] {
	const sorted = unarranged && apps.every((app, i) => i === 0 || byName(apps[i - 1], app) <= 0);
	return sorted ? [...apps, ...kept].sort(byName) : [...apps, ...kept];
}

/** How long a starter app's place is kept for it; after that the place goes and a notice says it has not arrived. */
const SLOT_KEEP_MS = 20000;

/** The app the last card of a first tour offers to open. */
const BUILDER_ID = 'rocketride.pipeBuilder';

/** The host's stop on its account button. */
const ACCOUNT_STOP = 'account';

/** No starter app is on its way (a stable reference). */
const NO_IDS: readonly string[] = [];

/** The tile inside a kept place: it gives the place its size and is never seen or pressed. */
const UNSEEN: CSSProperties = { visibility: 'hidden' };
const NO_ADAPTER: DesktopAdapter = {};
const NO_REMOVAL = (): void => {};

/** A host that passes no tour stops of its own (a stable reference, so the tour is not rebuilt each render). */
const NO_STOPS: readonly never[] = [];

/** The line in an empty My apps when nothing else is on the Desktop. */
const EMPTY_MINE = 'Add from the Catalog, or drag something here';

/** A slim line on its way out: the group as it was drawn, and the group it was drawn before (null: last). */
interface ClosingLine {
	group: ShownGroup<DesktopApp>;
	next: string | null;
}

// =============================================================================
// FIRST-USE ANSWER
// =============================================================================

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
	return `${names} could not be added to your Desktop. You can add ${them} from the Catalog.`;
}

/**
 * The sentence naming the starter apps that have not arrived in time.
 *
 * @param late - Their ids (at least one).
 * @returns The message.
 */
function starterLateMessage(late: readonly string[]): string {
	const named = late.map(startAppName);
	const names = named.length === 1 ? named[0] : `${named.slice(0, -1).join(', ')} and ${named[named.length - 1]}`;
	return `${names} ${late.length === 1 ? 'has' : 'have'} not been added yet. If ${late.length === 1 ? 'it does' : 'they do'} not appear, add ${late.length === 1 ? 'it' : 'them'} from the Catalog.`;
}

/** The starter apps the tour is waiting for: the ones being added, and whether every add has settled. */
export interface IStartWait {
	ids: readonly string[];
	settled: boolean;
}

/**
 * Whether the tour must wait: for the first-use window, for the starter
 * apps (their adds to settle and their tiles to be on the Desktop), and for
 * those tiles to be set down. A tour that opened sooner pointed at tiles
 * that were still moving, or not drawn yet.
 *
 * @param o - The window is open; the starter apps awaited (null: none, or the wait ran out); the tiles on the Desktop; a landing is under way.
 * @returns True while the tour stays closed.
 */
export function tourWaits(o: { window: boolean; wait: IStartWait | null; onDesktop: readonly string[]; landing: boolean }): boolean {
	if (o.window || o.landing) return true;
	return !!o.wait && (!o.wait.settled || o.wait.ids.some((id) => !o.onDesktop.includes(id)));
}

/** Props for {@link StarterAddsNotice}. */
export interface IStarterAddsNoticeProps {
	/** The starter apps whose add failed; none draws nothing. */
	failed: readonly string[];
	/** The starter apps that have not arrived in time (their adds may still land). */
	late?: readonly string[];
	/** Hides the notice. */
	onDismiss: () => void;
	/** Its box, when not the grid's width (on Day 1 the centred block's, clear of the plan box). */
	style?: CSSProperties;
}

/**
 * The notice a failed first-use add leaves on the desktop: which starter
 * apps did not land, and where to add them.
 *
 * @param props - {@link IStarterAddsNoticeProps}.
 * @returns The banner, or null when every add landed.
 */
export function StarterAddsNotice({ failed, late = NO_IDS, onDismiss, style }: IStarterAddsNoticeProps): React.ReactElement | null {
	if (failed.length === 0 && late.length === 0) return null;
	// an add that fails after its place was given up is named once, as failed
	const waiting = late.filter((id) => !failed.includes(id));
	const text = [failed.length > 0 ? starterAddsMessage(failed) : '', waiting.length > 0 ? starterLateMessage(waiting) : ''].filter(Boolean).join(' ');
	return (
		<div style={style ?? S.notice}>
			<Banner variant="warning">
				<div style={S.noticeRow}>
					<span style={S.noticeText}>{text}</span>
					<Button variant="secondary" small onClick={onDismiss}>
						Dismiss
					</Button>
				</div>
			</Banner>
		</div>
	);
}

// =============================================================================
// FIRST-USE NAME
// =============================================================================

/** The first-use record's key for "the name step is done". */
const NAMED_KEY = 'named';

/** The identity fields the name step reads and writes. */
interface NameIdentity {
	displayName?: string;
	preferredUsername?: string;
	givenName?: string;
	familyName?: string;
	email?: string;
	phoneNumber?: string;
	locale?: string;
}

/**
 * The name the sign-in already has, to start the name step with. An invite
 * that carried no name holds the email in its place, which is not a name.
 *
 * @param who - The signed-in identity.
 * @returns The name, or '' when there is none.
 */
function givenNameOf(who: NameIdentity | null | undefined): string {
	const name = (who?.displayName ?? '').trim();
	return name.includes('@') ? '' : name;
}

/**
 * Saves the name from the name step to the person's profile: the full name,
 * its first word as the given name and the rest as the family name. The name
 * step does not come back for a failed save: the Desktop says so and offers
 * to try again.
 *
 * @param name - The confirmed name.
 * @param who - The signed-in identity (its other fields are sent as they are).
 * @returns True when the name was saved.
 */
async function saveName(name: string, who: NameIdentity): Promise<boolean> {
	const words = name.split(' ').filter(Boolean);
	try {
		const client = ConnectionManager.getInstance().getClient();
		if (!client) return false;
		await client.account.updateProfile({
			displayName: name,
			givenName: words[0] ?? name,
			familyName: words.slice(1).join(' '),
			preferredUsername: who.preferredUsername ?? '',
			email: who.email ?? '',
			phoneNumber: who.phoneNumber ?? '',
			locale: who.locale ?? '',
		});
		return true;
	} catch (err) {
		console.log('[desktop] saving the name failed:', err);
		return false;
	}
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
	apps: allApps,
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
	const hasPlanBox = showHeader && !!shownPlan(authUser?.platformPlan);
	// With the host's anchor and room for it, the box hangs at the window's right edge under the account
	// button and the content keeps clear of the open card; with the anchor but too narrow a window, it takes
	// its own line under the greeting. Without an anchor (older hosts, or a host whose account button is hidden
	// on a narrow window) it keeps its column beside the desktop on a wide window, else its own line too.
	const viewport = useViewportSize();
	const windowWidth = viewport.w;
	const railRoomy = hasPlanBox && railOn(planRail, windowWidth);
	const fold = usePlanBox(windowWidth);
	// The stop the tour is on (the tile-menu stop shows one tile's dots; the account stop tucks the plan box away)
	const [tourStop, setTourStop] = useState<string | null>(null);
	const open = !fold.minimised;
	const rootRef = useRef<HTMLDivElement>(null);

	// The person's groups, where the sign-in reply carries them (read
	// structurally). Without them the Desktop is the one grid. Memoised so the
	// document keeps its identity between renders.
	const rawLayout = (authUser as { desktopLayout?: unknown } | null)?.desktopLayout;
	const layout = useMemo(() => (showHeader ? readLayout(rawLayout) : null), [showHeader, rawLayout]);
	// The groups on screen: the server's, or the person's own copy while a change of theirs is saved
	const { doc, apply } = useDesktopLayout(layout);

	// Apps that arrived since the Desktop last drew land with a small drop (an add here or on another page, a
	// team's app). One that ends the Day 1 look from another page waits: the Desktop comes back as it was,
	// without it, and makes the change once its tiles have settled in.
	const workspaceId = authUser?.defaultOrgId ?? '';
	const arrivals = useArrivals(workspaceId, allApps.map((app) => app.id), LAND_MS);
	const [deferIds, setDeferIds] = useState<ReadonlySet<string> | null>(() => {
		if (!composed || !showHeader || arrivals.atMount.length === 0 || prefersReducedMotion()) return null;
		const shown = layout ? day1Groups(showGroups(layout, allApps)) : null;
		const groups = shown ? shown.map((group) => ({ id: group.id, n: group.apps.length })) : [{ id: 'all', n: allApps.length }];
		return endsDay1({ workspaceId, size: viewport, groups, n: allApps.length - arrivals.atMount.length }) ? new Set(arrivals.atMount) : null;
	});
	const deferred = useRef(deferIds);
	useEffect(() => {
		if (!deferIds) return;
		const timer = setTimeout(() => setDeferIds(null), 480);
		return () => clearTimeout(timer);
	}, [deferIds]);
	// Tiles removed here leave at once, so the gap closes as the icon vanishes; one the server still lists a
	// while after its removal settles comes back (the removal did not take)
	const [removed, setRemoved] = useState<ReadonlySet<string>>(NONE_REMOVED);
	const listed = useRef(allApps);
	listed.current = allApps;
	useEffect(() => {
		setRemoved((was) => (was.size > 0 && [...was].some((id) => !allApps.some((app) => app.id === id)) ? new Set([...was].filter((id) => allApps.some((app) => app.id === id))) : was));
	}, [allApps]);
	const onRemoved = useCallback((appId: string, removal: Promise<void>) => {
		setRemoved((was) => new Set(was).add(appId));
		const restore = (): void => {
			setRemoved((was) => {
				const next = new Set(was);
				next.delete(appId);
				return next;
			});
		};
		// Refused: the tile comes back now. Taken: it comes back only if the list still has it after a while
		const back = (): void => {
			setTimeout(() => {
				if (listed.current.some((app) => app.id === appId)) restore();
			}, REMOVE_GRACE_MS);
		};
		removal.then(back, restore);
	}, []);
	const realApps = useMemo(() => (deferIds || removed.size > 0 ? allApps.filter((app) => !deferIds?.has(app.id) && !removed.has(app.id)) : allApps), [allApps, deferIds, removed]);
	// The starter apps on their way after the name step: each has its place on the Desktop before it arrives, so
	// nothing shifts when it does. `slots` are the ones being added; `openSlots` adds the ones that will be
	// (while the name step is still up). A place is drawn as a tile (StarterSlot), so every layout counts it.
	const [slots, setSlots] = useState<readonly string[]>(NO_IDS);
	// The starter apps the first-use answer could not add. A place is given up in the same draw that says so,
	// so the notice and the place's going are one change, not two.
	const [failedAdds, setFailedAdds] = useState<string[]>([]);
	const [preSlots, setPreSlots] = useState<readonly string[]>(NO_IDS);
	// A place is kept where its tile will land. On a Desktop nobody has arranged (no stored groups: none sent,
	// or `rev` 0) the server and the host order the tiles A to Z, so the place goes in by name; once the
	// person has arranged it, a new tile is added at the end, and so is its place.
	const unarranged = !layout || !((layout.rev ?? 0) > 0);
	const { apps, slotIds } = useMemo(() => {
		const ids = [...preSlots, ...slots].filter((id, i, all) => all.indexOf(id) === i && !failedAdds.includes(id) && !realApps.some((app) => app.id === id));
		if (ids.length === 0) return { apps: realApps, slotIds: new Set<string>(NO_IDS) };
		const kept = ids.map((id): DesktopApp => ({ id, moduleId: id, name: startAppName(id) }));
		return { apps: withKeptPlaces(realApps, kept, unarranged), slotIds: new Set(ids) };
	}, [realApps, slots, preSlots, unarranged, failedAdds]);
	// The tiles now, for the console's first-visit reset (rrFirstUse), which reads them when it is called
	const appsRef = useRef(realApps);
	appsRef.current = realApps;
	// Editing (the pencil): every group drawn, headings always, the "New group" well; and the group being renamed
	const [editing, setEditing] = useState(false);
	const [renaming, setRenaming] = useState<string | null>(null);
	// The one tile whose menu is open
	const [menuFor, setMenuFor] = useState<string | null>(null);
	// The line a screen reader hears after a move
	const [moved, setMoved] = useState('');
	// For a moment after edit mode starts, the minus and the dots pop in and the New group well fades in
	const [editIn, setEditIn] = useState(false);
	// Counts changes of place, so the tiles and headings slide to their new places
	const [moves, setMoves] = useState(0);
	const bumpMoves = useCallback(() => setMoves((n) => n + 1), []);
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
	useEffect(() => {
		if (!editing) return setEditIn(false);
		setEditIn(true);
		const timer = setTimeout(() => setEditIn(false), 480);
		return () => clearTimeout(timer);
	}, [editing]);
	// Groups made with "+ New group" this time: one still empty when its naming is cancelled, or when edit mode ends, goes again
	const madeGroups = useRef<Set<string>>(new Set());
	const dropIfEmpty = (ids: readonly string[]): void => {
		apply((d) => {
			let next = d;
			for (const id of ids) {
				if (next.groups.find((group) => group.id === id)?.apps.length !== 0) continue;
				const result = deleteGroup(next, id);
				if ('doc' in result) next = result.doc;
			}
			// No "Deleted" toast: the person never kept it
			return { doc: next };
		});
	};
	// Edit mode ended (Done, Escape, a tour step): nothing is being named any more
	useEffect(() => {
		if (editing) return;
		setRenaming(null);
		if (madeGroups.current.size === 0) return;
		const ids = Array.from(madeGroups.current);
		madeGroups.current.clear();
		dropIfEmpty(ids);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- runs only when edit mode starts or ends
	}, [editing]);

	// Find: names only, over every group (a collapsed one opens for the search
	// only; nothing is saved). On only with the header row; off, the text is
	// never read, so the Desktop draws as it always has.
	const findOn = find && showHeader;
	// The host has a place of its own for the field (given, even while still null): then it is not drawn in the header
	const findElsewhere = findTarget !== undefined;
	const findInHeader = findOn && !findElsewhere;
	const [findText, setFindText] = useState('');
	const query = findOn ? findText : '';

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
			const next = onShownApps(d, apps, move);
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

	// Hold and drag: tiles and group headings, with the pointer or a finger
	// A drag works on the document holding every drawn tile, so its preview and its drop land where the tiles show
	const dragDoc = useMemo(() => (doc ? withShownApps(doc, apps) : null), [doc, apps]);
	const { drag, cue, dragging: dragNow, pressTile, pressGroup } = useDeskDrag({
		rootRef,
		doc: dragDoc,
		editing,
		setEditing,
		blocked: renaming !== null || query.trim() !== '',
		apply: (op) => apply((d) => onShownApps(d, apps, op)),
		toNewGroup: (appId) => {
			const app = apps.find((a) => a.id === appId);
			if (app) runMove(app, (d) => dropResult(d, appId, { well: true }));
		},
		announce: setMoved,
		nameOf: (kind, id) => (kind === 'tile' ? (apps.find((a) => a.id === id)?.name ?? '') : (doc?.groups.find((g) => g.id === id)?.name ?? '')),
		menu: setMenuFor,
		onReorder: bumpMoves,
	});
	// The groups as drawn: the drag's preview while one is under way
	const shownDoc = drag?.preview ?? doc;
	// The groups as the person placed them (no edit-only groups), shared by Find, Day 1 and the drawn groups
	const ownGroups = useMemo(() => {
		if (!shownDoc) return null;
		const shown = showGroups(shownDoc, apps);
		// showGroups puts what the document does not hold at the end of My apps. A kept place goes where the
		// server will put its tile: on a Desktop nobody has arranged, A to Z among the others.
		if (slotIds.size === 0 || !unarranged) return shown;
		return shown.map((group) => (group.mine && group.apps.some((app) => slotIds.has(app.id)) ? { ...group, apps: [...group.apps].sort(byName) } : group));
	}, [shownDoc, apps, slotIds, unarranged]);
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

	// Asked from outside the Desktop (the bell) to show an app's Info. Its tile shows it, so a search that hides the tile ends first.
	const [infoFor, setInfoFor] = useState<string | null>(null);
	useEffect(
		() =>
			onOpenAppInfo((id) => {
				if (!apps.some((app) => app.id === id)) return false;
				if (!found.visibleIds.has(id)) setFindText('');
				setInfoFor(id);
				return true;
			}),
		[apps, found.visibleIds],
	);

	// The header's rules (the pencil's hover and tip, the fades), the groups' and edit mode's, and focus rings for keyboard use only
	injectHeaderStyles();
	injectEditStyles();
	// The wallpaper, and whether it is drawn in the Desktop's own box
	const [wallpaper] = useWallpaper();
	const [wallInline, setWallInline] = useState(false);
	useEffect(() => installKeyboardMode(), []);

	// --- First use: the window (the name, then the question or what was set up), then the tour ----
	// Both wait for the workspace file: until it is read the record is unknown,
	// and a returning user must not see either flash. The tour is remembered
	// under the id of the app hosting this desktop, as any app's would be, and
	// that app's account menu offers it again ("Tour").
	const record = useFirstUse();
	const hostAppId = useOptionalWorkspace()?.activeAppId ?? '';
	const welcome = !!firstUse?.welcome;
	// A person invited into someone else's workspace hears what was set up for them instead of the question
	const invited = welcome && !isOrgAdminOf(authUser);
	// A first visit: nothing answered and the tour never ended. "Tour" in the account menu clears only the tour's
	// own flag, so the record must say elsewhere that the tour has ended once. That mark is written here, as
	// soon as the record shows the tour's flag set: right after the tour closes, and on load for a record whose
	// tour ended before the mark existed. (A write of its own, after the tour's: two writes to the record in one
	// tick can be answered out of step, and the tour would flicker open.) Without the mark a record with no
	// answer (an invited person, an older account) took the menu's Tour for a first visit, name step and all.
	// Read from the record itself as well: the menu's Tour leaves the tour's flag there, cleared, which a flag
	// never set does not look like.
	const shellPrefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const rawRecord = usePref(shellPrefs, 'firstUse');
	const visit = useMemo(() => ({ ready: record.ready, mode: record.mode, isFirstUse: record.isFirstUse, asked: !!hostAppId && rawRecord?.[hostAppId] === false }), [record, rawRecord, hostAppId]);
	const tourEnded = useRef(false);
	const seenKey = tourSeenKey(hostAppId);
	useEffect(() => {
		if (!firstUse || !record.ready || !hostAppId) return;
		if (!record.isFirstUse(hostAppId) && record.isFirstUse(seenKey)) record.markUsed(seenKey);
	}, [firstUse, record, hostAppId, seenKey]);
	const fresh = firstVisit(visit, hostAppId) && !tourEnded.current;
	const askMode = !!firstUse?.askMode;
	const wanted = useMemo<FirstUseStep[]>(() => {
		const out: FirstUseStep[] = [];
		if (welcome && fresh && record.isFirstUse(NAMED_KEY)) out.push('name');
		if (invited) {
			if (fresh) out.push('setup');
		} else if (askMode && record.ready && hostAppId && !record.mode) out.push('role');
		return out;
	}, [welcome, fresh, invited, askMode, record, hostAppId]);
	// The steps are fixed when the window opens, so giving one answer never takes a step out from under the person
	const [flow, setFlow] = useState<readonly FirstUseStep[] | 'done' | null>(null);
	const steps = flow === 'done' ? null : (flow ?? (wanted.length > 0 ? wanted : null));
	useEffect(() => {
		if (flow === null && wanted.length > 0) setFlow(wanted);
	}, [flow, wanted]);
	const [stepNow, setStepNow] = useState<FirstUseStep | null>(null);
	// The window is closing for good after Continue: the name is given, so the greeting shows it while the window goes
	const [windowLeaving, setWindowLeaving] = useState(false);
	const nameOpen = !!steps && (stepNow ?? steps[0]) === 'name' && !windowLeaving;
	// The name the person confirmed, shown until the host's own catches up with it
	const [confirmed, setConfirmed] = useState<string | null>(null);
	const hostName = useRef(greetingName);
	useEffect(() => {
		if (hostName.current !== greetingName) setConfirmed(null);
		hostName.current = greetingName;
	}, [greetingName]);
	// The host draws its avatar without initials while the name step is up
	const onNameWaitingRef = useRef(firstUse?.onNameWaiting);
	onNameWaitingRef.current = firstUse?.onNameWaiting;
	const toldOpen = useRef(false);
	useEffect(() => {
		if (toldOpen.current === nameOpen) return;
		toldOpen.current = nameOpen;
		onNameWaitingRef.current?.(nameOpen, nameOpen ? undefined : (confirmed ?? undefined));
	}, [nameOpen, confirmed]);

	// The greeting: the part of the day, then the first name. While the name step is open the
	// name is left out and the pencil hidden; when the person gives it, both fade in.
	const waiting = (nameWaiting || nameOpen) && greetingOverride === undefined;
	const firstName = waiting ? undefined : (confirmed ? confirmed.split(' ')[0] : greetingName) || undefined;
	const wasWaiting = useRef(waiting);
	const [nameIn, setNameIn] = useState(false);
	useEffect(() => {
		if (wasWaiting.current && !waiting) setNameIn(true);
		wasWaiting.current = waiting;
	}, [waiting]);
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
	// The Desktop enters when it mounts and when its first apps arrive: the header fades in and the tiles
	// settle in one after another (not when it changes look later)
	const populated = apps.length > 0;
	const [entering, setEntering] = useState(true);
	const wasPopulated = useRef(populated);
	useEffect(() => {
		if (populated && !wasPopulated.current) setEntering(true);
		wasPopulated.current = populated;
	}, [populated]);
	useEffect(() => {
		if (!entering) return;
		const timer = setTimeout(() => setEntering(false), 700);
		return () => clearTimeout(timer);
	}, [entering]);
	const reveal = useStaggerReveal(populated ? 'apps' : 'empty', entering);
	injectTileMotion();

	// Tile style: Details (cards) or Icons, the person's choice in Settings > Appearance
	const [tileStyle] = useTileStyle();
	const phoneGrid = windowWidth <= 600;
	const gridStyle = useMemo(() => tileGridStyle(tileStyle, phoneGrid), [tileStyle, phoneGrid]);

	// Day 1: one group of up to six apps draws centred, the greeting sized to
	// the window. Derived, never stored: it holds while the Desktop is edited,
	// searched or dragged in (every group with tiles then draws inside the
	// block, so a moved tile stays on screen), and is weighed again when that
	// ends. A group of only team or workspace apps the server made counts with My apps.
	const d1Shown = useMemo(() => (ownGroups ? day1Groups(ownGroups) : null), [ownGroups]);
	const d1Counts = useMemo(() => (d1Shown ? d1Shown.map((group) => ({ id: group.id, n: group.apps.length })) : [{ id: 'all', n: apps.length }]), [d1Shown, apps.length]);
	// Its blocks: the groups with tiles (one, unless frozen), else the Desktop's own order without groups
	const d1Blocks = d1Shown ? d1Shown.filter((group) => group.apps.length > 0) : null;
	const frozen = editing || query.trim() !== '' || drag !== null;
	/** The group an app is in, for Move to and drag (Day 1 may draw it in My apps' block). */
	const gidOf = (id: string): string | undefined => ownGroups?.find((group) => group.apps.some((app) => app.id === id))?.id;
	const day1 = useComposed({
		workspaceId: authUser?.defaultOrgId ?? '',
		live: viewport,
		groups: d1Counts,
		// Sized from the tiles drawn, before Find filters them (so typing never reflows)
		n: d1Blocks ? Math.max(0, ...d1Blocks.map((group) => group.apps.length)) : apps.length,
		frozen,
		// Day 1 is sized to the window, so never inside the side column, which takes part of it
		enabled: composed && showHeader && !(hasPlanBox && !planRail && windowWidth >= MINIMISED_BELOW),
		planOpen: railRoomy && open,
		style: tileStyle,
	});
	// On Day 1 under 1024px wide the centred greeting and apps cannot give up the open card's width on both
	// sides, so the open card takes its own line under the greeting there; minimised, the ring keeps its spot
	const rail = railRoomy && !(day1.layout && open && windowWidth < DAY1_RAIL_MIN);
	const inFlow = hasPlanBox && !rail && (!!planRail || windowWidth < MINIMISED_BELOW);
	// Where the box is drawn: the rail; without room for it, its own line under the greeting, or minimised, its ring at
	// the right of the greeting row; else the column beside the Desktop, which keeps it open
	// While the tour is on the account button, the open box folds to its ring: the button is right above it, so
	// the tour's card would otherwise lie on top of it. Only how the box is drawn changes: the Desktop keeps the
	// room it gave the open box, so nothing else moves, and the person's own choice is not touched.
	const planTucked = tourStop === ACCOUNT_STOP && open;
	const planAt = rail ? 'rail' : inFlow ? (open ? 'line' : 'head') : hasPlanBox ? 'side' : null;
	const planBox = planAt === 'side' ? <PlanBox /> : <PlanBox minimised={fold.minimised || planTucked} onMinimise={fold.onMinimise} instant={fold.instant && !planTucked} foldRef={fold.foldRef} />;
	const planOpen = rail && open;
	// The root takes the rail's room (margin and padding) only outside the Day 1 look
	const railShift = rail && !day1.composed;
	const room = useRailRoom(rootRef, rail ? planRail : undefined, open, windowWidth, railShift);

	// Motion: the Day 1 look ending or coming back, a tile style swap and the plan box opening or minimising glide;
	// a remove, a move or a group folding slides what moved; reduced motion is instant
	const order = useMemo(() => (ownGroups ? ownGroups.map((group) => `${group.id}:${group.apps.map((app) => app.id).join(',')}`).join('|') : apps.map((app) => app.id).join(',')), [ownGroups, apps]);
	useFlip(rootRef, { composed: day1.composed, style: tileStyle, planOpen, planPref: fold.pref, moves, order });
	// The starter apps the first-use answer is adding: the tour waits until their writes settle and their
	// tiles are on the Desktop (they arrive later, with the account's next update), so it can name them all
	const [startWait, setStartWait] = useState<IStartWait | null>(null);
	const onDesktop = useMemo(() => realApps.map((a) => a.id), [realApps]);
	const starting = tourWaits({ window: false, wait: startWait, onDesktop, landing: false });
	const waitingStart = startWait !== null;
	useEffect(() => {
		if (!waitingStart) return;
		// A tile that never arrives must not keep the tour away for good
		const timer = setTimeout(() => setStartWait(null), START_WAIT_MS);
		return () => clearTimeout(timer);
	}, [waitingStart]);
	// The role question is hidden for now: with welcome on and askMode off, a person in their own workspace
	// starts with START_APPS.builder after the name step, and the tour runs as for "Build your own". Invited
	// people and hosts without welcome (hello-ui) are untouched.
	const autoStart = welcome && !askMode && !invited;
	// From the window to the tour, one mascot (StarterLanding): it starts where the window's stood, sets the
	// starter tiles down as they arrive, and ends on the tour's first stop. `done` once the tour may open.
	const [landing, setLanding] = useState<{ from: { left: number; top: number; width: number; height: number } | null; done: boolean } | null>(null);
	/** The starter apps of this visit's start; the ones a place was kept for; and the ones set down in it. */
	const startIds = useRef<readonly string[]>(NO_IDS);
	const awaited = useRef(new Set<string>());
	const setDown = useRef(new Set<string>());
	slotIds.forEach((id) => awaited.current.add(id));
	// A tile whose place was kept is set down in it as it is drawn: the same way with the mascot beside it
	// (the landing) or after the tour has opened, whenever the tile comes
	const settling = useRef<(() => void)[]>([]);
	useLayoutEffect(() => {
		for (const id of onDesktop) {
			if (!awaited.current.has(id) || setDown.current.has(id)) continue;
			setDown.current.add(id);
			const stop = setTileDown(id);
			if (stop) settling.current.push(stop);
		}
	}, [onDesktop]);
	useEffect(() => {
		const running = settling.current;
		return () => {
			running.forEach((stop) => stop());
		};
	}, []);
	// The tour waits for the steps (the name step among them), then for the starter tiles to be on the Desktop
	// and set down: the name step's Continue starts the adds and the landing in the handler that closes the
	// window, so one hold takes over from the other with no gap
	const appTour = useAppTour(firstUse ? hostAppId : '', tourWaits({ window: !!steps, wait: startWait, onDesktop, landing: !!landing && !landing.done }));
	const touring = appTour.open;
	// The stop the tour is on (the tile-menu stop shows one tile's dots), and its place among the stops
	const [tourAt, setTourAt] = useState(-1);

	// The starter apps the first-use answer could not add, and the ones that have not arrived in time: shown
	// until dismissed, since a refused add does not bring the question back
	const [lateAdds, setLateAdds] = useState<readonly string[]>(NO_IDS);
	const dismissFailedAdds = useCallback(() => {
		setFailedAdds([]);
		setLateAdds(NO_IDS);
	}, []);
	// A place is given up when its app arrives or its add fails; one still empty after a long while goes, with a notice
	useEffect(() => {
		if (slots.length === 0) return;
		const open = slots.filter((id) => !onDesktop.includes(id) && !failedAdds.includes(id));
		if (open.length !== slots.length) setSlots(open.length === 0 ? NO_IDS : open);
	}, [slots, onDesktop, failedAdds]);
	const slotsOpen = slots.length > 0;
	useEffect(() => {
		if (!slotsOpen) return;
		const timer = setTimeout(() => {
			setSlots((open) => {
				if (open.length > 0) setLateAdds(open);
				return NO_IDS;
			});
		}, SLOT_KEEP_MS);
		return () => clearTimeout(timer);
	}, [slotsOpen]);
	// A late app that arrives after all is no longer late
	useEffect(() => {
		if (lateAdds.length === 0 || !lateAdds.some((id) => onDesktop.includes(id))) return;
		setLateAdds((late) => late.filter((id) => !onDesktop.includes(id)));
	}, [lateAdds, onDesktop]);
	// While the name step is up on a first visit, the starter apps that Continue will add already have their places
	const willStart = autoStart && fresh && !!steps && !record.mode;
	useEffect(() => {
		const ids = willStart ? startChanges('builder', onDesktop).add : NO_IDS;
		setPreSlots((was) => (was.join('\n') === ids.join('\n') ? was : ids));
	}, [willStart, onDesktop]);

	// A name that could not be saved: said on the Desktop, with a way to try again
	const [unsavedName, setUnsavedName] = useState<string | null>(null);
	const keepName = useCallback(
		(name: string) => {
			if (!authUser) return;
			void saveName(name, authUser).then((saved) => {
				setUnsavedName(saved ? null : name);
				if (saved) setUnsaved((n) => n + 1);
			});
		},
		[authUser],
	);
	// Counts saves that landed after a failed one, so "Name saved." is said once for each
	const [unsaved, setUnsaved] = useState(0);
	const retried = useRef(false);
	useEffect(() => {
		if (unsaved > 0 && retried.current) showToast('Name saved.');
		retried.current = false;
	}, [unsaved]);

	/**
	 * The first-use answer: remember it, then start the desktop from it.
	 *
	 * @param mode - The answer.
	 * @param keepWindow - The window closes by itself (the name step's Continue): it is not taken away here.
	 */
	const answer = useCallback(
		(mode: FirstUseMode, keepWindow = false) => {
			const desktop = realApps.map((a) => a.id);
			const add = startChanges(mode, desktop).add;
			// A first day: the starter apps may start Day 1 with as many as fit
			markFirstDay(authUser?.defaultOrgId ?? '');
			if (!keepWindow) setFlow('done');
			startIds.current = add;
			setSlots(add.length === 0 ? NO_IDS : add);
			setStartWait({ ids: add, settled: false });
			void startDesktop(mode, desktop, adapter, record.setMode).then((failed) => {
				setFailedAdds(failed);
				setStartWait((wait) => wait && { ids: wait.ids.filter((id) => !failed.includes(id)), settled: true });
			});
		},
		[realApps, adapter, record, authUser?.defaultOrgId],
	);
	const onAnswer = useCallback((mode: FirstUseMode) => answer(mode), [answer]);

	/** Continue on the name step: remembered, shown at once, and saved to the profile when it changed. */
	const giveName = useCallback(
		(name: string) => {
			record.markUsed(NAMED_KEY);
			setConfirmed(name);
			// The last step: the window closes by itself (onWindowClosed), into the mascot that goes on to the tour
			if (steps && steps[steps.length - 1] === 'name') {
				setWindowLeaving(true);
				if (autoStart && !record.mode) answer('builder', true);
			}
			if (authUser && name !== (authUser.displayName ?? '').trim()) keepName(name);
		},
		[record, steps, authUser, autoStart, answer, keepName],
	);

	/** The window starts to close with the tour to come: the mascot goes on from where the window's stood. */
	const onWindowLeave = useCallback((from: DOMRect | null) => {
		setLanding({ from: from ? { left: from.left, top: from.top, width: from.width, height: from.height } : null, done: false });
	}, []);
	/** The window has closed after the name step. */
	const onWindowClosed = useCallback(() => {
		setFlow('done');
		setWindowLeaving(false);
	}, []);

	// A record that says the name step is done but holds no answer (the person left before the question, when
	// one followed the name): the starter apps are added now, once, as Continue would have
	const lateStart = useRef(false);
	useEffect(() => {
		if (lateStart.current || !autoStart || !fresh || steps || flow !== null || record.isFirstUse(NAMED_KEY)) return;
		lateStart.current = true;
		setLanding({ from: null, done: false });
		answer('builder');
	}, [autoStart, fresh, steps, flow, record, answer]);

	// Typed in the browser console, rrFirstUse() plays this person's first visit again with no reload: the
	// tour, and on a host with welcome the name step and then the start (or, when invited, what was set up).
	// It forgets their own first-use record (the answer, the name step and every app's tour) and nothing else:
	// no tiles are removed and no other person or server data is touched, so it ships in every build. It does
	// not recreate the sign-up seed: the start only adds the starter apps that are missing, so to see them
	// land, remove RocketRide and Playground first (a fresh sign-up tests the seed).
	useEffect(() => {
		if (!firstUse || !hostAppId) return;
		const host = window as unknown as { rrFirstUse?: () => string };
		const hook = (): string => {
			forgetFirstUse();
			setFlow(null);
			setStepNow(null);
			setConfirmed(null);
			setFailedAdds([]);
			setLateAdds(NO_IDS);
			setStartWait(null);
			setSlots(NO_IDS);
			setLanding(null);
			setWindowLeaving(false);
			setUnsavedName(null);
			startIds.current = NO_IDS;
			setDown.current.clear();
			awaited.current.clear();
			tourEnded.current = false;
			lateStart.current = false;
			const save = 'Wait a second before reloading, so the reset is saved.';
			if (!autoStart) return `First visit reset: it plays again. ${save}`;
			const missing = START_APPS.builder.filter((id) => !appsRef.current.some((a) => a.id === id)).map(startAppName);
			const adds = missing.length === 0 ? 'Every starter app is already on your Desktop, so nothing will be added.' : `${missing.join(', ')} will be added after the name step.`;
			return `First visit reset: the name step, the starter apps and the tour play again. ${adds} ${save}`;
		};
		host.rrFirstUse = hook;
		return () => {
			if (host.rrFirstUse === hook) delete host.rrFirstUse;
		};
	}, [firstUse, hostAppId, autoStart]);

	// What an invited person's workspace put on their Desktop: the tiles a team or the workspace gave
	const teamTiles = useMemo(() => {
		const ids: string[] = [];
		for (const group of doc?.groups ?? []) for (const entry of group.apps) if (entry.by.some((mark) => mark === 'org' || mark.startsWith('team:')) && apps.some((a) => a.id === entry.id)) ids.push(entry.id);
		return ids;
	}, [doc, apps]);
	const setupInfo = useMemo<IFirstUseSetup>(() => {
		const workspace = authUser?.organization?.name ?? '';
		const teams = authUser?.organization?.teams ?? [];
		let from = '';
		for (const group of doc?.groups ?? []) {
			for (const entry of group.apps) {
				if (from || !teamTiles.includes(entry.id)) continue;
				const team = entry.by.find((mark) => mark.startsWith('team:'));
				from = team ? (teams.find((t) => t.id === team.slice('team:'.length))?.name ?? '') : workspace;
			}
		}
		// Without groups the server says nothing of where tiles came from: everything on the Desktop was set up
		return doc ? { workspace, count: teamTiles.length, from: from || workspace } : { workspace, count: apps.length, from: workspace };
	}, [authUser, doc, teamTiles, apps.length]);

	/** The invited person's window closes: on to the tour, or straight to the Desktop (the tour is then done). */
	const closeTourNow = appTour.close;
	const setupDone = useCallback(
		(tour: boolean) => {
			setFlow('done');
			if (tour) return;
			// Straight to the Desktop: the tour is done, and from here on it is a replay
			tourEnded.current = true;
			closeTourNow();
		},
		[closeTourNow],
	);

	const menuAppId = tourMenuApp(record.mode, realApps);
	const hostStops = firstUse?.tourStops ?? NO_STOPS;
	const stopsFor = firstUse?.tourStopsFor;
	// Day 1 has no add tile, so its tour has no stop for one
	const canAdd = !!onAddApps && !day1.composed;
	const tourPhone = windowWidth <= 600;
	// The first tour, or one shown again from the account menu (shorter, and it never brings the first visit back)
	const tourFirst = !tourSeen(visit, hostAppId) && !tourEnded.current;
	const tourAdmin = isOrgAdminOf(authUser);
	const workspaceName = authUser?.organization?.name ?? '';
	// The last card's "Open RocketRide": the tour finishes first, then the app opens
	const openAfter = useRef(false);
	const openBuilder = useCallback(() => {
		openAfter.current = true;
	}, []);
	// The first stop's words name the starter apps that are on the Desktop: built again when one arrives late, but
	// only while the tour is still on that stop
	const startersNow = (record.mode ? START_APPS[record.mode] : NO_IDS).filter((id) => onDesktop.includes(id)).join(',');
	const startersSaid = useRef(startersNow);
	if (tourAt <= 0) startersSaid.current = startersNow;
	const guided = touring || !!landing;
	const lastTour = useRef<IDesktopTour | null>(null);
	const tour = useMemo(() => {
		if (!guided) return lastTour.current;
		const stops = stopsFor ? stopsFor({ kind: invited ? 'invite' : record.mode, admin: tourAdmin, phone: tourPhone, first: tourFirst, workspace: workspaceName }) : hostStops;
		return desktopTour({ mode: record.mode, invite: invited, first: tourFirst, admin: tourAdmin, phone: tourPhone, workspace: workspaceName, teamTiles, apps: realApps, menuAppId, canAdd, name: greetingName, edit: !!doc, hostStops: stops, onOpenBuilder: openBuilder });
		// eslint-disable-next-line react-hooks/exhaustive-deps -- the tiles and the groups are read when the tour starts (and when a starter app arrives on its first stop): building it again as they change would swap the stops under the person
	}, [guided, record.mode, menuAppId, canAdd, greetingName, hostStops, stopsFor, invited, tourFirst, tourPhone, startersSaid.current]);
	lastTour.current = tour;
	const tourRef = useRef(tour);
	tourRef.current = tour;
	const perch = useCallback(() => (tourRef.current ? firstPerch(tourRef.current.stops) : null), []);
	const onLanded = useCallback(() => setLanding((was) => was && { ...was, done: true }), []);
	const onLandingGone = useCallback(() => setLanding(null), []);
	const onTourStop = useCallback((id: string, index: number) => {
		setTourStop(id);
		setTourAt(index);
	}, []);
	const closeTour = appTour.close;
	const afterTour = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
	useEffect(() => () => clearTimeout(afterTour.current), []);
	const launchRef = useRef<(appId: string) => void>(() => {});
	const endTour = useCallback(
		(reason: 'finished' | 'skipped') => {
			setTourStop(null);
			setTourAt(-1);
			// From here on the tour is a replay: the menu's Tour never brings the first visit back
			tourEnded.current = true;
			closeTour();
			const open = openAfter.current && reason === 'finished';
			openAfter.current = false;
			clearTimeout(afterTour.current);
			afterTour.current = setTimeout(() => {
				if (open) {
					launchRef.current(BUILDER_ID);
					return;
				}
				// The first tour started from the name window, which is gone: focus would be left on nothing
				const active = document.activeElement;
				if (!active || active === document.body) rootRef.current?.querySelector<HTMLElement>(`.${TILE.hit}`)?.focus({ preventScroll: true });
			}, 0);
		},
		[closeTour],
	);

	/**
	 * One app's tile.
	 *
	 * @param app - The app.
	 * @param i - Its place in the entrance cascade, counted across the whole Desktop.
	 * @param gid - The group it is in, when the Desktop has groups (Move to and drag).
	 * @param day1Size - Its Day 1 size, in the Day 1 look.
	 * @returns The card.
	 */
	const renderCard = (app: DesktopApp, i: number, gid?: string, day1Size?: Day1TileSize): React.ReactElement => {
		// A starter app on its way: its place, the size of its tile, so nothing shifts when it arrives
		if (slotIds.has(app.id)) {
			return (
				<StarterSlot key={`slot:${app.id}`} appId={app.id} label={slots.includes(app.id) ? `Adding ${app.name}` : undefined}>
					<DesktopAppCard app={app} onLaunch={() => {}} adapter={NO_ADAPTER} allowRemove={false} resolveIcon={resolveIcon} animStyle={UNSEEN} look={tileStyle} day1={day1Size} phone={phoneGrid} onRemoved={NO_REMOVAL} />
				</StarterSlot>
			);
		}
		// A tile whose place was kept is set down in it (setTileDown), and never plays the plain landing as well
		const carried = awaited.current.has(app.id);
		const dropping = !carried && arrivals.arriving(app.id) && !deferred.current?.has(app.id) && !prefersReducedMotion();
		return (
			<DesktopAppCard
				key={app.id}
				app={app}
				onLaunch={isAgent(app) ? () => leaveThen(app.id, () => launchAgent(app)) : (id) => leaveThen(id, () => launch(id))}
				adapter={isAgent(app) ? agentAdapter : adapter}
				status={statusOf(app.id)}
				allowRemove={allowRemove}
				resolveIcon={resolveIcon}
				animStyle={carried ? undefined : dropping ? LAND_STYLE : reveal.getItemStyle(i)}
				arriving={dropping}
				tourDots={tourStop === TILE_MENU_STOP && app.id === menuAppId}
				menuOpen={menuFor === app.id}
				onMenu={(on) => setMenuFor(on ? app.id : null)}
				look={tileStyle}
				day1={day1Size}
				first={found.active && found.firstId === app.id}
				infoAsked={infoFor === app.id}
				onInfoShown={() => setInfoFor(null)}
				phone={phoneGrid}
				editing={editing}
				onEdit={doc ? () => setEditing((on) => !on) : undefined}
				cue={cue?.id === app.id ? cue.cue : null}
				placeholder={drag?.kind === 'tile' && drag.id === app.id}
				onRemoved={(removal) => onRemoved(app.id, removal)}
				{...(doc && gid !== undefined ? moveProps(doc, app, gid) : null)}
			/>
		);
	};

	/**
	 * Opening an app from its tile: the Desktop first dissolves (fades and grows a little) while the
	 * tile's icon grows, then the app opens. Reduced motion, or no Web Animations: it opens at once.
	 * If the Desktop is still here a moment later (the host keeps it), it comes back.
	 *
	 * @param appId - The app.
	 * @param open - Opens it.
	 */
	launchRef.current = (appId: string) => leaveThen(appId, () => launch(appId));
	function leaveThen(appId: string, open: () => void): void {
		const root = rootRef.current;
		if (!root || typeof root.animate !== 'function' || prefersReducedMotion()) return open();
		const box = root.querySelector<HTMLElement>(`[data-rr-desktop-tile="${appId.replace(/["\\]/g, '\\$&')}"] .rr-dk-tile-box`);
		const timing = { duration: 240, easing: 'cubic-bezier(.2,.8,.2,1)', fill: 'forwards' as const };
		// The fade on the root; the growth on each part in the flow, about the root's middle (a transform on the root
		// itself would move the fixed plan box)
		const out = [root.animate([{ opacity: 1 }, { opacity: 0 }], { ...timing, duration: 200, easing: 'ease' })];
		const r = root.getBoundingClientRect();
		const midX = r.left + r.width / 2;
		const midY = r.top + Math.min(r.height, window.innerHeight - r.top) / 2;
		Array.prototype.slice.call(root.children).forEach((part: HTMLElement) => {
			if (typeof part.animate !== 'function' || window.getComputedStyle(part).position === 'fixed') return;
			const p = part.getBoundingClientRect();
			const origin = `${Math.round(midX - p.left)}px ${Math.round(midY - p.top)}px`;
			out.push(part.animate([{ transform: 'none', transformOrigin: origin }, { transform: 'scale(1.04)', transformOrigin: origin }], timing));
		});
		if (box) out.push(box.animate([{ transform: 'none' }, { transform: 'scale(1.5)' }], timing));
		let done = false;
		const go = (): void => {
			if (done) return;
			done = true;
			open();
			setTimeout(() => out.forEach((animation) => animation.cancel()), 600);
		};
		setTimeout(go, 240);
	}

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
	 * A group just made with "+ New group" whose naming is cancelled (Escape, or
	 * no name) goes again if it is still empty. The same name kept on a blur leaves
	 * it: pressing a tile blurs the field first, and that tile may be on its way in.
	 *
	 * @param gid - The group.
	 * @param name - The name typed, or null when cancelled.
	 * @param current - Its name now.
	 */
	const finishRename = (gid: string, name: string | null, current: string): void => {
		setRenaming(null);
		if (madeGroups.current.has(gid) && (name === null || name.trim() === '')) {
			madeGroups.current.delete(gid);
			dropIfEmpty([gid]);
			return;
		}
		if (name === null || name.trim() === current) return;
		// A group the person named is theirs to keep, empty or not
		madeGroups.current.delete(gid);
		apply((d) => renameGroup(d, gid, name));
	};

	/**
	 * A tile's Move to, drag and keyboard moves, on a Desktop with groups.
	 *
	 * @param layoutDoc - The layout on screen.
	 * @param app - The tile's app.
	 * @param gid - The group it is in.
	 * @returns The card's moveTo, press and key-move props.
	 */
	const moveProps = (layoutDoc: LayoutDoc, app: DesktopApp, gid: string) => ({
		gid,
		moveTo: {
			groups: layoutDoc.groups.map((group) => ({ id: group.id, name: group.name })),
			current: gid,
			onMove: (to: string) => runMove(app, (d) => moveApp(d, app.id, to)),
			onNew: () => runMove(app, (d) => dropResult(d, app.id, { well: true })),
		},
		onPress: (e: React.PointerEvent<HTMLElement>) => pressTile(e, app.id),
		onKeyMove: found.active ? undefined : (key: 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown') => keyMove(app, gid, key),
	});

	/**
	 * Alt and an arrow on a focused tile: one place left or right (into the group before or after at its ends),
	 * or up or down into the group above or below. Said for a screen reader.
	 *
	 * @param app - The tile's app.
	 * @param gid - The group it is in.
	 * @param key - The arrow.
	 */
	const keyMove = (app: DesktopApp, gid: string, key: 'ArrowLeft' | 'ArrowRight' | 'ArrowUp' | 'ArrowDown'): void => {
		if (!doc) return;
		const groups = drawnGroups(ownGroups ?? showGroups(doc, apps), { editing, dragging: null, keepMine: !!addTile });
		const gi = groups.findIndex((g) => g.id === gid);
		const src = groups[gi];
		if (!src) return;
		const at = src.apps.findIndex((a) => a.id === app.id);
		const step = key === 'ArrowUp' || key === 'ArrowLeft' ? -1 : 1;
		let dest = src;
		let to = at;
		if (key === 'ArrowLeft' || key === 'ArrowRight') {
			if (at + step >= 0 && at + step < src.apps.length) to = at + step;
			else if (groups[gi + step]) {
				dest = groups[gi + step];
				to = step < 0 ? dest.apps.length : 0;
			}
		} else if (groups[gi + step]) {
			dest = groups[gi + step];
			to = Math.min(at, dest.apps.length);
		}
		if (dest === src && to === at) {
			setMoved(`${app.name} cannot move further that way.`);
			return;
		}
		// A collapsed group takes it at its end and stays collapsed
		const shut = dest !== src && dest.collapsed;
		const rest = dest.apps.filter((a) => a.id !== app.id).map((a) => a.id);
		const index = shut ? rest.length : to;
		const result = apply((d) => onShownApps(d, apps, (full) => moveApp(full, app.id, dest.id, rest[index] ?? null)));
		if (!result || !('doc' in result)) return;
		bumpMoves();
		focusAfter.current = { appId: app.id, gid: dest.id };
		setMoved(shut ? `Moved ${app.name} to ${dest.name}. ${dest.name} is collapsed.` : `${app.name}, ${dest.name}, ${index + 1} of ${rest.length + 1}.`);
	};

	// After a key move, focus follows the tile (or the collapsed group it went into)
	const focusAfter = useRef<{ appId: string; gid: string } | null>(null);
	useLayoutEffect(() => {
		const want = focusAfter.current;
		const root = rootRef.current;
		if (!want || !root) return;
		focusAfter.current = null;
		const all = (attr: string): HTMLElement[] => Array.prototype.slice.call(root.querySelectorAll(`[${attr}]`));
		const tile = all('data-rr-desktop-tile').find((el) => el.getAttribute('data-rr-desktop-tile') === want.appId);
		const section = all('data-rr-group').find((el) => el.getAttribute('data-rr-group') === want.gid);
		const to = tile && tile.getClientRects().length ? tile.querySelector<HTMLElement>('.rr-dk-tile-hit') : section?.querySelector<HTMLElement>(`.${GROUP.collapse}`);
		to?.focus();
	});

	/** Makes a new group at the end and opens its name for typing. */
	const newGroup = (): void => {
		const id = newGroupId();
		const made = apply((d) => createGroup(d, id));
		if (!made || !('doc' in made)) return;
		madeGroups.current.add(id);
		setRenaming(id);
	};

	// Slim lines: the ones that appear open from nothing, 30ms apart; the ones that go fold away in place
	const tileDrag = drag?.kind === 'tile' ? drag.id : null;
	const slimSeen = useRef<Map<string, number>>(new Map());
	const slimNow = useRef<ClosingLine[]>([]);
	const slimDrawn = useRef<ClosingLine[]>([]);
	const [closing, setClosing] = useState<ClosingLine[]>([]);
	slimNow.current = [];
	let slimOpening = 0;
	/**
	 * Notes a slim line drawn now, and gives its place among the lines opening now.
	 *
	 * @param group - The group.
	 * @param next - The group drawn after it (null: last).
	 * @returns Its place in the stagger, or undefined when it was already there.
	 */
	const slimLine = (group: ShownGroup<DesktopApp>, next: string | null): number | undefined => {
		slimNow.current.push({ group, next });
		if (!slimSeen.current.has(group.id)) slimSeen.current.set(group.id, slimOpening++);
		const at = slimSeen.current.get(group.id) as number;
		return at >= 0 ? at : undefined;
	};
	const closingTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
	useEffect(() => () => clearTimeout(closingTimer.current), []);
	useEffect(() => {
		const now = slimNow.current;
		const ids = new Set(now.map((line) => line.group.id));
		// Lines that were drawn last time and are gone now fold away (none under reduced motion),
		// but not one that now holds a tile: it is drawn whole
		const gone = slimDrawn.current.filter((line) => !ids.has(line.group.id) && !(ownGroups ?? []).some((g) => g.id === line.group.id && g.apps.length > 0));
		slimDrawn.current = now;
		// A line stops counting as new once its opening has played
		slimSeen.current.forEach((at, id) => {
			if (!ids.has(id)) slimSeen.current.delete(id);
			else if (at >= 0) setTimeout(() => slimSeen.current.has(id) && slimSeen.current.set(id, -1), 180 + at * 30);
		});
		const still = typeof window !== 'undefined' && typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
		if (gone.length === 0 || still) return;
		setClosing(gone);
		clearTimeout(closingTimer.current);
		closingTimer.current = setTimeout(() => setClosing([]), 180);
	}, [editing, tileDrag, ownGroups]);

	/**
	 * One empty group as a slim line, or one on its way out.
	 *
	 * @param group - The group.
	 * @param controls - Its controls.
	 * @param opening - Its place among the lines opening now.
	 * @param out - It is folding away.
	 * @returns The line.
	 */
	const renderSlim = (group: ShownGroup<DesktopApp>, controls: IDesktopGroupControls, opening?: number, out = false): React.ReactElement => (
		<DesktopGroup key={out ? `out:${group.id}` : group.id} group={group} heading collapsed={false} slim opening={opening} closing={out} gridStyle={gridStyle} controls={controls}>
			{null}
		</DesktopGroup>
	);

	/** The controls of a line on its way out: it takes no presses. */
	const GONE: IDesktopGroupControls = { editing: false, dragging: false, renaming: false, moves: { up: false, down: false }, onRename: () => {}, onMenu: () => {}, over: false, placeholder: false };

	/**
	 * The New group well under the last group: "+ New group" while editing, the drop target during a drag.
	 *
	 * @param style - Its width (on Day 1).
	 * @returns The well, or nothing.
	 */
	const renderWell = (style?: CSSProperties): React.ReactNode => {
		if (!editing && !tileDrag) return null;
		const classes: string[] = [GROUP.well];
		if (tileDrag) classes.push(GROUP_IS.dragging);
		if (drag?.overWell) classes.push(GROUP_IS.over);
		return (
			<button type="button" className={classes.join(' ')} style={style} data-rr-well="" data-flip-key="well" data-flip-kind="lt" onClick={tileDrag ? undefined : newGroup}>
				{tileDrag ? <FolderPlus size={14} aria-hidden="true" /> : <Plus size={14} aria-hidden="true" />}
				{tileDrag ? COPY.dropNew : COPY.newGroup}
			</button>
		);
	};

	/**
	 * The controls of one drawn group.
	 *
	 * @param layoutDoc - The layout.
	 * @param group - The group.
	 * @param collapsed - Whether it is drawn folded.
	 * @param heldOpen - A search holds it open (no fold meanwhile).
	 * @param drawnIds - The groups on screen, for moving up and down.
	 * @returns Its controls.
	 */
	const groupControls = (layoutDoc: LayoutDoc, group: ShownGroup<DesktopApp>, collapsed: boolean, heldOpen: boolean, drawnIds: string[]): IDesktopGroupControls => {
		const toggle = (): void => {
			const done = apply((d) => setCollapsed(d, group.id, !collapsed));
			if (done && 'doc' in done) bumpMoves();
		};
		return {
			editing,
			dragging: !!tileDrag,
			renaming: renaming === group.id,
			moves: canMoveGroup(layoutDoc, group.id, drawnIds),
			onToggle: heldOpen ? undefined : toggle,
			onRename: (name: string | null) => finishRename(group.id, name, group.name),
			onMenu: (act: GroupAct): void => {
				if (act === 'rename') setRenaming(group.id);
				else if (act === 'collapse') toggle();
				else if (act === 'up' || act === 'down') {
					const done = apply((d) => moveGroup(d, group.id, act === 'up' ? -1 : 1, drawnIds));
					if (done && 'doc' in done && done.doc !== layoutDoc) {
						bumpMoves();
						setMoved(`Moved ${group.name} ${act}.`);
					}
				} else apply((d) => deleteGroup(d, group.id));
			},
			onPress: group.mine ? undefined : (e) => pressGroup(e, group.id),
			over: drag?.overFold === group.id,
			placeholder: drag?.kind === 'group' && drag.id === group.id,
		};
	};

	/**
	 * The person's groups, one grid each, in their order: My apps first when
	 * drawn, headings once more than one group is drawn (a lone group's
	 * heading only while editing), the slim lines and the New group well while
	 * editing or dragging. A lone group is never folded away.
	 *
	 * @param layoutDoc - The tidy layout.
	 * @returns The groups' column.
	 */
	const renderGroups = (layoutDoc: LayoutDoc): React.ReactElement => {
		const drawn = drawnGroups(ownGroups ?? showGroups(layoutDoc, apps), { editing, dragging: tileDrag, keepMine: !!addTile });
		const heading = drawn.length > 1;
		// Move up and down step over the groups on screen, so not over one a search hides
		const shown = drawn.filter((group) => !found.hiddenGroupIds.has(group.id));
		const drawnIds = shown.map((group) => group.id);
		let index = 0;
		/** Lines folding away that were drawn before this group. */
		const outBefore = (next: string | null): React.ReactNode =>
			closing.filter((line) => line.next === next || (next === null && !drawnIds.includes(line.next ?? ''))).map((line) => renderSlim(line.group, GONE, undefined, true));
		// When Find hides every group the column takes no row, so what Find shows instead sits right under the header
		const empty = shown.length === 0 && closing.length === 0 && !editing && !tileDrag;
		return (
			<div key={reveal.revealKey} style={empty ? { ...S.groups, display: 'none' } : S.groups}>
				{shown.map((group, g) => {
					const next = shown[g + 1]?.id ?? null;
					const before = closing.length > 0 ? outBefore(group.id) : null;
					// A search opens a folded group with a match for the search only; it offers no fold meanwhile
					const heldOpen = heading && group.collapsed && found.openGroupIds.has(group.id);
					const collapsed = heading && group.collapsed && !heldOpen;
					const controls = groupControls(layoutDoc, group, collapsed, heldOpen, drawnIds);
					const mineExtra = group.mine && !!addTile;
					if (group.apps.length === 0 && (editing || tileDrag) && !mineExtra) {
						return (
							<React.Fragment key={group.id}>
								{before}
								{renderSlim(group, controls, slimLine(group, next))}
							</React.Fragment>
						);
					}
					return (
						<React.Fragment key={group.id}>
							{before}
							<DesktopGroup
								group={group}
								heading={heading}
								editOnly={!heading}
								collapsed={collapsed}
								slim={false}
								emptyLine={group.mine && !mineExtra ? EMPTY_MINE : undefined}
								gridStyle={gridStyle}
								controls={controls}
							>
								{group.apps.filter(shownTile).map((app) => renderCard(app, index++, group.id))}
								{group.mine && addTile}
							</DesktopGroup>
						</React.Fragment>
					);
				})}
				{closing.length > 0 && outBefore(null)}
				{renderWell()}
			</div>
		);
	};

	/**
	 * Day 1 while frozen with tiles in more than one group: each such group
	 * under its heading, at the Day 1 tile size, inside the centred block.
	 *
	 * @param layoutDoc - The tidy layout.
	 * @param blocks - The groups with tiles.
	 * @param layout - The Day 1 layout.
	 * @returns The groups.
	 */
	const renderDay1Groups = (layoutDoc: LayoutDoc, blocks: ShownGroup<DesktopApp>[], layout: Day1Layout): React.ReactNode => {
		const ids = blocks.map((group) => group.id);
		const grid = day1GridStyle(layout);
		let index = 0;
		return blocks.map((group) => (
			<DesktopGroup key={group.id} group={group} heading collapsed={false} slim={false} gridStyle={grid} controls={groupControls(layoutDoc, group, false, false, ids)}>
				{group.apps.filter(shownTile).map((app) => renderCard(app, index++, gidOf(app.id), layout.tile))}
			</DesktopGroup>
		));
	};

	/**
	 * Escape on the Desktop ends editing; not while a name is being typed, and
	 * not from a field or a menu (theirs closes them).
	 *
	 * @param e - The key event.
	 */
	const onRootKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
		if (e.key !== 'Escape' || !editing || renaming !== null || dragNow()) return;
		const target = e.target as Element | null;
		// A key from something drawn elsewhere (the tour's card, in the page body) is not the Desktop's
		if (rootRef.current && target && !rootRef.current.contains(target)) return;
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
		// A press on something drawn elsewhere (the tour's card, a menu, in the page body) is not on the Desktop's background
		if (rootRef.current && target && !rootRef.current.contains(target)) return;
		if (target?.closest?.(`button, input, textarea, a, label, h2, [role="menu"], [role="dialog"], [data-rr-desktop-tile], [data-rr-edit-bar], .${GROUP.head}`)) return;
		setEditing(false);
	};

	// Find: Escape anywhere on the page clears the text, once nothing nearer takes it (a menu, a sheet, a rename,
	// a field, edit mode). The field's own Escape is onFindKey's.
	const findTextRef = useRef(findText);
	findTextRef.current = findText;
	const escBlockedRef = useRef(false);
	escBlockedRef.current = editing || renaming !== null || drag !== null;
	useEffect(() => {
		if (!findOn) return;
		const onKey = (e: KeyboardEvent): void => {
			if (e.key !== 'Escape' || e.defaultPrevented || !findTextRef.current || escBlockedRef.current) return;
			const target = e.target as Element | null;
			if (target?.closest?.('input, textarea, select, [contenteditable="true"], [role="menu"], [role="dialog"]')) return;
			setFindText('');
		};
		document.addEventListener('keydown', onKey);
		return () => document.removeEventListener('keydown', onKey);
	}, [findOn]);

	// Find: Enter presses the first match's tile, so it does what the tile does (opens the app, offers a lapsed
	// plan's fix, or opens its menu while editing); Esc clears the text, or leaves the field when it is empty
	const onFindKey = (e: React.KeyboardEvent<HTMLInputElement>): void => {
		if (e.key === 'Enter') {
			if (e.nativeEvent.isComposing || e.keyCode === 229) return;
			e.preventDefault();
			if (found.firstId === null) return;
			rootRef.current?.querySelector<HTMLElement>(`[data-rr-desktop-tile="${found.firstId.replace(/["\\]/g, '\\$&')}"] .${TILE.hit}`)?.click();
		} else if (e.key === 'Escape') {
			if (findText) setFindText('');
			else e.currentTarget.blur();
		}
	};

	// Find: "Search the Catalog" carries the text when the host can take it; else it just opens the Catalog
	const searchCatalog = onSearchCatalog ? () => onSearchCatalog(findText.trim()) : onAddApps;
	// Find: the team and workspace apps that match but sit in no group, each saying which team it is in
	const offRows = useMemo(() => {
		const teams = authUser?.organization?.teams;
		return offDesktopRows(reachable, findGroups, query, authUser, (id) => teams?.find((team) => team.id === id)?.name);
	}, [reachable, findGroups, query, authUser]);

	// The pencil and the Find field: one element each, in the header row or in the Day 1 header.
	// The pencil turns into a check while editing (a press ends it); the tip says what a press does.
	const isPhone = windowWidth <= 600;
	const planLineClass = isPhone ? `${PLAN_LINE} ${PLAN_LINE_PHONE}` : day1.layout ? `${PLAN_LINE} ${PLAN_LINE_CENTRE}` : PLAN_LINE;
	const editIconPx = isPhone ? 18 : 16;
	const editWords = editing ? COPY.doneEditing : COPY.editDesktop;
	const pencil = doc && (
		<span className={nameIn ? `${EDIT_WRAP} ${NAME_IN}` : EDIT_WRAP} data-flip-key="pen" data-flip-kind="mid">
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
	const findField = findOn && <FindField value={findText} onChange={setFindText} onKeyDown={onFindKey} compact={isPhone} />;

	// A notice is as wide as the grid; on Day 1, as the centred block (at least 440px), so it keeps clear of the plan box
	const noticeStyle: CSSProperties | undefined = day1.layout ? { width: Math.max(day1.layout.blockW, 440), maxWidth: '100%', marginLeft: 2 * day1.layout.shift, marginTop: 16 } : undefined;

	// The notices: a starter app that could not be added or has not arrived, and a name that could not be saved
	const notices = (
		<>
			{/* Starter apps the first-use answer could not add, and where to add them */}
			<StarterAddsNotice failed={failedAdds} late={lateAdds} onDismiss={dismissFailedAdds} style={noticeStyle} />

			{/* A name that could not be saved: kept for this visit, with a way to try again */}
			{unsavedName !== null && !landing && (
				<div style={noticeStyle}>
					<Banner variant="warning">
						<div style={S.noticeRow}>
							<span style={S.noticeText}>Your name was not saved, so it will not be here next time.</span>
							<Button
								variant="secondary"
								small
								onClick={() => {
									retried.current = true;
									keepName(unsavedName);
								}}
							>
								Try again
							</Button>
							<span style={{ width: 8, flex: 'none' }} />
							<Button variant="secondary" small onClick={() => setUnsavedName(null)}>
								Dismiss
							</Button>
						</div>
					</Banner>
				</div>
			)}
		</>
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
					ring={planAt === 'head' ? planBox : undefined}
				/>
			)}

			{/* The header: the greeting on one line, the pencil after it, Find at the right */}
			{showHeader && !day1.layout && (
				<div className={entering ? HEAD_ENTER : undefined} style={{ ...S.head, ...(isPhone ? S.headPhone : null), ...(isPhone && planAt === 'line' ? S.headPhoneTop : null), ...(isPhone && editing ? S.headPhoneEditing : null), ...(rail && !open && room.ring ? { paddingRight: room.ring } : null) }} {...{ [HEADER_ATTR]: '' }}>
					<div style={{ ...S.hello, ...(isPhone ? { flexBasis: '100%' } : null), ...(planAt === 'head' ? { paddingRight: 56 } : null) }}>
						{/* data-rr-private: the greeting carries the user's real first name —
						    session replay masks it and click capture ignores it (home-ui
						    telemetry selectors; see replay.ts maskTextSelector). Hosts add
						    their own masking markers via greetingAttrs; the built-in marker
						    is spread last so it can never be overridden away. */}
						{/* The greeting and its pencil as one box that hugs them: what the tour's pencil stop rings */}
						<span style={S.words} {...{ [GREETING_ATTR]: '' }}>
							<h1 {...greetingAttrs} data-rr-private="" data-flip-key="greeting" data-flip-kind="box" style={isPhone ? { ...S.greeting, ...S.greetingPhone } : S.greeting}>
								{greeting}
							</h1>
							{pencil}
						</span>
					</div>
					{findInHeader && (
						<div style={isPhone ? { ...S.tools, ...S.toolsPhone } : S.tools} data-flip-key="tools" data-flip-kind="lt">
							{findField}
						</div>
					)}
					{planAt === 'head' && (
						<div className={PLAN_LINE} style={S.ring} data-flip-key="plan" data-flip-kind="lt">
							{planBox}
						</div>
					)}
				</div>
			)}

			{/* The open plan box on its own line under the greeting, when the window is too narrow to hang it */}
			{planAt === 'line' && (
				<div
					className={planLineClass}
					style={day1.layout ? { ...S.planLine, marginTop: 16 - day1.layout.headGap, marginBottom: day1.layout.headGap - DESK_ROW_GAP } : isPhone ? { ...S.planLine, ...S.planLinePhone } : S.planLine}
					data-flip-key="plan"
					data-flip-kind="lt"
				>
					{planBox}
				</div>
			)}

			{/* The notices: above the tiles, except on Day 1 (below) */}
			{!day1.layout && notices}

			{/* The host's content above the cards (its plan, its balance): shown with or without the header, and on an empty desktop */}
			{aboveApps != null && aboveApps !== false && <div style={S.aboveApps}>{aboveApps}</div>}

			{/* Empty state: without the header row (picker/compact surfaces), or with nothing to draw and no way to add */}
			{apps.length === 0 && (!showHeader || (!doc && !onAddApps)) && <p style={S.empty}>{emptyMessage}</p>}

			{/* App grid: with a Catalog to open, it is there even when empty; the add tile is the way to fill it.
			    With the person's groups, one grid per group, My apps first, drawn even on an empty Desktop;
			    the add tile is the last cell of My apps. */}
			{day1.layout ? (
				// Day 1: the one group's tiles as one centred block, no add tile. Frozen with tiles in more
				// than one group (a move while editing), each of those groups draws in the block under its heading.
				<>
					<ComposedGrid
						layout={day1.layout}
						groupId={d1Blocks?.[0]?.id ?? 'all'}
						apps={(d1Blocks?.[0]?.apps ?? apps).filter(shownTile)}
						renderTile={(app, size, i) => renderCard(app, i, gidOf(app.id), size)}
					>
						{doc && d1Blocks && d1Blocks.length > 1 ? renderDay1Groups(doc, d1Blocks, day1.layout) : undefined}
					</ComposedGrid>
					{/* While editing or dragging, the empty groups as slim lines and the New group well, centred under the block */}
					{doc && (editing || tileDrag) && (
						<div style={{ width: Math.max(day1.layout.blockW, 400), maxWidth: '100%' }}>
							{(d1Shown ?? [])
								.filter((group) => group.apps.length === 0)
								.map((group, g, rest) => renderSlim(group, groupControls(doc, group, false, false, []), slimLine(group, rest[g + 1]?.id ?? null)))}
							{renderWell()}
						</div>
					)}
					{/* On Day 1 the notices go under the tiles, so one that appears never pushes them down */}
					{notices}
				</>
			) : (apps.length > 0 || onAddApps || doc) && (
				doc ? (
					renderGroups(doc)
				) : (
					<div key={reveal.revealKey} style={gridStyle} data-flip-key="group:all" data-flip-kind="lt">
						{apps.filter(shownTile).map((app, i) => renderCard(app, i))}
						{addTile}
					</div>
				)
			)}

			{/* Find: when no tile matches, the way to the Catalog with the text; then the team and workspace apps that match but sit in no group */}
			{found.active && found.firstId === null && offRows.length === 0 && (
				<p style={FIND_S.none}>
					{`Nothing here called “${findText.trim()}”. `}
					{searchCatalog && (
						<button type="button" className={FIND_LINK} onClick={searchCatalog}>
							Search the Catalog
						</button>
					)}
				</p>
			)}
			{found.active && (
				<FindOffDesktop
					rows={offRows}
					workspaceName={authUser?.organization?.name}
					resolveIcon={resolveIcon}
					onAdd={adapter.addApp ? (id) => adapter.addApp!(id) : undefined}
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

	// Beside the hung, open card the content moves left as far as the window allows, then narrows
	const rootStyle: CSSProperties = railShift ? { ...S.root, ...style, marginLeft: room.margin || undefined, paddingLeft: room.left || undefined, paddingRight: room.right } : { ...S.root, ...style };
	// A wallpaper drawn in the Desktop's own box (no page scroll area around it): the root holds it, behind the content
	if (wallInline && showHeader && wallpaper !== PLAIN) Object.assign(rootStyle, { position: 'relative', isolation: 'isolate' });

	return (
		<div ref={rootRef} className={editIn ? EDIT_IN : undefined} onKeyDown={onRootKey} onClick={onRootClick} style={rootStyle}>
			{/* The wallpaper: behind everything, under a see-through top bar */}
			{showHeader && wallpaper !== PLAIN && <DesktopWallpaper id={wallpaper} onInline={setWallInline} />}

			{/* The org's plan and tokens (subscribe, manage, top up), the same on every host's desktop. Only where
			    the server sells plans (the sign-in reply carries one) and the greeting row is shown. Hung at the
			    window's right edge when the host says where its account button is; else a column of its own at
			    the right, its top level with the greeting, the cards beside it. */}
			{/* The rail comes first in the page, so the keyboard reaches it where it shows, at the top; it is fixed, so
			    where it sits here does not move it. The content keeps its place in the tree whether the rail is drawn
			    or not, so the box moving between the rail and its own line never draws the Desktop anew. */}
			{planAt === 'rail' && planRail && (
				<PlanRail anchor={planRail}>{planBox}</PlanRail>
			)}
			{planAt === 'side' ? (
				<div style={S.withSide}>
					<div style={S.main}>{content}</div>
					<div style={S.side}>{planBox}</div>
				</div>
			) : (
				content
			)}

			{/* Edit mode's bar: wallpaper, Details or Icons, Light or Dark, Done; it steps aside during a drag */}
			{editing && doc && <EditBar onDone={() => setEditing(false)} away={!!drag} phone={isPhone} />}

			{/* First use: the window first; the tour once it closes */}
			{steps && (
				<FirstUseDialog
					steps={steps}
					givenName={givenNameOf(authUser)}
					setup={setupInfo}
					onStep={setStepNow}
					onName={giveName}
					onAnswer={onAnswer}
					onSetupDone={setupDone}
					onLeave={onWindowLeave}
					onClosed={onWindowClosed}
				/>
			)}
			{/* From the window to the tour: the mascot sets the starter tiles down, then stands where the tour's first stop is */}
			{landing && (
				<StarterLanding
					from={landing.from}
					pending={slots}
					arrived={startIds.current.filter((id) => onDesktop.includes(id))}
					ready={!steps && !starting}
					perch={perch}
					onDone={onLanded}
					onGone={onLandingGone}
				/>
			)}
			{/* The tour: no dim, the page stays usable. It stays mounted after it closes, for the mascot's way to the account button */}
			{firstUse && tour && (
				<MascotGuide stops={tour.stops} open={touring} onStop={onTourStop} onClose={endTour} dock={tour.dock} replay={!tourFirst} colour label="Desktop tour" />
			)}
		</div>
	);
};

export default DesktopView;
