// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * PipelineProvider — the .pipe custom editor (canvas, file I/O, run/stop,
 * publish) plus the readonly live-task viewer (task: docs).
 *
 * The editor webview is a BUS REALM: boot state rides host.pipeline.load,
 * per-document state rides the pipeline:doc:<doc> topics, engine access is
 * request('client.*'). NOTHING rides postMessage any more: publish is an
 * op, the subscribe overlay is a per-doc signal, and subscription state is
 * derived realm-side from the mirrored account.
 *
 * NOTE: the viewType stays 'rocketride.page.project' on purpose — it is
 * VS Code's tab-restore identity; renaming it orphans every user's open
 * .pipe tabs (decision: keep, 2026-10-18).
 */

import * as vscode from 'vscode';
import * as path from 'path';
import { GenericEvent, ConnectionState, ConnectionStatus, PIPE_BUILDER_APP_ID } from '../shared/types';
import { PIPELINE_PARTITION } from 'shared/tools/pipelines/types';
import { resolveDefaultPipelineDir } from '../shared/util/pipelineSave';
import { SHORT_ID_PATTERN } from '../shared/util/pipeFileDecision';
import type { TaskStatus } from 'shared/tools/pipelines/types';
import { ConnectionManager } from '../connection/connection';
import { CloudAuthProvider } from '../auth/CloudAuthProvider';
import { ConfigManager } from '../config';
import { PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import type { PipelineConfig } from 'rocketride';
import { besidePath } from 'shared/components/assets/assetsModel';
import { appIconDataUri, MAX_README_IMAGE_BYTES } from 'shared/tools/appdev';
import { hostWorkspaceFs } from './toolhost/hostWorkspaceFs';
import { packPipe, scaffoldPipe } from 'rocketride/app-pack';
import { getLogger } from '../shared/util/output';
// Deep import on purpose — see SidebarProvider: the barrel drags view types
// into the extension-host compile; parse.ts is pure.
import { parsePipelineContent } from 'shared/tools/pipelines/utils/parse';
import { mintEndpointKey } from 'shared/tools/pipelines/components/pipeline-actions/endpointKey';
import { openToolDocKey, openToolTitle, pipelineNameOfText } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import { controlIdOfRun } from 'shared/tools/pipelines/sidebar/taskFold';
import type { TaskRunRef } from 'shared/tools/pipelines/sidebar/types';
import { isSubscribed } from '../shared/util/subscriptionGate';
import { isDeployRunBody } from 'shared/tools/pipelines/runKind';
import { handleMissingEnvVars } from '../shared/util/envVarCheck';
import { offerRestartOnEnvChanged } from '../shared/util/envChangedRestart';
import { offerConnectionsOnAuthRequired } from '../shared/util/authRequiredOffer';
import { NOTHING_TO_RESTART, restartSource } from 'shared/tools/pipelines/envChanged';
import type { IRestartClient } from 'shared/tools/pipelines/envChanged';
import { isCloudConnectionConfigured as hasCloudConnectionConfigured } from '../shared/util/connectionModeAuth';
import { savePipelineDocument } from '../shared/util/pipelineSave';
import { openExternalLink } from './pipeline/externalLink';
import type { BusHost } from './toolhost/busHost';
import { renderWebviewHtml } from './toolhost/frameworkProvider';
// Deep import on purpose — ext-host-safe .ts leaf (see busHost.ts).
import { registerOpHandlers } from 'shell/src/ops/busOps';
import type { OpImplTable } from 'shell/src/ops/busOps';
import { publishOutcomeOf, type PipelineHostOpMap, type PipelineLoadPayload } from 'shared/ops/pipelineOps';

// =============================================================================
// CONSTANTS
// =============================================================================

// Per-document VIEW STATE (which page, flow view, viewport, toolbar
// position, navigation mode, canvas layout) lives in the pipeline tool's
// partition in the WORKSPACE file, keyed by document URI — so it roams with
// the workspace like every other piece of persisted state, instead of
// sitting in a VS Code Memento. It is NOT prefs: moving the toolbar in one
// pipeline must not move it in all of them.
// workspaceState key prefix for the auto-backup of an untitled pipeline's
// content. VS Code does not hot-exit-back-up a custom-editor untitled document,
// so we persist it ourselves (keyed by the untitled URI) and restore it when
// the editor re-resolves empty after a restart. Cleared when the editor closes.
const UNTITLED_BACKUP_PREFIX = 'rocketride.untitledBackup:';

/**
 * A restored untitled backup with the format marker: a backup saved before
 * new pipelines carried one gains `schema`, every other member as it was.
 * Text that is not a JSON object, or that already names a `schema`, is
 * returned as it is.
 *
 * @param text - The backup's text.
 * @returns The text to seed the document with.
 */
function withFormatMarker(text: string): string {
	let parsed: unknown;
	try {
		parsed = JSON.parse(text);
	} catch {
		return text;
	}
	if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed) || 'schema' in parsed) return text;
	return JSON.stringify({ ...(parsed as Record<string, unknown>), schema: PIPELINE_FORMAT_SCHEMA }, null, 2);
}

/**
 * Parses a readonly live-task doc (`task:<projectId>.<sourceId>`, with or
 * without the `#<controlId>` of the one run it shows), else null.
 *
 * Splits on the LAST dot: the source is one dot-free component id, so the
 * segment after the last dot is exactly the source and everything before it
 * is the project id, whatever that id looks like.
 */
function parseTaskDoc(doc: string): { projectId: string; sourceId: string } | null {
	if (!doc.startsWith('task:')) return null;
	// A viewer opened on one control carries `#<controlId>` after its task (see openTaskStatus)
	const rest = doc.slice('task:'.length).split('#')[0];
	const dot = rest.lastIndexOf('.');
	if (dot <= 0 || dot === rest.length - 1) return null;
	return { projectId: rest.slice(0, dot), sourceId: rest.slice(dot + 1) };
}

/**
 * The URI of a file beside a pipeline document, or null when the document
 * is untitled (no folder yet) or the path leaves the folder (besidePath's
 * ruling) — the one containment check PACKAGE › Assets' ops share.
 *
 * @param document - The open pipeline document.
 * @param relPath - The requested path, relative to the document's folder.
 * @returns The target URI, or null to refuse.
 */
function besideDocument(document: vscode.TextDocument, relPath: string): vscode.Uri | null {
	if (document.isUntitled) return null;
	const rel = besidePath(relPath);
	return rel ? vscode.Uri.joinPath(document.uri, '..', ...rel.split('/')) : null;
}

/**
 * The bytes of a file beside a document: null when it does not exist or is
 * not a plain file; any other failure rejects.
 *
 * @param target - The file URI.
 * @returns The bytes, or null.
 */
async function readBesideFile(target: vscode.Uri): Promise<Uint8Array | null> {
	try {
		const stat = await vscode.workspace.fs.stat(target);
		if ((stat.type & vscode.FileType.File) === 0) return null;
		return await vscode.workspace.fs.readFile(target);
	} catch (err) {
		if (err instanceof vscode.FileSystemError && err.code === 'FileNotFound') return null;
		throw err;
	}
}

// =============================================================================
// TYPES
// =============================================================================

interface EditorState {
	document: vscode.TextDocument;
	webviewPanel: vscode.WebviewPanel;
	projectId?: string;
	isDisposed: boolean;
	isReady: boolean;
	cachedStatuses: Record<string, TaskStatus>;
	/**
	 * The realm's content edits being applied to the document, in order.
	 * The bus runs op handlers concurrently, so a save sent right behind a
	 * content change waits on this before it saves.
	 */
	pendingEdits: Promise<void>;
	/**
	 * The realm's last content edit did not reach the document (VS Code
	 * refused it). The save the realm sent behind that edit is skipped: it
	 * would write the document from before the change as if it were saved.
	 */
	editFailed: boolean;
}

// =============================================================================
// PROVIDER
// =============================================================================

export class PipelineProvider implements vscode.CustomTextEditorProvider {
	private disposables: vscode.Disposable[] = [];
	private editorStates: Map<vscode.WebviewPanel, EditorState> = new Map();
	private connectionManager = ConnectionManager.getInstance();
	private logger = getLogger();
	private savesForRun: Set<string> = new Set();
	/** Readonly live-task viewer panels (doc = task:<projectId>.<sourceId>, or task:<address> for a run its opener named by address; `#<controlId>` follows when the opener named the control, so each run has its own viewer). */
	private taskPanels: Map<string, vscode.WebviewPanel> = new Map();
	/** The run each readonly viewer shows, as its opener named it (same keys as taskPanels). */
	private taskRuns: Map<string, { projectId: string; sourceId: string; run?: TaskRunRef }> = new Map();

	constructor(
		private readonly context: vscode.ExtensionContext,
		/** The shell bus router — every project editor webview attaches as a
		 *  realm so shell components (checkout, stripe key) ride the bus. The
		 *  project:* postMessage protocol itself migrates in a later pass. */
		private readonly busHost: BusHost
	) {
		this.registerCommands();
		this.setupEventListeners();
		this.registerPipelineOps();
		// Drop an untitled pipeline's auto-backup once its editor closes: an
		// explicit save reverts-and-closes it, and a discard just closes it, so
		// only a full VS Code exit leaves the backup behind — which is exactly
		// the case we want to restore on the next launch.
		this.context.subscriptions.push(
			vscode.workspace.onDidCloseTextDocument((closed) => {
				if (closed.isUntitled) {
					void this.context.workspaceState.update(`${UNTITLED_BACKUP_PREFIX}${closed.uri.toString()}`, undefined);
				}
			})
		);
	}

	// =========================================================================
	// SAVE-FOR-RUN CHECK
	// =========================================================================

	public isSaveForRun(uri: vscode.Uri): boolean {
		return this.savesForRun.has(uri.toString());
	}

	public getTaskStatus(projectId: string, sourceId: string): TaskStatus | undefined {
		for (const editorState of this.editorStates.values()) {
			if (editorState.projectId === projectId) {
				return editorState.cachedStatuses[sourceId];
			}
		}
		return undefined;
	}

	// =========================================================================
	// EVENT LISTENERS
	// =========================================================================

	private setupEventListeners(): void {
		// Named handlers removed with off() on dispose — ConnectionManager is
		// a Node EventEmitter, so on() returns the SHARED manager, which must
		// never land in disposables (its dispose() tears the manager down).
		const onShellEvent = (event: GenericEvent): void => {
			try {
				this.handleEvent(event);
			} catch (error) {
				this.logger.error(`Handling event: ${error}`);
			}
		};
		this.connectionManager.on('shell:event', onShellEvent);

		// Subscription state is NOT pushed: every realm mirrors shell:account
		// and derives it with isAppSubscribed. The host only GATES run.

		const onEnvKeysChanged = (): void => {
			void this.broadcastEnvKeys();
		};
		this.connectionManager.on('shell:envKeysChanged', onEnvKeysChanged);

		// Connection + services state ride the framework's retained topics
		// ('shell:status' / 'shell:services' — busHost.startMirrors) and the
		// realm-local shell events; no typed pushes. The reconnect hook below
		// only restarts monitoring (realm-side in a later step).
		const onStatusChange = (connectionStatus: ConnectionStatus): void => {
			try {
				if (connectionStatus.state === ConnectionState.CONNECTED) {
					// Monitoring is realm-owned now (brokered client.addMonitor
					// with cross-realm refcounts; the broker resubscribes on
					// reconnect) — the host only clears its stale status fold.
					this.onConnectedClearStaleData();
				}
			} catch (error) {
				this.logger.error(`Handling connection state change: ${error}`);
			}
		};
		this.connectionManager.on('shell:statusChange', onStatusChange);

		const configChangeListener = vscode.workspace.onDidChangeConfiguration((event) => {
			if (event.affectsConfiguration('rocketride.development.connectionMode') || event.affectsConfiguration('rocketride.deployment.connectionMode')) {
				this.publishCloudSetup();
			}
		});
		// Seed the topic so a panel opening before any config change replays it.
		this.publishCloudSetup();

		this.disposables.push(
			{ dispose: () => this.connectionManager.off('shell:event', onShellEvent) },
			{ dispose: () => this.connectionManager.off('shell:envKeysChanged', onEnvKeysChanged) },
			{ dispose: () => this.connectionManager.off('shell:statusChange', onStatusChange) },
			configChangeListener
		);
	}

	// =========================================================================
	// EVENT ROUTING
	// =========================================================================

	private handleEvent(event: GenericEvent): void {
		// The realms receive the event firehose THEMSELVES (mirror.event →
		// realm-local shell:event; the webview's own filters are complete),
		// so nothing is relayed here. The host keeps exactly one fold: the
		// status cache that seeds project:load's canvas and answers the
		// sidebar's getTaskStatus.
		const projectId = event.body?.project_id;
		if (!projectId || event.event !== 'apaevt_status_update') return;
		// Deploy-run statuses (delivered whenever a team-scoped subscription
		// is open) must not enter the DEV canvas cache.
		const source = event.body?.source;
		if (source && !isDeployRunBody(event.body)) {
			for (const editorState of this.editorStates.values()) {
				if (!editorState.isDisposed && editorState.projectId === projectId) {
					editorState.cachedStatuses[source] = event.body as TaskStatus;
				}
			}
		}
	}

	// =========================================================================
	// BROADCASTING
	// =========================================================================

	private isCloudConnectionConfigured(): boolean {
		return hasCloudConnectionConfigured({
			development: { connectionMode: vscode.workspace.getConfiguration('rocketride.development').get('connectionMode', 'local') },
			deployment: { connectionMode: vscode.workspace.getConfiguration('rocketride.deployment').get('connectionMode', null) },
		});
	}

	/** Cloud-setup facts are a retained topic — config-derived and global. */
	private publishCloudSetup(): void {
		this.busHost.retained.publish('pipeline:cloudSetup', { cloudConnectionConfigured: this.isCloudConnectionConfigured() });
	}

	/**
	 * Re-fetches env key names from the server and broadcasts them to all
	 * open editor webviews so the autocomplete list stays in sync after
	 * variables are added or removed on the Environment page.
	 */
	private async broadcastEnvKeys(): Promise<void> {
		const client = this.connectionManager.getClient();
		if (!client) return;
		try {
			this.busHost.retained.publish('pipeline:env', { envKeys: await client.account.getEnvironmentKeys() });
		} catch {
			/* transient — the next envKeysChanged republishes */
		}
	}


	// =========================================================================
	// MONITORING
	// =========================================================================

	private onConnectedClearStaleData(): void {
		for (const editorState of this.editorStates.values()) {
			editorState.cachedStatuses = {};
		}
	}

	// =========================================================================
	// COMMANDS
	// =========================================================================

	private registerCommands(): void {
		const commands = [
			vscode.commands.registerCommand('rocketride.openPipelineAsText', (uri: vscode.Uri) => {
				const targetUri = uri || vscode.window.activeTextEditor?.document.uri;
				if (targetUri) {
					vscode.commands.executeCommand('vscode.openWith', targetUri, 'default');
				} else {
					vscode.window.showErrorMessage('No pipeline file selected');
				}
			}),

			vscode.commands.registerCommand('rocketride.editor.save', async () => {
				if (vscode.window.activeTextEditor?.document.languageId === 'pipeline') {
					await vscode.commands.executeCommand('workbench.action.files.save');
				}
			}),

			vscode.commands.registerCommand('rocketride.editor.refresh', async () => {
				if (vscode.window.activeTextEditor?.document.languageId === 'pipeline') {
					await vscode.commands.executeCommand('workbench.action.reloadWindow');
				}
			}),
		];

		this.disposables.push(...commands);
		commands.forEach((command) => this.context.subscriptions.push(command));
	}

	// =========================================================================
	// OAUTH TOKEN DELIVERY
	// =========================================================================

	/**
	 * The live editor state for a document, if any. The custom editor is
	 * registered with supportsMultipleEditorsPerDocument: false, so at most
	 * one live webview exists per document.
	 */
	/**
	 * The pipeline page's host verbs (shared/ops/pipelineOps.ts), registered
	 * at the root — `doc` (the document URI) addresses the panel.
	 */
	private registerPipelineOps(): void {
		const stateFor = (doc: string): EditorState => {
			const editorState = this.findLiveEditorState(doc);
			if (!editorState) throw new Error(`No open pipeline editor for ${doc}`);
			return editorState;
		};
		const impls: OpImplTable<PipelineHostOpMap> = {
			'host.pipeline.load': (p) => this.loadForRealm(p.doc),
			// Publish snapshots the DOCUMENT, never webview state: the immutable
			// registry must hold exactly what is on disk, so a never-saved doc
			// rejects outright and a dirty one is saved first. A throw here IS
			// the realm's rejection — the bus does the correlation.
			'host.pipeline.publish': async (p) => {
				const document = stateFor(p.doc).document;
				const deployClient = this.connectionManager.getClient();
				if (!deployClient) throw new Error('Not connected to server');
				if (document.isUntitled) throw new Error('Save the pipeline first');
				if (document.isDirty) {
					const saved = await document.save();
					if (!saved) throw new Error('Save failed; publish cancelled');
				}
				// A pipeline publishes PER PIPE, BY REFERENCE (plan §9): the pipe
				// file, the readme and icon its `store` block declares, and every
				// file the readme references. The SDK's packer reads them (the
				// extension host is Node); a packer error IS the publish failure.
				const packed = packPipe(document.uri.fsPath);
				for (const warning of packed.warnings) this.logger.info(`Publish ${vscode.workspace.asRelativePath(document.uri)}: ${warning}`);
				const result = await deployClient.deploy.add({
					pipeline: packed.pipeline as unknown as PipelineConfig & { name: string },
					data: packed.data,
					...(p.comment ? { comment: p.comment } : {}),
					...(p.deployTo ? { deployTo: p.deployTo } : {}),
				});
				// Only the conversion notices go back to the webview, nothing else of the reply.
				return publishOutcomeOf(result.conversion);
			},
			'host.pipeline.contentSet': async (p) => {
				const editorState = stateFor(p.doc);
				const document = editorState.document;
				if (p.project === undefined || p.project === null) return;
				const content = typeof p.project === 'string' ? p.project : JSON.stringify(p.project);
				// Edits apply in the order they arrived, and a save that follows
				// one waits for it (host.pipeline.save reads pendingEdits)
				const edit = editorState.pendingEdits.then(() => this.applyDocumentEdit(document, content));
				editorState.pendingEdits = edit.then(
					(result) => {
						editorState.editFailed = result.changed && !result.applied;
					},
					() => {
						editorState.editFailed = true;
					}
				);
				const { changed, applied } = await edit;
				// An edit VS Code refused leaves the realm ahead of the document.
				// The realm is shown the document as it is, and the author is told:
				// the change is not in the file and the save behind it will not run.
				if (changed && !applied) {
					this.sendCanvasUpdate(document);
					void vscode.window.showErrorMessage(`RocketRide could not apply your change to ${vscode.workspace.asRelativePath(document.uri)}, so it was not saved. The editor shows the file as it is; make the change again.`);
					return;
				}
				// Auto-backup untitled pipelines so in-progress work survives a
				// VS Code restart (hot exit does not preserve custom-editor
				// untitled documents). Cleared when the editor closes.
				if (document.isUntitled) {
					void this.context.workspaceState.update(`${UNTITLED_BACKUP_PREFIX}${document.uri.toString()}`, document.getText());
				}
				// One-shot save after an OAuth token apply: the realm stamps the
				// exact change that applied the tokens (no host-side arming, no
				// next-change race).
				if (p.saveAfter && (applied || document.isDirty)) {
					await document.save();
				}
			},
			'host.pipeline.viewState': (p) => {
				// Readonly task: docs never persist — each opened task would
				// otherwise leave a permanent appState entry.
				if (!p.viewState || parseTaskDoc(p.doc)) return;
				this.busHost.prefs.setAppStateKey(PIPELINE_PARTITION, p.doc, p.viewState);
			},
			'host.pipeline.oauthStart': (p) => this.startOAuth(stateFor(p.doc).document, p.url),
			'host.pipeline.run': (p) => this.runFromRealm(stateFor(p.doc), p.action, p.source),
			'host.pipeline.stop': async (p) => {
				// The readonly live-task viewer stops through the task registry
				// (it has no document). It ends the run its opener named: the
				// viewer's own source by that run's control id; another source of
				// the same pipeline is the same address with that source, which
				// has no control id here, so it is not looked up by project and
				// source (that would select the caller's own run: controlIdOfRun)
				const task = this.taskOf(p.doc);
				if (task) {
					const client = this.connectionManager.getClient();
					if (!client) throw new Error('Not connected to server');
					const sibling = task.run?.address ? { address: task.run.address.replace(/[^.]+$/, p.source) } : undefined;
					const run = p.source === task.sourceId ? task.run : sibling;
					const token = await controlIdOfRun((pid, source) => client.getTaskToken({ projectId: pid, source }), task.projectId, p.source, run);
					if (token) await client.terminate(token);
					return;
				}
				const editorState = stateFor(p.doc);
				await this.stopPipeline(p.source, editorState.document);
			},
			'host.pipeline.save': async (p) => {
				// Same save flow as the Ctrl+S keybinding: in place for titled
				// files, the native OS Save dialog for untitled ones. Reveal
				// first so the revert-and-close inside the untitled branch
				// targets this editor. A content change the realm sent just
				// before the save (the PACKAGE page's Save) lands first; when
				// that change did not reach the document, this save is the one
				// that belonged to it and does not run (the failure was reported
				// where it happened, and the realm shows the document again).
				const editorState = stateFor(p.doc);
				await editorState.pendingEdits;
				const editFailed = editorState.editFailed;
				editorState.editFailed = false;
				if (editFailed) return;
				editorState.webviewPanel.reveal(undefined, false);
				await savePipelineDocument(editorState.document);
			},
			'host.pipeline.revert': async (p) => {
				// The PACKAGE page's Cancel: VS Code's own Revert File on this
				// editor, after any content change the realm sent just before.
				// The TextDocument change it makes reaches the realm as every
				// other document change does. An untitled document has no
				// saved state to go back to.
				const editorState = stateFor(p.doc);
				await editorState.pendingEdits;
				editorState.editFailed = false;
				if (editorState.document.isUntitled) return;
				editorState.webviewPanel.reveal(undefined, false);
				await vscode.commands.executeCommand('workbench.action.files.revert');
			},
			'host.pipeline.missingEnv': async (p) => {
				if (p.keys?.length) await handleMissingEnvVars(p.keys);
			},
			'host.pipeline.openLink': (p) => {
				if (p.url) openExternalLink(p.url);
			},
			// The node's front end (plan 3.6): the app's dev-tool panel bound to
			// the running control's address and the node — the same command the
			// bus peer's summon and the sidebar use (DevToolPanelProvider.show),
			// opened BESIDE the pipeline so the canvas stays in view (W2); an
			// open panel is revealed where it is.
			'host.pipeline.openTool': async (p) => {
				// The tab names the pipeline by its own `name`, read from the
				// document the button was pressed in. The address stays the
				// title when no editor holds that document any more, or the
				// pipeline has no name.
				const editorState = p.doc ? this.findLiveEditorState(p.doc) : undefined;
				const pipeName = editorState ? pipelineNameOfText(editorState.document.getText()) : undefined;
				await vscode.commands.executeCommand('rocketride.devtool.open', p.appId, openToolDocKey(p.address, p.nodeId), openToolTitle(p.address, p.nodeId, pipeName), true);
			},
			// The endpoint modal's Create API key: the webview holds no client,
			// so the extension mints on its behalf with the shared minter (one
			// shape for every host: task.data, this address, the home team).
			'host.pipeline.createEndpointKey': async (p) => {
				const client = this.connectionManager.getClient();
				if (!client) throw new Error('Not connected to server');
				return mintEndpointKey(client, p.address);
			},
			// The org's developer id (plan §2.1): the webview has no shell
			// identity, so the extension answers it (the claim itself is the
			// developer-id gate's, on the shared client).
			'host.pipeline.developerId': async () => {
				const client = this.connectionManager.getClient();
				if (!client) throw new Error('Not connected to server');
				const status = await client.developerStatus();
				return { developerId: status.developerId ?? '' };
			},
			// The New Pipeline form (plan §2.1, §9): the untitled document asks
			// the name (the pipeline's id); the extension scaffolds
			// `<pipelines dir>/<name>/` (the pipe with its store block, icon,
			// README, assets/) through the SDK and swaps the documents.
			'host.pipeline.newIdentity': async () => {
				const folder = vscode.workspace.workspaceFolders?.[0];
				const developerId = this.connectionManager.getClient()?.getAccountInfo()?.organization?.developerId ?? '';
				if (!folder) return { developerId, workspaceOpen: false, existingNames: [] };
				const dir = resolveDefaultPipelineDir();
				const dirUri = dir ? vscode.Uri.joinPath(folder.uri, ...dir.split('/')) : folder.uri;
				let existingNames: string[] = [];
				try {
					existingNames = (await vscode.workspace.fs.readDirectory(dirUri)).map(([name, type]) => (type === vscode.FileType.Directory ? name : name.replace(/\.pipe$/i, '')));
				} catch {
					existingNames = [];
				}
				return { developerId, workspaceOpen: true, existingNames };
			},
			'host.pipeline.create': async (p) => {
				const folder = vscode.workspace.workspaceFolders?.[0];
				if (!folder) throw new Error('Open a workspace folder first. The pipeline is created in it.');
				// The name is the id AND two path segments: the grammar is enforced
				// here, not only in the form (a caller that bypasses the form must
				// not reach the file system with `..`).
				if (!SHORT_ID_PATTERN.test(p.name)) throw new Error('A pipeline id is one dot-free segment: letters, digits, _ and - only.');
				const dir = resolveDefaultPipelineDir();
				const dirUri = dir ? vscode.Uri.joinPath(folder.uri, ...dir.split('/')) : folder.uri;
				const pipeDir = vscode.Uri.joinPath(dirUri, p.name);
				try {
					await vscode.workspace.fs.stat(pipeDir);
					throw new Error(`"${vscode.workspace.asRelativePath(pipeDir)}" already exists. Choose another name.`);
				} catch (error) {
					if (error instanceof Error && error.message.endsWith('Choose another name.')) throw error;
				}
				// Step 1: the SDK scaffold — the same files the CLI writes: the pipe
				// with its default store block, README.md and assets/.
				const scaffolded = scaffoldPipe(folder.uri.fsPath, p.name, { name: p.displayName, ...(dir ? { dir } : {}) });
				const pipeFile = vscode.Uri.file(scaffolded.pipePath);
				// Step 2: the untitled document's content rides along (its
				// components stay) on top of the scaffold's identity and block.
				const base = p.project && typeof p.project === 'object' ? (p.project as Record<string, unknown>) : {};
				if (Array.isArray(base.components) && base.components.length > 0) {
					const scaffoldedPipe = JSON.parse(Buffer.from(await vscode.workspace.fs.readFile(pipeFile)).toString('utf8')) as Record<string, unknown>;
					const content = JSON.stringify({ ...base, ...scaffoldedPipe, components: base.components }, null, 2);
					await vscode.workspace.fs.writeFile(pipeFile, Buffer.from(`${content}\n`, 'utf8'));
				}
				// Step 3: retire the untitled form document and open the file in its place.
				const editorState = this.findLiveEditorState(p.doc);
				if (editorState) {
					editorState.webviewPanel.reveal(undefined, false);
					await vscode.commands.executeCommand('workbench.action.revertAndCloseActiveEditor');
				}
				await vscode.commands.executeCommand('vscode.openWith', pipeFile, 'rocketride.page.project');
			},
			'host.pipeline.cancelNew': async (p) => {
				const editorState = this.findLiveEditorState(p.doc);
				if (!editorState) return;
				editorState.webviewPanel.reveal(undefined, false);
				await vscode.commands.executeCommand('workbench.action.revertAndCloseActiveEditor');
			},
			// PACKAGE › Assets: the files beside the document's .pipe. A path is
			// served only when it stays inside the pipe's folder after
			// normalisation (besidePath); reads answer null for an untitled
			// document, a missing file, a directory or a refused path and reject
			// on any other failure; writes and opens reject on all of those.
			'host.pipeline.readFile': async (p) => {
				const target = besideDocument(stateFor(p.doc).document, p.relPath);
				if (!target) return { text: null };
				const bytes = await readBesideFile(target);
				return { text: bytes ? Buffer.from(bytes).toString('utf8') : null };
			},
			'host.pipeline.readImageDataUri': async (p) => {
				const target = besideDocument(stateFor(p.doc).document, p.relPath);
				if (!target) return { dataUri: null };
				return { dataUri: (await appIconDataUri(hostWorkspaceFs, target.fsPath, MAX_README_IMAGE_BYTES)) ?? null };
			},
			'host.pipeline.writeFile': async (p) => {
				const target = besideDocument(stateFor(p.doc).document, p.relPath);
				if (!target) throw new Error(`Cannot write ${p.relPath}: the path must stay inside the pipeline's folder.`);
				await vscode.workspace.fs.createDirectory(vscode.Uri.joinPath(target, '..'));
				const bytes = p.dataB64 !== undefined ? Buffer.from(p.dataB64, 'base64') : Buffer.from(p.text ?? '', 'utf8');
				await vscode.workspace.fs.writeFile(target, bytes);
			},
			'host.pipeline.pickFile': async (p) => {
				const document = stateFor(p.doc).document;
				const picked = await vscode.window.showOpenDialog({
					canSelectMany: false,
					defaultUri: document.isUntitled ? undefined : vscode.Uri.joinPath(document.uri, '..'),
					openLabel: 'Select',
					filters: p.accept === 'image' ? { Images: ['svg', 'png', 'jpg', 'jpeg', 'gif', 'webp'] } : { Markdown: ['md'] },
				});
				if (!picked || picked.length === 0) return null;
				const bytes = await vscode.workspace.fs.readFile(picked[0]);
				return { name: path.basename(picked[0].fsPath), dataB64: Buffer.from(bytes).toString('base64') };
			},
			'host.pipeline.openAsset': async (p) => {
				const target = besideDocument(stateFor(p.doc).document, p.relPath);
				if (!target) throw new Error(`Cannot open ${p.relPath}: the path must stay inside the pipeline's folder.`);
				const textDocument = await vscode.workspace.openTextDocument(target);
				await vscode.window.showTextDocument(textDocument, vscode.ViewColumn.Beside);
			},
		};
		registerOpHandlers<PipelineHostOpMap>(this.busHost.rootBus, impls);
	}

	/**
	 * Run/restart with the host's policy: subscription gate (pushes
	 * checkout:required to the panel), save-first (untitled documents drive
	 * the OS Save dialog; cancelling cancels the run), and the save-for-run
	 * suppression window pipelineFiles.isSaveForRun reads. A Run is Play
	 * (`use()`); a Restart puts the saved pipeline on the running control in
	 * place (`restart()`), as the sidebar's restart does.
	 *
	 * @returns Whether the action went through: a run started, or a restart
	 *   reached a running control. False when the connection, the
	 *   subscription gate, the save (cancelled or failed), the start or the
	 *   restart stopped it. The canvas's Open in Playground stops waiting on a
	 *   false.
	 */
	private async runFromRealm(editorState: EditorState, action: 'run' | 'restart', source?: string): Promise<boolean> {
		// Step 1: the connection both a run and a restart go through
		const { document, webviewPanel } = editorState;
		const runClient = this.connectionManager.getClient();
		if (!runClient) {
			vscode.window.showErrorMessage('Not connected to server');
			return false;
		}

		// Step 2: the subscription gate, for a run and a restart alike
		const sub = isSubscribed(runClient, PIPE_BUILDER_APP_ID);
		if (!sub) {
			// A one-shot "open the Subscribe overlay" — a SIGNAL, not state:
			// replaying it after a later subscribe would reopen the overlay.
			this.busHost.retained.signal(`pipeline:doc:${document.uri.toString()}:checkout`, { required: true });
			return false;
		}

		// Step 3: the save this action makes must not prompt the sidebar's
		// restart-on-save, so the document's URI is marked for the window
		const uriKey = document.uri.toString();
		let savedKey: string | undefined;
		let started = false;
		this.savesForRun.add(uriKey);
		try {
			// Capture the text up front: the untitled save flow below closes
			// the buffer, after which the document is disposed.
			const text = document.getText();
			let runTarget: vscode.Uri | undefined = document.uri;
			if (document.isUntitled) {
				webviewPanel.reveal(undefined, false);
				runTarget = await savePipelineDocument(document);
			} else if (document.isDirty && !(await document.save())) {
				// saveDocument() diffs content and skips identical text, which
				// would leave a dirty buffer unsaved — save the document itself.
				throw new Error('The pipeline could not be saved; run cancelled');
			}
			if (runTarget) {
				// The untitled save reopens the file under a NEW URI — the
				// save-for-run suppression must follow it.
				savedKey = runTarget.toString();
				this.savesForRun.add(savedKey);
				// An untitled save stamps the file's name as the id (and may
				// place it in a bundle), so the run uses what was SAVED, not the
				// text captured before the save.
				const savedText = document.isUntitled ? Buffer.from(await vscode.workspace.fs.readFile(runTarget)).toString('utf8') : text;
				const parsed = JSON.parse(savedText);
				const pipeName = path.basename(runTarget.fsPath, '.pipe');
				const pipeline = { ...parsed, source: source ?? parsed.source };
				// A Restart goes on the running control (restart()); only a Run is Play (use())
				started = action === 'restart' ? await this.restartFromRealm(runClient, pipeline) : await this.runPipeline({ pipeline }, pipeName);
			}
		} catch (error: unknown) {
			// Step 4: a failed save, parse or restart is said in the action's own words
			const message = error instanceof Error ? error.message : String(error);
			vscode.window.showErrorMessage(`Failed to ${action} pipeline: ${message}`);
		}

		// Step 5: the save's file events have landed by now; the marks go
		setTimeout(() => {
			this.savesForRun.delete(uriKey);
			if (savedKey) this.savesForRun.delete(savedKey);
		}, 2000);
		return started;
	}

	/**
	 * The document's full boot state (host.pipeline.load). Task docs
	 * (`task:<projectId>.<sourceId>`) answer the READONLY live-task viewer:
	 * the pipeline comes off the running task (the one its opener named),
	 * falling back to a synthesized single-node project so the page always
	 * renders something.
	 */
	private async loadForRealm(doc: string): Promise<PipelineLoadPayload> {
		const task = this.taskOf(doc);
		if (task) {
			const client = this.connectionManager.getClient();
			let project: unknown;
			try {
				const token = client ? await controlIdOfRun((pid, source) => client.getTaskToken({ projectId: pid, source }), task.projectId, task.sourceId, task.run) : undefined;
				project = token ? await client!.getTaskPipeline(token) : undefined;
			} catch {
				project = undefined;
			}
			if (!project) {
				project = { project_id: task.projectId, components: [{ id: task.sourceId, provider: 'unknown', name: task.sourceId, config: {} }] };
			}
			return {
				project,
				viewState: { mode: 'design' },
				statuses: {},
				isSubscribed: true,
				isReadonly: true,
				isDirty: false,
				isNew: false,
			};
		}

		const editorState = this.findLiveEditorState(doc);
		if (!editorState) throw new Error(`No open pipeline editor for ${doc}`);
		const document = editorState.document;

		const text = document.getText();
		const parsed = parsePipelineContent(text, document.uri.fsPath);
		let project: Record<string, unknown> | undefined;
		if (parsed.isValid) {
			try {
				project = JSON.parse(this.enrichComponentNames(text));
			} catch {
				/* invalid JSON */
			}
		}

		// The tool's partition may never have been activated — load it before
		// reading, or a fresh window restores every editor to defaults.
		await this.busHost.prefs.ensurePartition(PIPELINE_PARTITION);
		const layout = (this.busHost.prefs.appStateFor(PIPELINE_PARTITION)[doc] as Record<string, unknown> | undefined) ?? {};
		const client = this.connectionManager.getClient();
		let envKeys: string[] | undefined;
		try {
			envKeys = await client?.account?.getEnvironmentKeys();
		} catch {
			envKeys = undefined;
		}

		// Seed the doc's dirty topic alongside the load so late subscribers
		// replay a current value.
		this.busHost.retained.publish(`pipeline:doc:${doc}`, { isDirty: document.isDirty, isNew: document.isUntitled });

		// Kick off background services refresh (the realm reads the mirrored
		// services topic as it lands).
		this.connectionManager.refreshServices().catch((err) => {
			this.logger.error(`Background services refresh failed: ${err}`);
		});

		return {
			project,
			viewState: { mode: 'design', ...layout },
			statuses: editorState.cachedStatuses,
			isSubscribed: isSubscribed(client, PIPE_BUILDER_APP_ID),
			isDirty: document.isDirty,
			isNew: document.isUntitled,
			// The OAuth broker only allows https://*.rocketride.ai redirect URLs,
			// so tokens bounce off the CLOUD SERVER's hosted page, which forwards
			// them to the `<uriScheme>://rocketride.rocketride/auth/google` deep
			// link. The bounce host is the effective cloud target (a setting,
			// never a bake) — a custom server hosts its own bounce endpoint.
			oauthReturnUrl: `${ConfigManager.getInstance().getEffectiveCloudUrl()}/auth/vscode/google?scheme=${vscode.env.uriScheme}`,
			...(envKeys ? { envKeys } : {}),
		};
	}

	/**
	 * OAuth login: open the broker URL in the system browser (Google's
	 * consent screen refuses to render in a webview iframe) and arm a
	 * one-shot callback — the deep-link return publishes the tokens on the
	 * doc's retained oauth topic.
	 */
	private async startOAuth(document: vscode.TextDocument, url: string): Promise<void> {
		if (!url) return;
		// Realm-supplied URL: require a parseable https target before arming
		// any OAuth state (OAuth brokers are https-only).
		let parsedUrl: URL;
		try {
			parsedUrl = new URL(url);
		} catch {
			this.logger.error('[PipelineProvider] Blocked unparseable OAuth URL');
			return;
		}
		if (parsedUrl.protocol !== 'https:') {
			this.logger.error(`[PipelineProvider] Blocked OAuth URL scheme: ${parsedUrl.protocol}`);
			vscode.window.showErrorMessage(`Sign-in blocked: the OAuth broker URL must use https (got "${parsedUrl.protocol}//"). Rebuild the extension without a non-https REACT_APP_OAUTH_ROOT_URL override.`);
			return;
		}
		// Key the waiter by the node that started the login so the deep-link
		// return routes to the right document's topic.
		const nodeId = parsedUrl.searchParams.get('node_id') || url;
		const docKey = document.uri.toString();
		const unregister = CloudAuthProvider.getInstance().setPendingGoogleOAuth(nodeId, (tokens, state) => {
			this.deliverOAuthTokens(docKey, tokens, state);
		});
		// Pass the raw string: Uri.parse re-encodes the query and un-escapes
		// %3B/%3A, and Zitadel's Go parser rejects raw semicolons in queries
		// (microsoft/vscode#85930). openExternal accepts a string at runtime.
		try {
			const opened = await vscode.env.openExternal(url as unknown as vscode.Uri);
			if (!opened) throw new Error('the system browser refused to open');
		} catch (error) {
			// A dead waiter would swallow a later unrelated deep link.
			unregister();
			this.logger.error(`[PipelineProvider] Failed to open OAuth URL: ${error}`);
			vscode.window.showErrorMessage('Could not open the browser for sign-in. Check your default browser and try again.');
		}
	}

	/**
	 * Opens (or reveals) the READONLY live-task viewer for a running task
	 * with no local .pipe file — the same pipeline page served with a
	 * `task:` doc (the StatusProvider replacement: one panel per task,
	 * stop-only, no persistence).
	 *
	 * @param projectId - The task's project id.
	 * @param sourceId - The task's source component id.
	 * @param run - The run the opener's row names (its control id, its address), when it knows it. Two runs of one project and source (two developers' pipelines) are then two viewers, each on its own run.
	 */
	public openTaskStatus(projectId: string, sourceId: string, run?: TaskRunRef): void {
		// One viewer per RUN: two controls at one address (the Builder's Play
		// and an app's run of the same pipeline) are two viewers, each
		// loading and stopping its own. Keyed by the address alone, the
		// second Open would reveal the first run's panel and point its Stop
		// at the second run. A run the opener names by no control id keeps
		// the key of its task, and opening the same control again reveals
		// its panel.
		const doc = `task:${run?.address ?? `${projectId}.${sourceId}`}${run?.controlId ? `#${run.controlId}` : ''}`;
		// The run this viewer shows, kept for its load and its Stop
		this.taskRuns.set(doc, { projectId, sourceId, ...(run ? { run } : {}) });
		const existing = this.taskPanels.get(doc);
		if (existing) {
			existing.reveal(vscode.ViewColumn.One);
			return;
		}
		const panel = vscode.window.createWebviewPanel('rocketride.page.status', `Task: ${sourceId}`, vscode.ViewColumn.One, {
			enableScripts: true,
			retainContextWhenHidden: true,
			localResourceRoots: [this.context.extensionUri],
		});
		this.taskPanels.set(doc, panel);
		panel.webview.html = this.getHtmlForWebview(panel.webview, doc);
		const detachRealm = this.busHost.attachWebview(panel.webview, `page:pipeline/${doc}`);
		panel.onDidDispose(() => {
			detachRealm();
			this.taskPanels.delete(doc);
			this.taskRuns.delete(doc);
		});
	}

	/**
	 * The task a readonly viewer shows.
	 *
	 * @param doc - A document key.
	 * @returns The task as its opener named it; for a viewer with no opener on record, what its `task:` key says; null for any other document.
	 */
	private taskOf(doc: string): { projectId: string; sourceId: string; run?: TaskRunRef } | null {
		return this.taskRuns.get(doc) ?? parseTaskDoc(doc);
	}

	private findLiveEditorState(docKey: string): EditorState | undefined {
		for (const editorState of this.editorStates.values()) {
			if (!editorState.isDisposed && editorState.isReady && editorState.document.uri.toString() === docKey) {
				return editorState;
			}
		}
		return undefined;
	}

	/**
	 * Deliver broker OAuth tokens as the document's retained oauth topic —
	 * retention IS the redelivery stash (the editor that started the login
	 * may be recycled during the browser round-trip; its replacement replays
	 * the topic on subscribe). The consuming page RETRACTS after applying.
	 */
	private deliverOAuthTokens(docKey: string, tokens: string, state: string): void {
		this.busHost.retained.publish(`pipeline:doc:${docKey}:oauth`, { tokens, state });
	}

	// =========================================================================
	// RESOLVE CUSTOM TEXT EDITOR
	// =========================================================================

	public async resolveCustomTextEditor(document: vscode.TextDocument, webviewPanel: vscode.WebviewPanel, _token: vscode.CancellationToken): Promise<void> {
		const webview = webviewPanel.webview;

		// A hot-exit restored untitled pipeline comes back with empty content
		// (VS Code does not preserve the programmatically-seeded text), which
		// would parse to no project and render a blank canvas. Restore our own
		// auto-backup of the in-progress pipeline if there is one; otherwise
		// seed the empty-pipeline template so the starting-point wizard shows.
		if (document.isUntitled && document.getText().trim() === '') {
			const backup = this.context.workspaceState.get<string>(`${UNTITLED_BACKUP_PREFIX}${document.uri.toString()}`);
			const seedText = backup && backup.trim() !== '' ? withFormatMarker(backup) : JSON.stringify({ components: [], schema: PIPELINE_FORMAT_SCHEMA }, null, 2);
			const seed = new vscode.WorkspaceEdit();
			seed.insert(document.uri, new vscode.Position(0, 0), seedText);
			await vscode.workspace.applyEdit(seed);
		}

		const fileName = document.uri.fsPath.split(/[\\/]/).pop() ?? document.uri.fsPath;
		webviewPanel.title = fileName.replace(/\.pipe(\.json)?$/i, '');

		const { projectId } = this.extractPipelineIds(document);

		const editorState: EditorState = {
			document,
			webviewPanel,
			projectId,
			isDisposed: false,
			// No handshake: the realm pulls host.pipeline.load when it boots.
			isReady: true,
			cachedStatuses: {},
			pendingEdits: Promise.resolve(),
			editFailed: false,
		};

		this.editorStates.set(webviewPanel, editorState);

		webview.options = {
			enableScripts: true,
			localResourceRoots: [this.context.extensionUri],
		};

		webview.html = this.getHtmlForWebview(webview, document.uri.toString());

		// The editor is also a bus realm: shell components inside it (checkout,
		// stripe key) use request('client.*')/host.* ops over the `__rrbus`
		// envelope, which never collides with the typed project:* messages.
		const detachRealm = this.busHost.attachWebview(webview, `page:pipeline/${document.uri.toString()}`);

		// --- Handle messages from the webview (ProjectViewOutgoing) -----------

		webview.onDidReceiveMessage(async (data) => {
			switch (data.type) {
				// Checkout rides the bus (client.billing.* ops + host.stripeKey)
				// — no checkout:* request handling here. checkout:required and
				// checkout:subscriptionUpdate remain host-originated pushes.

			}
		});

		// Document changes (undo/redo, external edits) ride the doc topics:
		// the canvas echo is a SIGNAL (transient by nature — a retained
		// snapshot would fight the document), dirty state is RETAINED.
		const docKey = document.uri.toString();
		const changeDocumentSubscription = vscode.workspace.onDidChangeTextDocument((e) => {
			if (e.document.uri.toString() === docKey) {
				const { projectId: newProjectId } = this.extractPipelineIds(e.document);
				editorState.projectId = newProjectId;
				this.sendCanvasUpdate(e.document);
				this.busHost.retained.publish(`pipeline:doc:${docKey}`, { isDirty: e.document.isDirty, isNew: e.document.isUntitled });
			}
		});

		// Saves clear dirty state in the canvas.
		const saveDocumentSubscription = vscode.workspace.onDidSaveTextDocument((savedDoc) => {
			if (savedDoc.uri.toString() === docKey) {
				this.busHost.retained.publish(`pipeline:doc:${docKey}`, { isDirty: false, isNew: savedDoc.isUntitled });
			}
		});

		// Clean up when panel is disposed — the doc's retained topics RETRACT
		// (one snapshot per ever-opened URI would otherwise leak at the root).
		webviewPanel.onDidDispose(async () => {
			detachRealm();
			this.busHost.retained.publish(`pipeline:doc:${docKey}`, undefined);
			this.busHost.retained.publish(`pipeline:doc:${docKey}:oauth`, undefined);
			editorState.cachedStatuses = {};
			editorState.isDisposed = true;
			this.editorStates.delete(webviewPanel);
			changeDocumentSubscription.dispose();
			saveDocumentSubscription.dispose();
		});

	}

	// =========================================================================
	// DOCUMENT I/O
	// =========================================================================

	private sendCanvasUpdate(document: vscode.TextDocument): void {
		const text = document.getText();
		const parsed = parsePipelineContent(text, document.uri.fsPath);
		if (!parsed.isValid) {
			return;
		}

		const enriched = this.enrichComponentNames(text);
		try {
			const project = JSON.parse(enriched);
			this.busHost.retained.signal(`pipeline:doc:${document.uri.toString()}:canvas`, { project });
		} catch {
			// Invalid JSON — skip
		}
	}

	private enrichComponentNames(text: string): string {
		const cached = this.connectionManager.getCachedServices();
		const services = cached?.services;
		if (!services || Object.keys(services).length === 0) return text;

		const pipeline = JSON.parse(text);
		const components = pipeline.components as Array<{ provider: string; name?: string }> | undefined;
		if (!components) return text;

		let changed = false;
		for (const component of components) {
			if (!component.name) {
				const service = services[component.provider] as { title?: string } | undefined;
				if (service?.title) {
					component.name = service.title;
					changed = true;
				}
			}
		}

		return changed ? JSON.stringify(pipeline, null, 2) : text;
	}

	private toVerboseJson(content: string | Record<string, unknown>): string {
		const obj = typeof content === 'string' ? JSON.parse(content) : content;
		return JSON.stringify(obj, null, 2);
	}

	private async applyDocumentEdit(document: vscode.TextDocument, content: string): Promise<{ changed: boolean; applied: boolean }> {
		let normalizedNew: string;
		try {
			normalizedNew = this.toVerboseJson(content);
		} catch {
			normalizedNew = content;
		}
		const currentText = document.getText();
		let normalizedCurrent: string;
		try {
			normalizedCurrent = this.toVerboseJson(currentText);
		} catch {
			normalizedCurrent = currentText;
		}
		if (normalizedNew === normalizedCurrent) {
			return { changed: false, applied: false };
		}

		const edit = new vscode.WorkspaceEdit();
		const fullRange = new vscode.Range(document.positionAt(0), document.positionAt(currentText.length));
		edit.replace(document.uri, fullRange, normalizedNew);
		const success = await vscode.workspace.applyEdit(edit);
		if (!success) {
			this.logger.error('[PipelineProvider] Failed to apply document edit');
		}
		return { changed: true, applied: success };
	}

	private async saveDocument(document: vscode.TextDocument, content: string | Record<string, unknown>): Promise<void> {
		const contentStr = typeof content === 'string' ? content : JSON.stringify(content);
		const { changed, applied } = await this.applyDocumentEdit(document, contentStr);
		if (applied) {
			await document.save();
		} else if (changed) {
			vscode.window.showErrorMessage('Failed to save pipeline file');
		}
	}

	private extractPipelineIds(document: vscode.TextDocument): { projectId?: string; sourceId?: string } {
		try {
			const content = document.getText();
			const parsed = JSON.parse(content);
			return { projectId: parsed.project_id, sourceId: parsed.source };
		} catch {
			return { projectId: undefined, sourceId: undefined };
		}
	}

	// =========================================================================
	// PIPELINE EXECUTION
	// =========================================================================

	/**
	 * Starts the pipeline from its source with the workspace's run settings.
	 *
	 * @returns Whether the server started it; a refusal is shown here and answers false.
	 */
	private async runPipeline(document: { pipeline: PipelineConfig }, name?: string): Promise<boolean> {
		// Step 1: the connection; without one there is nothing to start
		const client = this.connectionManager.getClient();
		if (!client) {
			vscode.window.showErrorMessage('Failed to run pipeline: Not connected to server');
			return false;
		}
		const project = document.pipeline;

		try {
			// Step 2: TTL, trace level, task arguments, and debug output are
			// workspace settings; the host reads them here and passes them per
			// task to the engine. There is no per-pipeline override.
			const cfg = ConfigManager.getInstance().getConfig();

			// Step 3: Play
			await client.use({
				pipeline: project,
				source: project.source,
				pipelineTraceLevel: cfg.pipelineTraceLevel,
				args: ConfigManager.getInstance().getTaskArgs(),
				name,
				// ttl comes straight from settings (0 = no timeout).
				...(cfg.pipelineTtl !== undefined ? { ttl: cfg.pipelineTtl } : {}),
			});
			return true;
		} catch (error: unknown) {
			// Step 4: a Play refused because the live control runs with other
			// environment values offers the restart that applies them; it
			// starts nothing, so the run still did not start
			const target = { projectId: project.project_id ?? '', source: project.source ?? '', pipeline: project as unknown as Record<string, unknown>, name: name ?? '' };
			if (await offerRestartOnEnvChanged(client, error, target)) return false;

			// Step 5: nodes with no connection to use offer Settings where the
			// connections are chosen; the run did not start
			if (offerConnectionsOnAuthRequired(error, target.name)) return false;

			// Step 6: any other refusal is reported as it always was
			const message = error instanceof Error ? error.message : String(error);
			vscode.window.showErrorMessage(`Failed to run pipeline: ${message}`);
			return false;
		}
	}

	/**
	 * The canvas's Restart: the saved pipeline goes on the source's running
	 * control in place (`restart()`), the same call the sidebar's restart
	 * makes. Nothing is started: the control's next request starts its engine.
	 *
	 * @param client - The connection's client.
	 * @param pipeline - The pipeline as saved, its `source` the source restarted.
	 * @returns True when a running control took the pipeline; false when none
	 *   runs (the user is told) or the restart was refused (shown by the caller).
	 */
	private async restartFromRealm(client: IRestartClient, pipeline: Record<string, unknown>): Promise<boolean> {
		// Step 1: the control the restart goes on is the source's own
		const projectId = typeof pipeline.project_id === 'string' ? pipeline.project_id : '';
		const source = typeof pipeline.source === 'string' ? pipeline.source : '';

		// Step 2: put the pipeline on it; with none running, Play is the way on
		const restarted = await restartSource(client, projectId, source, pipeline);
		if (!restarted) void vscode.window.showInformationMessage(NOTHING_TO_RESTART);
		return restarted;
	}

	private async stopPipeline(componentId: string, document: vscode.TextDocument): Promise<void> {
		try {
			const client = this.connectionManager.getClient();
			if (!client) throw new Error('Not connected to server');

			const parsed = JSON.parse(document.getText());
			const projectId = parsed.project_id;

			if (!projectId || !componentId) {
				this.logger.error(`[PipelineProvider] Missing projectId or componentId`);
				vscode.window.showErrorMessage('Invalid pipeline: missing project ID or component ID');
				return;
			}

			const token = await client.getTaskToken({ projectId, source: componentId });

			if (!token) {
				this.logger.error('[PipelineProvider] No token found for running task');
				vscode.window.showErrorMessage('No running task found to stop');
				return;
			}

			await client.terminate(token);
		} catch (error: unknown) {
			this.logger.error(`[PipelineProvider] Unable to stop pipeline: ${error}`);
			const message = error instanceof Error ? error.message : String(error);
			vscode.window.showErrorMessage(`Failed to stop pipeline: ${message}`);
		}
	}

	// =========================================================================
	// HTML GENERATION
	// =========================================================================

	private getHtmlForWebview(webview: vscode.Webview, doc: string): string {
		return renderWebviewHtml(this.context, webview, {
			htmlFile: 'page-pipeline.html',
			stamps: { doc },
			// This page hosts Stripe Elements for the in-editor checkout, so it
			// replaces the template's CSP with one admitting js.stripe.com
			// (scripts/frames) and api.stripe.com (network).
			transform: (html) =>
				html.replace(
					'<head>',
					`<head>\n\t<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval' ${webview.cspSource} https://js.stripe.com; style-src 'unsafe-inline' ${webview.cspSource}; font-src ${webview.cspSource} data:; frame-src https://js.stripe.com; connect-src ${webview.cspSource} https://api.stripe.com; img-src ${webview.cspSource} data:;">`
				),
		});
	}


	// =========================================================================
	// DISPOSAL
	// =========================================================================

	public dispose(): void {
		this.disposables.forEach((disposable) => disposable.dispose());
		this.disposables = [];
	}
}
