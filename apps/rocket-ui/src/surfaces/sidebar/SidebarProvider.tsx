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
import { useShellConnection, ConnectionManager, ConfirmDialog, useWorkspace, createWorkspaceFs } from 'shell';
import type { ShellNotification } from 'shell';
import { getDocs } from '../../docs';
import { SidebarChrome } from 'shared/tools/core/chrome/SidebarChrome';
import { ToolHostProvider, useArmedToolPeers } from 'shared/tools/core';
import { useToolStrip } from 'shared/tools/core/chrome/useToolStrip';
import { AGENT_ENABLED } from 'shared/tools/agent/enabled';
import { toolDocUri } from 'shell';
import { realmPrefsHub } from 'shell';
import type { BuiltinToolServices } from 'shared/tools/core';
import { registerBuiltinTools } from 'shared/tools/builtins';
import { appdevFrames } from '../preview/session/appdevFrames';
import { BxExport, useSidebarCollapsed, useSidebarActiveView } from 'shell';
import type { ProjectEntry, TaskRunRef } from 'shared/tools/pipelines/sidebar/types';
import { controlIdOfRun } from 'shared/tools/pipelines/sidebar/taskFold';
import { play } from 'shared/tools/pipelines/playClient';
import { developerStateOf, noteRegistered } from 'shared/tools/pipelines/developerRequired';
import type { IDeveloperOffer } from 'shared/tools/pipelines/developerRequired';
import { DeveloperRequiredDialog } from 'shared/tools/pipelines/components/DeveloperRequiredDialog';
import { getSourceComponents } from 'shared/tools/pipelines/utils/parse';
import { NOTHING_TO_RESTART, restartOfferOf, restartSource } from 'shared/tools/pipelines/envChanged';
import type { IRestartOffer } from 'shared/tools/pipelines/envChanged';
import { RestartOfferMessage } from 'shared/tools/pipelines/components/RestartOfferMessage';
import { authOfferOf, openSettingsAt } from 'shared/tools/pipelines/authRequired';
import { AuthRequiredMessage } from 'shared/tools/pipelines/components/AuthRequiredMessage';
import { defaultStoreBlock } from 'rocketride';
import type { PipelineConfig } from 'rocketride';
import type { SidebarMode, ToolTabsSidebar } from 'shared/tools/core/chrome/types';
import type { AppListItem } from 'shared/tools/appdev/sidebarTypes';
import { useDevToolPins } from '../devtools/devToolPins';
import { getSidebarPeer, getToolChannel } from '../devtools/peer';
import DevToolMount from '../devtools/DevToolMount';
import { isPipelineFile, pipelineExtension } from '../workspace/projectStore';
import { createProjectVfs, pipelineViewPath } from '../workspace/projectVfs';
import { ensurePipeReadme } from '../pipelines/scaffoldPipe';
import { getWorkspaceVfs, storePathToVirtual } from '../workspace/vfs/workspace';
import { renameWithTabs } from '../workspace/vfs/openWorkspaceFile';
import { scopedFileSystem } from 'shared/modules/vfs/scopedFileSystem';
import { downloadJson } from '../../utils/downloadFile';
import { scanApps } from '../preview/session/appStore';
import { INTRO_PAGES } from 'shared/tools/introCatalog';
import type { IntroMode } from 'shared/tools/introCatalog';
import { holdConfirm } from './confirmSlot';
import type { ConfirmResolver } from './confirmSlot';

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
 */
const SidebarCollapsedGate: React.FC<{ children: ReactNode }> = ({ children }) => {
	// Collapsed flag provided by the shell around the sidebar slot.
	const collapsed = useSidebarCollapsed();
	return (
		<div style={{ display: collapsed ? 'none' : 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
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
	// The pipelines mount of the shared staged view, project-relative — the
	// ONE adapter every pipeline file operation goes through.
	const projectVfs = useMemo(() => createProjectVfs(client), [client]);

	// --- Build entries from server file tree ----------------------------------

	const [entries, setEntries] = useState<ProjectEntry[]>([]);
	const refreshCountRef = useRef(0);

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

	/**
	 * Recursively lists .pipe files from the server and parses each one
	 * to extract projectId and source components.
	 */
	const refresh = useCallback(async () => {
		if (!client || !isConnected) {
			setEntries([]);
			return;
		}
		const id = ++refreshCountRef.current;

		try {
			// Recursive list — through the workspace VIEW, so staged
			// (uncommitted) pipelines list exactly like committed ones.
			const view = getWorkspaceVfs();
			const listRecursive = async (dir: string): Promise<ProjectEntry[]> => {
				const result = { entries: await view.list(dir ? `pipelines/${dir}` : 'pipelines') };
				const out: ProjectEntry[] = [];
				for (const e of result.entries ?? []) {
					// Dot-directories at the store root are OTHER surfaces'
					// trees (.appdev working copies) — never pipeline content.
					if (!dir && e.type === 'dir' && e.name.startsWith('.')) continue;
					const path = dir ? `${dir}/${e.name}` : e.name;
					if (e.type === 'dir') {
						out.push({ path, type: 'dir' });
						out.push(...(await listRecursive(path)));
					} else if (isPipelineFile(e.name)) {
						// Parse pipeline for projectId + sources
						try {
							const pipeline = JSON.parse(String(await view.read(`pipelines/${path}`)));
							out.push({
								path,
								type: 'file',
								projectId: pipeline?.project_id,
								...(typeof pipeline?.name === 'string' && pipeline.name.trim() ? { name: pipeline.name.trim() } : {}),
								// The sources are the components whose config says mode: "Source"
								sources: Array.isArray(pipeline?.components) ? getSourceComponents(pipeline).map((c) => ({ id: c.id, name: c.name ?? c.id, provider: c.provider })) : [],
							});
						} catch {
							out.push({ path, type: 'file' });
						}
					}
				}
				return out;
			};

			const all = await listRecursive('');
			// Only update if this is still the latest refresh
			if (id === refreshCountRef.current) setEntries(all);
		} catch {
			if (id === refreshCountRef.current) setEntries([]);
		}
	}, [client, isConnected]);

	// Refresh on connect and on project:saved events
	useEffect(() => {
		refresh();
	}, [refresh]);
	useEffect(() => {
		const handler = () => refresh();
		window.addEventListener('project:saved', handler);
		return () => window.removeEventListener('project:saved', handler);
	}, [refresh]);
	// Staged workspace ticks (agent writes, commits, rollbacks) re-list too
	useEffect(() => getWorkspaceVfs().subscribe(() => refresh()), [refresh]);

	// --- Active tasks (from server events) -----------------------------------

	// Task state, folding, and per-source status live in the PIPELINES TOOL
	// now (shared tools/pipelines) — this host only feeds it the workspace
	// VIEW's entry list through the pipelineEntries service below.
	const entriesCurRef = useRef<ProjectEntry[]>([]);
	const entrySubsRef = useRef(new Set<(e: ProjectEntry[]) => void>());
	useEffect(() => {
		entriesCurRef.current = entries;
		entrySubsRef.current.forEach((cb) => cb(entries));
	}, [entries]);

	// --- Active file path (highlights the currently open file in sidebar) ----
	// getDocs() may be null on the first render before RocketApp creates it.
	// Subscribe to Documents state changes so the highlight updates when the
	// user switches editor tabs.

	const [activeFilePath, setActiveFilePath] = useState('');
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
		setActiveFilePath(readActive());
		return docs.subscribe(() => setActiveFilePath(readActive()));
	}, []);

	// --- Callbacks -----------------------------------------------------------

	// Action error state — shown as a dialog when a file action or a run/stop fails
	const [actionError, setActionError] = useState<string | null>(null);
	// A Play in an organization with no developer id: the offer to register
	// one, in place of a run (nothing started)
	const [developerOffer, setDeveloperOffer] = useState<IDeveloperOffer | null>(null);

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
			docs.createDocument(undefined, { components: [] });
		}
	}, []);

	/**
	 * Opens a file in the Documents singleton.
	 */
	const handleOpenFile = useCallback((path: string) => {
		getDocs()?.openDocument(path);
	}, []);

	/**
	 * Handles file management actions via the RocketRide client.
	 */
	const handleFileManage = useCallback(
		async (action: 'rename' | 'delete' | 'createFolder' | 'createFile', path: string, newName?: string) => {
			if (!client) return;
			try {
				switch (action) {
					case 'rename': {
						// `newName` is a bare leaf (e.g. "renamed"); construct a full path
						// that preserves the parent dir and whichever pipeline extension
						// the file carried (directories carry none).
						if (!newName) break;
						const dir = path.includes('/') ? path.substring(0, path.lastIndexOf('/')) : '';
						const ext = pipelineExtension(path);
						const newPath = dir ? `${dir}/${newName}${ext}` : `${newName}${ext}`;
						if (newPath !== path) await renameWithTabs(getWorkspaceVfs(), getDocs(), pipelineViewPath(path), pipelineViewPath(newPath));
						break;
					}
					case 'delete': {
						// Confirm before deleting
						const label = path.split('/').pop() ?? path;
						const confirmed = await showConfirm('Delete', `Are you sure you want to delete "${label}"?`, 'Delete');
						if (!confirmed) break;

						// The view routes by actual kind (files delete, folders
						// remove recursively) — one verb covers both.
						await projectVfs.delete(path);

						// Force-remove the document and all editors regardless of dirty state
						// so stale content doesn't linger if a new file reuses the same name
						// (a folder delete discards every open descendant too).
						const docs = getDocs();
						if (docs) {
							docs.discardDocument(path);
							for (const uri of Object.keys(docs.getState().documents)) {
								if (uri.startsWith(`${path}/`)) docs.discardDocument(uri);
							}
						}
						break;
					}
					case 'createFolder':
						await projectVfs.mkdir(path);
						break;
					case 'createFile': {
						// The Explorer's inline create: ONE `.pipe` at the typed path (plan
						// §9: no folder rule), carrying a freshly minted id and the default
						// store block, with the starter README the block names beside it
						// when the folder has none. The name is not the id: the identity
						// lives inside the file and is chosen on PACKAGE › Identity (the
						// New Pipeline form is the path that asks the id up front).
						const file = path.endsWith('.pipe') ? path : `${path}.pipe`;
						// An existing entry at that path is never truncated: the
						// view's stat answers null for a missing path (a missing
						// parent folder included) and rejects on any other failure,
						// so no error is mistaken for an empty folder.
						if ((await scopedFileSystem(getWorkspaceVfs(), 'pipelines').stat(file)) !== null) {
							throw new Error(`"${file}" already exists; choose another name.`);
						}
						await projectVfs.write(file, { project_id: crypto.randomUUID(), store: defaultStoreBlock(), components: [] });
						// The pipe exists from here on: a README that cannot be written is
						// told as that, and the Explorer still refreshes to show the pipe.
						try {
							await ensurePipeReadme(file, file.slice(file.lastIndexOf('/') + 1, -'.pipe'.length));
						} catch (err) {
							console.error('[SidebarProvider] starter README failed:', err);
							setActionError(`"${file}" was created, but its starter README could not be written: ${err instanceof Error ? err.message : String(err)}`);
						}
						break;
					}
				}
				refresh();
			} catch (err) {
				// Constant format string (SAST rule): the action rides as an arg.
				console.error('[SidebarProvider] action failed:', action, err);
				// The user asked for this action; a refusal (a bundle that already
				// exists, a failed rename) is told in the dialog, not only logged.
				setActionError(err instanceof Error ? err.message : String(err));
			}
		},
		[client, refresh, projectVfs]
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
				const pipeline = await projectVfs.read(path);
				const filename = path.split('/').pop() ?? 'pipeline.pipe';
				downloadJson(filename, pipeline);
			} catch (err) {
				console.error('[SidebarProvider] export failed:', err);
			}
		},
		[client, projectVfs]
	);


	// The run call honors the pipeline settings (it hard-coded 'full' before
	// the settings unification — the one reader that bypassed the setting).
	const { settings: workspaceSettings } = useWorkspace();

	/**
	 * Shows the restart offer of a Play the server refused because the live
	 * control runs with other environment values, and restarts the source
	 * with the saved pipeline when the user chooses it.
	 *
	 * @param offer - The offer (restartOfferOf).
	 * @param projectId - The pipeline's project id.
	 * @param sourceId - The source the Play was for.
	 * @param pipeline - The pipeline as saved.
	 */
	const offerRestart = useCallback(
		async (offer: IRestartOffer, projectId: string, sourceId: string, pipeline: Record<string, unknown>): Promise<void> => {
			// Step 1: the shell's confirm, the changed variables listed beneath the
			// message (an older server's own words instead), as the editor's offer shows them
			const confirmed = await showConfirm(offer.title, <RestartOfferMessage offer={offer} />, offer.confirmLabel);
			if (!confirmed || !client) return;

			// Step 2: restart; a control that stopped meanwhile has nothing to
			// restart (Play is the way on), and a refusal is the error dialog
			try {
				if (!(await restartSource(client, projectId, sourceId, pipeline))) setActionError(NOTHING_TO_RESTART);
			} catch (err) {
				setActionError(err instanceof Error ? err.message : String(err));
			}
		},
		[client, showConfirm]
	);

	/** Claims the organization's developer id on this connection (the offer's action; the server refuses anyone but an org admin). */
	const registerDeveloper = useCallback(
		async (developerId: string): Promise<string> => {
			if (!client || !isConnected) throw new Error('Not connected to server');
			// The organization this registration is for, before the call
			const organizationId = client.getAccountInfo()?.organization?.id;
			const res = await client.registerDeveloper(developerId);
			const registered = typeof res.developerId === 'string' ? res.developerId : developerId;
			// Play reads it before the account push arrives (noteRegistered)
			noteRegistered(organizationId, registered);
			return registered;
		},
		[client, isConnected]
	);

	/**
	 * Handles run/stop actions on source components.
	 */
	const handleSourceAction = useCallback(
		async (action: 'run' | 'stop', filePath: string, sourceId: string, projectId?: string, run?: TaskRunRef) => {
			if (!client || !isConnected) return;
			if (action === 'run' && filePath) {
				// The pipeline and its name, kept for the restart offer a refused Play makes:
				// its own `name` once read, the file name only while it has none
				let name =
					filePath
						.split('/')
						.pop()
						?.replace(/\.pipe$/, '') ?? filePath;
				let pipeline: Record<string, unknown> | undefined;
				try {
					// D1: a run executes what is SAVED to the workspace (staged
					// included) — the view, not necessarily the server copy.
					pipeline = JSON.parse(String(await projectVfs.read(filePath))) as Record<string, unknown>;
					if (typeof pipeline.name === 'string' && pipeline.name.trim()) name = pipeline.name.trim();
					const rawTrace = workspaceSettings['rocketride.pipeBuilder.pipelineTraceLevel'];
					const traceLevel = rawTrace === 'none' || rawTrace === 'metadata' || rawTrace === 'summary' || rawTrace === 'full' ? rawTrace : 'full';
					// The developer's own pipeline, run as VS Code runs it: the shared
					// client stamps no appId, so the run carries the account's developer
					// id. An organization with none has no name to run under: Play
					// starts nothing there and offers the registration (play)
					const shared = ConnectionManager.getInstance().getClient();
					const account = developerStateOf((shared ?? client).getAccountInfo());
					const runPipeline = pipeline as unknown as PipelineConfig;
					const outcome = await play({
						appClient: client,
						sharedClient: shared,
						developerId: account.developerId,
						pipelineName: name,
						canRegister: account.canRegister,
						start: (runner) => runner.use({ pipeline: runPipeline, source: sourceId, name, pipelineTraceLevel: traceLevel }),
					});
					if (outcome.offer) setDeveloperOffer(outcome.offer);
				} catch (err) {
					// A Play refused because the live control runs with other
					// environment values offers the restart that applies them
					const offer = restartOfferOf(err, name);
					if (offer && pipeline) {
						await offerRestart(offer, typeof pipeline.project_id === 'string' ? pipeline.project_id : '', sourceId, pipeline);
						return;
					}
					// Nodes with no connection to use offer Settings where the
					// connections are chosen (the one action), the nodes listed
					const auth = authOfferOf(err, name);
					if (auth) {
						if (await showConfirm(auth.title, <AuthRequiredMessage offer={auth} />, auth.confirmLabel)) openSettingsAt(ConnectionManager.getInstance(), auth.section);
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
		[client, isConnected, projectVfs, workspaceSettings, offerRestart, showConfirm]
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
			const rescan = (): void => {
				const req = ++seq;
				const cm = ConnectionManager.getInstance();
				if (!cm.isConnected()) {
					cb([]);
					return;
				}
				scanApps()
					.then((scanned) => { if (req === seq) cb(scanned.map((a): AppListItem => ({ id: a.id, name: a.name }))); })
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
	const { prefs, updatePrefs } = useWorkspace();

	// --- Dev tools (pinned tool tabs + catalog) --------------------------------

	// Pins, strip order, and the server's devTool catalog — prefs-backed, one
	// source of truth shared with RocketApp's rail containers.
	const { list: pins, setList: setPins, tabOrder, catalog: toolCatalog, pinnedTools, unpin: unpinTool, setTabOrder } = useDevToolPins();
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
	// Dev Tools catalog tab to the mode strip (classic mode); the workbench
	// rail mirrors the same pins through RocketApp's sidebarViews.



	/** Opens an embedded page by key — the tools' generic page surface.
	 *  Intro keys derive their title from the page table; everything else
	 *  ('desktop', 'newapp', 'app:<id>', 'agent:<id>') opens at the key. */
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
		activeDocKey: activeFilePath,
		appdevApps,
		appdevFrames,
		pipelineEntries: {
			subscribe: (cb: (e: ProjectEntry[]) => void) => {
				entrySubsRef.current.add(cb);
				cb(entriesCurRef.current);
				return () => { entrySubsRef.current.delete(cb); };
			},
			refresh,
		},
	}), [openPage, handleOpenFile, handleFileManage, handleExportPipeline, handleSourceAction, handleNavigate, handleOpenUnknownTask, showConfirm, activeFilePath, appdevApps, refresh]);

	// Shared builtin-strip glue: items (each with its OWN prefs partition), store
	// rows, and the activation/deactivation discipline — over this host's
	// per-tool peer/channel/documents and the Documents reveal verb.
	const documentsFor = useCallback((toolId: string) => ({
		open: (key: string, title: string) => getDocs()?.openStaticDocument(toolDocUri(toolId, key), title),
		close: (key: string) => getDocs()?.discardDocument(toolDocUri(toolId, key)),
	}), []);
	const channelFor = useCallback((toolId: string) => getToolChannel(toolId, 'sidebar'), []);
	const { builtinItems, builtinStoreRows, toggleBuiltin, focusTool: handleFocusTool, deactivateReplacedTab, announceBuiltinSelected } = useToolStrip({
		host: 'rocket',
		services: toolServices,
		prefsHub,
		pins,
		onPinsChange: setPins,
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
			getDocs()?.openStaticDocument(`toolreadme:${id}`, `Dev Tool: ${name}`);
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
	// DELIBERATE per-host default: 'agent' on web ('apps' while AGENT_ENABLED
	// is off), 'apps' in VS Code. A
	// persisted mode whose tool is disabled falls back in SidebarChrome.
	const [sidebarMode, setSidebarMode] = useState<SidebarMode>(() => (prefs?.sidebarMode as SidebarMode | undefined) ?? (AGENT_ENABLED ? 'agent' : 'apps'));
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
	const effectiveMode = shellView && isKnownMode(shellView.activeViewId) ? shellView.activeViewId : sidebarMode;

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
			<SidebarCollapsedGate>
				<ToolHostProvider value={toolServices}>
					<SidebarChrome
						items={builtinItems}
						showModeStrip
						hideModeStrip={!!shellView}
						sidebarMode={effectiveMode}
						onSidebarModeChange={handleSidebarModeChange}
						toolTabs={toolTabs}
						tabOrder={tabOrder}
						onReorderTabs={setTabOrder}
					/>
				</ToolHostProvider>
			</SidebarCollapsedGate>
			{confirmState && <ConfirmDialog title={confirmState.title} message={confirmState.message} confirmLabel={confirmState.confirmLabel} cancelLabel="Cancel" onConfirm={() => handleConfirmResult(true)} onCancel={() => handleConfirmResult(false)} />}
			{actionError && <ConfirmDialog title="Pipeline Error" message={actionError} confirmLabel="OK" onConfirm={() => setActionError(null)} onCancel={() => setActionError(null)} />}
			{/* A Play in an organization with no developer id: what is missing
			    and the registration itself. Nothing was started; Play again
			    once the id is registered. */}
			{developerOffer && <DeveloperRequiredDialog offer={developerOffer} onRegister={registerDeveloper} onClose={() => setDeveloperOffer(null)} />}
		</>
	);
};

export default SidebarProvider;
