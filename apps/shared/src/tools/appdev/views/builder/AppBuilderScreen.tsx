// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// APP BUILDER SCREEN — the complete shared App Builder surface
// =============================================================================

/**
 * The App Builder's entire view surface: a top TabControl strip switching
 * the activity views — DESIGN | PACKAGE | DEPLOY — with the app's
 * `id · version` in the trailing slot (revised decision D1: activity names,
 * no coach bar, no artifact views). DESIGN is the landing view; PACKAGE
 * describes the app in side tabs (Identity, Assets, Build, Store,
 * Requirements, Review). DASHBOARD was retired and STORE folded into
 * PACKAGE on 2026-11-16 (named-pipes mockups 1.x).
 * Code editing lives OUTSIDE this screen on every host (VSCode edits
 * natively; the web edits through the workspace Explorer's file tabs).
 *
 * Hosts mount this ONE component in exactly one of two ways:
 * rocket-ui direct-mounts it with an adapter over the live client; the
 * VSCode `page-app` webview mounts it with an adapter that bridges every
 * accessor/action over useMessaging to the extension host. The preview
 * surface is the only host-rendered piece, passed in as a slot.
 */

import React, { useEffect, useMemo, useState } from 'react';
import { TabControl } from 'shell';
import type { ViewMenu } from 'shell';
import { DesignView } from './panels/design/DesignView';
import { DeployView } from './panels/deploy/DeployView';
import { PackageView } from './panels/package/PackageView';
import type { AppBuilderStage, AppSummary, IAppBuilderHost } from '../../types';

// =============================================================================
// TYPES
// =============================================================================

/** The prefs key holding the active activity view; the agent's show_view writes it too. */
export const STAGE_PREF_KEY = 'stage';

/**
 * Maps a persisted stage to the CURRENT vocabulary, defaulting to the landing
 * view (DESIGN). Legacy values must not resurrect a tab that is gone:
 * 'develop' predates the DEVELOP -> DESIGN rename, 'code' predates the web
 * host dropping the CODE tab, 'dashboard' predates the DASHBOARD retirement
 * and 'store' predates STORE becoming a PACKAGE side tab (2026-11-16).
 *
 * @param raw - The persisted value, or undefined when never persisted.
 * @returns A stage that exists today.
 */
function normalizeStage(raw: unknown): AppBuilderStage {
	if (raw === 'design' || raw === 'package' || raw === 'deploy') return raw;
	// 'develop' predates the DEVELOP -> DESIGN rename; 'dashboard' predates
	// the DASHBOARD retirement (DESIGN is the landing view now); 'store'
	// predates STORE becoming a PACKAGE side tab (2026-11-16).
	if (raw === 'store') return 'package';
	return 'design';
}

/** Props for the {@link AppBuilderScreen} component. */
export interface IAppBuilderScreenProps {
	/** The host adapter — the single seam to platform data and actions. */
	host: IAppBuilderHost;
	/** The app being built. */
	app: AppSummary;
	/** Host-rendered live preview surface (iframe wrapper). */
	previewPane?: React.ReactNode;
	/**
	 * Show only the preview panel: its toolbar and frame, no tab strip, no
	 * Preview/Components row, no console. The stored tab, pane and console
	 * choices are left as they are, so turning it off shows them again.
	 * Default false.
	 */
	previewOnly?: boolean;
	/** The view the host shows for now, whatever the strip or `previewOnly` would show; the stored tab is left as it is. */
	show?: AppBuilderStage;
	/** The frame the host chose for the preview (see {@link IDesignViewProps.previewFrame}). Absent: the toolbar's own choice. */
	previewFrame?: 'fill' | 'phone';
}

// =============================================================================
// STYLES
// =============================================================================

const styles: Record<string, React.CSSProperties> = {
	wrap: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		minHeight: 0,
		background: 'var(--rr-bg-default)',
	},
	body: {
		flex: 1,
		minHeight: 0,
		position: 'relative',
		display: 'flex',
		flexDirection: 'column',
	},
	// One stage view's layer: fills the body as the view did when it was the
	// body's only child; `display` is set per render (flex shown, none hidden).
	layer: {
		flex: 1,
		minHeight: 0,
		flexDirection: 'column',
	},
	trailing: {
		fontSize: 11,
		fontFamily: 'var(--rr-font-mono, Consolas, monospace)',
		color: 'var(--rr-text-disabled)',
		alignSelf: 'center',
		paddingRight: 4,
	},
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the App Builder screen: TabControl strip + the active view.
 *
 * @param props - See {@link IAppBuilderScreenProps}.
 */
export const AppBuilderScreen: React.FC<IAppBuilderScreenProps> = ({
	host, app, previewPane, previewOnly = false, show, previewFrame,
}) => {
	// ── Stage — the active activity view ─────────────────────────────────
	// Persisted HERE, not by the host: it is a pref like every other App
	// Builder UI pref, read synchronously off the host's prefs partition.
	// Both hosts used to carry identical stage plumbing of their own.
	const [stage, setStage] = useState<AppBuilderStage>(() => normalizeStage(host.getPref?.(STAGE_PREF_KEY)));
	// The stage follows its pref live, so a write from outside this screen (the agent showing Design) moves
	// an open builder too. The first read catches a write that landed between render and subscribe.
	// Hosts without live prefs (VS Code) read it once more here and never again.
	useEffect(() => {
		const follow = (): void => setStage(normalizeStage(host.getPref?.(STAGE_PREF_KEY)));
		follow();
		return host.subscribePrefs?.(follow);
	}, [host]);

	// The activity views (named-pipes mockups 1.x, 2026-11-16): Design lands
	// first; Package describes the app, Store included, in side tabs.
	const viewMenu: ViewMenu = useMemo(() => ({
		entries: [
			{ id: 'design', label: 'Design' },
			{ id: 'package', label: 'Package' },
			{ id: 'deploy', label: 'Deploy' },
		],
	}), []);

	/** Switch views and persist the selection. */
	const selectStage = (id: string): void => {
		const next = id as AppBuilderStage;
		setStage(next);
		host.setPref?.(STAGE_PREF_KEY, next);
	};

	// Preview-only shows DESIGN without selecting it: the stored stage stays
	// what the strip last chose, so turning preview-only off lands there again.
	const shown: AppBuilderStage = show ?? (previewOnly ? 'design' : stage);

	// ── Stage lifetime — a view mounts on its first showing, then stays ──
	// Hiding a view must not drop it: an unsaved Package or Deploy draft
	// would be reloaded from disk on its next mount, and the preview (its
	// iframe and dev session) rebooted, by a tab switch or a Coder/Builder
	// switch, neither of which asks to discard anything. A view never shown
	// is never mounted. Adjusted during render (React's derived-state
	// pattern) so the newly shown view mounts in this same pass.
	const [visited, setVisited] = useState<ReadonlySet<AppBuilderStage>>(() => new Set([shown]));
	if (!visited.has(shown)) setVisited(new Set(visited).add(shown));

	/**
	 * The style of a stage view's layer: laid out like the body while shown,
	 * display:none while hidden. A hidden layer measures 0x0; DesignView
	 * keeps its last real size through that and re-measures when shown.
	 *
	 * @param id - The stage the layer holds.
	 * @returns The layer's style.
	 */
	const layer = (id: AppBuilderStage): React.CSSProperties => ({ ...styles.layer, display: shown === id ? 'flex' : 'none' });

	// Each retained view is told whether it is the one shown (`active`).
	// Hiding is not enough on its own: a hidden view's open dialog keeps the
	// keyboard and a portalled menu stays on screen, so an inactive view
	// closes them; and a hidden view sees no package.json edit, so a view
	// shown again re-reads the file, carrying only the fields its user
	// changed in an unsaved draft.

	// Every child below keeps its slot whether preview-only is on or off (a
	// hidden piece renders `false` in its place), so DesignView, and the
	// preview iframe inside it, is the same instance across a switch.
	return (
		<div style={styles.wrap}>
			{/* Top strip — the stock TabControl with the id·version note */}
			{!previewOnly && (
				<TabControl
					menu={viewMenu}
					activeId={stage}
					onSelect={selectStage}
					trailing={
						<span style={styles.trailing}>
							{app.id}{app.version ? ` · v${app.version}` : ''}
						</span>
					}
				/>
			)}

			{/* View body — every visited view, the shown one visible */}
			<div style={styles.body}>
				{visited.has('design') && (
					<div style={layer('design')}>
						<DesignView host={host} previewPane={previewPane} previewOnly={previewOnly} previewFrame={previewFrame} active={shown === 'design'} />
					</div>
				)}
				{/* The files carry the app's SLUG; the organization that deploys
				    attaches its developer id, so there is no namespace to gate. */}
				{visited.has('package') && (
					<div style={layer('package')}>
						<PackageView host={host} app={app} onNavigate={selectStage} active={shown === 'package'} />
					</div>
				)}
				{visited.has('deploy') && (
					<div style={layer('deploy')}>
						<DeployView host={host} app={app} active={shown === 'deploy'} publishCheck={host.publishCheck} />
					</div>
				)}
			</div>
		</div>
	);
};
