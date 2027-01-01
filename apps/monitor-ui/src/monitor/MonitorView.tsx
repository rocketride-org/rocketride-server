// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * MonitorView — Top-level entry point for the server monitor dashboard.
 *
 * This is the single component that host applications render. It receives
 * the dashboard snapshot, the activity events and the engine map as props
 * (data-in, callbacks-out), so the host controls all data fetching and DAP
 * communication.
 *
 * Five pages: Overview, Engines, Connections, Tasks, Activity. Overview,
 * Engines and Tasks are drawn from the ENGINE MAP (tasks, the engine each
 * points to, pipes, IGlobal sets), which the server pushes: they ask the
 * server for nothing. Connections renders the shared server grid; a host
 * with a client passes the paged `listConnections` fetcher and polls the
 * combined `onRefetchReady` trigger.
 *
 * A click on anything that names a task, an engine or an IGlobal set opens
 * it in the detail pane (EngineMapDetail), which this view owns, so every
 * page opens the same pane.
 */

import React, { useState, useMemo, useRef, useCallback, useEffect, CSSProperties } from 'react';
import type { ListPageRequest, ListPageResponse } from 'rocketride';
import type { DashboardResponse, DashboardConnection, ActivityEvent } from './types';
import { OverviewPanel, ConnectionsPanel, TasksPanel, ActivityPanel, EnginesPanel, EngineMapDetail, GlobalContextPage } from './components';
import { TabPanel } from 'shell';
import { ContentHeader } from 'shell';
import { TabControl } from 'shell';
import type { ITabPanelPanel } from 'shell';
import type { ViewMenu } from 'shell';
import { commonStyles } from 'shell';
import type { IEngineMapData } from './useEngineMap';
import type { IMonitorFilter, MonitorPageId } from './engineMap/model';
import type { MonitorPick } from './engineMap/visuals';
import { mergeActivity } from './utils';

export type { MonitorPageId } from './engineMap/model';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	root: {
		position: 'relative',
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		fontFamily: 'var(--rr-font-family-widget)',
		fontSize: 'var(--rr-font-size-widget)',
		color: 'var(--rr-text-primary)',
		backgroundColor: 'var(--rr-bg-default)',
		lineHeight: 1.5,
	} as CSSProperties,
	disconnected: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		flexDirection: 'column',
		gap: 8,
		padding: '60px 24px',
		color: 'var(--rr-text-secondary)',
		textAlign: 'center',
	} as CSSProperties,
	// Fills the space below the top TabControl strip; TabPanel's
	// 100%-height wrapper resolves against this definite flex box.
	pageBody: {
		display: 'flex',
		flexDirection: 'column',
		flex: 1,
		minWidth: 0,
		minHeight: 0,
	} as CSSProperties,
	// The Engines page while an IGlobal context page takes its place
	hidden: {
		display: 'none',
	} as CSSProperties,
};

// =============================================================================
// TYPES
// =============================================================================

export interface IMonitorViewProps {
	/**
	 * Document display name for the page header. When provided, the view
	 * renders a stock {@link ContentHeader} titled with this name (matching
	 * the host's tab title), pinned between the page strip and the scrolling
	 * page bodies. No header renders without it.
	 */
	documentTitle?: string;
	/** Full dashboard snapshot from rrext_dashboard response, or null if not yet loaded. */
	data: DashboardResponse | null;
	/** Activity events pushed from the server (newest first). */
	events: ActivityEvent[];
	/** The engine map (from useEngineMap): tasks, engines, pipes and IGlobal sets, kept by pushed events. */
	map: IEngineMapData;
	/** Callback to request a manual data refresh from the host. */
	onRefresh?: () => void;
	/**
	 * Optional server-paginated connections fetcher — presence switches the
	 * Connections grid to REMOTE mode (host binds it to `listConnections`).
	 */
	listConnections?: (req: ListPageRequest) => Promise<ListPageResponse<DashboardConnection>>;
	/**
	 * Receives a refetch that silently re-requests the current page of the
	 * remote Connections grid — the host polls it (usePolling, 3s) the way
	 * the admin views poll their own grids.
	 */
	onRefetchReady?: (refetch: () => void) => void;
	/**
	 * Controlled active page. When set, the view renders this page and
	 * ignores its internal tab state; page switches (a strip tab, or a page
	 * sending the user to another, as "Show on Engines" does) are reported
	 * through `onPageChange` instead of applied locally. Hosts that render
	 * their own switcher (monitor-ui's sidebar menu) pair this with
	 * `hideTabs`.
	 */
	activePage?: MonitorPageId;
	/** Fired with the target page id when the view wants another page shown. */
	onPageChange?: (page: MonitorPageId) => void;
	/**
	 * Hide the top TabControl strip — the host provides the page switcher
	 * (e.g. a sidebar menu) and drives the view via `activePage`.
	 */
	hideTabs?: boolean;
}

type TabId = MonitorPageId;

/**
 * Per-page header subtitles — "{Page} — {short descriptor}" (the ProjectView
 * DOC_SUBVIEW_SUBTITLES convention).
 */
const PAGE_SUBTITLES: Record<TabId, string> = {
	overview: 'Overview: server health at a glance.',
	engines: 'Engines: every engine and the tasks on it.',
	connections: 'Connections: every client attached to this server.',
	tasks: 'Tasks: every task, by agent.',
	activity: 'Activity: the live server event feed.',
};

// =============================================================================
// COMPONENT
// =============================================================================

const MonitorView: React.FC<IMonitorViewProps> = ({ documentTitle, data, events, map, onRefresh, listConnections, onRefetchReady, activePage, onPageChange, hideTabs }) => {
	const [localTab, setLocalTab] = useState<TabId>('overview');
	// Controlled when the host passes activePage; self-managed otherwise.
	const activeTab = activePage ?? localTab;
	/** Routes a page pick to the controller (host or local state). */
	const selectTab = useCallback(
		(id: TabId): void => {
			if (activePage !== undefined) onPageChange?.(id);
			else setLocalTab(id);
		},
		[activePage, onPageChange]
	);

	// ── What the detail pane shows, and the IGlobal set whose full page is open ──
	const [pick, setPick] = useState<MonitorPick | null>(null);
	const [contextSet, setContextSet] = useState<string | null>(null);

	// ── A filter one page handed another ("Show on Engines"); a new object each time, so it applies again ──
	const [enginesFilter, setEnginesFilter] = useState<IMonitorFilter | undefined>(undefined);
	const [tasksFilter, setTasksFilter] = useState<IMonitorFilter | undefined>(undefined);

	/** Switch page, optionally handing the target page a filter. */
	const navigate = useCallback(
		(page: MonitorPageId, filter?: IMonitorFilter): void => {
			if (page === 'engines') {
				setContextSet(null);
				if (filter) setEnginesFilter({ ...filter });
			}
			if (page === 'tasks' && filter) setTasksFilter({ ...filter });
			selectTab(page);
		},
		[selectTab]
	);

	/** Open an IGlobal set's full page: it takes the place of the Engines page. */
	const openContext = useCallback(
		(setId: string): void => {
			setContextSet(setId);
			setPick(null);
			selectTab('engines');
		},
		[selectTab]
	);

	// ── Connections grid refetch ─────────────────────────────────────────
	const connectionsRefetchRef = useRef<(() => void) | null>(null);
	/** Registration callback handed to the Connections grid. */
	const handleConnectionsRefetchReady = useCallback((refetch: () => void) => {
		connectionsRefetchRef.current = refetch;
	}, []);
	// Hand the host one stable trigger (no-op until the grid mounts).
	useEffect(() => {
		onRefetchReady?.(() => {
			connectionsRefetchRef.current?.();
		});
	}, [onRefetchReady]);

	// One activity stream: the server's events and the engine and IGlobal changes read off the map
	const activity = useMemo(() => mergeActivity(events, map.changes), [events, map.changes]);

	const { view } = map;

	// ViewMenu declaration — rendered by this view's own TabControl strip.
	const viewMenu = useMemo<ViewMenu>(
		() => ({
			entries: [
				{ id: 'overview', label: 'Overview' },
				{ id: 'engines', label: 'Engines', ...(view.ready ? { count: view.engines.length } : {}) },
				{ id: 'connections', label: 'Connections', ...(data ? { count: data.overview.totalConnections } : {}) },
				{ id: 'tasks', label: 'Tasks', ...(view.ready ? { count: view.tasks.length } : data ? { count: data.overview.activeTasks } : {}) },
				{ id: 'activity', label: 'Activity', ...(activity.length > 0 ? { count: activity.length } : {}) },
			],
		}),
		[data, view.ready, view.engines.length, view.tasks.length, activity.length]
	);

	const panels = useMemo<Record<string, ITabPanelPanel>>(() => {
		const loading = {
			content: (
				<div style={commonStyles.tabContent}>
					<div style={styles.disconnected}>
						<div style={commonStyles.textMuted}>Loading dashboard data...</div>
					</div>
				</div>
			),
		};
		return {
			// Overview and Connections need the dashboard snapshot; Engines and Tasks are drawn from the map alone
			overview: data
				? {
						content: (
							<div style={commonStyles.tabContent}>
								<OverviewPanel data={data} events={activity} map={map} onPick={setPick} onNavigate={navigate} onRefresh={onRefresh} />
							</div>
						),
					}
				: loading,
			engines: {
				content: (
					<div style={commonStyles.tabContent}>
						{contextSet != null && <GlobalContextPage setId={contextSet} view={view} onBack={() => setContextSet(null)} onPick={setPick} />}
						{/* Hidden, not unmounted, while a context page is open (as TabPanel hides a page): its filters and sort are there on the way back */}
						<div style={contextSet != null ? styles.hidden : undefined}>
							<EnginesPanel map={map} onPick={setPick} selected={pick} filter={enginesFilter} />
						</div>
					</div>
				),
			},
			connections: data
				? {
						content: (
							<div style={commonStyles.tabContent}>
								{/* Snapshot rows back the LOCAL grid; a host fetcher switches
								    it REMOTE (conditional spread keeps the prop truly absent
								    for hosts without one). */}
								<ConnectionsPanel connections={data.connections} {...(listConnections ? { listConnections } : {})} onRefetchReady={handleConnectionsRefetchReady} map={view} onPick={setPick} />
							</div>
						),
					}
				: loading,
			tasks: {
				content: (
					<div style={commonStyles.tabContent}>
						<TasksPanel map={view} onPick={setPick} filter={tasksFilter} mapError={map.error} />
					</div>
				),
			},
			activity: {
				content: (
					<div style={commonStyles.tabContent}>
						<ActivityPanel events={activity} />
					</div>
				),
			},
		};
	}, [data, activity, map, view, pick, contextSet, enginesFilter, tasksFilter, navigate, onRefresh, listConnections, handleConnectionsRefetchReady]);

	return (
		<div style={styles.root}>
			{/* Page strip — the view renders its own tabs at the very top,
			    unless the host supplies its own switcher (hideTabs). */}
			{!hideTabs && <TabControl menu={viewMenu} activeId={activeTab} onSelect={(id) => selectTab(id as TabId)} />}
			{/* Page title, PINNED with the strip (shell hosts only — see the
			    documentTitle prop); only the panel bodies below scroll. */}
			{documentTitle && <ContentHeader title={documentTitle} subtitle={PAGE_SUBTITLES[activeTab]} />}
			{/* Page bodies fill the space below the strip. */}
			<div style={styles.pageBody}>
				<TabPanel panels={panels} activeId={activeTab} />
			</div>
			{/* The detail pane: a task, an engine or an IGlobal set, opened from any page. */}
			<EngineMapDetail pick={pick} view={view} onPick={setPick} onClose={() => setPick(null)} onOpenContext={openContext} onNavigate={navigate} />
		</div>
	);
};

export default MonitorView;
