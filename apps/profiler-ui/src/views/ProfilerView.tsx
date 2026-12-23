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
// PROFILER VIEW — the profiler FRAME (viz + table; controls live in the sidebar)
// =============================================================================
//
// SnakeViz-style stack: Sunburst/Icicle → Call Stack → Stats Table. The
// control entries (target, session, start/stop, viz knobs) moved to the
// sidebar panel (2026-10-14): this frame owns ALL state and server calls,
// publishes a ProfilerControlsState over its channel, and applies the
// ProfilerActions the panel sends back (see profilerBridge.ts).
//
// The profiled server is ALWAYS the host's connected engine (the shell
// connection singleton) — per-connection host/port selection is gone.
// Table row click and viz arc click both re-root the visualisation.
// =============================================================================

import React, { useEffect, useState, useCallback, useRef } from 'react';
import type { CSSProperties } from 'react';
import { commonStyles } from 'shell';
import type { ProfileThreadInfo, ProfileThreadsResponse, ProfileTreeNode, ProfileTreeResponse, VizStyle } from './visualizations/types';
import type { ProfilerAction, ProfilerControlsState, ProfilerFrameChannel } from '../profilerBridge';
import type { ProfilerEngine } from '../engine';
import { extractProfilerError, formatStatusLine } from '../profilerStatus';
import type { CProfileStatus } from '../profilerStatus';
import ReportText from './visualizations/ReportText';
import FlameGraph from './visualizations/FlameGraph';
import SunburstChart from './visualizations/SunburstChart';
import StatsTable from './visualizations/StatsTable';

// =============================================================================
// TYPES
// =============================================================================

/** A running task entry from rrext_get_tasks. */
interface TaskEntry {
	name: string;
	token: string;
	status: string;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** Status polling interval in milliseconds. */
const STATUS_POLL_MS = 3000;

/** Task list refresh interval in milliseconds. */
const TASKS_POLL_MS = 10000;

/** Available depth options for the viz depth dropdown (matches snakeviz). */
const DEPTH_OPTIONS = [3, 5, 10, 15, 20];

/** Available cutoff options for the viz cutoff dropdown (matches snakeviz). */
const CUTOFF_OPTIONS = [
	{ value: 0.001, label: '1/1000' },
	{ value: 0.01, label: '1/100' },
	{ value: 0, label: 'None' },
];

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	/** Root container fills entire client area. */
	container: {
		...commonStyles.columnFill,
		padding: 20,
		gap: 12,
		overflow: 'hidden',
	} as CSSProperties,

	/** Generic button base (the report modal's close button). */
	button: {
		padding: '6px 14px',
		border: 'none',
		borderRadius: 4,
		fontSize: 13,
		cursor: 'pointer',
		fontWeight: 500,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	// =========================================================================
	// VIZ CONTROLS ROW
	// =========================================================================

	/** Viz controls bar — thread, style, depth, cutoff, reset. */
	vizControls: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		flexWrap: 'wrap',
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	/** Label within viz controls. */
	vizLabel: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
	} as CSSProperties,

	/** Smaller dropdown for viz controls. */
	smallSelect: {
		padding: '4px 8px',
		border: '1px solid var(--rr-border)',
		background: 'var(--rr-bg-input)',
		color: 'var(--rr-text-primary)',
		borderRadius: 4,
		fontSize: 12,
		fontFamily: 'var(--rr-font-family)',
	} as CSSProperties,

	/** Small button for Reset Root. */
	smallButton: {
		padding: '4px 10px',
		border: '1px solid var(--rr-border)',
		borderRadius: 4,
		fontSize: 12,
		cursor: 'pointer',
		fontFamily: 'var(--rr-font-family)',
		background: 'var(--rr-bg-input)',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	/** Disconnected state placeholder. */
	disconnected: {
		...commonStyles.columnFill,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-text-secondary)',
		fontSize: 14,
	} as CSSProperties,

	// =========================================================================
	// CALL STACK
	// =========================================================================

	/** Call stack breadcrumb bar. */
	callStack: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		padding: '6px 8px',
		fontSize: 12,
		fontFamily: 'var(--rr-font-mono, monospace)',
		color: 'var(--rr-text-secondary)',
		borderTop: '1px solid var(--rr-border)',
		borderBottom: '1px solid var(--rr-border)',
		flexWrap: 'wrap',
	} as CSSProperties,

	/** Clickable call stack entry. */
	callStackLink: {
		color: 'var(--rr-text-link)',
		cursor: 'pointer',
		background: 'none',
		border: 'none',
		padding: 0,
		fontFamily: 'inherit',
		fontSize: 12,
	} as CSSProperties,

	/** Call stack separator arrow. */
	callStackSep: {
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// =========================================================================
	// LAYOUT SECTIONS
	// =========================================================================

	/** Visualisation area — takes available space. */
	vizArea: {
		flex: 1,
		display: 'flex',
		flexDirection: 'column',
		minHeight: 200,
		overflow: 'hidden',
	} as CSSProperties,

	/** Table area — takes remaining space. */
	tableArea: {
		flex: 1,
		display: 'flex',
		flexDirection: 'column',
		minHeight: 150,
		overflow: 'hidden',
	} as CSSProperties,

	// =========================================================================
	// REPORT MODAL
	// =========================================================================

	/** Modal backdrop. */
	modalBackdrop: {
		// The shell's modal backdrop (its scrim colour); this one keeps its own stacking level
		...commonStyles.modalOverlay,
		zIndex: 9000,
	} as CSSProperties,

	/** Modal dialog. */
	modalDialog: {
		background: 'var(--rr-bg-paper)',
		borderRadius: 8,
		width: '80%',
		maxWidth: 900,
		maxHeight: '80vh',
		display: 'flex',
		flexDirection: 'column',
		overflow: 'hidden',
		border: '1px solid var(--rr-border)',
		boxShadow: '0 8px 32px var(--rr-shadow-widget)',
	} as CSSProperties,

	/** Modal header. */
	modalHeader: {
		display: 'flex',
		justifyContent: 'space-between',
		alignItems: 'center',
		padding: '12px 16px',
		borderBottom: '1px solid var(--rr-border)',
	} as CSSProperties,

	/** Modal body. */
	modalBody: {
		flex: 1,
		overflow: 'hidden',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

interface ProfilerViewProps {
	/**
	 * The controls channel this frame publishes state to and receives panel
	 * actions from — the in-document emitter in the full app, the peer-backed
	 * face in a dev-tool mount.
	 */
	channel: ProfilerFrameChannel;
	/**
	 * The engine surface — local (the realm's client) in the full app,
	 * controller-routed in dev-tool frames. The view never holds a client.
	 */
	engine: ProfilerEngine;
}

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Find a node in the tree by identity (file + line + name).
 * Returns the path (ancestor chain) from root to the found node.
 */
function findNodePath(
	root: ProfileTreeNode,
	target: ProfileTreeNode,
): ProfileTreeNode[] | null {
	if (root.name === target.name && root.file === target.file && root.line === target.line) {
		return [root];
	}
	for (const child of root.children) {
		const path = findNodePath(child, target);
		if (path) return [root, ...path];
	}
	return null;
}

/** Dropdown label for a thread; the tid tells apart threads that share a name. */
function threadLabel(thread: ProfileThreadInfo): string {
	return `${thread.name ?? 'unnamed'} · tid ${thread.tid} · ${thread.ttot.toFixed(3)}s`;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * SnakeViz-style profiler frame against the host's connected engine.
 *
 * Stacked layout: sunburst/icicle → call stack → table (always visible
 * simultaneously). All controls render in the sidebar panel and arrive here
 * as channel actions.
 */
const ProfilerView: React.FC<ProfilerViewProps> = ({ channel, engine }) => {
	const isConnected = engine.ready;

	// =========================================================================
	// STATE
	// =========================================================================

	// Server state
	const [status, setStatus] = useState<CProfileStatus | null>(null);
	const [treeData, setTreeData] = useState<ProfileTreeResponse | null>(null);
	const [report, setReport] = useState<string>('');
	const [tasks, setTasks] = useState<TaskEntry[]>([]);
	const [target, setTarget] = useState<string | null>(null);
	const [error, setError] = useState<string>('');
	const [statusError, setStatusError] = useState<string>('');

	// Viz state — snakeviz controls
	const [vizStyle, setVizStyle] = useState<VizStyle>('sunburst');
	const [vizDepth, setVizDepth] = useState<number>(10);
	const [vizCutoff, setVizCutoff] = useState<number>(0.001);
	const [showSystemCalls, setShowSystemCalls] = useState<boolean>(false);

	// Thread breakdown — a null selection shows all threads merged
	const [threads, setThreads] = useState<ProfileThreadInfo[]>([]);
	const [selectedThread, setSelectedThread] = useState<number | null>(null);

	// Root tracking — distinct from tree root
	const [vizRoot, setVizRoot] = useState<ProfileTreeNode | null>(null);
	const [originalRoot, setOriginalRoot] = useState<ProfileTreeNode | null>(null);
	const [callStack, setCallStack] = useState<ProfileTreeNode[]>([]);

	// Report modal
	const [showReportModal, setShowReportModal] = useState(false);
	// Dialog box ref — receives focus on open so keyboard/screen-reader users
	// land inside the modal.
	const reportDialogRef = useRef<HTMLDivElement | null>(null);

	// Escape closes the report modal (matching the shell modal pattern); the
	// backdrop stays inert per the deliberate-dismissal policy.
	useEffect(() => {
		if (!showReportModal) return;
		// Move focus into the freshly-opened dialog.
		reportDialogRef.current?.focus();
		const onKeyDown = (e: KeyboardEvent): void => {
			if (e.key === 'Escape') setShowReportModal(false);
		};
		document.addEventListener('keydown', onKeyDown);
		return () => document.removeEventListener('keydown', onKeyDown);
	}, [showReportModal]);

	// Polling refs
	const statusIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);
	const tasksIntervalRef = useRef<ReturnType<typeof setInterval> | null>(null);

	// Guard against stale async responses when target or engine changes mid-flight
	const fetchIdRef = useRef<number>(0);
	const statusIdRef = useRef<number>(0);
	const statusAppliedIdRef = useRef<number>(0);
	const tasksIdRef = useRef<number>(0);
	const tasksAppliedIdRef = useRef<number>(0);
	const tasksGenRef = useRef<number>(0);
	const targetRef = useRef<string | null>(null);
	const targetGenRef = useRef<number>(0);
	const statusGenRef = useRef<number>(-1);
	const prevEngineRef = useRef<ProfilerEngine>(engine);

	// Guard so an existing server-side report is rehydrated at most once per target
	const rehydratedTargetRef = useRef<string | null | undefined>(undefined);

	/** Drop in-flight report fetches and clear cached report/tree/thread state. */
	const clearReportData = useCallback(() => {
		fetchIdRef.current++;
		setReport('');
		setTreeData(null);
		setOriginalRoot(null);
		setVizRoot(null);
		setCallStack([]);
		setThreads([]);
		setSelectedThread(null);
	}, []);

	/** Invalidate per-target requests and clear all per-target state. */
	const resetTargetState = useCallback(() => {
		targetGenRef.current++;
		statusAppliedIdRef.current = statusIdRef.current;
		rehydratedTargetRef.current = undefined;
		clearReportData();
		setStatus(null);
		setStatusError('');
		setError('');
		setShowReportModal(false);
	}, [clearReportData]);

	// Clear cached state on disconnect or when the engine instance is swapped
	// so reconnecting cannot retain a previous server's report or tasks.
	useEffect(() => {
		if (!isConnected || prevEngineRef.current !== engine) {
			prevEngineRef.current = engine;
			tasksGenRef.current++;
			tasksAppliedIdRef.current = tasksIdRef.current;
			resetTargetState();
			setTasks([]);
		}
	}, [isConnected, engine, resetTargetState]);

	// =========================================================================
	// STATUS POLLING
	// =========================================================================

	/** Fetch profiling status for the selected target. */
	const fetchStatus = useCallback(async () => {
		if (!engine.ready) return;
		const id = ++statusIdRef.current;
		const gen = targetGenRef.current;
		try {
			const args: Record<string, unknown> = {};
			if (target) args.target = target;
			const result = await engine.call<CProfileStatus>('rrext_cprofile_status', args);
			if (gen !== targetGenRef.current || id < statusAppliedIdRef.current) return;
			statusAppliedIdRef.current = id;
			statusGenRef.current = gen;
			setStatus(result);
			setStatusError('');
		} catch (err) {
			console.log('[ProfilerView] Status fetch failed:', err);
			if (gen !== targetGenRef.current || id < statusAppliedIdRef.current) return;
			statusAppliedIdRef.current = id;
			statusGenRef.current = gen;
			setStatus(null);
			setStatusError(extractProfilerError(err, 'Failed to fetch profiling status'));
		}
	}, [engine, target]);

	/** Start polling status when connected. */
	useEffect(() => {
		if (!isConnected) {
			if (statusIntervalRef.current) { clearInterval(statusIntervalRef.current); statusIntervalRef.current = null; }
			return;
		}
		fetchStatus();
		statusIntervalRef.current = setInterval(fetchStatus, STATUS_POLL_MS);
		return () => {
			if (statusIntervalRef.current) { clearInterval(statusIntervalRef.current); statusIntervalRef.current = null; }
		};
	}, [isConnected, fetchStatus]);

	// =========================================================================
	// TASK LIST POLLING
	// =========================================================================

	/** Fetch the list of running tasks/pipelines for the target dropdown. */
	const fetchTasks = useCallback(async () => {
		if (!engine.ready) return;
		const id = ++tasksIdRef.current;
		const gen = tasksGenRef.current;
		try {
			const result = await engine.call<{ tasks: TaskEntry[] }>('rrext_get_tasks', {});
			if (gen !== tasksGenRef.current || id < tasksAppliedIdRef.current) return;
			tasksAppliedIdRef.current = id;
			setTasks(result.tasks || []);
		} catch {
			if (gen !== tasksGenRef.current || id < tasksAppliedIdRef.current) return;
			tasksAppliedIdRef.current = id;
			setTasks([]);
		}
	}, [engine]);

	/** Start polling task list when connected. */
	useEffect(() => {
		if (!isConnected) {
			if (tasksIntervalRef.current) { clearInterval(tasksIntervalRef.current); tasksIntervalRef.current = null; }
			return;
		}
		fetchTasks();
		tasksIntervalRef.current = setInterval(fetchTasks, TASKS_POLL_MS);
		return () => {
			if (tasksIntervalRef.current) { clearInterval(tasksIntervalRef.current); tasksIntervalRef.current = null; }
		};
	}, [isConnected, fetchTasks]);

	// =========================================================================
	// REPORT FETCHING
	// =========================================================================

	/** Fetch both the text report and structured tree data. */
	const fetchReport = useCallback(async (systemCalls?: boolean) => {
		if (!engine.ready) return;

		// Increment fetch ID so stale responses from a previous target are ignored
		const id = ++fetchIdRef.current;

		const args: Record<string, unknown> = {};
		if (target) args.target = target;

		// Fetch text report
		try {
			const textResult = await engine.call<{ report: string }>('rrext_cprofile_report', args);
			if (fetchIdRef.current !== id) return; // stale response
			setReport(textResult.report || 'No report available.');
		} catch (err) {
			console.log('[ProfilerView] Text report fetch failed:', err);
			if (fetchIdRef.current !== id) return;
			setReport('');
		}

		// Fetch the thread list. A server without the command only hides the
		// selector; everything else keeps working on all threads
		let thread = selectedThread;
		try {
			const threadsResult = await engine.call<ProfileThreadsResponse>('rrext_cprofile_threads', args);
			if (fetchIdRef.current !== id) return; // stale response
			const threadList = threadsResult.threads || [];
			setThreads(threadList);
			// The selection may name a thread of an earlier session
			if (thread !== null && !threadList.some((t) => t.id === thread)) {
				thread = null;
				setSelectedThread(null);
			}
		} catch (err) {
			console.log('[ProfilerView] Thread list fetch failed:', err);
			if (fetchIdRef.current !== id) return;
			setThreads([]);
			thread = null;
			setSelectedThread(null);
		}

		// Fetch tree data — pass include_system flag to server
		const treeArgs: Record<string, unknown> = { ...args };
		const includeSystem = systemCalls ?? showSystemCalls;
		treeArgs.include_system = includeSystem;
		if (thread !== null) treeArgs.thread = thread;
		try {
			const treeResult = await engine.call<ProfileTreeResponse>('rrext_cprofile_report_tree', treeArgs);
			if (fetchIdRef.current !== id) return; // stale response
			setTreeData(treeResult);
			// Set the original root and initial viz root
			if (treeResult.tree) {
				setOriginalRoot(treeResult.tree);
				setVizRoot(treeResult.tree);
				setCallStack([treeResult.tree]);
			} else {
				// Clear stale roots when tree response is empty
				setOriginalRoot(null);
				setVizRoot(null);
				setCallStack([]);
			}
		} catch (err) {
			console.log('[ProfilerView] Tree report fetch failed:', err);
			if (fetchIdRef.current !== id) return;
			setTreeData(null);
			setOriginalRoot(null);
			setVizRoot(null);
			setCallStack([]);
		}
	}, [engine, target, showSystemCalls, selectedThread]);

	// Re-fetch tree when the system calls toggle or the thread changes (if we
	// have data). The thread list counts as data: a thread whose tree failed
	// to load must still be switchable back to all threads
	useEffect(() => {
		if (treeData?.tree || threads.length > 0) {
			fetchReport();
		}
	// eslint-disable-next-line react-hooks/exhaustive-deps
	}, [showSystemCalls, selectedThread]);

	// Rehydrate an existing report when this view mounts (or re-mounts) without
	// local data — e.g. after the tab is split, which mounts fresh ProfilerView
	// instances. Report DATA lives only in local state and is otherwise populated
	// solely by the live Stop flow, so a fresh instance shows "No profiling data
	// available" even though the server still holds a report (status.has_report
	// stays true because it is server-backed). Fetch it once per target.
	useEffect(() => {
		if (!isConnected) { rehydratedTargetRef.current = undefined; return; }
		if (statusGenRef.current !== targetGenRef.current) return; // wait for current target's status
		if (status?.active === true) return;   // a live session owns the data
		if (!status?.has_report) return;       // nothing on the server to rehydrate
		if (treeData?.tree != null) return;    // already have data locally
		if (rehydratedTargetRef.current === target) return; // already attempted for this target
		rehydratedTargetRef.current = target;
		fetchReport();
	}, [isConnected, status?.active, status?.has_report, target, treeData, fetchReport]);

	// =========================================================================
	// ROOT CHANGE HANDLER
	// =========================================================================

	/**
	 * Handle re-rooting the visualisation (from viz click or table row click).
	 * Builds the call stack by finding the path from the original root.
	 */
	const handleRootChange = useCallback((node: ProfileTreeNode) => {
		// Find the matching node in the ORIGINAL tree (not a pruned/copied node
		// from d3 — those lose their full subtree after limitDepth/pruneTree)
		if (originalRoot) {
			const path = findNodePath(originalRoot, node);
			if (path) {
				// Use the last element of the path — that's the node from the
				// original tree with its full subtree intact
				setVizRoot(path[path.length - 1]);
				setCallStack(path);
				return;
			}
		}
		// Fallback: use the clicked node directly
		setVizRoot(node);
		setCallStack([node]);
	}, [originalRoot]);

	// =========================================================================
	// ACTIONS
	// =========================================================================

	/** Start a new profiling session on the selected target. */
	const handleStart = async (session: string) => {
		if (!engine.ready) return;
		const gen = targetGenRef.current;
		try {
			const args: Record<string, unknown> = {};
			if (target) args.target = target;
			if (session.trim()) args.session = session.trim();

			const result = await engine.call<{ status: string; message?: string }>('rrext_cprofile_start', args);
			if (targetGenRef.current !== gen) return;
			if (result.status === 'error') {
				setError(result.message || 'Failed to start profiling');
			} else {
				setError('');
				// Drop any report fetch still in flight, or it would restore
				// the previous session's data cleared below
				clearReportData();
			}
			await fetchStatus();
		} catch (err: unknown) {
			if (targetGenRef.current !== gen) return;
			setError(extractProfilerError(err, 'Failed to start profiling'));
		}
	};

	/** Stop the active profiling session and fetch the report. */
	const handleStop = async () => {
		if (!engine.ready) return;
		const gen = targetGenRef.current;
		try {
			const args: Record<string, unknown> = {};
			if (target) args.target = target;

			const result = await engine.call<{ status: string; message?: string }>('rrext_cprofile_stop', args);
			if (targetGenRef.current !== gen) return;
			if (result.status === 'error') {
				setError(result.message || 'Failed to stop profiling');
			} else {
				setError('');
				await fetchReport();
				if (targetGenRef.current !== gen) return;
			}
			await fetchStatus();
		} catch (err: unknown) {
			if (targetGenRef.current !== gen) return;
			setError(extractProfilerError(err, 'Failed to stop profiling'));
		}
	};

	/** Reset Zoom — go back to original root. */
	const handleResetRoot = useCallback(() => {
		if (originalRoot) {
			setVizRoot(originalRoot);
			setCallStack([originalRoot]);
		}
	}, [originalRoot]);

	// =========================================================================
	// CONTROLS CHANNEL — publish state, apply panel actions
	// =========================================================================

	const isActive = status?.active === true;
	const hasData = treeData?.tree != null;

	// Publish the session-controls state on every relevant change. The channel
	// replays the latest snapshot to a late-attaching panel.
	useEffect(() => {
		const statusLine = formatStatusLine(status);
		const state: ProfilerControlsState = {
			connected: isConnected,
			active: isActive,
			ownedByOther: isActive && status?.owned === false,
			statusLine,
			hasReport: status?.has_report === true,
			error: error || statusError,
			targets: tasks.map((t) => ({ token: t.token, label: `${t.name} (${t.status})` })),
			target: target ?? '',
		};
		channel.publishState(state);
	}, [channel, isConnected, isActive, status, error, statusError, tasks, target]);

	// Apply panel actions. The subscription is stable per channel; the handler
	// ref always sees the latest closures (start/stop/fetch bind live state).
	const actionRef = useRef<(action: ProfilerAction) => void>(() => {});
	useEffect(() => {
		actionRef.current = (action) => {
			switch (action.op) {
				case 'setTarget': {
					const nextTarget = action.target || null;
					if (nextTarget !== targetRef.current) {
						targetRef.current = nextTarget;
						resetTargetState();
						setTarget(nextTarget);
					}
					break;
				}
				case 'start':
					if (target !== targetRef.current) return;
					void handleStart(action.session);
					break;
				case 'stop':
					if (target !== targetRef.current) return;
					void handleStop();
					break;
				case 'viewReport':
					if (target !== targetRef.current) return;
					if (!report) void fetchReport();
					setShowReportModal(true);
					break;
			}
		};
	});
	useEffect(() => channel.subscribeActions((action) => actionRef.current(action)), [channel]);

	// =========================================================================
	// RENDER
	// =========================================================================

	// Disconnected state — the profiled server is the host's engine.
	if (!isConnected) {
		return <div style={styles.disconnected}>Waiting for the server connection...</div>;
	}

	const totalTime = treeData?.total_time ?? 0;

	return (
		<div style={styles.container}>
			{/* Viz controls toolbar — only shown when data is available */}
			{(hasData || threads.length > 0) && (
				<div style={styles.vizControls}>
					{/* Thread dropdown — all threads merged, or one alone */}
					{threads.length > 0 && (
						<span style={styles.vizLabel}>
							Thread:
							<select
								style={styles.smallSelect}
								value={selectedThread ?? ''}
								onChange={(e) => setSelectedThread(e.target.value === '' ? null : Number(e.target.value))}
							>
								<option value="">All threads ({threads.length})</option>
								{threads.map((t) => (
									<option key={t.id} value={t.id}>{threadLabel(t)}</option>
								))}
							</select>
						</span>
					)}

					{/* Style dropdown */}
					<span style={styles.vizLabel}>
						Style:
						<select
							style={styles.smallSelect}
							value={vizStyle}
							onChange={(e) => setVizStyle(e.target.value as VizStyle)}
						>
							<option value="sunburst">Sunburst</option>
							<option value="icicle">Icicle</option>
						</select>
					</span>

					{/* Depth dropdown */}
					<span style={styles.vizLabel}>
						Depth:
						<select
							style={styles.smallSelect}
							value={vizDepth}
							onChange={(e) => setVizDepth(Number(e.target.value))}
						>
							{DEPTH_OPTIONS.map((d) => (
								<option key={d} value={d}>{d}</option>
							))}
						</select>
					</span>

					{/* Cutoff dropdown */}
					<span style={styles.vizLabel}>
						Cutoff:
						<select
							style={styles.smallSelect}
							value={vizCutoff}
							onChange={(e) => setVizCutoff(Number(e.target.value))}
						>
							{CUTOFF_OPTIONS.map((opt) => (
								<option key={opt.label} value={opt.value}>{opt.label}</option>
							))}
						</select>
					</span>

					{/* System calls checkbox — off by default, only show project code */}
					<label style={{ ...styles.vizLabel, cursor: 'pointer' }}>
						<input
							type="checkbox"
							checked={showSystemCalls}
							onChange={(e) => setShowSystemCalls(e.target.checked)}
						/>
						System calls
					</label>

					{/* Reset Root button */}
					<button
						style={styles.smallButton}
						onClick={handleResetRoot}
						disabled={vizRoot === originalRoot}
					>
						Reset Root
					</button>
				</div>
			)}

			{/* Visualisation area */}
			<div style={styles.vizArea}>
				{/* No chart while a session is live — the stats table below
				    carries the single empty-state message. */}
				{!isActive && (vizStyle === 'sunburst' ? (
					<SunburstChart
						root={vizRoot}
						totalTime={totalTime}
						maxDepth={vizDepth}
						cutoff={vizCutoff}
						onRootChange={handleRootChange}
					/>
				) : (
					<FlameGraph
						root={vizRoot}
						totalTime={totalTime}
						maxDepth={vizDepth}
						cutoff={vizCutoff}
						onRootChange={handleRootChange}
					/>
				))}
			</div>

			{/* Call stack — shows path from root to current viz root */}
			{hasData && callStack.length > 1 && (
				<div style={styles.callStack}>
					<span>Call Stack:</span>
					{callStack.map((node, i) => (
						<React.Fragment key={i}>
							{i > 0 && <span style={styles.callStackSep}>{'\u2192'}</span>}
							<button
								style={styles.callStackLink}
								onClick={() => handleRootChange(node)}
							>
								{node.name === '<root>' ? 'All' : node.name}
							</button>
						</React.Fragment>
					))}
				</div>
			)}

			{/* Stats table — always visible below the viz */}
			<div style={styles.tableArea}>
				<StatsTable
					treeData={treeData}
					vizRoot={vizRoot}
					onRootChange={handleRootChange}
					showSystemCalls={showSystemCalls}
				/>
			</div>

			{/* Report modal */}
			{showReportModal && (
				/* Backdrop is inert: dismissal is deliberate-only (close button) per
				   the 2026-07-08 design decision — clicking outside must NOT close. */
				<div style={styles.modalBackdrop}>
					<div
						ref={reportDialogRef}
						style={styles.modalDialog}
						role="dialog"
						aria-modal="true"
						aria-labelledby="profiler-report-title"
						// tabIndex -1 lets the box itself take initial focus.
						tabIndex={-1}
					>
						<div style={styles.modalHeader}>
							<h3 id="profiler-report-title" style={{ margin: 0, fontSize: 14 }}>Raw Profile Report</h3>
							{/* Top-right close button. */}
							<button
								style={styles.button}
								onClick={() => setShowReportModal(false)}
								aria-label="Close"
							>
								✕
							</button>
						</div>
						<div style={styles.modalBody}>
							<ReportText report={report} />
						</div>
					</div>
				</div>
			)}
		</div>
	);
};

export default ProfilerView;
