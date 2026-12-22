// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// PIPELINES TOOL — the builtin pipelines tool's CONTROLLER
// =============================================================================
//
// Owns the whole pipelines sidebar state in-realm: file discovery over the
// host's workspaceFs capability, the live task feed on the realm's OWN
// engine connection (dashboard seed + apaevt_task folding via the shared
// fold), and host-pushed per-source diagnostics. The host contributes only
// generic verbs (openFile / manageFile / pipelineAction / pages).
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { DevToolProps } from 'shell';
import { ConnectionManager, useShellConnection } from 'shell';
import { useToolHost } from '../core/ToolContext';
import { PipelinesSidebarPanel } from './sidebar/PipelinesSidebarPanel';
import { startPipelineDiscovery } from './sidebar/discovery';
import type { IPipelineDiscovery } from './sidebar/discovery';
import { foldTaskEvent, foldTaskStatus, liveRunOf, reconcileTasks, runMatchesEntry, seedTaskState } from './sidebar/taskFold';
import type { DashboardTaskRow, TaskLifecycleEvent, TaskStatusEvent } from './sidebar/taskFold';
import type { ActiveTaskState, ProjectEntry, UnknownTask } from './sidebar/types';
import type { ServiceClassInfo } from './utils/parse';
import { onSourceDiagnostics } from './diagnostics';
import type { IntroMode } from '../introCatalog';

/** One dashboard task row (the snapshot seed's shape). */
type DashboardTaskDTO = DashboardTaskRow & { id: string; state: number };

/** The pipelines tool's sidebar controller. */
export const PipelinesTool: React.FC<DevToolProps> = () => {
	const services = useToolHost();
	const { isConnected } = useShellConnection();

	// ── Discovery ────────────────────────────────────────────────────────────
	// Two sources, host's choice: a workspace-VIEW entry feed when the host
	// provides one (rocket-ui — staged files included), else the shared
	// workspaceFs discovery (VS Code).
	// Null until the first listing answers: no row then means "still loading", not "none".
	const [listed, setListed] = useState<ProjectEntry[] | null>(null);
	const entries = useMemo(() => listed ?? [], [listed]);
	const discoveryRef = useRef<IPipelineDiscovery | null>(null);
	useEffect(() => {
		const feed = services.pipelineEntries;
		if (!feed) return;
		return feed.subscribe(setListed);
	}, [services.pipelineEntries]);
	useEffect(() => {
		const fs = services.workspaceFs;
		if (!fs || services.pipelineEntries) return;
		const cm = ConnectionManager.getInstance();
		const discovery = startPipelineDiscovery(
			fs,
			{ getServices: () => cm.getCachedServices()?.services as Record<string, ServiceClassInfo> | undefined },
			setListed,
		);
		discoveryRef.current = discovery;
		// A catalog landing/refreshing re-derives source rows without rereads.
		const offServices = cm.on('shell:servicesUpdated', () => discovery.refresh({ reparse: false }));
		return () => {
			offServices();
			discoveryRef.current = null;
			discovery.stop();
		};
	}, [services.workspaceFs, services.pipelineEntries]);

	// ── Task state (shared fold; sync refs — events burst faster than renders)
	const [activeTasks, setActiveTasks] = useState<Map<string, ActiveTaskState>>(new Map());
	const [unknownTasks, setUnknownTasks] = useState<UnknownTask[]>([]);
	const activeTasksRef = useRef(activeTasks);
	const unknownTasksRef = useRef(unknownTasks);
	useEffect(() => { activeTasksRef.current = activeTasks; }, [activeTasks]);
	useEffect(() => { unknownTasksRef.current = unknownTasks; }, [unknownTasks]);
	const entriesRef = useRef(entries);

	/** The signed-in org's developer id: with a run's address, the full name a run is matched by. */
	const developerIdOf = (): string | null => ConnectionManager.getInstance().getClient()?.getAccountInfo()?.organization?.developerId || null;

	/** Whether a run matches any discovered local file: by its full address when it carries one. */
	const isKnownTask = useCallback((projectId: string, sourceId: string, address?: string): boolean => {
		const developerId = developerIdOf();
		return entriesRef.current.some((e) => runMatchesEntry(e, projectId, sourceId, address, developerId));
	}, []);

	useEffect(() => {
		entriesRef.current = entries;
		// The files changed, so which runs are local ones may have: a listed
		// run whose file was just discovered moves to the file's row, and a
		// run whose file is gone moves to the ad-hoc list, where its end
		// (keyed by what is true when it arrives) will look for it
		const reconciled = reconcileTasks(activeTasksRef.current, unknownTasksRef.current, isKnownTask);
		if (!reconciled) return;
		activeTasksRef.current = reconciled.activeTasks;
		unknownTasksRef.current = reconciled.unknownTasks;
		setActiveTasks(reconciled.activeTasks);
		setUnknownTasks(reconciled.unknownTasks);
	}, [entries, isKnownTask]);

	/** Folds one apaevt_task event (the shared fold filters deploy runs). */
	const handleTaskEvent = useCallback((event: TaskLifecycleEvent) => {
		const folded = foldTaskEvent(event, activeTasksRef.current, unknownTasksRef.current, isKnownTask);
		if (folded) {
			activeTasksRef.current = folded.activeTasks;
			unknownTasksRef.current = folded.unknownTasks;
			setActiveTasks(folded.activeTasks);
			setUnknownTasks(folded.unknownTasks);
		}
	}, [isKnownTask]);

	/** Folds one apaevt_status_update body (the shared fold: a status that reads over ends the run). */
	const handleTaskStatus = useCallback((body: TaskStatusEvent) => {
		// Step 1: the shared fold decides; null = not a dev run
		const folded = foldTaskStatus(body, activeTasksRef.current, unknownTasksRef.current, isKnownTask);
		if (!folded) return;

		// Step 2: the refs first (events burst faster than renders), then the render state
		activeTasksRef.current = folded.activeTasks;
		unknownTasksRef.current = folded.unknownTasks;
		setActiveTasks(folded.activeTasks);
		setUnknownTasks(folded.unknownTasks);
	}, [isKnownTask]);

	/** Seeds active + unknown tasks from a dashboard snapshot. */
	const seedFromDashboard = useCallback((tasks: DashboardTaskDTO[]): void => {
		// The shared seed: the same keys and the same classification as every event path
		const seeded = seedTaskState(tasks, activeTasksRef.current, unknownTasksRef.current, isKnownTask);
		activeTasksRef.current = seeded.activeTasks;
		unknownTasksRef.current = seeded.unknownTasks;
		setActiveTasks(seeded.activeTasks);
		setUnknownTasks(seeded.unknownTasks);
	}, [isKnownTask]);

	// Live feed through the realm's client: monitor + dashboard seed on every
	// (re)connect (the real client at the framework root, the realm client —
	// requests over the bridge — in spoke realms), apaevt_task events folded
	// as they arrive off the local event lane (socket- or mirror-fed).
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		const seed = (): void => {
			const client = cm.getClient();
			if (!client) return;
			void client.addMonitor({ token: '*' }, ['task']).catch(() => { /* feed degrades to dashboard-only */ });
			client.getDashboard().then((dashboard) => {
				const tasks = (dashboard as { tasks?: DashboardTaskDTO[] } | null)?.tasks;
				if (tasks) seedFromDashboard(tasks);
			}).catch(() => { /* no snapshot — events still fold */ });
		};
		const offEvent = cm.on('shell:event', ({ event }) => {
			const e = event as { event?: string; body?: unknown };
			if (e?.event === 'apaevt_task' && e.body) {
				handleTaskEvent(e.body as TaskLifecycleEvent);
				return;
			}
			if (e?.event === 'apaevt_status_update' && e.body) {
				// Incremental per-source status straight off the engine feed:
				// the list follows the status the server announces as well as
				// the lifecycle events, for the servers that predate two of
				// them: one that sends no begin when a request joins a running
				// engine (a current server sends the control its own), and one
				// that announces a moved control only by its stopped status
				// (a current server also sends the restart end). Deploy runs
				// never touch the dev lists (same classification as the fold).
				handleTaskStatus(e.body as TaskStatusEvent);
			}
		});
		const offDisconnected = cm.on('shell:disconnected', () => {
			activeTasksRef.current = new Map();
			unknownTasksRef.current = [];
			setActiveTasks(new Map());
			setUnknownTasks([]);
		});
		const offConnected = cm.on('shell:connected', seed);
		if (cm.isConnected()) seed();
		return () => {
			offEvent();
			offConnected();
			offDisconnected();
		};
	}, [handleTaskEvent, handleTaskStatus, seedFromDashboard]);

	// Host-pushed per-source diagnostics (the canvas editor's cache).
	useEffect(() => {
		return onSourceDiagnostics(({ projectId, sourceId, errors, warnings }) => {
			// A local pipeline's source: its row's key (see taskFold's taskKeyOf)
			const key = `${projectId}.${sourceId}`;
			const next = new Map(activeTasksRef.current);
			const existing = next.get(key) ?? { running: false, errors: [], warnings: [] };
			next.set(key, { ...existing, errors, warnings });
			activeTasksRef.current = next;
			setActiveTasks(next);
		});
	}, []);

	return (
		<PipelinesSidebarPanel
			isConnected={isConnected}
			entries={entries}
			loaded={listed !== null}
			activeTasks={activeTasks}
			unknownTasks={unknownTasks}
			{...(services.activeDocKey !== undefined ? { activeFilePath: services.activeDocKey } : {})}
			onNavigate={() => services.newPipeline?.()}
			onOpenFile={(path) => services.openFile?.(path)}
			{...(services.manageFile ? { onFileManage: services.manageFile } : {})}
			{...(services.fileActions ? { fileActions: services.fileActions } : {})}
			onSourceAction={(action, filePath, sourceId, projectId, run) => {
				// A Stop names the run it ends: an ad-hoc row brings its own; a
				// file's row takes the control its entry holds live, so with two
				// controls at one address (the Builder's and an app's) each
				// press ends one the row really shows
				const target = run ?? (action === 'stop' && projectId ? liveRunOf(activeTasksRef.current, projectId, sourceId) : undefined);
				services.pipelineAction?.(action, filePath, sourceId, projectId, target);
			}}
			onRefresh={() => (services.pipelineEntries ? services.pipelineEntries.refresh() : discoveryRef.current?.refresh())}
			{...(services.openUnknownTask ? { onOpenUnknownTask: services.openUnknownTask } : {})}
			onShowIntro={(mode: IntroMode) => services.openPage(`intro:${mode}`)}
		/>
	);
};
