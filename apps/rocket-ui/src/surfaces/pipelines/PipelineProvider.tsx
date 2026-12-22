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
// PROJECT PAGE — this host's DOCUMENT SEAM around the shared pipeline editor
// =============================================================================
//
// The editor itself (canvas, sections, deploy page, record drawers, DVR,
// monitors, event folding) is the shared PipelineEditor
// (shared/tools/pipelines); what lives here is exactly what the cloud host
// owns and no other host does:
//
//   - the Documents-store document: save / save-as (SaveFileDialog over the
//     project VFS), dirty-run choreography, tab re-pointing after save-as. A
//     save names the version the canvas loaded (canvasDocument.ts), so a
//     pipeline that changed outside this editor offers Reload or Overwrite;
//   - run settings resolution (the pipeline-builder settings) and the
//     client.use/terminate/restart verbs. Rocket Builder has no subscription
//     of its own: a run needs only tokens, and the server refuses a run when
//     the org has none (that refusal lands in the error dialog below);
//   - a Play refused for its nodes' connections: the "Connections required"
//     dialog and the connection pane it opens over the canvas (the shared
//     pipelines tool's playRefused.ts);
//   - publish (client.deploy.add of the saved snapshot) and export.
// =============================================================================

import React, { useCallback, useMemo, useRef, useState, CSSProperties, useEffect } from 'react';
import { commonStyles } from 'shell';
import { getClient, useShellConnection, useWorkspace, ConnectionManager, ConfirmDialog, SaveFileDialog, toolDocUri } from 'shell';
import { getDocs } from '../../docs';
import type { Documents, PipelineConfig } from 'shell';
// Project module is imported via subpath (not the 'shared' barrel) so the
// canvas bundles into THIS app, not the shell's eager shared chunk.
import { PipelineEditor } from 'shared/tools/pipelines/PipelineEditor';
import type { IPipelineEditorHost } from 'shared/tools/pipelines/PipelineEditor';
import { mintEndpointKey } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import { restartSource } from 'shared/tools/pipelines/restartSource';
import { isAuthRequiredRefusal } from 'shared/tools/pipelines/authRequired';
import { withNodeConnection } from 'shared/tools/pipelines/requiredLines';
import { AuthRequiredDialog } from 'shared/tools/pipelines/components/AuthRequiredDialog';
import { refusedPlayStep } from 'shared/tools/pipelines/playRefused';
import { PaneOverDialog } from 'shared/components/pane-over-dialog/PaneOverDialog';
import type { IRefusedPlay, RefusedPlayEvent } from 'shared/tools/pipelines/playRefused';
import { openToolDocKey, openToolDocument, openToolTitle } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { play } from 'shared/tools/pipelines/playClient';
import { playOptions, playSaveOf } from '../playOptions';
import { developerStateOf } from 'shared/tools/pipelines/developerRequired';
import { assertExternalUrl } from 'shared/ops/hostOps';
import { isShortId, pipeStemOf } from 'shared/tools/pipelines/sidebar/bundles';
import type { NewPipelineIdentity } from 'shared/tools/pipelines/components/NewPipelineForm';
import type { ViewState } from 'shared/tools/pipelines';
import { displayName as projectDisplayName } from '../workspace/projectStore';
import { packPipe } from './packBundle';
import { ensurePipeReadme, scaffoldPipe } from './scaffoldPipe';
import { createProjectVfs, defaultPipelineDir, pipelineDocUri, pipelineViewPath } from '../workspace/projectVfs';
import { defaultStoreBlock } from 'rocketride';
import { besidePath, imageDataUri, isImageName } from 'shared/components/assets/assetsModel';
import { MAX_README_IMAGE_BYTES } from 'shared/tools/appdev';
import { ensureWorkspaceParents, getWorkspaceVfs, readWorkspaceBytes, writeWorkspaceBytes } from '../workspace/vfs/workspace';
import { openWorkspaceFile } from '../workspace/vfs/openWorkspaceFile';
import { RESTORED, registerUntitledSave, useCanvasDocument, type CanvasDocs } from './canvasDocument';
import { SaveDroppedError, StaleVersionError, StaleWriteError } from 'shared/modules/vfs/stagedFileSystem';
import { downloadJson } from '../../utils/downloadFile';
import { pickLocalFile } from '../../utils/pickLocalFile';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	container: {
		...commonStyles.columnFill,
		flex: 1,
		// The connection pane is a contained panel: it covers the canvas
		position: 'relative',
		backgroundColor: 'var(--rr-bg-default)',
	} as CSSProperties,
};

// =============================================================================
// IN-FLIGHT CREATES
// =============================================================================

/**
 * The pipeline folders a New Pipeline create is still scaffolding, lower-
 * cased: the existence check and the first write are not one step at the
 * store, so a second create for the same name while the first is in flight
 * is refused here instead of overwriting the first's files. Module-level:
 * two untitled editors share it.
 */
const creatingFolders = new Set<string>();

// =============================================================================
// TOOL GROUPS
// =============================================================================

/**
 * The editor group each canvas opened its tool documents in, keyed by the
 * canvas document's URI (W1: the Playground opens beside the canvas, never
 * in front of it). Module-level, like {@link creatingFolders}: it outlives a
 * remount of this provider.
 */
const toolGroups = new Map<string, string>();

/**
 * The group a canvas's new tool document opens in: the group it opened one
 * in before, while that group exists and does not hold the canvas; else a
 * new group split to the right of the canvas's own (the active group when it
 * holds the canvas, else the first that does).
 *
 * @param docs - The app's Documents instance.
 * @param canvasUri - The canvas document's URI.
 * @returns The group id, or undefined when no group holds the canvas (the
 *   active group then takes the document, as before).
 */
function besideCanvasGroup(docs: Documents, canvasUri: string): string | undefined {
	const state = docs.getState();
	const holdsCanvas = (groupId: string): boolean => (state.groups[groupId]?.editorIds ?? []).some((editorId) => state.editors[editorId]?.documentUri === canvasUri);

	const remembered = toolGroups.get(canvasUri);
	if (remembered && state.groups[remembered] && !holdsCanvas(remembered)) return remembered;

	const canvasGroup = holdsCanvas(state.activeGroupId) ? state.activeGroupId : Object.keys(state.groups).find(holdsCanvas);
	if (!canvasGroup) return undefined;
	const groupId = docs.splitGroup(canvasGroup, 'horizontal');
	if (!docs.getState().groups[groupId]) return undefined;
	toolGroups.set(canvasUri, groupId);
	return groupId;
}

// =============================================================================
// PROPS
// =============================================================================

/**
 * Props for PipelineProvider — received from RocketApp's editor content router.
 */
interface ProjectPageProps {
	/** Document URI / file path. */
	uri: string;
	/** Parsed PipelineConfig object. */
	pipeline: PipelineConfig;
	/** Whether the document has unsaved changes. */
	isDirty: boolean;
	/** Whether the document has never been saved to disk. */
	isNew: boolean;
	/** Whether the pipeline should be displayed in read-only mode (e.g. status views for unknown tasks). */
	isReadonly?: boolean;
	/**
	 * Per-editor saved view state (active tab, viewport, flow mode). Typed
	 * `unknown` because it is an untyped persisted blob from the Documents
	 * store; it was originally written from a ProjectView `ViewState`, so it
	 * is narrowed back to that shape where it is handed to the editor.
	 */
	initialViewState?: unknown;
	/** Called when the pipeline editor modifies the content. */
	onContentChanged: (updatedPipeline: any) => void;
	/** Called when view state changes (tab switch, viewport pan/zoom). */
	onViewStateChange?: (viewState: Record<string, unknown>) => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Pipeline editor view — the cloud host's seam around the shared editor.
 *
 * @param props - Project page configuration.
 */
const PipelineProvider: React.FC<ProjectPageProps> = ({ uri, pipeline, isDirty, isNew, isReadonly = false, initialViewState, onContentChanged, onViewStateChange: onViewStateChangeProp }) => {
	const { client, isConnected } = useShellConnection();
	const { settings } = useWorkspace();

	// --- Unified settings (effective values incl. manifest defaults) ----------

	// Workspace-relative directory preselected when saving an untitled pipeline;
	// SaveFileDialog renders it even before it exists and mkdirs it on confirm
	const settingDefaultDir = String(settings['rocketride.pipeBuilder.defaultPipelinePath'] ?? '').replace(/^\/+|\/+$/g, '') || 'pipelines';
	// The workspace folder the New Pipeline form scaffolds in: the same setting,
	// read as VS Code reads it (the Pipelines pane's new entries go there too)
	const newPipelineDir = defaultPipelineDir(settings['rocketride.pipeBuilder.defaultPipelinePath']);

	// The Save As dialog: closed, a plain Save As, or a Play's "Save and run"
	const [saveDialogOpen, setSaveDialogOpen] = useState<false | 'save' | 'saveAndRun'>(false);
	// The run a "Save and run" waits to start once the pipeline is saved where the person chose
	const deferredRunRef = useRef<{ action: string; source?: string } | null>(null);
	// The answer owed to a run that waits on the "Save and run" dialog: whether it started (runAction's promise)
	const runSettleRef = useRef<((started: boolean) => void) | null>(null);
	// The answer owed to a Play the server refused for its connections: held while the
	// "Connections required" dialog is up, then whether the run its fix started did start
	// (false for Cancel). The canvas's Open in Playground waits on it, so a fixed Play still
	// opens the place to ask.
	const refusalSettleRef = useRef<((started: boolean) => void) | null>(null);
	const [pipelineError, setPipelineError] = useState<string | null>(null);
	// True when pipelineError is a save refused because the file changed outside this editor.
	const [staleSave, setStaleSave] = useState(false);
	// A Play the server refused because nodes cannot run on the connection
	// they name: its "Connections required" dialog, or the connection pane a
	// line opened over the canvas (shared playRefused.ts). The ref is the current
	// value a step reads, so a step never acts on a stale render's copy.
	const [refusedPlay, setRefusedPlay] = useState<IRefusedPlay | null>(null);
	const refusedPlayRef = useRef<IRefusedPlay | null>(null);
	// Run in the dialog goes through the run choreography, defined further down
	const runActionRef = useRef<(action: 'run', source?: string) => Promise<boolean>>(async () => false);

	/** Answers the run waiting on a prompt, once: true when it started, false when it did not. */
	const settleRun = useCallback((started: boolean) => {
		const settle = runSettleRef.current;
		runSettleRef.current = null;
		settle?.(started);
	}, []);

	/** Answers the refused Play, once: true when the run its fix started did start, false when none did. */
	const settleRefusal = useCallback((started: boolean) => {
		const settle = refusalSettleRef.current;
		refusalSettleRef.current = null;
		settle?.(started);
	}, []);

	// A run still waiting on a prompt or a refusal's dialog when the editor closes never started
	useEffect(
		() => () => {
			settleRun(false);
			settleRefusal(false);
		},
		[settleRun, settleRefusal]
	);

	const projectId = pipeline?.project_id ?? '';
	const filename = uri;

	// The pipeline's display name: its own `name`, as an app's manifest names
	// the app; the file name only while the pipeline has none. Every title
	// this editor gives (its tab, its headers, a run, a tool tab) is this one
	const pipeName = (typeof pipeline?.name === 'string' && pipeline.name.trim()) || projectDisplayName(filename);

	// The tab follows the name, a Package-page rename included
	const ownName = typeof pipeline?.name === 'string' ? pipeline.name : '';
	useEffect(() => {
		// A LATE verb of the shell's Documents: a host whose shell predates
		// it has none, and the tab then keeps the file name
		getDocs()?.setLabel?.(uri, ownName);
	}, [uri, ownName]);

	// Project-store VFS for the stock SaveFileDialog — the dialog loads its own
	// folder tree and drives its own overwrite confirm through this adapter.
	const projectVfs = useMemo(() => createProjectVfs(client), [client]);

	// --- The canvas document: the loaded version and the overlay -------------

	const viewPath = pipelineViewPath(uri);
	// Only a saved, editable file has a version to check and changes the agent could hit.
	const tracked = !isReadonly && !isNew;
	// The latest pipeline, and this canvas's save (set below), for the document's registration.
	const pipelineRef = useRef(pipeline);
	pipelineRef.current = pipeline;
	const saveRef = useRef<() => Promise<void>>(async () => undefined);
	const canvasSave = useCallback(() => saveRef.current(), []);
	// Shared with every split of this document.
	const doc = useCanvasDocument(getWorkspaceVfs(), getDocs() as CanvasDocs, viewPath, uri, projectVfs, canvasSave, tracked);

	// --- Viewport restore on view activation ----------------------------------

	useEffect(() => {
		const unsub = ConnectionManager.getInstance().on('shell:viewActivated', () => {
			window.dispatchEvent(new CustomEvent('canvas:restoreViewport'));
		});
		return unsub;
	}, []);

	// --- Save logic -----------------------------------------------------------

	/**
	 * The content a save writes: the pipeline as it stands, with the default
	 * store block stamped when the file has none (plan §9: every saved pipe
	 * is listable, as every scaffolded one is). The same object comes back
	 * when nothing is stamped, so callers can tell the two apart by identity.
	 * The one helper both the save and the save-as call.
	 *
	 * @param project - The pipeline configuration about to be saved.
	 * @returns The configuration to write.
	 */
	const stampStoreBlock = useCallback((project: PipelineConfig): PipelineConfig => (project.store ? project : { ...project, store: defaultStoreBlock() }), []);

	/**
	 * Writes the starter README beside a pipe a save just stamped: the block
	 * it was given names `./README.md`, and the file it names exists from the
	 * start (a README already in the folder is left as it is). A failure is
	 * told, never thrown: the pipeline itself is saved.
	 *
	 * @param pipePath - The saved pipe's document URI (its path relative to the pipelines mount).
	 * @param config - The pipeline as saved; its name titles the README.
	 */
	const writeStarterReadme = useCallback(async (pipePath: string, config: PipelineConfig): Promise<void> => {
		try {
			await ensurePipeReadme(pipelineViewPath(pipePath), String(config.name || pipeStemOf(pipePath) || 'Pipeline'));
		} catch (err) {
			setPipelineError(`The pipeline is saved, but its starter README could not be written: ${err instanceof Error ? err.message : String(err)}`);
		}
	}, []);

	/**
	 * Saves the pipeline to disk and marks the document clean.
	 *
	 * @param saveFilename - The file path to save to.
	 * @param project      - The pipeline configuration to save.
	 * @param opts         - When `rethrow` is set, a save failure re-throws
	 *   after surfacing the error (the save-and-publish path awaits the save,
	 *   so a swallowed failure would publish an unsaved pipeline). A save the
	 *   user dropped meanwhile shows nothing (with `rethrow` it rejects with
	 *   SaveDroppedError). `overwrite` saves over a newer pipeline (the stale
	 *   dialog's Overwrite).
	 */
	const performSave = useCallback(
		async (saveFilename: string, project: PipelineConfig, opts?: { rethrow?: boolean; overwrite?: boolean }) => {
			if (!client || !isConnected) {
				// step: a caller that waits on the save (the close dialog's Save) must not take this for one that landed
				if (opts?.rethrow) throw new Error('Not connected');
				return;
			}
			try {
				// A save stamps the store block when the file has none. The
				// stamped content goes into the document BEFORE the first await,
				// so the document and the file carry one value, and an edit made
				// while the write is in flight is never replaced by this older
				// snapshot.
				const stamped = stampStoreBlock(project);
				if (stamped !== project) onContentChanged(stamped);
				await doc.save(stamped, { overwrite: opts?.overwrite, filename: saveFilename });
				setStaleSave(false);
				window.dispatchEvent(new CustomEvent('project:saved', { detail: { projectId } }));
				// The block this save stamped names a README: it exists from the start
				if (stamped !== project) await writeStarterReadme(saveFilename, stamped);
			} catch (err) {
				// step: the user dropped this pipeline while the save waited: nothing to show, but it did not land
				if (err instanceof SaveDroppedError) {
					if (opts?.rethrow) throw err;
					return;
				}
				console.log('[PipelineProvider] Save failed:', err);
				// Surface the failure — a silent catch leaves the user believing
				// the document was saved.
				const stale = err instanceof StaleWriteError;
				const restored = err instanceof StaleVersionError && err.expected === RESTORED;
				setStaleSave(stale);
				setPipelineError(restored ? 'These unsaved changes were restored from before the page reloaded, so the stored pipeline may have changed since. Reload it to see the stored pipeline, or overwrite it with your version.' : stale ? 'This pipeline changed outside this editor since it was loaded. Reload it to see the change, or overwrite it with your version.' : `Save failed: ${err instanceof Error ? err.message : String(err)}`);
				if (opts?.rethrow) throw err;
			}
		},
		[client, isConnected, projectId, doc, onContentChanged, stampStoreBlock, writeStarterReadme]
	);

	/** The stale dialog's Reload (see CanvasDocument.reloadStored); true when the stored pipeline was loaded. */
	const reloadStored = useCallback(async (): Promise<boolean> => {
		const reloaded = await doc.reloadStored();
		if (reloaded) setStaleSave(false);
		return reloaded;
	}, [doc]);

	// The document saves through the newest canvas, which shows a failure.
	saveRef.current = () => performSave(filename, pipelineRef.current, { rethrow: true });

	// --- A Play refused for its nodes' connections -----------------------------

	/**
	 * Applies one step of the refused Play: the dialog or the pane, the name a
	 * saved pane writes into its node, and the run Run (or a pane's fix) starts.
	 * Once the dialog is done, the refused Play is answered: by whether that run
	 * started, or false when none was started.
	 */
	const applyRefusal = useCallback(
		(event: RefusedPlayEvent) => {
			const held = refusedPlayRef.current;
			const step = refusedPlayStep(held, event);
			refusedPlayRef.current = step.state;
			setRefusedPlay(step.state);
			if (step.write) onContentChanged(withNodeConnection(pipelineRef.current, step.write.nodeId, step.write.name));
			if (!held || step.state) return;
			// step: the dialog is done; the refused Play's answer is the run it starts, if any
			const settle = refusalSettleRef.current;
			refusalSettleRef.current = null;
			if (step.run) void runActionRef.current('run', step.run.source).then((started) => settle?.(started));
			else settle?.(false);
		},
		[onContentChanged]
	);

	// The view hears each dirty flip: the agent reads the overlay.
	useEffect(() => {
		if (tracked) getWorkspaceVfs().notify();
	}, [isDirty, tracked]);

	// --- Pipeline run/stop/restart -------------------------------------------

	/**
	 * Executes a pipeline action (run, stop, restart) via the RocketRide client.
	 * Resolves whether the action went through: for a run, that it started
	 * (the client's `use` answered); false when it was refused before or by
	 * the server.
	 */
	const executePipelineAction = useCallback(
		(action: string, source?: string, project?: PipelineConfig): Promise<boolean> => {
			// `project` is the SAVED snapshot when a save-as ran first (its id is
			// the new file's name); otherwise the document as it stands.
			const target = project ?? pipeline;
			if (!client || !isConnected || !target) return Promise.resolve(false);
			const pid = target.project_id;
			if (!source || !pid) return Promise.resolve(false);

			/** A refused action: the error dialog says why, and it did not go through. */
			const refused = (err: unknown): boolean => {
				setPipelineError(err instanceof Error ? err.message : String(err));
				return false;
			};

			/** A refused Play: the "Connections required" dialog when nodes
			 *  cannot run on the connection they name, answered once the dialog
			 *  is done (applyRefusal); else the error dialog, and it did not start. */
			const refusedRun = (err: unknown): boolean | Promise<boolean> => {
				// Step 1: nodes that cannot run on their connection, told apart by its code
				if (isAuthRequiredRefusal(err)) {
					// An earlier refused Play still held never started
					settleRefusal(false);
					return new Promise<boolean>((resolve) => {
						refusalSettleRef.current = resolve;
						applyRefusal({ kind: 'refused', refusal: err, source });
					});
				}
				// Step 2: any other refusal is the error dialog
				return refused(err);
			};

			if (action === 'run') {
				// Trace level, ttl, task arguments and debug output come from the effective pipeline-builder
				// settings, as every Play in the builder reads them (playOptions).
				// The developer's own pipeline, run as VS Code runs it: through
				// the shared client, which stamps no appId, so the server names
				// it with the account's developer id (acme.<pipe>.<source>), not
				// the Builder's (an app's client would stamp rocketride.pipeBuilder).
				// An organization with no developer id has no name to run under:
				// Play starts nothing there and the error dialog says where the
				// id is registered (play). Play asks for an isolated run, so the
				// task arguments apply on an engine of the developer's own
				const shared = getClient();
				const account = developerStateOf((shared ?? client).getAccountInfo());
				return play({
					appClient: client,
					sharedClient: shared,
					developerId: account.developerId,
					start: (runner) =>
						runner.use({
							pipeline: target,
							source,
							name: pipeName,
							...playOptions(settings),
						}),
				}).then(() => true, refusedRun);
			} else if (action === 'stop') {
				return client
					.getTaskToken({ projectId: pid, source })
					.then((token: string | undefined) => (token ? client.terminate(token) : undefined))
					.then(() => true, refused);
			} else if (action === 'restart') {
				// The one restart call every host makes: with no running control
				// there is nothing to restart, and nothing is sent (as stop does)
				return restartSource(client, pid, source, target as unknown as Record<string, unknown>).then(() => true, refused);
			}
			return Promise.resolve(false);
		},
		[client, isConnected, pipeline, filename, pipeName, settings, applyRefusal, settleRefusal]
	);

	/** Initiates save — the save dialog for new documents, else direct. */
	const handleSave = useCallback(() => {
		if (!pipeline) return;
		if (isNew) {
			// step: a pipeline with no id yet shows the New Pipeline form, whose Create makes it; a Save As
			// would write it without a project_id, which nothing repairs and no run accepts
			if (typeof pipeline.project_id !== 'string' || pipeline.project_id === '') return;
			setSaveDialogOpen('save');
			return;
		}
		performSave(filename, pipeline);
	}, [isNew, filename, pipeline, performSave]);

	// An untitled pipeline puts no editor on the view (tracked is false), so
	// Ctrl+S reaches its Save As through this registration instead; a split's
	// canvas behind another tab says it is not shown, so the one on screen opens
	const handleSaveRef = useRef(handleSave);
	handleSaveRef.current = handleSave;
	const containerRef = useRef<HTMLDivElement | null>(null);
	useEffect(
		() => (isNew && !isReadonly ? registerUntitledSave(uri, () => handleSaveRef.current(), () => (containerRef.current?.getClientRects().length ?? 0) > 0) : undefined),
		[isNew, isReadonly, uri]
	);

	/** Exports the current pipeline as a downloaded .pipe file (SaaS-only). */
	const handleExport = useCallback(() => {
		if (!pipeline) return;
		const name = filename.split('/').pop() ?? 'pipeline.pipe';
		downloadJson(name, pipeline);
	}, [filename, pipeline]);

	/** Handles save-dialog confirmation with a new file path. */
	const handleSaveDialogConfirm = useCallback(
		async (dialogPath: string) => {
			if (!pipeline || !client || !isConnected) return;
			setSaveDialogOpen(false);

			// The pipe lands at the typed path (plan §9: no folder rule; the
			// dialog ran its own overwrite confirm). The name is the FILE's; the
			// pipeline's id lives inside the file and is not derived from it (the
			// author picks it on PACKAGE › Identity).
			const fileRelPath = pipeStemOf(dialogPath) ? dialogPath : `${dialogPath}.pipe`;
			// A save-as is a save: the same stamping as performSave. The new
			// file is re-opened from disk below, so the document carries it.
			const saved = stampStoreBlock(pipeline);
			try {
				await projectVfs.write(fileRelPath, saved);
			} catch (err) {
				console.log('[PipelineProvider] Save-as failed:', err);
				setPipelineError(`Save failed: ${err instanceof Error ? err.message : String(err)}`);
				// Drop the run intent — a later unrelated save-as must not run it.
				deferredRunRef.current = null;
				settleRun(false);
				return;
			}
			// The block this save stamped names a README: it exists from the start
			if (saved !== pipeline) await writeStarterReadme(fileRelPath, saved);

			// Close old tab and open the new file so the tab name updates
			const docs = getDocs();
			if (docs) {
				const st = docs.getState();
				const editorIds = Object.entries(st.editors)
					.filter(([, ed]) => ed.documentUri === uri)
					.map(([id]) => id);
				for (const eid of editorIds) docs.closeEditor(eid);
				await docs.openDocument(fileRelPath);
			}

			window.dispatchEvent(new CustomEvent('project:saved', { detail: { projectId } }));

			// If there was a deferred run (save-and-run flow), execute it now
			const deferredRun = deferredRunRef.current;
			deferredRunRef.current = null;
			if (deferredRun) {
				// Run what was SAVED, not a later edit of the closed document.
				void executePipelineAction(deferredRun.action, deferredRun.source, saved).then(settleRun);
			}
		},
		[pipeline, client, isConnected, uri, projectId, executePipelineAction, projectVfs, stampStoreBlock, writeStarterReadme, settleRun]
	);

	/**
	 * Pipeline action, saving first for a run (playSaveOf): unsaved changes
	 * are saved and run, asking nothing; a pipeline never saved opens "Save
	 * and run", whose confirm saves where the person chose and runs. Resolves
	 * whether it went through; a run that waits on that dialog answers once
	 * it settles (runSettleRef).
	 */
	const runAction = useCallback(
		(action: 'run' | 'stop' | 'restart', source?: string): Promise<boolean> => {
			if (action !== 'run') return executePipelineAction(action, source);
			const first = playSaveOf(isDirty, isNew);
			if (first === 'run') return executePipelineAction(action, source);
			// An earlier run still waiting on "Save and run" never started
			settleRun(false);
			if (!pipeline || !client || !isConnected) return Promise.resolve(false);
			if (first === 'save') {
				// step: performSave shows its own failure; the run only follows a save that landed, so a save the
				// user dropped meanwhile (it rejects with SaveDroppedError) runs nothing
				return performSave(filename, pipeline, { rethrow: true }).then(
					() => executePipelineAction(action, source),
					() => false
				);
			}
			// step: a pipeline with no id yet is the New Pipeline form's to create; nothing runs it
			if (typeof pipeline.project_id !== 'string' || pipeline.project_id === '') return Promise.resolve(false);
			return new Promise<boolean>((resolve) => {
				runSettleRef.current = resolve;
				// exactOptionalPropertyTypes: omit `source` entirely when absent.
				deferredRunRef.current = source !== undefined ? { action, source } : { action };
				setSaveDialogOpen('saveAndRun');
			});
		},
		[isDirty, isNew, pipeline, client, isConnected, filename, performSave, executePipelineAction, settleRun]
	);
	runActionRef.current = runAction;

	// --- Publish (client.deploy.add of the saved snapshot) --------------------

	const handlePublish = useCallback(
		async (comment: string, deployTo?: string): Promise<void> => {
			if (!client || !pipeline) throw new Error('Not connected');
			// A pipeline publishes PER PIPE, BY REFERENCE (plan §9): the pipe
			// file, the readme and icon its `store` block declares and every file
			// the readme references, packed from the store as COMMITTED: in
			// manual commit mode a save only stages, so the packer refuses a
			// pipe whose files carry uncommitted changes (the app packer's
			// commit-first gate) rather than deploying the committed text
			// behind a staged save. A packer error IS the publish failure.
			const packed = await packPipe(client, viewPath);
			await client.deploy.add({
				pipeline: packed.pipeline as unknown as PipelineConfig & { name: string },
				data: packed.data,
				...(comment ? { comment } : {}),
				...(deployTo ? { deployTo } : {}),
			});
		},
		[client, pipeline, viewPath]
	);

	// --- The host seam ---------------------------------------------------------

	/** Docs links open in the browser (one scheme allowlist with host.openExternal);
	 *  a node's front end never goes through here — that is `openTool`. */
	const handleOpenLink = useCallback((url: string) => {
		try {
			window.open(assertExternalUrl(url), '_blank', 'noopener');
		} catch (e) {
			console.log('[PipelineProvider] openLink refused', url, e);
		}
	}, []);

	/** The node's front end (plan 3.6): the app's tool document bound to the
	 *  running control's address and the node, `tool:<appId>/<address>/<nodeId>`.
	 *  It opens beside the canvas (W1): the first open splits the canvas's
	 *  group to the right, later ones reuse that group while it exists. An
	 *  already-open document is focused where it is, under the pipeline's
	 *  name as it is now (it may have been renamed since the tab opened). */
	const handleOpenTool = useCallback(
		(appId: string, address: string, nodeId: string) => {
			const docs = getDocs();
			if (!docs) return;
			const toolUri = toolDocUri(appId, openToolDocKey(address, nodeId));
			openToolDocument(docs, toolUri, openToolTitle(address, nodeId, pipeName), () => besideCanvasGroup(docs, uri));
		},
		[uri, pipeName]
	);

	// The editor's headers (the Package page's title among them) name the pipeline
	const documentTitle = pipeName;

	/** The endpoint modal's Create API key: the shared minter on this
	 *  connection's own client (task.data, the one address, the home team). */
	const handleCreateEndpointKey = useCallback(
		(address: string) => {
			if (!client || !isConnected) return Promise.reject(new Error('Not connected to server'));
			return mintEndpointKey(client, address);
		},
		[client, isConnected]
	);

	// ── New Pipeline form (plan §2.1, §9) ─────────────────────────────────────
	/** Names already taken in the new-pipeline folder: its folders and pipe stems. */
	const handleNewPipelineIdentity = useCallback(async (): Promise<NewPipelineIdentity> => {
		if (!client || !isConnected) return { developerId: '', workspaceOpen: false, existingNames: [] };
		const developerId = client.getAccountInfo()?.organization?.developerId ?? '';
		const entries = await getWorkspaceVfs().list(newPipelineDir).catch(() => []);
		const existingNames = entries.map((e) => (e.type === 'dir' ? e.name : (pipeStemOf(e.name) ?? e.name)));
		return { developerId, workspaceOpen: true, existingNames };
	}, [client, isConnected, newPipelineDir]);
	/** Scaffolds `<dir>/<name>/` (the pipe with its store block, README.md,
	 *  assets/) with the name as the id, retires this untitled document and
	 *  opens the pipe. */
	const handleCreatePipeline = useCallback(
		async (name: string, displayName: string, project: unknown): Promise<void> => {
			if (!client || !isConnected) throw new Error('Not connected to server');
			// The name is the id AND two path segments: the grammar is enforced
			// here, not only in the form.
			if (!isShortId(name)) throw new Error('A pipeline id is one dot-free segment: letters, digits, _ and - only.');
			// The defaultPipelinePath folder, a workspace path (pipelines/ unless set)
			const dir = newPipelineDir;
			const folder = `${dir}/${name}`;
			// Step 1: reserve the name for the whole create — the store has no
			// exclusive create, so the reservation is what keeps two overlapping
			// creates of one name from writing over each other
			const reservation = folder.toLowerCase();
			if (creatingFolders.has(reservation)) throw new Error(`"${folder}" is being created. Choose another name.`);
			creatingFolders.add(reservation);
			try {
				const taken = await getWorkspaceVfs().list(dir).catch(() => []);
				if (taken.some((e) => e.name.toLowerCase() === name.toLowerCase())) throw new Error(`"${folder}" already exists. Choose another name.`);
				// Step 2: the untitled document's content rides along (its
				// components stay) on top of the scaffold's identity and store block
				const scaffolded = await scaffoldPipe(dir, name, displayName, project);
				const docs = getDocs();
				docs?.discardDocument(uri);
				// The pipe's one document URI, as the Files explorer opens it
				await docs?.openDocument(pipelineDocUri(scaffolded.pipePath));
				window.dispatchEvent(new CustomEvent('project:saved', { detail: { projectId: name } }));
			} finally {
				creatingFolders.delete(reservation);
			}
		},
		[client, isConnected, newPipelineDir, uri]
	);
	const handleCancelNew = useCallback(() => {
		getDocs()?.discardDocument(uri);
	}, [uri]);

	/** PACKAGE › Assets: the files beside this document's .pipe (wherever the
	 *  pipe is in the workspace), through the staged view (text) and the
	 *  store's byte escape hatch (images). A path is served only when it stays
	 *  inside the pipe's folder after normalisation (besidePath) and the
	 *  document has a file at all: reads resolve null otherwise (and for a
	 *  missing file or a directory); writes and opens reject. Any other
	 *  failure rejects. Paths are workspace paths. */
	const besideDoc = useCallback(
		(relPath: string): string | null => {
			if (isNew) return null;
			const rel = besidePath(relPath);
			if (!rel) return null;
			return `${viewPath.slice(0, viewPath.lastIndexOf('/'))}/${rel}`;
		},
		[viewPath, isNew]
	);
	const handleReadFile = useCallback(
		async (relPath: string): Promise<string | null> => {
			const path = besideDoc(relPath);
			if (!path) return null;
			const view = getWorkspaceVfs();
			if ((await view.stat(path)) !== 'file') return null;
			return String(await view.read(path));
		},
		[besideDoc]
	);
	const handleReadImageDataUri = useCallback(
		async (relPath: string): Promise<string | null> => {
			const path = besideDoc(relPath);
			if (!path || !isImageName(path)) return null;
			const bytes = await readWorkspaceBytes(path, MAX_README_IMAGE_BYTES);
			return bytes ? imageDataUri(path, bytes) : null;
		},
		[besideDoc]
	);
	const handleWriteFile = useCallback(
		async (relPath: string, data: Uint8Array | string): Promise<void> => {
			const path = besideDoc(relPath);
			if (!path) throw new Error(`Cannot write ${relPath}: the path must stay inside the pipeline's folder.`);
			await ensureWorkspaceParents(path);
			if (typeof data === 'string') await getWorkspaceVfs().write(path, data);
			else await writeWorkspaceBytes(path, data);
		},
		[besideDoc]
	);
	const handleOpenFile = useCallback(
		async (relPath: string): Promise<void> => {
			const path = besideDoc(relPath);
			if (!path) throw new Error(`Cannot open ${relPath}: the path must stay inside the pipeline's folder.`);
			if (!(await openWorkspaceFile(path))) throw new Error(`No editor opens ${relPath} in this workspace.`);
		},
		[besideDoc]
	);

	const editorHost = useMemo<IPipelineEditorHost>(
		() => ({
			documentTitle,
			isDirty,
			isNew,
			isReadonly,
			...(initialViewState ? { initialViewState: initialViewState as ViewState } : {}),
			onViewStateChange: (viewState: ViewState) => onViewStateChangeProp?.({ ...viewState }),
			onContentChanged,
			save: handleSave,
			// Cancel on the PACKAGE page: the document reloads the saved file
			// and is clean again, and saves still waiting their turn are dropped.
			// A document never saved has no file to go back to.
			...(isNew ? {} : { revert: async () => void (await doc.reloadStored(false)) }),
			// The publish flow awaits the save; a failed or dropped save MUST abort it.
			saveDocument: () => performSave(filename, pipeline, { rethrow: true }),
			publish: handlePublish,
			runAction,
			openLink: handleOpenLink,
			openTool: handleOpenTool,
			createEndpointKey: handleCreateEndpointKey,
			// The New Pipeline form: an untitled document with no id yet.
			newPipelineIdentity: handleNewPipelineIdentity,
			createPipeline: handleCreatePipeline,
			cancelNew: handleCancelNew,
			readFile: handleReadFile,
			readImageDataUri: handleReadImageDataUri,
			writeFile: handleWriteFile,
			pickFile: pickLocalFile,
			openFile: handleOpenFile,
			exportDocument: handleExport,
		}),
		[documentTitle, isDirty, isNew, isReadonly, doc, initialViewState, onViewStateChangeProp, onContentChanged, handleSave, performSave, filename, pipeline, handlePublish, runAction, handleOpenLink, handleOpenTool, handleCreateEndpointKey, handleNewPipelineIdentity, handleCreatePipeline, handleCancelNew, handleReadFile, handleReadImageDataUri, handleWriteFile, handleOpenFile, handleExport]
	);

	// --- Render --------------------------------------------------------------

	return (
		<div ref={containerRef} style={styles.container}>
			<PipelineEditor project={pipeline} host={editorHost} />
			{/* Preselect the document's own folder/name (an untitled doc has no
			    folder, so it opens at the workspace's default pipeline directory
			    with its "Untitled-N" placeholder). */}
			{saveDialogOpen && <SaveFileDialog title={saveDialogOpen === 'saveAndRun' ? 'Save and run' : 'Save Pipeline As'} vfs={projectVfs} fileTypes={[{ label: 'RocketRide Pipeline', extension: '.pipe' }]} defaultDir={filename.includes('/') ? filename.slice(0, filename.lastIndexOf('/')) : settingDefaultDir} initialName={projectDisplayName(filename)} onConfirm={handleSaveDialogConfirm} onCancel={() => { deferredRunRef.current = null; setSaveDialogOpen(false); settleRun(false); }} />}
			{/* A Play refused because nodes cannot run on the connection they
			    name: each node and why, with the one button that opens the
			    connection pane over the canvas in the dialog's place, a pick of
			    another connection, and Run once none is left. */}
			{refusedPlay && (
				<PaneOverDialog pane={refusedPlay.pane?.request ?? null} onPaneClosed={() => applyRefusal({ kind: 'paneClosed' })} onPaneSaved={(connection) => applyRefusal({ kind: 'paneSaved', connection })}>
					<AuthRequiredDialog
						refusal={refusedPlay.refusal}
						pipelineName={pipeName}
						pipeline={pipeline}
						services={ConnectionManager.getInstance().getCachedServices()?.services as Record<string, unknown> | undefined}
						onOpenPane={(request, nodeId) => applyRefusal({ kind: 'openPane', request, nodeId })}
						onChoose={(nodeId, name) => applyRefusal({ kind: 'choose', nodeId, name })}
						onRun={() => applyRefusal({ kind: 'run' })}
						onClear={() => applyRefusal({ kind: 'clear' })}
						onClose={() => applyRefusal({ kind: 'close' })}
					/>
				</PaneOverDialog>
			)}
			{pipelineError && !staleSave && <ConfirmDialog title="Pipeline Error" message={pipelineError} confirmLabel="OK" onConfirm={() => setPipelineError(null)} onCancel={() => setPipelineError(null)} />}
			{pipelineError && staleSave && (
				<ConfirmDialog
					title="Pipeline changed"
					message={pipelineError}
					confirmLabel="Reload"
					secondaryLabel="Overwrite"
					cancelLabel="Cancel"
					onConfirm={() => {
						setPipelineError(null);
						// step: a reload that fails keeps the dialog, so Overwrite stays the only way past the change
						void reloadStored().then((reloaded) => {
							if (!reloaded) setPipelineError('This pipeline could not be loaded again: the stored file is gone, is not valid JSON, or could not be read. Overwrite saves your version over it.');
						});
					}}
					onSecondary={() => {
						setPipelineError(null);
						void performSave(filename, pipeline, { overwrite: true });
					}}
					onCancel={() => setPipelineError(null)}
				/>
			)}
		</div>
	);
};

export default PipelineProvider;
