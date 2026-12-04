// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP VIEW — the shared desktop page (greeting + quote + app-card grid)
// =============================================================================
//
// The one desktop implementation consumed by every launcher host: the OSS
// hello app, the SaaS home app, and rocket-ui's Desktop document page. It
// renders ONLY the desktop content — greeting + subtitle on the left, the
// rotating AI-leader quote on the right, and the responsive card grid below.
// Hosts own all chrome (nav, footer, background, padding) and pass the app
// list; launch, versions, overrides, remove, unsubscribe, and subscription
// status are handled internally (see adapter.ts) unless overridden.
//
// A host that passes `firstUse` also gets the first-run experience: the
// "How will you use RocketRide?" question (when it asks for it), then a
// guided tour of the page. Both are remembered in the workspace's first-use
// record, so each shows once per account.

import React, { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react';
import { Plus } from 'lucide-react';
import { useSubscriptions } from '../../hooks/useSubscriptions';
import { GuidedTour } from '../../components/guided-tour/GuidedTour';
import { useAppTour, useFirstUse, type FirstUseMode } from '../../components/workspace/firstUse';
import { useOptionalWorkspace } from '../../components/workspace/WorkspaceContext';
import { DesktopAppCard } from './DesktopAppCard';
import { FirstUseDialog } from './FirstUseDialog';
import { ADD_ATTR, HEADER_ATTR, TILE_MENU_STOP, desktopTour, tourMenuApp } from './desktopTour';
import { startChanges } from './firstUseApps';
import { RevealText } from './RevealText';
import { useStaggerReveal } from './useStaggerReveal';
import { createShellDesktopAdapter, defaultLaunch, launchAgent } from './adapter';
import { isAgent } from './launch';
import { getGreeting } from './greeting';
import { DESKTOP_QUOTES, currentQuoteIndex } from './quotes';
import type { DesktopViewProps } from './types';

// =============================================================================
// STYLES
// =============================================================================

const S = {
	/** Root column — centred content; the HOST supplies padding/background. */
	root: {
		display: 'flex',
		flexDirection: 'column' as const,
		alignItems: 'center',
		gap: 32,
		width: '100%',
		boxSizing: 'border-box' as const,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	/** Header row — 3 columns (greeting 40% / spacer 20% / quote 40%). */
	headerRow: {
		display: 'flex',
		width: '100%',
		maxWidth: 1080,
		alignItems: 'flex-start',
	} as CSSProperties,

	headerLeft: {
		flex: '0 0 40%',
		minWidth: 0,
		textAlign: 'left' as const,
	} as CSSProperties,

	headerSpacer: {
		flex: '0 0 20%',
	} as CSSProperties,

	headerRight: {
		flex: '0 0 40%',
		minWidth: 0,
		textAlign: 'right' as const,
	} as CSSProperties,

	greetingTitle: {
		margin: '0 0 6px',
		fontSize: 28,
		fontWeight: 800,
		color: 'var(--rr-text-primary)',
		letterSpacing: -0.5,
	} as CSSProperties,

	greetingSub: {
		margin: 0,
		fontSize: 14,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Quote text — bold, standing out from body text. */
	quoteText: {
		margin: 0,
		fontSize: 14,
		fontWeight: 700,
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.5,
	} as CSSProperties,

	/** Attribution — small italic, underneath the quote. */
	quoteAttribution: {
		margin: '4px 0 0',
		fontSize: 12,
		fontStyle: 'italic' as const,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** App grid — responsive columns, up to 3 per row. */
	grid: {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))',
		gap: 24,
		width: '100%',
		maxWidth: 1080,
	} as CSSProperties,

	/** The "Add apps and agents" tile — a dashed outline the size of its neighbours. */
	addTile: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		gap: 8,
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
};

/** A host that passes no tour stops of its own (a stable reference, so the tour is not rebuilt each render). */
const NO_STOPS: readonly never[] = [];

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
	showQuote = true,
	showHeader = true,
	allowRemove = true,
	resolveIcon,
	adapter: adapterProp,
	greetingAttrs,
	popoverBoundarySelector,
	subtitle = 'What do you want to do today?',
	emptyMessage = 'No apps installed. Build and deploy an app to see it here.',
	onAddApps,
	firstUse,
	style,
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
	const { getStatus } = useSubscriptions();
	const statusOf = adapter.getStatus ?? getStatus;

	// Greeting — picked once per mount so it stays stable through re-renders.
	const greeting = useMemo(
		() => greetingOverride ?? getGreeting(greetingName),
		[greetingOverride, greetingName],
	);

	// Rotating quote — index derives from the wall clock so it advances every
	// quote interval and is identical across clients/tabs.
	const [quoteIndex, setQuoteIndex] = useState(currentQuoteIndex);
	useEffect(() => {
		if (!showQuote) return;
		// Re-derive once a second; setState bails out while the bucket is
		// unchanged, so this re-renders only when the quote advances.
		const id = setInterval(() => setQuoteIndex(currentQuoteIndex()), 1000);
		return () => clearInterval(id);
	}, [showQuote]);
	const quote = showQuote ? DESKTOP_QUOTES[quoteIndex] : null;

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
	const hostAppId = useOptionalWorkspace()?.activeAppId ?? '';
	const asking = !!firstUse?.askMode && record.ready && !!hostAppId && !record.mode;
	const appTour = useAppTour(firstUse ? hostAppId : '', asking);
	const touring = appTour.open;
	// The stop the tour is on: the tile-menu stop holds one tile's hover card open.
	const [tourStop, setTourStop] = useState<string | null>(null);

	/** The first-use answer: start the desktop from it, then remember it. */
	const answer = useCallback(
		(mode: FirstUseMode) => {
			const { add, remove } = startChanges(mode, apps.map((a) => a.id));
			for (const id of remove) adapter.removeApp?.(id);
			for (const id of add) adapter.addApp?.(id);
			record.setMode(mode);
		},
		[apps, adapter, record],
	);

	const menuAppId = tourMenuApp(record.mode, apps);
	const hostStops = firstUse?.tourStops ?? NO_STOPS;
	const canAdd = !!onAddApps;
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

	return (
		<div style={{ ...S.root, ...style }}>
			{/* Header row — greeting (40%) / spacer (20%) / quote (40%) */}
			{showHeader && (
			<div style={S.headerRow}>
				<div style={S.headerLeft} {...{ [HEADER_ATTR]: '' }}>
					{/* data-rr-private: the greeting carries the user's real first name —
			    session replay masks it and click capture ignores it (home-ui
			    telemetry selectors; see replay.ts maskTextSelector). Hosts add
			    their own masking markers via greetingAttrs; the built-in marker
			    is spread last so it can never be overridden away. */}
			<h1 {...greetingAttrs} data-rr-private="" style={S.greetingTitle}>
						<RevealText key={greeting} text={greeting} />
					</h1>
					<p style={S.greetingSub}>
						{apps.length > 0 ? subtitle : emptyMessage}
					</p>
				</div>
				<div style={S.headerSpacer} />
				<div style={S.headerRight}>
					{quote && (
						<>
							{/* Quote slightly bolder; attribution italic underneath */}
							<p style={S.quoteText}>{'“'}{quote.quote}{'”'}</p>
							<p style={S.quoteAttribution}>{quote.who} — {quote.audience}, {quote.date}</p>
						</>
					)}
				</div>
			</div>
			)}

			{/* Empty state without the header row (picker/compact surfaces). */}
			{!showHeader && apps.length === 0 && <p style={S.greetingSub}>{emptyMessage}</p>}

			{/* App grid — with a Catalog to open, it is there even when empty: the add tile is the way to fill it */}
			{(apps.length > 0 || onAddApps) && (
				<div key={reveal.revealKey} style={S.grid}>
					{apps.map((app, i) => (
						<DesktopAppCard
							key={app.id}
							app={app}
							onLaunch={isAgent(app) ? () => launchAgent(app) : launch}
							adapter={isAgent(app) ? agentAdapter : adapter}
							status={statusOf(app.id)}
							allowRemove={allowRemove}
							resolveIcon={resolveIcon}
							popoverBoundarySelector={popoverBoundarySelector}
							animStyle={reveal.getItemStyle(i)}
							menuOpen={tourStop === TILE_MENU_STOP && app.id === menuAppId}
						/>
					))}
					{onAddApps && (
						// Raw button: the shell has no tile control (a dashed, tile-sized
						// drop-in for the grid); Button is a text button.
						<button type="button" style={S.addTile} onClick={onAddApps} title="Browse the Catalog and add apps and agents to your desktop" {...{ [ADD_ATTR]: '' }}>
							<Plus size={18} />
							Add apps and agents
						</button>
					)}
				</div>
			)}

			{/* First use — the question first; the tour once it is answered */}
			{asking && <FirstUseDialog onAnswer={answer} />}
			{tour && <GuidedTour stops={tour.stops} welcome={tour.welcome} finish={tour.finish} onStop={setTourStop} onClose={endTour} />}
		</div>
	);
};

export default DesktopView;
