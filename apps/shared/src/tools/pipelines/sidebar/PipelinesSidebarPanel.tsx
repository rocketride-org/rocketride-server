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
// TOOLS/PIPELINES — the Pipelines tool's SIDEBAR PANEL
// =============================================================================
//
// Extracted from the fixed-mode SidebarView monolith (Phase 5): the + New
// pipeline nav, the Explorer tree over the discovered entries, and the
// ad-hoc (unknown-task) section. The hosts feed it the discovery output
// (the controller's entries) and the task fold; everything rendered here is
// this tool's business alone.
// =============================================================================

import React, { useCallback, useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { commonStyles } from 'shell';
import { BxChevronDown, BxChevronRight, BxNote, BxPlus, BxStop } from 'shell';
import { Explorer, NOOP_VFS, SidebarMenu } from 'shell';
import type { ExplorerConfig, ExplorerEntry, ExplorerStatus, ViewMenu } from 'shell';
import type { ExplorerFileAction } from 'shell';
import { PANEL_HOVER_BG, panelStyles } from '../../core/chrome/panelStyles';
import { runCanBeNamed } from './taskFold';
import type { ActiveTaskState, ProjectEntry, TaskRunRef, UnknownTask } from './types';
import { collapseBundles, entryPathOfFile, fileOfEntry } from './bundles';
import type { IntroMode } from '../../introCatalog';

/** Default configuration for the pipeline Explorer panel; the empty words point at the first start. */
const PIPELINE_CONFIG: ExplorerConfig = {
	title: 'My Pipelines',
	extensions: ['.pipe'],
	displayName: (name: string) => name.replace(/\.pipe$/, '') || name,
	createPlaceholder: 'pipeline name',
	emptyMessage: 'No pipelines yet. New pipeline starts one: pick "Chat with a model" to talk to a model.',
};

/** The panel while the first listing is on its way: the tree's empty line says so, never "none". */
const LOADING_CONFIG: ExplorerConfig = { ...PIPELINE_CONFIG, emptyMessage: 'Loading pipelines…' };

/** Props for {@link PipelinesSidebarPanel}. */
export interface IPipelinesSidebarPanelProps {
	/** Whether the engine connection is up (gates run/stop affordances). */
	isConnected: boolean;
	/** The discovered pipeline entries (the tool controller's state). */
	entries: ProjectEntry[];
	/** Whether the first listing has answered: until it has, no row means "still loading", not "none". */
	loaded: boolean;
	/** Live task state per `projectId.sourceId`. */
	activeTasks: Map<string, ActiveTaskState>;
	/** Running tasks with no matching local file. */
	unknownTasks?: UnknownTask[];
	/** Highlight the entry for this path (active editor), when known. */
	activeFilePath?: string;
	/** Navigation actions ('new' = create pipeline). */
	onNavigate: (target: 'new') => void;
	/** Open a pipeline file. */
	onOpenFile: (path: string) => void;
	/** File management, hosts that support it. */
	onFileManage?: (action: 'rename' | 'delete' | 'createFolder' | 'createFile', path: string, newName?: string) => void | Promise<void>;
	/** Extra per-file actions (e.g. Export). */
	fileActions?: ExplorerFileAction[];
	/** Run/stop a source component; `run` names the run an ad-hoc row's Stop acts on. */
	onSourceAction: (action: 'run' | 'stop', filePath: string, sourceId: string, projectId?: string, run?: TaskRunRef) => void;
	/** Refresh the discovery. */
	onRefresh: () => void;
	/** Open the status page for an ad-hoc task: the run `run` names. */
	onOpenUnknownTask?: (projectId: string, sourceId: string, displayName: string, run?: TaskRunRef) => void;
	/** Open the embedded Introduction page. */
	onShowIntro?: (mode: IntroMode) => void;
}

/**
 * The Pipelines tool's sidebar body: nav, Explorer tree, ad-hoc tasks.
 */
export const PipelinesSidebarPanel: React.FC<IPipelinesSidebarPanelProps> = ({ isConnected, entries, loaded, activeTasks, unknownTasks, activeFilePath, onNavigate, onOpenFile, onFileManage, fileActions, onSourceAction, onRefresh, onOpenUnknownTask, onShowIntro }) => {
	const [hoveredRow, setHoveredRow] = useState<string | null>(null);
	const [unknownExpanded, setUnknownExpanded] = useState(true);

	const hasUnknown = (unknownTasks?.length ?? 0) > 0;
	const hoverBg = (id: string): CSSProperties => (hoveredRow === id ? { background: PANEL_HOVER_BG } : {});

	// "+ New pipeline" with the embedded Introduction row above it.
	const navMenu: ViewMenu = {
		entries: [...(onShowIntro ? [{ id: 'intro', label: 'Introduction to Pipelines', icon: <BxNote size={16} /> }] : []), { id: 'new', label: 'New pipeline', icon: <BxPlus size={16} /> }],
	};

	// A folder holding exactly one `.pipe` (plan §9) is ONE entry at its
	// folder's path — a cosmetic collapse only; what the Explorer hands back
	// for it is mapped to the `.pipe` inside before any host callback sees it.
	const shown = useMemo(() => collapseBundles(entries), [entries]);
	const explorerEntries: ExplorerEntry[] = shown.map((e) => ({
		path: e.path,
		type: e.type,
		documentId: e.projectId,
		// The pipeline's own `name`, as an app row shows its manifest name
		...(e.name ? { label: e.name } : {}),
		children: e.sources?.map((s) => ({ id: s.id, name: s.name, provider: s.provider })),
	}));

	const handleOpenFile = useCallback((path: string) => onOpenFile(fileOfEntry(shown, path)), [onOpenFile, shown]);

	const handleChildAction = useCallback(
		(action: 'run' | 'stop', filePath: string, childId: string, documentId?: string) => {
			onSourceAction(action, fileOfEntry(shown, filePath), childId, documentId);
		},
		[onSourceAction, shown],
	);

	/** File management on a collapsed folder acts on the folder; a rename
	 *  renames the pipe inside first so the folder keeps collapsing (same name). */
	const handleFileManage = useCallback(
		async (action: 'rename' | 'delete' | 'createFolder' | 'createFile', path: string, newName?: string): Promise<void> => {
			if (!onFileManage) return;
			const entry = shown.find((e) => e.path === path);
			if (entry?.file && action === 'rename' && newName) {
				// The pipe first, then the folder: the inner rename must land before
				// its parent path changes under it.
				await onFileManage('rename', entry.file, newName);
			}
			await onFileManage(action, path, newName);
		},
		[onFileManage, shown],
	);

	/** Host file actions (Export, …) receive the FILE a collapsed entry stands for. */
	const mappedFileActions = useMemo(() => {
		const map = (actions: ExplorerFileAction[]): ExplorerFileAction[] =>
			actions.map((a) => ({
				...a,
				...(a.onSelect ? { onSelect: (path: string) => a.onSelect!(fileOfEntry(shown, path)) } : {}),
				...(a.children ? { children: typeof a.children === 'function' ? (path: string) => map((a.children as (p: string) => ExplorerFileAction[])(fileOfEntry(shown, path))) : map(a.children) } : {}),
			}));
		return fileActions ? map(fileActions) : fileActions;
	}, [fileActions, shown]);

	return (
		<div style={panelStyles.panelColumn}>
			{/* ── Navigation ──────────────────────────────────────────────── */}
			<div style={panelStyles.navSection}>
				<SidebarMenu
					menu={navMenu}
					activeId=""
					onSelect={(id) => {
						if (id === 'new') onNavigate(id);
						if (id === 'intro') onShowIntro?.('pipelines');
					}}
				/>
			</div>

			{/* ── Explorer (file tree) — vfs is the typed no-op (frozen shell
			    contract shape; unused here) ───────────────────────────────── */}
			<Explorer vfs={NOOP_VFS} config={loaded ? PIPELINE_CONFIG : LOADING_CONFIG} entries={explorerEntries} statuses={activeTasks as Map<string, ExplorerStatus>} isConnected={isConnected} activeFilePath={activeFilePath ? entryPathOfFile(shown, activeFilePath) : activeFilePath} onOpenFile={handleOpenFile} onFileManage={onFileManage ? handleFileManage : undefined} fileActions={mappedFileActions} onChildAction={handleChildAction} onRefresh={onRefresh} />

			{/* ── Ad-hoc — server tasks with no local .pipe file ──────────── */}
			{hasUnknown && (
				<div style={{ padding: '2px 6px', flexShrink: 0 }}>
					<div style={{ ...panelStyles.row, marginTop: 4, ...hoverBg('unknown-root') }} onMouseEnter={() => setHoveredRow('unknown-root')} onMouseLeave={() => setHoveredRow(null)} onClick={() => setUnknownExpanded((p) => !p)}>
						{unknownExpanded ? <BxChevronDown size={14} /> : <BxChevronRight size={14} />}
						<span style={{ ...panelStyles.rowName, ...commonStyles.labelUppercase, color: 'var(--rr-text-secondary)' }}>Ad-hoc</span>
						<span style={panelStyles.spacer} />
						<span style={{ fontSize: 11, color: 'var(--rr-text-secondary)' }}>{unknownTasks!.length} running</span>
					</div>
					{unknownExpanded &&
						unknownTasks!.map((ut) => {
							// One row per run: two developers' runs of one project and source are two rows
							const utKey = `ut:${ut.address ?? `${ut.projectId}:${ut.sourceId}`}`;
							// The row's own run, for its Open and its Stop: project and
							// source alone would name the caller's run of them
							const run: TaskRunRef = { ...(ut.controlId ? { controlId: ut.controlId } : {}), ...(ut.address ? { address: ut.address } : {}) };
							return (
								<div key={utKey} style={{ ...panelStyles.row, paddingLeft: 28, ...hoverBg(utKey) }} onMouseEnter={() => setHoveredRow(utKey)} onMouseLeave={() => setHoveredRow(null)} onClick={() => onOpenUnknownTask?.(ut.projectId, ut.sourceId, ut.displayName, run)} title={`Project: ${ut.projectId}\nSource: ${ut.sourceId}\nRunning (no local .pipe file)`}>
									<div style={panelStyles.dot('var(--rr-color-success)')} />
									<span style={panelStyles.rowName}>{ut.displayName}</span>
									<span style={{ fontSize: 10, color: 'var(--rr-text-secondary)', marginLeft: 4 }}>{ut.projectLabel}</span>
									<span style={panelStyles.spacer} />
									{/* Stop only where it can end THIS row's run (runCanBeNamed) */}
									{hoveredRow === utKey && isConnected && runCanBeNamed(run) && (
										<button
											style={panelStyles.actionBtn('var(--rr-color-error)')}
											title="Stop"
											onClick={(e) => {
												e.stopPropagation();
												onSourceAction('stop', '', ut.sourceId, ut.projectId, run);
											}}
										>
											<BxStop size={16} />
										</button>
									)}
								</div>
							);
						})}
				</div>
			)}
		</div>
	);
};

export default PipelinesSidebarPanel;
