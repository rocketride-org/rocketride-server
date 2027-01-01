// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PICKER — the one catalog of apps and agents, for every host
// =============================================================================
//
// The category pills, the entries as a grid of cards or a list of rows, and
// the detail panel an entry opens (README, API, parameters, a source's
// endpoint dialog). home-ui's store and hello-ui's catalog both mount this;
// neither draws a second one.
//
// What the picker owns: the catalog read (`rrext_public_catalog`, every page
// of it, see catalogPaging), the category filter (over the entries held),
// an entry's action (sign in, open, subscribe, ask the workspace, add to the
// desktop) and the detail panel. What the HOST owns: everything around it
// (navigation, a heading, the grid/list toggle, a footer), the colours
// (`palette`; none = the shell theme), how a sign-in is asked for, and what
// it records of the viewer's actions (`onEvent`).

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Button, EmptyState, checkoutAppOf, formatCategory, getShellApi, showToast } from 'shell';
import type { AppManifestEntry } from 'shell';
import { CommandException } from 'rocketride';
import { AppDetailPanel, scrollerOf } from './AppDetailPanel';
import { AppListRowSkeleton } from './AppListRowSkeleton';
import { CatalogBody } from './CatalogBody';
import { CatalogParts, partsLabel } from './CatalogPartsView';
import { CategoryFilter } from './CategoryFilter';
import { canLaunchEntry, isAgentEntry, isAnonymousEntry, launchEntry, type LaunchSurface } from './agentEntry';
import { catalogActionLabel, catalogActionRoute } from './catalogAction';
import { shareOf } from './listingFacts';
import { ListingPage } from './ListingPage';
import type { ListingEntry } from './listingPublisher';
import { firstGroupName, type Shelf } from './catalogParts';
import { listingMatches, listingView } from './listingAddress';
import { ListingNotFound } from './ListingNotFound';
import { SHELL_PALETTE, type CatalogView, type ICatalogPalette } from './palette';
import { useCatalogApps } from './useCatalogApps';
import { useCatalogPrefs } from './useCatalogPrefs';
import { useMyAppRequests } from './useMyAppRequests';
import { useOpenRequests } from './useOpenRequests';
import { FREE_ON_EVERY_PLAN } from '../../tools/core/moduleAccess';

// Shell runtime access flows through the single curated contract accessor.
// The launch rule (switchAppRequestOf) postdates the shell contract a host
// may run: an optional capability, read by agentEntry (without it, no agent
// can be opened on that host).
const shellApi = getShellApi() as ReturnType<typeof getShellApi> & LaunchSurface;
const { ConnectionManager } = shellApi;

// =============================================================================
// CONSTANTS
// =============================================================================

/** What an agent's panel says on a host whose shell cannot open agents (canLaunchEntry). */
const AGENT_HOST_NOTICE = "This host can't open agents: its shell predates them. Open this agent from an up-to-date RocketRide host.";

/** The entrance of the catalog body, defined here so the picker needs no host stylesheet. */
const KEYFRAMES =
	'@keyframes rr-fade-up{from{opacity:0;transform:translateY(24px)}to{opacity:1;transform:translateY(0)}}' +
	'@keyframes rr-placeholder-pulse{from{opacity:0.14}to{opacity:0.30}}';

/** What a failed ask says. */
const REQUEST_FAILED = "Couldn't send the request. Try again.";

/**
 * Copies words to the clipboard: the clipboard API where the page may use
 * it, else a hidden text field and the copy command (older browsers, and
 * pages the API refuses).
 *
 * @param text - The words.
 * @returns True when they were copied.
 */
async function copyText(text: string): Promise<boolean> {
	try {
		if (typeof navigator !== 'undefined' && navigator.clipboard && window.isSecureContext) {
			await navigator.clipboard.writeText(text);
			return true;
		}
	} catch {
		// fall through to the copy command
	}
	try {
		const field = document.createElement('textarea');
		field.value = text;
		field.setAttribute('readonly', '');
		field.style.position = 'fixed';
		field.style.top = '-1000px';
		field.style.opacity = '0';
		document.body.appendChild(field);
		field.select();
		const ok = document.execCommand('copy');
		document.body.removeChild(field);
		return ok;
	} catch {
		return false;
	}
}

/** Clears the last line said; one at a time across every picker. */
let sayClear: ReturnType<typeof setTimeout> | null = null;

/**
 * Says one line in the host's status line (a host that draws toasts shows
 * it as one), and clears it after five seconds.
 *
 * @param message - The line.
 */
function say(message: string): void {
	const cm = ConnectionManager.getInstance();
	cm.emit('shell:statusMessage', { message });
	if (sayClear) clearTimeout(sayClear);
	sayClear = setTimeout(() => {
		sayClear = null;
		cm.emit('shell:statusMessage', { message: null });
	}, 5000);
}

// =============================================================================
// TYPES
// =============================================================================

/** What the viewer did, for a host that records it. */
export type CatalogEvent =
	/** An entry's detail was opened. */
	| { type: 'view'; appId: string }
	/** A signed-out viewer asked for an entry: the host's sign-in follows. */
	| { type: 'signin'; appId: string }
	/** The viewer asked to subscribe to an entry. */
	| { type: 'subscribe'; appId: string }
	/** The viewer added an entry to the desktop. */
	| { type: 'add'; appId: string };

/** Props for the {@link CatalogPicker}. */
export interface ICatalogPickerProps {
	/** The signed-in viewer; null or undefined while browsing signed out. */
	identity: unknown;
	/** Shell-compatibility filter sent to the catalog ('saas', 'oss', 'vscode'); omitted, every reachable entry is listed. */
	shell?: string;
	/** Grid of cards or list of rows (default 'grid'). The host owns the toggle. */
	view?: CatalogView;
	/** The colours and faces to draw with; omitted, the shell's theme. */
	palette?: ICatalogPalette;
	/** Entry ids never shown (the host launcher itself). */
	excludeIds?: readonly string[];
	/** Asks for a sign-in on behalf of an entry. Omitted, the shell's login request is emitted. */
	onSignIn?: (app: AppManifestEntry) => void;
	/** Told what the viewer did, for a host that records it. */
	onEvent?: (event: CatalogEvent) => void;
	/** Told when the first load settles and when it starts again, so a host can hold its own controls (the toggle) until then. */
	onReadyChange?: (ready: boolean) => void;
	/** Drawn under the entries once the first load settles (a host's own section). */
	footer?: React.ReactNode;
	/**
	 * The body's layout (default 'store'): 'store' is the category pills and
	 * the host's grid or list; 'parts' is the signed-in Catalog page (the
	 * switch, Made here, Start here, the plain list), which ignores `view`.
	 */
	layout?: 'store' | 'parts';
	/**
	 * The signed-in viewer's workspace: its name, its developer id once it has
	 * claimed one, and whether the viewer belongs to more than one workspace
	 * (the listing then says which one an add goes to).
	 */
	viewerWorkspace?: { name: string; developerId?: string; several?: boolean };
	/** The 'parts' layout's search as it first shows (a host's `?q=`); read once on mount. */
	initialQuery?: string;
	/**
	 * The listing the host's address shows (its `app` value, for example
	 * `acme/chat`); set, the listing page shows in place of the entries.
	 */
	listing?: string | null;
	/** Given, pressing an entry calls it (the host changes the address) instead of opening the drawer. */
	onOpenListing?: (app: AppManifestEntry) => void;
	/** The listing page's Back and "Go to the Catalog" (the host clears the address). */
	onCloseListing?: () => void;
	/** Where reports of a listing go; absent = the listing page offers no "Report this listing". */
	reportTo?: string;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The catalog picker: the category pills, the entries in the host's view and
 * the detail panel an entry opens.
 *
 * @param props - {@link ICatalogPickerProps}.
 */
export const CatalogPicker: React.FC<ICatalogPickerProps> = ({ identity, shell, view = 'grid', palette, excludeIds, onSignIn, onEvent, onReadyChange, footer, layout = 'store', viewerWorkspace, initialQuery, listing, onOpenListing, onCloseListing, reportTo }) => {
	// The host's colours, and the catalog read: every page of it, under the
	// host's shell filter (the one filter the server applies)
	const t = palette ?? SHELL_PALETTE;
	const query = useMemo(() => (shell ? { shell } : undefined), [shell]);
	const { apps: catalogApps, loading, loadingMore, timedOut, failed, patchApp, retry } = useCatalogApps(query);
	const cm = ConnectionManager.getInstance();
	// The member's open requests to the workspace (Request permission)
	const { byApp: requests, ask, cancel } = useMyAppRequests(identity);
	// For an admin: what members asked the workspace for, answered on the listing
	const openRequests = useOpenRequests(identity, say);

	const [activeCategory, setActiveCategory] = useState('all');
	// The 'parts' layout's switch, and the entries added on this visit (they
	// stay where they were pressed until the page is left)
	const parts = layout === 'parts';
	const [shelf, setShelf] = useState<Shelf>('all');
	const [kept, setKept] = useState<ReadonlySet<string>>(() => new Set());
	// The 'parts' layout's search, filtered in the browser (never sent to the server)
	const [searchText, setSearchText] = useState(() => initialQuery ?? '');
	// What the 'parts' layout remembers per workspace (the line under the title, Made here's fold)
	const catalogPrefs = useCatalogPrefs();

	// The width, only to tell the detail panel when it is the whole screen
	// (the body itself is one responsive grid at every width).
	const [isMobile, setIsMobile] = useState(() => typeof window !== 'undefined' && window.innerWidth <= 768);
	useEffect(() => {
		const onResize = () => setIsMobile(window.innerWidth <= 768);
		window.addEventListener('resize', onResize, { passive: true });
		return () => window.removeEventListener('resize', onResize);
	}, []);

	// Detail panel state
	// The entry the panel shows is the CATALOG's entry of that id, so a
	// subscription or a desktop change that lands while the panel is open
	// shows in it; the snapshot stands in once the entry has left the catalog
	// (the slide-out, a sign-out).
	const [detailSnapshot, setDetailApp] = useState<AppManifestEntry | null>(null);
	const detailApp = useMemo(() => (detailSnapshot ? (catalogApps.find((a) => a.id === detailSnapshot.id) ?? detailSnapshot) : null), [detailSnapshot, catalogApps]);
	const [panelOpen, setPanelOpen] = useState(false);
	// The clear that follows a close, so opening another entry inside the slide-out cancels it
	const clearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
	useEffect(() => () => { if (clearTimer.current) clearTimeout(clearTimer.current); }, []);
	// The entry just added, so the panel plays its one-shot success on the action
	const [justAddedId, setJustAddedId] = useState<string | null>(null);

	// -- Reveal gate ------------------------------------------------------------
	// The entries are shown once the catalog AND the first screenful of icons
	// AND the web font have arrived, in one cascade, instead of cards whose
	// icons and face settle a beat later. Each wait has a cap, so a slow or
	// missing asset never holds the picker on its placeholder.
	const [iconsReady, setIconsReady] = useState(false);
	const [fontReady, setFontReady] = useState(false);

	useEffect(() => {
		if (catalogApps.length === 0) return;
		let done = false;
		const finish = () => { if (!done) { done = true; setIconsReady(true); } };
		const urls = catalogApps.slice(0, 24).map((a) => a.icon).filter(Boolean) as string[];
		if (urls.length === 0) { finish(); return; }
		let remaining = urls.length;
		const tick = () => { remaining -= 1; if (remaining <= 0) finish(); };
		urls.forEach((src) => { const img = new Image(); img.onload = tick; img.onerror = tick; img.src = src; });
		const safety = setTimeout(finish, 600);
		return () => clearTimeout(safety);
	}, [catalogApps]);

	useEffect(() => {
		const ready = typeof document !== 'undefined' ? (document as Document).fonts?.ready : undefined;
		if (!ready || typeof ready.then !== 'function') { setFontReady(true); return; }
		let cancelled = false;
		void ready.then(() => { if (!cancelled) setFontReady(true); });
		const safety = setTimeout(() => { if (!cancelled) setFontReady(true); }, 800);
		return () => { cancelled = true; clearTimeout(safety); };
	}, []);

	// An empty catalog has no icons to wait for: the face alone unblocks the message
	const contentReady = !loading && fontReady && (catalogApps.length === 0 || iconsReady);
	const isInitialLoad = !timedOut && !contentReady;

	// The placeholder rows show only when the wait passes 160ms; a fast load skips them
	const [showSkeleton, setShowSkeleton] = useState(false);
	useEffect(() => {
		if (!isInitialLoad) { setShowSkeleton(false); return; }
		const id = setTimeout(() => setShowSkeleton(true), 160);
		return () => clearTimeout(id);
	}, [isInitialLoad]);

	useEffect(() => { onReadyChange?.(!isInitialLoad); }, [isInitialLoad, onReadyChange]);

	// -- The entries shown --------------------------------------------------------
	const shownApps = useMemo(() => {
		const excluded = new Set(excludeIds ?? []);
		return catalogApps.filter((a) => !excluded.has(a.id));
	}, [catalogApps, excludeIds]);

	// The categories the entries carry, by label (the plan tag is an access flag, not a category to browse)
	const categories = useMemo(() => {
		const seen = new Map<string, string>();
		for (const a of shownApps) {
			for (const c of a.categories ?? []) {
				if (c !== FREE_ON_EVERY_PLAN && !seen.has(c)) seen.set(c, formatCategory(c));
			}
		}
		return [...seen.entries()].map(([key, label]) => ({ key, label })).sort((a, b) => a.label.localeCompare(b.label));
	}, [shownApps]);

	// A selected category no entry carries any more falls back to 'all' (a
	// sign-out drops entries, and with them possibly the only ones in it)
	useEffect(() => {
		if (activeCategory !== 'all' && !categories.some((c) => c.key === activeCategory)) setActiveCategory('all');
	}, [categories, activeCategory]);

	const filteredApps = useMemo(() => {
		if (parts || activeCategory === 'all') return shownApps;
		return shownApps.filter((a) => a.categories?.includes(activeCategory));
	}, [shownApps, activeCategory, parts]);

	// A signed-out viewer keeps only what an anonymous read answers: the panel
	// showing anything else closes with the session
	useEffect(() => {
		if (identity || !detailApp || isAnonymousEntry(detailApp)) return;
		setPanelOpen(false);
		setDetailApp(null);
	}, [identity, detailApp]);

	// -- The listing page ----------------------------------------------------------
	// What the host's listing address shows. The picker stays mounted under it,
	// so the switch and the search are as she left them when she comes back.
	const listingShown = useMemo(
		() => (listing ? listingView(listing, shownApps, { loading: loading || loadingMore, failed: failed || timedOut }) : null),
		[listing, shownApps, loading, loadingMore, failed, timedOut],
	);
	// A listing shown, however it was reached (an entry, an address, Back or Forward): one view each time it comes
	// up. Remembered by id, so a catalog re-read that drops and returns the entry does not count twice.
	const viewedListing = useRef<string | null>(null);
	const shownId = listingShown?.kind === 'entry' ? listingShown.entry.id : null;
	useEffect(() => {
		if (!listing) { viewedListing.current = null; return; }
		if (!shownId || viewedListing.current === shownId) return;
		viewedListing.current = shownId;
		onEvent?.({ type: 'view', appId: shownId });
	}, [listing, shownId, onEvent]);
	const closeListing = useCallback(() => onCloseListing?.(), [onCloseListing]);
	// The listing page starts at the top: the Catalog's scroll (in whatever
	// element the page scrolls in) is kept when a listing is opened and put
	// back when the address leaves it
	const rootRef = useRef<HTMLDivElement | null>(null);
	const listScroll = useRef<{ el: Element; top: number } | null>(null);
	useEffect(() => {
		if (listing || !listScroll.current) return;
		listScroll.current.el.scrollTop = listScroll.current.top;
		listScroll.current = null;
	}, [listing]);

	// -- Actions ---------------------------------------------------------------------
	const handleAppClick = useCallback((app: AppManifestEntry) => {
		// A host with listing addresses opens the listing page; one already showing it stays
		if (onOpenListing) {
			if (listing && listingMatches(app, listing)) return;
			const scroller = listing ? null : scrollerOf(rootRef.current);
			if (scroller) listScroll.current = { el: scroller, top: scroller.scrollTop };
			onOpenListing(app);
			return;
		}
		onEvent?.({ type: 'view', appId: app.id });
		if (clearTimer.current) { clearTimeout(clearTimer.current); clearTimer.current = null; }
		setDetailApp(app);
		requestAnimationFrame(() => setPanelOpen(true));
	}, [onEvent, onOpenListing, listing]);

	const handleDetailClose = useCallback(() => {
		setPanelOpen(false);
		// The entry is cleared once the slide-out has played
		if (clearTimer.current) clearTimeout(clearTimer.current);
		clearTimer.current = setTimeout(() => { clearTimer.current = null; setDetailApp(null); }, 350);
	}, []);

	/** The action's label for an entry (catalogActionLabel). */
	const getCtaLabel = useCallback((app: AppManifestEntry): string => catalogActionLabel(app, identity, requests.get(app.id)?.createdAt), [identity, requests]);
	// An open request: the action is done and waits on the workspace, so its button is drawn quiet
	const isWaiting = useCallback((app: AppManifestEntry): boolean => !!requests.get(app.id)?.createdAt && catalogActionRoute(app, identity, requests.get(app.id)?.createdAt) === 'none', [identity, requests]);
	// An open request of the viewer's: the 'parts' layout's row then reads "Requested"
	const isRequested = useCallback((app: AppManifestEntry): boolean => !!requests.get(app.id)?.createdAt, [requests]);

	const cancelOf = (app: AppManifestEntry) =>
		requests.has(app.id)
			? () =>
					void cancel(app.id).then(
						() => say('Request cancelled.'),
						(err: unknown) => {
							console.log('[CatalogPicker] cancel failed:', err);
							say("Couldn't cancel the request. Try again.");
						},
					)
			: undefined;

	/**
	 * Copies the listing's address and says so.
	 *
	 * @param app - The listing's entry.
	 */
	const shareListing = useCallback((app: AppManifestEntry) => {
		const { url, said } = shareOf(app as ListingEntry, typeof window !== 'undefined' ? window.location.origin : undefined, viewerWorkspace?.name);
		void copyText(url).then((ok) => say(ok ? said : "Couldn't copy the link."));
	}, [viewerWorkspace?.name]);

	/**
	 * Takes the entry off the viewer's Desktop; the change is shown at once and
	 * taken back when the server refuses.
	 *
	 * @param app - The entry.
	 */
	const removeListing = useCallback((app: AppManifestEntry) => {
		const client = cm.getClient();
		if (!client) return;
		patchApp(app.id, { onDesktop: false });
		client.call('rrext_app', { subcommand: 'desktop_remove', appId: app.id }).catch((err: unknown) => {
			console.log('[CatalogPicker] desktop_remove failed:', err);
			patchApp(app.id, { onDesktop: true });
			say(`Couldn't remove ${app.name}. Try again.`);
		});
	}, [cm, patchApp]);

	/**
	 * Opens an entry. An agent this host cannot open is not sent: its detail
	 * panel shows instead (a list row's button opened none), and says why.
	 *
	 * @param app - The entry to open.
	 */
	const openEntry = useCallback((app: AppManifestEntry) => {
		// step: an app, or an agent on a host that binds it, opens in its app
		if (launchEntry(cm, shellApi, app)) return;
		// step: otherwise the agent's panel says it cannot open here; one already showing it stays as it is
		if (!panelOpen || detailSnapshot?.id !== app.id) handleAppClick(app);
	}, [cm, detailSnapshot, handleAppClick, panelOpen]);

	const handleCta = useCallback((app: AppManifestEntry) => {
		// Where the click goes is decided by catalogActionRoute (sign-in, checkout, request, nothing, open, add)
		const route = catalogActionRoute(app, identity, requests.get(app.id)?.createdAt);
		if (route === 'signin') {
			onEvent?.({ type: 'signin', appId: app.id });
			if (onSignIn) onSignIn(app);
			else cm.emit('shell:loginRequest', {});
			return;
		}
		if (route === 'checkout') {
			// The entry's own checkout, or the platform plan's for a RocketRide dev tool (checkoutAppOf)
			onEvent?.({ type: 'subscribe', appId: app.id });
			cm.emit('shell:subscribe', { app: checkoutAppOf(app) });
			return;
		}
		if (route === 'request') {
			// Sent at once; the requests reload and the label turns to "Requested"
			const workspace = (identity as { organization?: { name?: string } | null } | null)?.organization?.name ?? 'your workspace';
			void ask(app).then(
				() => say(`Request sent to ${workspace}.`),
				(err: unknown) => {
					console.log('[CatalogPicker] request failed:', err);
					// The server's refusal says what to do ("Join a team to request apps"); trying again would not help
					say(err instanceof CommandException ? err.message : REQUEST_FAILED);
				},
			);
			return;
		}
		if (route === 'none') return;
		if (route === 'open') {
			// An app opens by its id; an agent opens its host app bound to its address
			openEntry(app);
			return;
		}
		// The 'parts' layout keeps an added entry where it was pressed (the row, the tile or its open panel)
		if (parts) setKept((prev) => (prev.has(app.id) ? prev : new Set(prev).add(app.id)));
		// free, subscribed, trialing: onto the desktop. The flip is shown at once
		// (the entry drives the badge, the panel's snapshot its action) and
		// taken back when the server refuses. An agent also opens in the same
		// click (below); an app is only added.
		const client = cm.getClient();
		if (!client) return;
		onEvent?.({ type: 'add', appId: app.id });
		patchApp(app.id, { onDesktop: true });
		setDetailApp((prev) => (prev && prev.id === app.id ? { ...prev, onDesktop: true } : prev));
		setJustAddedId(app.id);
		window.setTimeout(() => setJustAddedId((id) => (id === app.id ? null : id)), 1800);
		client.call('rrext_app', { subcommand: 'desktop_add', appId: app.id }).then(
			() => {
				// Once the server has it, the page says where it went, with a way to open it; an agent opens at once instead (below)
				if (parts && !isAgentEntry(app)) showToast(`Added to ${firstGroupName(identity)}.`, { label: 'Open', onAction: () => openEntry(app) });
			},
			(err: unknown) => {
				console.log('[CatalogPicker] desktop_add failed:', err);
				patchApp(app.id, { onDesktop: false });
				setDetailApp((prev) => (prev && prev.id === app.id ? { ...prev, onDesktop: false } : prev));
				setJustAddedId((id) => (id === app.id ? null : id));
				say(err instanceof CommandException ? err.message : `Couldn't add ${app.name}. Try again.`);
			},
		);
		// An agent is there to be used, whether or not its desktop row is
		// written: it opens at once, as Open would, and a refused add takes
		// back only the desktop tile (above)
		if (isAgentEntry(app)) openEntry(app);
	}, [cm, patchApp, identity, requests, ask, onSignIn, onEvent, openEntry, parts]);

	// The listing page: the entry, placeholder rows while the catalog is read,
	// the failure and Retry, or "Not in the Catalog"
	if (listingShown) {
		return (
			<div ref={rootRef} style={{ fontFamily: t.font, color: t.textPri }}>
				<style>{KEYFRAMES}</style>
				{listingShown.kind === 'entry' ? (
					<ListingPage
						app={listingShown.entry}
						entries={shownApps}
						t={t}
						identity={identity}
						route={catalogActionRoute(listingShown.entry, identity, requests.get(listingShown.entry.id)?.createdAt)}
						getCtaLabel={getCtaLabel}
						onCta={handleCta}
						requestedAt={requests.get(listingShown.entry.id)?.createdAt ?? undefined}
						onCancelRequest={cancelOf(listingShown.entry)}
						onRemove={removeListing}
						onShare={shareListing}
						onOpen={handleAppClick}
						isRequested={isRequested}
						justAdded={justAddedId === listingShown.entry.id}
						notice={!canLaunchEntry(shellApi, listingShown.entry) ? AGENT_HOST_NOTICE : undefined}
						workspaceName={viewerWorkspace?.name}
						severalWorkspaces={viewerWorkspace?.several}
						viewerDeveloperId={viewerWorkspace?.developerId}
						reportTo={reportTo}
						openRequests={openRequests.byApp.get(listingShown.entry.id)}
						busyRequestId={openRequests.busyId}
						onApprove={openRequests.approve}
						onDecline={openRequests.decline}
					/>
				) : listingShown.kind === 'loading' ? (
					<div style={{ paddingTop: 20 }}>
						{Array.from({ length: 6 }).map((_, i) => (
							<AppListRowSkeleton key={`skeleton-${i}`} t={t} index={i} />
						))}
					</div>
				) : listingShown.kind === 'failed' ? (
					<div style={{ padding: '40px 0', textAlign: 'center' }}>
						<p style={{ margin: '0 0 12px', color: t.textMuted, fontSize: 14 }}>Couldn't load the catalog. Check your connection, then retry.</p>
						<Button variant="secondary" small onClick={retry}>
							Retry
						</Button>
					</div>
				) : (
					<ListingNotFound t={t} onBack={closeListing} />
				)}
			</div>
		);
	}

	return (
		<div ref={rootRef} style={{ fontFamily: t.font, color: t.textPri }}>
			<style>{KEYFRAMES}</style>

			{/* Category pills */}
			{!parts && !isInitialLoad && categories.length > 0 && (
				<div style={{ margin: '0 0 4px' }}>
					<CategoryFilter t={t} categories={categories} active={activeCategory} onChange={setActiveCategory} />
				</div>
			)}

			{/* The entries: placeholder rows on a slow load, a message when there are none (not while more pages are coming) */}
			{isInitialLoad ? (
				showSkeleton ? (
					<div style={{ paddingTop: 20 }}>
						{Array.from({ length: 6 }).map((_, i) => (
							<AppListRowSkeleton key={`skeleton-${i}`} t={t} index={i} />
						))}
					</div>
				) : null
			) : filteredApps.length === 0 && !loadingMore ? (
				(timedOut || failed) && catalogApps.length === 0 ? (
					// Nothing loaded: say so, and Retry reads the catalog again from the first page
					<div style={{ padding: '40px 0', textAlign: 'center' }}>
						<p style={{ margin: '0 0 12px', color: t.textMuted, fontSize: 14 }}>Couldn't load the catalog. Check your connection, then retry.</p>
						<Button variant="secondary" small onClick={retry}>
							Retry
						</Button>
					</div>
				) : (
					<p style={{ padding: '40px 0', color: t.textMuted, fontSize: 14, textAlign: 'center' }}>{activeCategory !== 'all' ? 'Nothing in this category.' : 'Nothing in the catalog yet.'}</p>
				)
			) : parts ? (
				<CatalogParts
					t={t}
					entries={filteredApps}
					identity={identity}
					isMobile={isMobile}
					shelf={shelf}
					onShelfChange={setShelf}
					kept={kept}
					ownDeveloperId={viewerWorkspace?.developerId}
					workspaceName={viewerWorkspace?.name}
					onOpen={handleAppClick}
					getCtaLabel={getCtaLabel}
					onCta={handleCta}
					query={searchText}
					onQueryChange={setSearchText}
					isRequested={isRequested}
					justAddedId={justAddedId}
					introClosed={catalogPrefs.introClosed}
					onIntroClosedChange={catalogPrefs.setIntroClosed}
					madeHereOpen={catalogPrefs.madeHereOpen}
					onMadeHereOpenChange={catalogPrefs.setMadeHereOpen}
					onSay={say}
				/>
			) : (
				<CatalogBody apps={filteredApps} t={t} view={view} onOpen={handleAppClick} getCtaLabel={getCtaLabel} onCta={handleCta} />
			)}

			{/* The end of the list: said while the later pages are read, and when one of them failed */}
			{!isInitialLoad && loadingMore && (
				<div style={{ marginTop: 24 }}>
					<EmptyState title="Loading the rest of the catalog…" />
				</div>
			)}
			{!isInitialLoad && !loadingMore && failed && catalogApps.length > 0 && (
				<div style={{ marginTop: 24 }}>
					<EmptyState
						title="Couldn't load the rest of the catalog."
						description="The entries above are the ones that loaded. Retry reads the catalog again from the start."
						action={
							<Button variant="secondary" small onClick={retry}>
								Retry
							</Button>
						}
					/>
				</div>
			)}

			{!isInitialLoad && footer}

			{/* The detail panel: slides in from the right, the whole screen when narrow */}
			<AppDetailPanel
				app={detailApp}
				t={t}
				open={panelOpen}
				onClose={handleDetailClose}
				ctaLabel={detailApp ? (parts ? partsLabel(getCtaLabel(detailApp)) : getCtaLabel(detailApp)) : ''}
				justAdded={detailApp ? justAddedId === detailApp.id : false}
				onCta={handleCta}
				ctaQuiet={detailApp ? isWaiting(detailApp) : false}
				onCancelRequest={detailApp ? cancelOf(detailApp) : undefined}
				notice={detailApp && !canLaunchEntry(shellApi, detailApp) ? AGENT_HOST_NOTICE : undefined}
				isMobile={isMobile}
				workspaceName={viewerWorkspace?.name}
			/>
		</div>
	);
};

export default CatalogPicker;
