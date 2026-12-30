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
// ROCKET SIDEBAR — pipelines Explorer, the app's AppLayout sidebar node
// =============================================================================
//
// Renders the pipelines sidebar — the Explorer file tree plus the
// running/other-task section — as the node RocketApp passes to its root
// <AppLayout sidebar={...}>, composing with the shell's fixed header/footer.
// State comes from the shared Documents singleton and the shell connection,
// so the sidebar and the editor surface are one program.
// =============================================================================

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { STAGE_TAB_ORDER, StageNav, type StageSection } from './StageNav';
import { useShellConnection, ConnectionManager, ConfirmDialog, useWorkspace, createWorkspaceFs } from 'shell';
import type { ShellNotification } from 'shell';
import { AgentSession } from 'shared/modules/agent/agent';
import { getDocs } from '../../docs';
import { SidebarChrome } from 'shared/tools/core/chrome/SidebarChrome';
import { ToolHostProvider, useArmedToolPeers } from 'shared/tools/core';
import { useToolStrip } from 'shared/tools/core/chrome/useToolStrip';
import { toolDocUri } from 'shell';
import { realmPrefsHub } from 'shell';
import type { BuiltinToolServices } from 'shared/tools/core';
import { registerBuiltinTools } from 'shared/tools/builtins';
import { appdevFrames } from '../preview/session/appdevFrames';
import { BxExport, useSidebarCollapsed, useSidebarActiveView } from 'shell';
import type { ProjectEntry, TaskRunRef } from 'shared/tools/pipelines/sidebar/types';
import type { IPipelineDiscovery } from 'shared/tools/pipelines/sidebar/discovery';
import { controlIdOfRun } from 'shared/tools/pipelines/sidebar/taskFold';
import { play } from 'shared/tools/pipelines/playClient';
import { playOptions } from '../playOptions';
import { developerStateOf } from 'shared/tools/pipelines/developerRequired';
import type { ServiceClassInfo } from 'shared/tools/pipelines/utils/parse';
import { sidebarRefusalOf } from 'shared/tools/pipelines/playRefused';
import { defaultStoreBlock, PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import type { PipelineConfig } from 'rocketride';
import type { SidebarMode, ToolTabsSidebar } from 'shared/tools/core/chrome/types';
import type { AppListItem } from 'shared/tools/appdev/sidebarTypes';
import { useDevToolPins } from '../devtools/devToolPins';
import { getSidebarPeer, getToolChannel } from '../devtools/peer';
import DevToolMount from '../devtools/DevToolMount';
import { pipelineExtension } from '../workspace/projectStore';
import { createProjectVfs, defaultPipelineDir, pipelineDocUri, pipelineViewPath } from '../workspace/projectVfs';
import { ensurePipeReadme } from '../pipelines/scaffoldPipe';
import { getWorkspace, getWorkspaceVfs, storePathToVirtual } from '../workspace/vfs/workspace';
import { openWorkspaceFile, renameWithTabs } from '../workspace/vfs/openWorkspaceFile';
import { deleteInWorkspace, deleteScope, folderStepOfRename, foldersUnder, pipeOfNonBundle, keptRows, placeNewEntry, requireSameWorkspace, rowsKeyOf, startPipelineFeed } from './pipelineFeed';
import type { IBoundWorkspace, IPipeRenameRecord } from './pipelineFeed';
import { collapseBundles } from 'shared/tools/pipelines/sidebar/bundles';
import { downloadJson } from '../../utils/downloadFile';
import { scanApps } from '../preview/session/appStore';
import { INTRO_PAGES } from 'shared/tools/introCatalog';
import type { IntroMode } from 'shared/tools/introCatalog';
import { holdConfirm } from './confirmSlot';
import type { ConfirmResolver } from './confirmSlot';
import { useBuilderLayout, useRocketMode } from '../mode/rocketMode';
import { STAGE_IN } from '../mode/stageMotion';
import { closeDeletedChat, isAppDocument, isStageOn, sessionBeside, showsTarget, stageChat, stageOf } from '../mode/stagePlace';
import { findEditor, openTarget } from '../../agent/userView';
import { BUILTIN_TOOL_IDS } from 'shared/tools/builtinIds';
import { BUILDER_MODULES } from '../devtools/moduleRail';

/** Builder mode's sidebar: the Agent and Pipelines, and nothing read from the stored module list. */
const BUILDER_MODE_PINS: readonly string[] = BUILDER_MODULES;
/** Builder mode's strip order: the Agent's container, then Pipelines'. */
const BUILDER_MODE_TAB_ORDER: string[] = [BUILTIN_TOOL_IDS.agent, BUILTIN_TOOL_IDS.pipelines];
/** The stage layout's sidebar is one column, with no rail: these three, switched by the menu at its top. */
const STAGE_PINS: readonly string[] = [...BUILDER_MODULES, `builtin.${BUILTIN_TOOL_IDS.apps}`];
/** The lists the stage layout's sidebar last showed, for when a mode switch draws it anew. Only that layout reads or writes them. */
const keptPipelines = keptRows<ProjectEntry[]>();
const keptApps = keptRows<AppListItem[]>();
/** Whose lists are read now (rowsKeyOf); null while a team switch has no workspace built yet. */
function rowsKey(): string | null {
	try {
		return rowsKeyOf(ConnectionManager.getInstance().getClient()?.getAccountInfo(), getWorkspace().scopeKey);
	} catch {
		return null;
	}
}
/** Builder mode never writes the module list. */
const keepModuleList = (): void => undefined;

/**
 * The active workspace: its view and the Documents over it.
 *
 * @returns Both, or null while a team switch has no workspace built yet.
 */
function activeWorkspace(): IBoundWorkspace | null {
	try {
		return { view: getWorkspaceVfs(), docs: getDocs() };
	} catch {
		return null;
	}
}

// A TOOL IS AN APP: the builtin tools register once per realm; this host's
// sidebar renders them by iterating the registry.
registerBuiltinTools();

// =============================================================================
// COLLAPSED GATE
// =============================================================================

/**
 * Collapse gate for the registered Explorer content. The shell renders
 * registered sidebar content even while the sidebar is collapsed to its icon
 * rail; this free-form Explorer content has no icon-rail form (a future
 * per-app design task), so the gate reads the shell-provided collapsed flag
 * and HIDES it while collapsed — preserving the previous hide-when-collapsed
 * look. Hidden, never unmounted: the content hosts the tool CONTROLLERS and
 * the host.mountToolSidebar summon handler, and a restored tool document (an
 * agent conversation tab) must reach its controller while collapsed — an
 * invisible sidebar is still a loaded sidebar. The confirm/error dialogs
 * mount OUTSIDE this gate so they stay up (and their promises resolve)
 * across a collapse.
 *
 * @param props.fades - Builder's stage layout: the content fades in as the sidebar opens.
 */
const SidebarCollapsedGate: React.FC<{ fades: boolean; children: ReactNode }> = ({ fades, children }) => {
	// Collapsed flag provided by the shell around the sidebar slot.
	const collapsed = useSidebarCollapsed();
	return (
		<div className={fades ? STAGE_IN : undefined} style={{ display: collapsed ? 'none' : 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
			{children}
		</div>
	);
};

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * RocketRide sidebar container.
 *
 * Renders shared's SidebarChrome over the builtin-tool registry and the
 * pinned store tools. Builds pipeline-specific data (entries with
 * sources, active tasks) and provides callbacks for all actions, and
 * renders the resulting node — RocketApp passes this component as its
 * AppLayout `sidebar` prop. A SidebarCollapsedGate hides the Explorer
 * while the sidebar is collapsed; the confirm/error dialogs sit outside
 * the gate so they persist across a collapse.
 */
const SidebarProvider: React.FC = () => {
	const { client, isConnected } = useShellConnection();
	// The shared staged view's pipeline adapter — the ONE adapter every
	// pipeline file read and write goes through. The pane speaks workspace
	// paths; a pipe's document URI (pipelineDocUri) is how it reaches one.
	const projectVfs = useMemo(() => createProjectVfs(client), [client]);

	// --- Entries: every .pipe in the workspace (the shared discovery) ---------

	const stageLayout = useBuilderLayout();
	const stageLayoutRef = useRef(stageLayout);
	stageLayoutRef.current = stageLayout;
	// Null until the first listing answers: the pane then says it is loading, never that there are none
	// (the stage layout starts from the rows it showed before a mode switch, and the listing replaces them)
	const [entries, setEntries] = useState<ProjectEntry[] | null>(() => (stageLayout ? keptPipelines.read(rowsKey()) : null));
	const feedRef = useRef<IPipelineDiscovery | null>(null);

	// Confirmation dialog — resolve ref avoids state-update cascades
	const confirmResolveRef = useRef<ConfirmResolver | null>(null);
	const [confirmState, setConfirmState] = useState<{
		title: string;
		message: ReactNode;
		confirmLabel: string;
	} | null>(null);

	/**
	 * Show a confirm dialog (its message text or markup) and return a promise that resolves to true/false.
	 * A confirmation still pending when another replaces the dialog resolves to false (cancelled).
	 */
	const showConfirm = useCallback((title: string, message: ReactNode, confirmLabel = 'Delete'): Promise<boolean> => {
		// The dialog renders from state; its resolver waits in a ref until a choice settles it,
		// and the one it displaces is answered as cancelled so its caller does not wait forever
		return new Promise((resolve) => {
			holdConfirm(confirmResolveRef, resolve);
			setConfirmState({ title, message, confirmLabel });
		});
	}, []);

	/** Dismiss the dialog and resolve the promise. */
	const handleConfirmResult = useCallback((confirmed: boolean) => {
		setConfirmState(null);
		// Resolve after state update via microtask to avoid mid-render cascades
		const resolve = confirmResolveRef.current;
		confirmResolveRef.current = null;
		if (resolve) queueMicrotask(() => resolve(confirmed));
	}, []);

	// The run call honors the pipeline settings (it hard-coded 'full' before
	// the settings unification — the one reader that bypassed the setting).
	const { settings: workspaceSettings } = useWorkspace();
	// The folder the pane's new pipelines and folders go in when none is
	// chosen in the tree: defaultPipelinePath, read as VS Code reads it
	const newPipelineDir = defaultPipelineDir(workspaceSettings['rocketride.pipeBuilder.defaultPipelinePath']);

	/**
	 * Lists every .pipe in the workspace while connected, as VS Code does: the
	 * shared discovery over the workspace VIEW (through this host's fs ops),
	 * so staged (uncommitted) pipelines list exactly like committed ones and
	 * every change the view announces (agent writes, saves, renames, deletes,
	 * commits, rollbacks) rescans. A catalog update re-derives the sources.
	 */
	useEffect(() => {
		if (!client || !isConnected) {
			setEntries(null);
			return;
		}
		const cm = ConnectionManager.getInstance();
		const key = stageLayoutRef.current ? rowsKey() : null;
		const feed = startPipelineFeed(
			createWorkspaceFs(cm),
			{
				getServices: () => cm.getCachedServices()?.services as Record<string, ServiceClassInfo> | undefined,
				folders: () => foldersUnder(getWorkspaceVfs().listEntries(), newPipelineDir),
			},
			(next) => {
				setEntries(next);
				// step: kept only while the workspace the feed was started in is still the active one
				if (stageLayoutRef.current && key === rowsKey()) keptPipelines.keep(key, next);
			},
		);
		feedRef.current = feed;
		const offServices = cm.on('shell:servicesUpdated', () => feed.refresh({ reparse: false }));
		return () => {
			offServices();
			if (feedRef.current === feed) feedRef.current = null;
			feed.stop();
		};
	}, [client, isConnected, newPipelineDir]);

	/** Rescans now: the Explorer's refresh, and a file action that just landed. */
	const refresh = useCallback(() => feedRef.current?.refresh(), []);

	// A canvas save announces itself on the window too
	useEffect(() => {
		const handler = () => refresh();
		window.addEventListener('project:saved', handler);
		return () => window.removeEventListener('project:saved', handler);
	}, [refresh]);

	// --- Active tasks (from server events) -----------------------------------

	// Task state, folding, and per-source status live in the PIPELINES TOOL
	// now (shared tools/pipelines) — this host only feeds it the discovered
	// entry list through the pipelineEntries service below.
	const entriesCurRef = useRef<ProjectEntry[] | null>(entries);
	const entrySubsRef = useRef(new Set<(e: ProjectEntry[] | null) => void>());
	useEffect(() => {
		entriesCurRef.current = entries;
		entrySubsRef.current.forEach((cb) => cb(entries));
	}, [entries]);

	// --- Active file path (highlights the currently open file in sidebar) ----
	// getDocs() may be null on the first render before RocketApp creates it.
	// Subscribe to Documents state changes so the highlight updates when the
	// user switches editor tabs.

	const [activeFilePath, setActiveFilePath] = useState('');
	// What the tools highlight: a pipeline canvas by its workspace path (the
	// Pipelines pane's entries are workspace paths), any other document by its URI
	const [activeDocKey, setActiveDocKey] = useState('');
	// Builder's stage shows two documents, so each section marks its own: Sessions the conversation, the others what is beside it
	const { prefs, updatePrefs } = useWorkspace();
	const [stageSection, setStageSection] = useState<StageSection>(() => (prefs?.builderSection as StageSection | undefined) ?? 'agent');
	const [stageKeys, setStageKeys] = useState({ chat: '', beside: '' });
	const shownDocKey = !stageLayout ? activeDocKey : stageSection === BUILTIN_TOOL_IDS.agent ? stageKeys.chat : stageKeys.beside;
	useEffect(() => {
		const docs = getDocs();
		if (!docs) return;
		/** Reads the active editor's documentUri from the Documents state. */
		const readActive = (): string => {
			const s = docs.getState();
			const group = s.groups[s.activeGroupId];
			if (!group) return '';
			const editorId = group.editorIds[group.activeEditorIndex];
			return editorId ? (s.editors[editorId]?.documentUri ?? '') : '';
		};
		/** Sets both: the URI, and the key the tools highlight by. */
		const apply = (): void => {
			const uri = readActive();
			const keyOf = (docUri: string): string => {
				const doc = docUri ? docs.getState().documents[docUri] : undefined;
				return doc && !doc.static ? pipelineViewPath(docUri) : docUri;
			};
			setActiveFilePath(uri);
			setActiveDocKey(keyOf(uri));
			const { chat, beside } = stageOf(docs.getState(), stageChat());
			// an app the agent opened is open by its folder too (`tool:apps/<id>/<folder>`): its row goes by the id
			const next = { chat: chat?.uri ?? '', beside: beside ? (isAppDocument(beside.uri) ? beside.uri.split('/').slice(0, 2).join('/') : keyOf(beside.uri)) : '' };
			setStageKeys((prev) => (prev.chat === next.chat && prev.beside === next.beside ? prev : next));
		};
		apply();
		return docs.subscribe(apply);
	}, []);

	// --- Callbacks -----------------------------------------------------------

	// Action error state — shown as a dialog when a file action or a run/stop fails
	const [actionError, setActionError] = useState<string | null>(null);

	// What the first step of a collapsed rename (the pipe) left for the second (the folder): single-use
	const renamedPipeRef = useRef<IPipeRenameRecord | null>(null);

	/**
	 * Handles navigation button clicks.
	 */
	const handleNavigate = useCallback((target: string) => {
		// getDocs() is null until RocketApp creates the Documents singleton.
		const docs = getDocs();
		if (!docs) return;
		if (target === 'new') {
			// No id yet: the untitled document opens as the New Pipeline form,
			// which asks the name (the pipeline's id) and creates the bundle.
			docs.createDocument(undefined, { components: [], schema: PIPELINE_FORMAT_SCHEMA });
		}
	}, []);

	/**
	 * Opens a listed pipeline by its workspace path, through the one route the
	 * Files explorer takes: the same document URI and tab title, so one file
	 * never opens as two tabs.
	 */
	const handleOpenFile = useCallback((path: string) => {
		void openWorkspaceFile(path);
	}, []);

	/**
	 * Handles file management actions on workspace paths, anywhere in the
	 * workspace (pipelines/, an app's folder, ...). A new pipeline or folder
	 * typed with no folder chosen goes in the new-pipeline folder.
	 */
	const handleFileManage = useCallback(
		async (action: 'rename' | 'delete' | 'createFolder' | 'createFile', path: string, newName?: string) => {
			if (!client) return;
			// A collapsed rename's record belongs to its own two steps only: the
			// call after the first takes it, whatever that call is, so it never
			// outlives the action that left it
			const record = renamedPipeRef.current;
			renamedPipeRef.current = null;
			try {
				const shown = collapseBundles(entriesCurRef.current ?? []);
				// The pane renames a collapsed folder's pipe first, then the folder.
				// Until the pipe is renamed, the record says the folder keeps its
				// name: a first step that fails anywhere, the workspace capture
				// included, leaves the folder alone
				const owner = action === 'rename' && newName ? shown.find((e) => e.file === path && e.path !== path) : undefined;
				if (owner) renamedPipeRef.current = { folder: owner.path, pipe: null, bundle: false, bound: null };
				// The second step: the folder is renamed in the workspace the pipe
				// was renamed in, or not at all (refused, saying the pipe moved,
				// when that workspace is no longer the active one, mid-switch too)
				const folderStep = action === 'rename' && newName ? folderStepOfRename(record, path, activeWorkspace()) : null;
				// The workspace the user chose the entry in: a rename or delete
				// changes this one, and is refused if another became active
				// while it waited (a team switch), never applied to the new one
				const bound: IBoundWorkspace = { view: getWorkspaceVfs(), docs: getDocs() };
				const list = (dir: string) => bound.view.list(dir);
				switch (action) {
					case 'rename': {
						if (!newName || folderStep === 'skip') break;
						const target: IBoundWorkspace = folderStep ?? bound;
						if (!folderStep) {
							// Not a second step: a collapsed folder that is not its
							// pipeline's bundle keeps its name (the pane renamed its pipe)
							const collapsed = shown.find((e) => e.path === path && e.file);
							if (collapsed?.file && (await pipeOfNonBundle(shown, path, list))) break;
						}
						// Whether the folder is the pipeline's own bundle is judged at
						// the first call, while the pipe still bears the folder's name
						const ownerIsBundle = owner ? (await pipeOfNonBundle(shown, owner.path, list)) === null : false;
						// `newName` is a bare leaf (e.g. "renamed"); construct a full path
						// that preserves the parent dir and whichever pipeline extension
						// the file carried (directories carry none).
						const dir = path.includes('/') ? path.substring(0, path.lastIndexOf('/')) : '';
						const ext = pipelineExtension(path);
						const newPath = dir ? `${dir}/${newName}${ext}` : `${newName}${ext}`;
						requireSameWorkspace(target, activeWorkspace(), 'rename');
						if (newPath !== path) await renameWithTabs(target.view, target.docs, path, newPath);
						if (owner) renamedPipeRef.current = { folder: owner.path, pipe: newPath, bundle: ownerIsBundle, bound };
						break;
					}
					case 'delete': {
						// A collapsed folder that is not its pipeline's bundle (an
						// app's own pipelines/ folder, a root) is deleted pipe-only,
						// never with the folder's other files; a bundle's folder is
						// proven again after the question, and refused if it changed
						const scope = await deleteScope(shown, path, list);
						const label = scope.target.split('/').pop() ?? scope.target;
						await deleteInWorkspace(bound, scope.target, () => showConfirm('Delete', `Are you sure you want to delete "${label}"?`, 'Delete'), activeWorkspace, scope.bundleOf);
						break;
					}
					case 'createFolder':
						await getWorkspaceVfs().mkdir(placeNewEntry(path, newPipelineDir));
						break;
					case 'createFile': {
						// The Explorer's inline create: ONE `.pipe` at the typed path (plan
						// §9: no folder rule), carrying a freshly minted id and the default
						// store block, with the starter README the block names beside it
						// when the folder has none. The name is not the id: the identity
						// lives inside the file and is chosen on PACKAGE › Identity (the
						// New Pipeline form is the path that asks the id up front).
						const placed = placeNewEntry(path, newPipelineDir);
						const file = placed.endsWith('.pipe') ? placed : `${placed}.pipe`;
						// An existing entry at that path is never truncated: the
						// view's stat answers null for a missing path (a missing
						// parent folder included) and rejects on any other failure,
						// so no error is mistaken for an empty folder.
						if ((await getWorkspaceVfs().stat(file)) !== null) {
							throw new Error(`"${file}" already exists; choose another name.`);
						}
						await projectVfs.write(pipelineDocUri(file), { schema: PIPELINE_FORMAT_SCHEMA, project_id: crypto.randomUUID(), store: defaultStoreBlock(), components: [] });
						// The pipe exists from here on: a README that cannot be written is
						// told as that, and the Explorer still refreshes to show the pipe.
						try {
							await ensurePipeReadme(file, file.slice(file.lastIndexOf('/') + 1, -'.pipe'.length));
						} catch (err) {
							console.log('[SidebarProvider] starter README failed:', err);
							setActionError(`"${file}" was created, but its starter README could not be written: ${err instanceof Error ? err.message : String(err)}`);
						}
						break;
					}
				}
				refresh();
			} catch (err) {
				// Constant format string (SAST rule): the action rides as an arg.
				console.log('[SidebarProvider] action failed:', action, err);
				// The user asked for this action; a refusal (a bundle that already
				// exists, a failed rename) is told in the dialog, not only logged.
				setActionError(err instanceof Error ? err.message : String(err));
			}
		},
		[client, refresh, projectVfs, newPipelineDir, showConfirm]
	);

	/**
	 * Exports a pipeline as a downloaded .pipe file. SaaS-only — injected into
	 * the Explorer kebab via `fileActions`; the VS Code host omits it.
	 */
	const handleExportPipeline = useCallback(
		async (path: string) => {
			if (!client) return;
			try {
				// Through the view: an export of a staged (uncommitted)
				// pipeline downloads what the user SEES, not the server copy.
				const pipeline = await projectVfs.read(pipelineDocUri(path));
				const filename = path.split('/').pop() ?? 'pipeline.pipe';
				downloadJson(filename, pipeline);
			} catch (err) {
				console.log('[SidebarProvider] export failed:', err);
			}
		},
		[client, projectVfs]
	);

	/**
	 * Handles run/stop actions on source components.
	 */
	const handleSourceAction = useCallback(
		async (action: 'run' | 'stop', filePath: string, sourceId: string, projectId?: string, run?: TaskRunRef) => {
			if (!client || !isConnected) return;
			if (action === 'run' && filePath) {
				// The pipeline's name, kept for the offer a refused Play makes:
				// its own `name` once read, the file name only while it has none
				let name =
					filePath
						.split('/')
						.pop()
						?.replace(/\.pipe$/, '') ?? filePath;
				try {
					// D1: a run executes what is SAVED to the workspace (staged
					// included) — the view, not necessarily the server copy. The
					// adapter parses it; `filePath` is a workspace path, wherever
					// the pipe is.
					const pipeline = (await projectVfs.read(pipelineDocUri(filePath))) as Record<string, unknown>;
					if (typeof pipeline.name === 'string' && pipeline.name.trim()) name = pipeline.name.trim();
					// The developer's own pipeline, run as VS Code runs it: the shared
					// client stamps no appId, so the run carries the account's developer
					// id. An organization with none has no name to run under: Play
					// starts nothing there and the error dialog says where the id
					// is registered (play). Play asks for an isolated run, with the
					// options the canvas's Play sends from the builder settings
					const shared = ConnectionManager.getInstance().getClient();
					const account = developerStateOf((shared ?? client).getAccountInfo());
					const runPipeline = pipeline as unknown as PipelineConfig;
					const options = playOptions(workspaceSettings);
					await play({
						appClient: client,
						sharedClient: shared,
						developerId: account.developerId,
						start: (runner) => runner.use({ pipeline: runPipeline, source: sourceId, name, ...options }),
					});
				} catch (err) {
					// Nodes that cannot run on the connection they name: no canvas is
					// under the sidebar, so the offer opens the pipeline in the editor,
					// where Play shows the dialog that fixes each node in place
					const offer = sidebarRefusalOf(err, name);
					if (offer) {
						if (await showConfirm(offer.title, offer.message, offer.action)) handleOpenFile(filePath);
						return;
					}
					// Any other failure is the error dialog
					setActionError(err instanceof Error ? err.message : String(err));
				}
			} else if (action === 'stop' && projectId) {
				try {
					// The run the row names (its control id), never whichever run
					// project and source would select for the caller (controlIdOfRun)
					const token = await controlIdOfRun((pid, source) => client.getTaskToken({ projectId: pid, source }), projectId, sourceId, run);
					if (token) await client.terminate(token);
				} catch (err) {
					setActionError(err instanceof Error ? err.message : String(err));
				}
			}
		},
		[client, isConnected, projectVfs, workspaceSettings, showConfirm, handleOpenFile]
	);

	/**
	 * Opens a read-only status view for a task that has no local .pipe file.
	 * Fetches the real pipeline config from the running task so the designer
	 * renders the full component graph (same approach as VS Code's StatusProvider).
	 * The task is the one the row names: its control id selects the pipeline,
	 * and its address and control id the document. Two runs of one project
	 * and source (two developers' pipelines) are two documents, and so are
	 * two controls at one address (a pinned and an unpinned run can hold
	 * different pipelines): opened under one URI, the second would only
	 * focus the first one's graph.
	 */
	const handleOpenUnknownTask = useCallback(
		async (projectId: string, sourceId: string, displayName: string, run?: TaskRunRef) => {
			const docs = getDocs();
			if (!docs || !client) return;

			// The same key the VS Code viewer uses (`task:<address>#<controlId>`);
			// a row that names no control keeps the key of its task
			const uri = `pipeline:${run?.address ?? `${projectId}.${sourceId}`}${run?.controlId ? `#${run.controlId}` : ''}`;

			// Fetch the real pipeline from the running task
			let pipeline: any;
			try {
				const token = await controlIdOfRun((pid, source) => client.getTaskToken({ projectId: pid, source }), projectId, sourceId, run);
				if (token) pipeline = await client.getTaskPipeline(token);
			} catch {
				// Fetch failed — fall back to a minimal stub
			}
			if (!pipeline) {
				pipeline = {
					project_id: projectId,
					components: [{ id: sourceId, name: displayName, provider: 'unknown', config: { mode: 'Source', name: displayName } }],
				};
			}

			// Open as a static (read-only) document
			docs.openStaticDocument(uri, displayName, pipeline);
		},
		[client]
	);

	// --- App Builder (MY APPS) -----------------------------------------------

	// The APPDEV TOOL owns the list; this host contributes only the
	// host-variant STREAM: the .appdev store scan (the web twin of VS Code's
	// workspace scan), re-run on the workspace view's change stream (staged
	// writes included) and the shell bus's cross-page fs notifies.
	const appdevApps = useMemo<NonNullable<BuiltinToolServices['appdevApps']>>(() => ({
		subscribe: (cb: (apps: AppListItem[]) => void) => {
			let seq = 0;
			const key = stageLayoutRef.current ? rowsKey() : null;
			const kept = keptApps.read(key);
			if (kept) cb(kept);
			const rescan = (): void => {
				const req = ++seq;
				const cm = ConnectionManager.getInstance();
				if (!cm.isConnected()) {
					cb([]);
					return;
				}
				scanApps()
					.then((scanned) => {
						if (req !== seq) return;
						const rows = scanned.map((a): AppListItem => ({ id: a.id, name: a.name }));
						cb(rows);
						if (stageLayoutRef.current && key === rowsKey()) keptApps.keep(key, rows);
					})
					.catch(() => { if (req === seq) cb([]); });
			};
			rescan();
			const cm = ConnectionManager.getInstance();
			const unsubView = getWorkspaceVfs().subscribe(rescan);
			const unsubBus = cm.on('shell:notify', (notification: ShellNotification) => {
				if (notification.kind !== 'onFsChange') return;
				if (storePathToVirtual(notification.uri)?.startsWith('apps')) rescan();
			});
			const unsubConn = cm.on('shell:connected', rescan);
			const unsubDisc = cm.on('shell:disconnected', rescan);
			return () => {
				seq++;
				unsubView();
				unsubBus();
				unsubConn();
				unsubDisc();
			};
		},
	}), []);

	// --- Agent (MY SESSIONS) ---------------------------------------------------
	// Fully owned by the AGENT TOOL (shared tools/agent) — nothing here.

	// --- Dev tools (pinned tool tabs + catalog) --------------------------------

	// Pins, strip order, and the server's devTool catalog — prefs-backed, one
	// source of truth shared with RocketApp's rail containers.
	const { list: pins, edit: editPins, tabOrder, catalog: toolCatalog, pinnedTools, unpin: unpinTool, moveTab } = useDevToolPins();
	// Arm this host's sidebar-side peers before any frame traffic arrives.
	useArmedToolPeers(useMemo(() => pinnedTools.map((t) => t.id), [pinnedTools]), getSidebarPeer);

	/** Opens (or focuses) a tool's frame as a `tool:<appId>` document. */
	const handleOpenTool = useCallback((id: string) => {
		const name = (toolCatalog ?? []).find((a) => a.id === id)?.name ?? id;
		getDocs()?.openStaticDocument(`tool:${id}`, name);
	}, [toolCatalog]);

	/** Host REVEAL verb: bring an OPEN document of the tool forward — never
	 *  create one here (the activation emit lives in useToolStrip). */
	const revealTool = useCallback((id: string) => {
		const docs = getDocs();
		if (!docs) return;
		const state = docs.getState();
		for (const [groupId, group] of Object.entries(state.groups)) {
			for (let i = 0; i < group.editorIds.length; i++) {
				const editorId = group.editorIds[i];
				const uri = editorId ? state.editors[editorId]?.documentUri : undefined;
				if (uri === `tool:${id}` || uri?.startsWith(`tool:${id}/`)) {
					docs.setActiveGroup(groupId);
					docs.setActiveEditor(groupId, i);
					return;
				}
			}
		}
	}, []);

	// A sidebar-mount peer post with no mounted frame summons the tool's
	// document — this host's `host.openToolPanel` implementation (the bus
	// peer emits the op; registration is the allowlist).
	useEffect(() => {
		const cm = ConnectionManager.getInstance();
		return cm.handle('host.openToolPanel', (params) => {
			const { appId } = params as { appId: string };
			if (typeof appId === 'string' && appId) handleOpenTool(appId);
		});
	}, [handleOpenTool]);

	// The dev-tool tabs contract: presence adds the pinned tool tabs and the
	// Modules catalog tab to the mode strip (classic mode); the workbench
	// rail mirrors the same pins through RocketApp's sidebarViews.



	/** Opens an embedded page by key — the tools' generic page surface.
	 *  Intro keys derive their title from the page table; everything else
	 *  ('newapp', 'app:<id>', 'agent:<id>') opens at the key. */
	const openPage = useCallback((key: string, title?: string) => {
		const docs = getDocs();
		if (!docs) return;
		if (key.startsWith('intro:')) {
			const mode = key.slice('intro:'.length) as IntroMode;
			docs.openStaticDocument(key, INTRO_PAGES[mode]?.title ?? title ?? key);
			return;
		}
		docs.openStaticDocument(key, title ?? key);
	}, []);

	// This realm's prefs hub — one mirrored store per partition. In the root
	// page these resolve locally (the manager serves the ops on this very
	// bus), so the code path is identical to a webview's.
	// The REALM's hub — one mirrored store per partition for the whole page.
	// Never disposed here: it outlives this component.
	const prefsHub = useMemo(() => realmPrefsHub(ConnectionManager.getInstance()), []);

	// The ONE services object the builtin tools read (ToolContext). Tools own
	// their state; this host contributes generic verbs + two host-variant
	// data sources (appdevScan, pipelineEntries).
	// THE workspace seam — one stateless client; the ops resolve locally
	// into the staged class (zero serialization in this root realm).
	const workspaceFs = useMemo(() => createWorkspaceFs(ConnectionManager.getInstance()), []);

	const toolServices = useMemo<BuiltinToolServices>(() => ({
		openPage,
		workspaceFs,
		openFile: handleOpenFile,
		manageFile: handleFileManage,
		fileActions: [{ id: 'export', label: 'Export', icon: <BxExport size={16} />, onSelect: handleExportPipeline }],
		pipelineAction: handleSourceAction,
		newPipeline: () => handleNavigate('new'),
		openUnknownTask: handleOpenUnknownTask,
		activeDocKey: shownDocKey,
		appdevApps,
		appdevFrames,
		pipelineEntries: {
			subscribe: (cb: (e: ProjectEntry[] | null) => void) => {
				entrySubsRef.current.add(cb);
				cb(entriesCurRef.current);
				return () => { entrySubsRef.current.delete(cb); };
			},
			refresh,
		},
	}), [openPage, handleOpenFile, handleFileManage, handleExportPipeline, handleSourceAction, handleNavigate, handleOpenUnknownTask, showConfirm, shownDocKey, appdevApps, refresh]);

	// Shared builtin-strip glue: items (each with its OWN prefs partition), store
	// rows, and the activation/deactivation discipline — over this host's
	// per-tool peer/channel/documents and the Documents reveal verb.
	const documentsFor = useCallback((toolId: string) => ({
		open: (key: string, title: string) => {
			const docs = getDocs();
			if (!docs) return;
			const uri = toolDocUri(toolId, key);
			// step: on Builder's stage an app another session keeps comes with that session, not beside this one
			if (toolId === BUILTIN_TOOL_IDS.apps && isStageOn() && isAppDocument(uri)) {
				const state = docs.getState();
				const session = sessionBeside(state, key);
				const chat = session ? findEditor(state, (u, id) => u === toolDocUri(BUILTIN_TOOL_IDS.agent, session) && !!findEditor(state, (kept) => kept === state.editors[id]?.viewState?.beside && showsTarget(uri, kept))) : null;
				if (chat) return docs.setActiveEditor(chat.groupId, chat.index);
			}
			openTarget(docs, uri, title);
		},
		close: (key: string) => {
			const docs = getDocs();
			// step: the Agent tool closes a conversation only once its chat is deleted (AgentTool onDeleteSession)
			if (docs && toolId === BUILTIN_TOOL_IDS.agent) void closeDeletedChat(docs, toolDocUri(toolId, key));
			else docs?.discardDocument(toolDocUri(toolId, key));
		},
	}), []);
	const channelFor = useCallback((toolId: string) => getToolChannel(toolId, 'sidebar'), []);
	// Builder mode's sidebar is the Agent and Pipelines modules, in every
	// frame. It is not Coder mode's list with the rest left out: that list may
	// not hold them at all (a person can remove them there), and Builder mode
	// would then have nothing to show. So the strip is given the two as its
	// whole list, and nothing it does in this mode is written back.
	const builderMode = useRocketMode().mode === 'builder';
	const { builtinItems, builtinStoreRows, toggleBuiltin, focusTool: handleFocusTool, deactivateReplacedTab, announceBuiltinSelected } = useToolStrip({
		host: 'rocket',
		services: toolServices,
		prefsHub,
		pins: stageLayout ? STAGE_PINS : builderMode ? BUILDER_MODE_PINS : pins,
		onPinsEdit: builderMode ? keepModuleList : editPins,
		channelFor,
		documentsFor,
		revealTool,
	});

	const toolTabs: ToolTabsSidebar = useMemo(() => ({
		tools: pinnedTools,
		onOpenTool: handleOpenTool,
		onFocusTool: handleFocusTool,
		onShowTool: (id: string) => {
			const name = (toolCatalog ?? []).find((a) => a.id === id)?.name ?? id;
			getDocs()?.openStaticDocument(`toolreadme:${id}`, `Module: ${name}`);
		},
		onRemoveTool: (id: string) => {
			// A removed tool keeps no live surface — close its open frame and
			// every per-document tab it opened (`tool:<id>/<docKey>`).
			unpinTool(id);
			const docs = getDocs();
			if (!docs) return;
			for (const uri of Object.keys(docs.getState().documents)) {
				if (uri === `tool:${id}` || uri.startsWith(`tool:${id}/`)) docs.discardDocument(uri);
			}
		},
		renderToolPanel: (id: string) => <DevToolMount appId={id} name={pinnedTools.find((t) => t.id === id)?.name ?? id} slot="sidebar" />,
		builtins: builtinStoreRows,
		onToggleBuiltin: toggleBuiltin,
	}), [pinnedTools, toolCatalog, handleOpenTool, handleFocusTool, unpinTool, builtinStoreRows, toggleBuiltin]);



	// --- Render ----------------------------------------------------------------

	// Mode tab selection (Agent | Apps | Nodes | Pipelines) — prefs-backed so
	// the choice survives reload via workspace state. Agent is the startup
	// default when no stored choice exists (requirement: default tab unless
	// workspace state says otherwise).
	// DELIBERATE per-host default: 'agent' on web, 'apps' in VS Code. A
	// persisted mode whose tool is disabled falls back in SidebarChrome.
	const [sidebarMode, setSidebarMode] = useState<SidebarMode>(() => (prefs?.sidebarMode as SidebarMode | undefined) ?? 'agent');
	// The TRUE previous mode, mirrored from state — only a strip selection
	// below emits the deactivation for the tab it replaces.
	const prevSidebarModeRef = useRef<SidebarMode>(sidebarMode);
	useEffect(() => { prevSidebarModeRef.current = sidebarMode; }, [sidebarMode]);

	const handleSidebarModeChange = useCallback(
		(mode: SidebarMode) => {
			deactivateReplacedTab(prevSidebarModeRef.current, mode);
			// Builtins mount in the strip itself — their activation (the
			// single-pane contract) rides the selection; MF pins get theirs
			// via SidebarChrome's onFocusTool.
			announceBuiltinSelected(mode);
			setSidebarMode(mode);
			updatePrefs({ sidebarMode: mode });
		},
		[updatePrefs, deactivateReplacedTab, announceBuiltinSelected]
	);

	// The shell workbench rail (AppLayout sidebarMode 'vscode'/'cursor') owns
	// the mode selection when it encloses this content: mirror its active
	// view and hide the in-panel strip — one switcher on screen. Null outside
	// a workbench (classic sidebar, compact drawer), where the strip and the
	// prefs-backed state behave exactly as before.
	const shellView = useSidebarActiveView();
	/** Narrows a rail container id to the SidebarView mode union. */
	const isKnownMode = (id: string | undefined): id is SidebarMode =>
		id === 'agent' || id === 'apps' || id === 'nodes' || id === 'pipelines' || id === 'toolStore' || !!id?.startsWith('tool:');
	const selectStageSection = (id: StageSection): void => {
		// a closed sidebar opens on the section asked for (nothing changes in an open one)
		ConnectionManager.getInstance().emit('shell:setSidebarCollapsed', { collapsed: false });
		if (id === stageSection) return;
		deactivateReplacedTab(stageSection, id);
		announceBuiltinSelected(id);
		setStageSection(id);
		updatePrefs({ builderSection: id });
	};
	const startSession = (): void => {
		const docs = getDocs();
		// step: on Builder's stage an open session with nothing said yet is the new one. A restored tab never drawn is not loaded, so it does not count as empty
		if (docs && isStageOn()) {
			const empty = findEditor(docs.getState(), (uri) => {
				const open = uri.startsWith('tool:agent/') ? AgentSession.loaded(uri.slice('tool:agent/'.length)) : null;
				return !!open && !open.group && open.chat?.snapshot().messages.length === 0;
			});
			if (empty) return docs.setActiveEditor(empty.groupId, empty.index);
		}
		const session = AgentSession.newSession();
		docs?.openStaticDocument(`tool:agent/${session.sessionId}`, session.title);
	};
	// Builder mode: the rail's Pipelines when it is selected, else the Agent
	// (the compact drawer has no rail, so the in-panel strip is hidden below too)
	const effectiveMode = stageLayout ? stageSection : builderMode ? (shellView?.activeViewId === BUILTIN_TOOL_IDS.pipelines ? 'pipelines' : 'agent') : shellView && isKnownMode(shellView.activeViewId) ? shellView.activeViewId : sidebarMode;

	// Rail → frame: SELECTING a tool's rail/strip container is REVEAL-ONLY —
	// bring an already-open document of the tool forward, never create one.
	// The tool's own sidebar panel decides what documents open (a connection
	// row, a pipeline entry); the generic landing frame is never summoned by
	// a mere tab selection. Transitions only — a page boot restoring a
	// remembered tool selection must not reshuffle tabs either.
	const prevShellViewRef = useRef<string | undefined>(shellView?.activeViewId);
	useEffect(() => {
		const id = shellView?.activeViewId;
		const prev = prevShellViewRef.current;
		prevShellViewRef.current = id;
		if (!id || id === prev) return;
		// Deactivation for the rail container a tool tab just lost, FIRST —
		// then the successor's activation (reveal for MF pins via
		// handleFocusTool; builtins mount in place, event only).
		if (prev !== undefined) deactivateReplacedTab(prev, id);
		if (prev !== undefined && id.startsWith('tool:')) handleFocusTool(id.slice('tool:'.length));
		if (prev !== undefined) announceBuiltinSelected(id);
	}, [shellView?.activeViewId, handleFocusTool, deactivateReplacedTab, announceBuiltinSelected]);

	// Frame → rail: focusing a tool's document highlights its rail container
	// (the VS Code host's onPanelFocused → setModeExternal, in-tree). The
	// container id is the tool, so a per-document URI (`tool:<appId>/<docKey>`)
	// maps back to its tool's container. BUILTIN tools are declared on the
	// rail with BARE ids ('apps', 'agent', ...) — only MF pins use the
	// `tool:` prefix — so prefixing a builtin here would select a container
	// the rail never declares, which the workbench resolves to the DEFAULT
	// tab (Agent) and persists.
	const builtinItemsRef = useRef(builtinItems);
	builtinItemsRef.current = builtinItems;
	useEffect(() => {
		if (!shellView || !activeFilePath.startsWith('tool:')) return;
		const appId = activeFilePath.slice('tool:'.length).split('/')[0];
		const containerId = builtinItemsRef.current.some((i) => i.id === appId) ? appId : `tool:${appId}`;
		if (shellView.activeViewId !== containerId) shellView.setActiveView(containerId);
		// eslint-disable-next-line react-hooks/exhaustive-deps -- sync on document focus changes only
	}, [activeFilePath]);

	// The sidebar node — the pipelines Explorer plus its confirm/error dialogs.
	// Only the Explorer sits behind the collapse gate: the shell frame owns the
	// collapse behaviour and hides free-form content while the sidebar is
	// collapsed, so no collapsed icon rail is drawn here. The dialogs render as
	// fixed-position overlays regardless of where in the tree they mount, and
	// stay OUTSIDE the gate so an open dialog survives a collapse — otherwise
	// the promise stashed by showConfirm() would never resolve.
	return (
		<>
			{/* Outside the gate: Builder's menu stays as icons while the sidebar is closed */}
			{stageLayout && <StageNav section={stageSection} onSelect={selectStageSection} onNewSession={startSession} />}
			<SidebarCollapsedGate fades={stageLayout}>
				<ToolHostProvider value={toolServices}>
					{/* The module's body takes the sidebar's height */}
					<div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
						<SidebarChrome
							items={builtinItems}
							showModeStrip
							hideModeStrip={!!shellView || builderMode}
							sidebarMode={effectiveMode}
							onSidebarModeChange={handleSidebarModeChange}
							toolTabs={toolTabs}
							tabOrder={stageLayout ? STAGE_TAB_ORDER : builderMode ? BUILDER_MODE_TAB_ORDER : tabOrder}
							{...(builderMode ? {} : { onMoveTab: moveTab })}
						/>
					</div>
				</ToolHostProvider>
			</SidebarCollapsedGate>
			{confirmState && <ConfirmDialog title={confirmState.title} message={confirmState.message} confirmLabel={confirmState.confirmLabel} cancelLabel="Cancel" onConfirm={() => handleConfirmResult(true)} onCancel={() => handleConfirmResult(false)} />}
			{actionError && <ConfirmDialog title="Pipeline Error" message={actionError} confirmLabel="OK" onConfirm={() => setActionError(null)} onCancel={() => setActionError(null)} />}
		</>
	);
};

export default SidebarProvider;
