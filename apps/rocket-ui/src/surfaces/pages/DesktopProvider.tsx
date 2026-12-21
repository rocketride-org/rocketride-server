// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DESKTOP PROVIDER — the shared desktop page as a document tab
// =============================================================================
//
// Opened as a static document with URI 'desktop' from the sidebar's Apps tab.
// Renders shell's shared DesktopView (greeting + rotating quote + app-card
// grid); launch, version switching, remove and subscription status are all
// internal to the component. rocket-ui runs inside the shell runtime, so the
// component's built-in server adapter applies. This provider supplies the
// app list, a scrollable document body and the host props: the plan box hangs
// from this pane's right edge, Day 1 and Find are on, and "Search the Catalog"
// opens the Catalog in a new tab (the engine's own origin on the cloud, else
// cloud.rocketride.ai).
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { getShellApi } from 'shell';
import type { DesktopViewProps } from 'shell';
import { catalogSearchUrl, railAnchorOf } from './desktopHost';
import type { IRailAnchor } from './desktopHost';

// DesktopView postdates older shell contracts: `shell` is a shared module
// with `import: null`, so against a host whose shell predates the member
// it is simply undefined — probe it guarded rather than crash the tab.
const shellApi = getShellApi();
const { useSubscriptions } = shellApi;
const DesktopView: React.FC<DesktopViewProps> | null =
	typeof (shellApi as { DesktopView?: unknown }).DesktopView === 'function'
		? (shellApi as unknown as { DesktopView: React.FC<DesktopViewProps> }).DesktopView
		: null;

// =============================================================================
// STYLES
// =============================================================================

/** The pane's side padding: the plan box lines up with the tiles inside it. */
const SIDE_PAD = 40;

const styles: Record<string, CSSProperties> = {
	container: {
		flex: 1,
		overflowY: 'auto',
		backgroundColor: 'var(--rr-bg-default)',
		// The top clears the folded plan box's ring (it hangs from the pane's top), so it never sits on the Find field
		padding: `64px ${SIDE_PAD}px 64px`,
		boxSizing: 'border-box',
	},
	unavailable: {
		padding: 24,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	},
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * The Desktop document tab: the shared desktop over the user's desktop apps
 * (self and the home app filtered out — they are launchers, not launchable).
 */
const DesktopProvider: React.FC = () => {
	// The identity's entries: on OSS they include every reachable app and the
	// agents just taken off the desktop, each with onDesktop false
	const { desktopApps } = useSubscriptions();

	// What the desktop shows: the entries on it, launchers excluded, by name
	const apps = useMemo(
		() => desktopApps
			.filter((a) => a.onDesktop && a.id !== 'rocketride.home' && a.id !== 'rocketride.hello' && a.id !== 'rocketride.pipeBuilder')
			.sort((a, b) => (a.name ?? '').localeCompare(b.name ?? '')),
		[desktopApps],
	);

	// Where the plan box hangs: this pane's right edge and top, measured on
	// mount, on a window resize and when the pane is shown or hidden (an
	// IntersectionObserver; no ResizeObserver, so a pane resized without the
	// window keeps its anchor until the next window resize). A hidden tab has
	// no width, so no anchor: the box then sits in the Desktop's column.
	const paneRef = useRef<HTMLDivElement>(null);
	const [planRail, setPlanRail] = useState<IRailAnchor | undefined>(undefined);
	useEffect(() => {
		const measure = (): void => {
			const pane = paneRef.current;
			const next = pane ? railAnchorOf(pane.getBoundingClientRect(), document.documentElement.clientWidth, SIDE_PAD) : undefined;
			setPlanRail((prev) => (prev?.right === next?.right && prev?.top === next?.top ? prev : next));
		};
		measure();
		window.addEventListener('resize', measure);
		const pane = paneRef.current;
		const seen = pane && typeof IntersectionObserver === 'function' ? new IntersectionObserver(measure) : null;
		if (seen && pane) seen.observe(pane);
		return () => {
			window.removeEventListener('resize', measure);
			seen?.disconnect();
		};
	}, []);

	// Find's "Search the Catalog": the Catalog in a new tab
	const onSearchCatalog = useCallback((text: string) => {
		window.open(catalogSearchUrl(text, window.location.origin), '_blank', 'noopener');
	}, []);

	// A host whose shell predates DesktopView gets a notice, not a crash
	if (!DesktopView) {
		return <div style={styles.unavailable}>The desktop requires a newer shell.</div>;
	}

	return (
		<div ref={paneRef} style={styles.container}>
			<DesktopView apps={apps} planRail={planRail} composed find onSearchCatalog={onSearchCatalog} />
		</div>
	);
};

export default DesktopProvider;
