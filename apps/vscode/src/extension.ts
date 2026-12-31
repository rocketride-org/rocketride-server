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

/**
 * Main Extension Entry Point
 *
 * Coordinates all extension providers and manages the overall extension lifecycle.
 */
import * as vscode from 'vscode';
import * as fs from 'fs';
import * as path from 'path';
import { PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import { getLogger } from './shared/util/output';
import { icons } from './shared/util/icons';
import { createCatalogueReporter } from 'shared/utils/catalogueDiagnostic';

import { ConnectionManager, disconnectCloudConnections } from './connection/connection';
import { DeployManager } from './connection/deploy-manager';
import { ConfigManager } from './config';
import { attachWorkspaceSettings } from './workspaceSettingsBridge';
import { savePipelineDocument } from './shared/util/pipelineSave';
import { EngineRegistry } from './engine';
import { getUserConfigDir, getSystemInstallDir, migrateLocalEngine, migrateServiceConfig } from './engine/config/config-migration';

import { SidebarProvider } from './providers/SidebarProvider';
import { PipelineProvider } from './providers/PipelineProvider';
import { HtmlPageProvider } from './providers/HtmlPageProvider';
// DeployProvider removed — Docker/Service operations now live in Settings panels
import { BarStatus } from './providers/BarStatusProvider';
import { FrameworkProvider } from './providers/toolhost/frameworkProvider';
import { DevToolStore } from './providers/DevToolStore';
import { BusHost } from './providers/toolhost/busHost';
import { registerVscodeOps } from './ops';
import { registerVscodeDevToolOps } from './ops/devtoolOps';
import { fetchDevToolCatalog } from 'shared/tools/core/devToolCatalog';
import { DevToolPanelProvider } from './providers/DevToolPanelProvider';
// BillingProvider removed — billing is now a tab in AccountProvider
// AuthProvider removed — auth failures now open the Settings page directly
import { AgentManager } from './agents/agent-manager';
import { syncServiceCatalog } from './agents/services';
import { CloudAuthProvider } from './auth/CloudAuthProvider';
import { AppScreenProvider } from './providers/AppScreenProvider';
import { initDevSessionManager } from './appdev/devSessionManager';
import { ensureShell, refreshVendoredPlatform } from './appdev/appTypes';

// Extension context — set once in activate(), available via getExtensionContext()
let extensionContext: vscode.ExtensionContext;

// Core managers
let connectionManager: ConnectionManager | undefined;
let engineRegistry: EngineRegistry | undefined;
let configManager: ConfigManager | undefined;

// Provider references
let sidebar: SidebarProvider | undefined;
let pipeline: PipelineProvider | undefined;
let _htmlPages: HtmlPageProvider | undefined;
// deploy removed — functionality moved to Settings panels
let appScreen: AppScreenProvider | undefined;
let barStatus: BarStatus | undefined;

/**
 * One-time migrations for settings/files that changed between extension versions.
 * Safe to run on every startup — each migration is idempotent.
 */
async function runMigrations(context: vscode.ExtensionContext): Promise<void> {
	const logger = getLogger();
	const config = vscode.workspace.getConfiguration('rocketride');

	// Migration 2: Remove old engine directory from extensionPath (v1.0.0 stored engine inside the extension folder)
	const oldEngineDir = path.join(context.extensionPath, 'engine');
	try {
		await fs.promises.access(oldEngineDir);
		await fs.promises.rm(oldEngineDir, { recursive: true });
		logger.output(`${icons.info} Removed legacy engine directory: ${oldEngineDir}`);
	} catch {
		// Directory doesn't exist or couldn't be removed — nothing to do
	}

	// Migration 3: Flat settings keys → grouped development.* / deployment.* keys
	if (!context.globalState.get('settingsMigrationV2Done')) {
		const keyMap: Array<[string, string]> = [
			// Development
			['connectionMode', 'development.connectionMode'],
			['hostUrl', 'development.hostUrl'],
			['local.engineVersion', 'development.local.engineVersion'],
			// Deployment
			['deployTargetMode', 'deployment.connectionMode'],
			['deployHostUrl', 'deployment.hostUrl'],
			['deploy.local.engineVersion', 'deployment.local.engineVersion'],
		];

		for (const [oldKey, newKey] of keyMap) {
			const inspected = config.inspect<unknown>(oldKey);
			const migrated = config.inspect<unknown>(newKey);
			if (inspected?.globalValue !== undefined) {
				if (migrated?.globalValue === undefined) {
					await config.update(newKey, inspected.globalValue, vscode.ConfigurationTarget.Global);
				}
				await config.update(oldKey, undefined, vscode.ConfigurationTarget.Global);
			}
			if (inspected?.workspaceValue !== undefined) {
				if (migrated?.workspaceValue === undefined) {
					await config.update(newKey, inspected.workspaceValue, vscode.ConfigurationTarget.Workspace);
				}
				await config.update(oldKey, undefined, vscode.ConfigurationTarget.Workspace);
			}
		}

		// Migrate secret storage keys
		const secretMap: Array<[string, string]> = [
			['rocketride.apiKey', 'rocketride.development.apiKey'],
			['rocketride.deployApiKey', 'rocketride.deployment.apiKey'],
		];
		for (const [oldSecret, newSecret] of secretMap) {
			try {
				const value = await context.secrets.get(oldSecret);
				if (value) {
					const existing = await context.secrets.get(newSecret);
					if (!existing) {
						await context.secrets.store(newSecret, value);
					}
					await context.secrets.delete(oldSecret);
				}
			} catch {
				// Ignore — secret may not exist
			}
		}

		await context.globalState.update('settingsMigrationV2Done', true);
		logger.output(`${icons.success} Migrated settings to development/deployment groups`);
	}

	// (The old "migration 3b" — folding legacy per-connection debug flags
	// into the flat pipelineDebugOutput key — is gone WITH that key: debug
	// output is a workspace setting now, and migrating into an unread key is
	// pointless. Stale legacy debug keys sit ignored.)

	// Migration 4: Move local engine from globalStorage to per-user dir
	// Old: globalStorage/engines/server-3.2.0--abc/engine.exe + pointer files
	// New: %LOCALAPPDATA%/RocketRide/engine/engine.exe + version.json
	const oldEnginesDir = path.join(context.globalStorageUri.fsPath, 'engines');
	migrateLocalEngine(oldEnginesDir);

	// Migration 5: Convert service config.json → engine/version.json
	// Old: %PROGRAMDATA%/RocketRide/config.json + engines/server-3.2.0--abc/
	// New: %PROGRAMDATA%/RocketRide/engine/engine.exe + engine/version.json
	migrateServiceConfig();

	// NOTE: the old "migration 6" (Memento keys -> the local prefs bag) is
	// gone with the bag itself. Prefs now live in the server-side workspace,
	// and existing local values are deliberately NOT carried across — users
	// reset to defaults once.
}

/**
 * Extension activation entry point
 *
 * @param context VS Code extension context
 */
export async function activate(context: vscode.ExtensionContext): Promise<void> {
	extensionContext = context;
	const logger = getLogger();
	logger.output(`${icons.begin} Activating RocketRide extension...`);

	// Initialize config manager with context for secure storage
	configManager = ConfigManager.getInstance();
	await configManager.initialize(context);

	// Initialize cloud auth provider (registers vscode:// URI handler)
	const cloudAuth = CloudAuthProvider.getInstance();
	cloudAuth.initialize(context);
	context.subscriptions.push(cloudAuth);

	// Run one-time migrations (idempotent — safe on every startup)
	await runMigrations(context);

	// Set initial context
	vscode.commands.executeCommand('setContext', 'rocketride.connected', false);

	try {
		await vscode.window.withProgress(
			{
				location: vscode.ProgressLocation.Notification,
				title: 'Initializing RocketRide Extension',
				cancellable: false,
			},
			async (progress) => {
				//-------------------------------------
				// Load configuration
				//-------------------------------------
				logger.output(`${icons.info} Loading configuration...`);
				progress.report({ increment: 10, message: 'Loading configuration...' });
				await sleep(200);

				//-------------------------------------
				// Load status bar
				//-------------------------------------
				logger.output(`${icons.info} Loading status bar...`);
				progress.report({ increment: 20, message: 'Loading status bar...' });
				barStatus = new BarStatus(context);
				barStatus.setInitializing();

				//-------------------------------------
				// Create connection manager
				//-------------------------------------
				logger.output(`${icons.info} Creating connection manager...`);
				progress.report({ increment: 30, message: 'Creating connection manager...' });

				// --- Engine Registry + Connection Managers ---
				// One EngineManager per mode, shared across dev and deploy.
				engineRegistry = EngineRegistry.getInstance({
					localParentDir: getUserConfigDir(),
					serviceInstallDir: getSystemInstallDir(),
				});

				connectionManager = ConnectionManager.getInstance();
				connectionManager.setEngineRegistry(engineRegistry);

				const deployManager = DeployManager.getDeployInstance();
				deployManager.setEngineRegistry(engineRegistry);

				//-------------------------------------
				// Create status bar
				//-------------------------------------
				logger.output(`${icons.info} Creating status bar...`);
				progress.report({ increment: 40, message: 'Creating status providers...' });

				//-------------------------------------
				// Register tree data providers
				//-------------------------------------
				logger.output(`${icons.info} Creating tree providers...`);
				progress.report({ increment: 50, message: 'Creating tree providers...' });

				// Pinned dev-tools store — created before the sidebar (which
				// renders the tool tabs) and shared with the picker below — is
				// constructed after the bus root, which owns the prefs store it
				// reads its pins from.
				const engineConnection = ConnectionManager.getInstance();

				// SHELL BUS ROOT: this process owns the engine connection, so
				// the bus router + client broker live here. Webview realms
				// attach as spokes (SidebarProvider wires its webview on
				// resolve) and reach the engine only through request() —
				// named client.* ops, broker-owned monitors, mirrored state.
				const busHost = new BusHost(engineConnection);
				// Everything this host serves over the bus — monitor broker,
				// client overrides, the shared client table, host.* ops, the
				// settings/cloud/engine family — registers in dependency order
				// in src/ops. The returned controller is the settings pages'
				// panel-lifecycle seam (open args, polling, close semantics).
				const devTools = new DevToolStore(busHost.prefs);
				// closeWizard closes the untitled App Builder panel — appScreen
				// is constructed below; the op can only fire once it exists.
				const settingsOps = registerVscodeOps(busHost, context, { closeWizard: () => appScreen?.closeUntitled() });
				busHost.startMirrors();
				context.subscriptions.push({ dispose: () => busHost.dispose() });

				// Pipeline-family AND integration values come from the SHARED
				// workspace settings (the server-side workspace); the bridge
				// keeps ConfigManager's sync cache + the integration read seam
				// current, and fires when an integration toggle's effective
				// value changes so the stubs apply to the repo. Debounced: one
				// Save commits several toggles as individual deltas.
				let agentInstallTimer: NodeJS.Timeout | undefined;
				const onIntegrationsChanged = (): void => {
					const workspaceRoot = vscode.workspace.workspaceFolders?.[0];
					if (!workspaceRoot) return;
					if (agentInstallTimer) clearTimeout(agentInstallTimer);
					agentInstallTimer = setTimeout(() => {
						new AgentManager().installFromSettings(workspaceRoot.uri).catch((err) => {
							vscode.window.showWarningMessage(`Agent documentation install failed: ${err}`);
						});
					}, 1000);
				};
				context.subscriptions.push(
					{ dispose: attachWorkspaceSettings(busHost.prefs, ConfigManager.getInstance(), onIntegrationsChanged) },
					{ dispose: () => { if (agentInstallTimer) clearTimeout(agentInstallTimer); } },
				);

				// The HOST owns the tools' reachability topic: every frame's
				// bus peer subscribes `host:connection` (retained — a late
				// panel replays it first) so enablement is right even before
				// any tool sidebar has mounted.
				const pushHostConnection = (): void => busHost.retained.publish('host:connection', { connected: engineConnection.isConnected() });
				pushHostConnection();
				engineConnection.on('shell:statusChange', pushHostConnection);
				context.subscriptions.push({ dispose: () => engineConnection.off('shell:statusChange', pushHostConnection) });

				// Register unified sidebar webview. retainContextWhenHidden: the
				// sidebar carries live state (dev-tool sidebar mounts, their SDK
				// connections, task indicators) that must survive switching to
				// another activity-bar container (Explorer, Git, ...).
				sidebar = new SidebarProvider(context.extensionUri, context, devTools, busHost);
				const sidebarWebviewProvider = vscode.window.registerWebviewViewProvider(SidebarProvider.viewType, sidebar, {
					webviewOptions: { retainContextWhenHidden: true },
				});

				context.subscriptions.push(sidebarWebviewProvider);

				//-------------------------------------
				// Create webview providers
				//-------------------------------------
				logger.output(`${icons.info} Creating webview providers...`);
				progress.report({ increment: 60, message: 'Creating webview providers...' });

				// Settings page: a framework page (page-frame + bus ops). The
				// open command's positional args (the focus section, then an
				// action to run there: 'subscribe' opens the plan selector)
				// ride the settings controller's open-args seam.
				const settingsPage = new FrameworkProvider(context, busHost, {
					page: 'settings',
					command: 'rocketride.page.settings.open',
					viewType: 'rocketride.page.settings',
					title: 'RocketRide Settings',
					onOpen: (args) => {
						settingsOps.setOpenArgs({
							focus: typeof args[0] === 'string' ? args[0] : undefined,
							...(args[1] === 'subscribe' ? { action: 'subscribe' as const } : {}),
						});
						settingsOps.pageOpened('settings');
					},
					onClose: (userClosed) => settingsOps.pageClosed('settings', userClosed),
				});
				// Credential commands kept as thin aliases (contributed in
				// package.json): setup/update open the page; clear is a
				// host-side confirm + delete + disconnect.
				context.subscriptions.push(
					vscode.commands.registerCommand('rocketride.page.settings.setupCredentials', () => vscode.commands.executeCommand('rocketride.page.settings.open')),
					vscode.commands.registerCommand('rocketride.page.settings.updateApiKey', () => vscode.commands.executeCommand('rocketride.page.settings.open')),
					vscode.commands.registerCommand('rocketride.page.settings.clearApiKey', async () => {
						const result = await vscode.window.showWarningMessage('Are you sure you want to clear the stored API key?', 'Yes', 'No');
						if (result === 'Yes') {
							await configManager?.deleteApiKey('development');
							// Disconnect since credentials are now invalid
							void connectionManager?.disconnect();
						}
					})
				);
				// Server Monitor is a DEV TOOL now — the old page command opens
				// the tool's frame panel (palette compatibility).
				context.subscriptions.push(vscode.commands.registerCommand('rocketride.page.monitor.open', () => {
					void vscode.commands.executeCommand('rocketride.devtool.open', 'rocketride.monitor');
				}));
				// Embedded "Introduction to ..." pages (sidebar Introduction rows).
				_htmlPages = new HtmlPageProvider(context);
				// deploy removed — register redirect command so sidebar "Deploy" opens Settings
				context.subscriptions.push(vscode.commands.registerCommand('rocketride.page.deploy.open', () => vscode.commands.executeCommand('rocketride.page.settings.open', 'deployment')));
				// App Builder — a first-class DOCUMENT, .pipe-style: a custom
				// editor over the app's real <name>.rrapp file (VSCode owns tab
				// identity, dedupe, and restore-on-reload; double-clicking the
				// file in the Explorer opens the App Builder), plus the
				// watch-session manager driving the inner loop.
				appScreen = new AppScreenProvider(context, busHost);
				// The guard wrapper ships beside the bundle (staged by
				// vscode:stage-files); every dev server spawns through it so
				// it dies with this extension host.
				const devSessions = initDevSessionManager(appScreen, context.asAbsolutePath('devServerGuard.cjs'));
				context.subscriptions.push(
					vscode.window.registerCustomEditorProvider('rocketride.appBuilder', appScreen, {
						webviewOptions: { retainContextWhenHidden: true },
						supportsMultipleEditorsPerDocument: false,
					}),
					appScreen,
					{ dispose: () => devSessions.dispose() },
				);
				// Tabs that predate this host ("Developer: Restart Extension
				// Host" keeps them open but never re-resolves them) still need
				// their dev servers — reconcile against the surviving tab list.
				void appScreen.reconcileOpenTabs();
				// Framework pages: shell components in a webview, engine access
				// over the bus — the host side is just command + panel + realm.
				// Welcome: first-run onboarding. Closing it by ANY user exit
				// counts as dismissal (the settings controller persists it);
				// Save & Connect runs the first initialize+reconcile inside
				// host.settings.save{connect} before the page retires itself.
				const welcomePage = new FrameworkProvider(context, busHost, {
					page: 'welcome',
					command: 'rocketride.page.welcome.open',
					viewType: 'rocketride.page.welcome',
					title: 'Welcome to RocketRide',
					onOpen: () => settingsOps.pageOpened('welcome'),
					onClose: (userClosed) => settingsOps.pageClosed('welcome', userClosed),
				});
				// The standalone Account page is gone — Account is a Settings nav
				// group (Profile / Billing / API Keys). The old command survives
				// as a deep link so every existing caller keeps working.
				context.subscriptions.push(
					vscode.commands.registerCommand('rocketride.page.account.open', (...args: unknown[]) => {
						const sub = typeof args[0] === 'string' ? args[0] : '';
						const focus = sub === 'billing' ? 'account:billing' : sub === 'api-keys' ? 'account:keys' : 'account';
						return vscode.commands.executeCommand('rocketride.page.settings.open', focus);
					})
				);
				// Dev tools: the tool panels (MF host webviews) + the modules
				// flow's details page (README + Install/Remove — Remove also
				// closes the tool's open panel). Each registers its own command.
				const devToolPanels = new DevToolPanelProvider(context, busHost);
				// Focusing a tool's editor tab highlights its tab on the
				// sidebar strip (and shows its sidebar body).
				devToolPanels.onPanelFocused = (appId) => sidebar?.setModeExternal(`tool:${appId}`);
				// Tool sidebars follow the editor's fronted tab: the fronted
				// tool document's key, or null when a non-tool tab is active.
				devToolPanels.onActiveDocChange = (appId, docKey) => sidebar?.notifyToolActiveDoc(appId, docKey);
				// The details page is ONE tab for every module: picking another
				// module shows it in the same tab. Identity stamped as
				// data-rr-args; the tab names the module.
				const devToolReadme = new FrameworkProvider(context, busHost, {
					page: 'devtool-readme',
					command: 'rocketride.devtool.readme',
					viewType: 'rocketride.page.devToolReadme',
					title: 'Module',
					subjectKey: (args) => (typeof args[0] === 'string' ? args[0] : ''),
					// At once, from the account's own apps. A module that is
					// not on the account is named only by the catalog
					// (subjectTitle); until that answers the tab says "Module",
					// never the module's id.
					instanceTitle: (args) => {
						const apps = (connectionManager?.getClient()?.getAccountInfo()?.apps ?? []) as Array<{ id: string; name?: string }>;
						const name = apps.find((a) => a?.id === args[0])?.name;
						return name ? `Module: ${name}` : 'Module';
					},
					subjectTitle: async (args) => {
						if (!connectionManager?.isConnected()) return undefined;
						const name = (await fetchDevToolCatalog(connectionManager.getClient())).find((entry) => entry.id === args[0])?.name;
						return name ? `Module: ${name}` : undefined;
					},
					instanceArgs: (args) => ({ appId: String(args[0]) }),
				});
				// Install/Remove for the details pages — the pinned set is host
				// state; changes push to every open surface.
				registerVscodeDevToolOps(busHost.rootBus, {
					context,
					devTools,
					// The README fetch for the details page: engine origin + the
					// connection's credential (undefined when none resolves).
					engineBase: () => (connectionManager?.getHttpUrl() || '').replace(/\/$/, ''),
					authCredential: () => (connectionManager ? connectionManager.resolveAuthCredential().catch(() => undefined) : Promise.resolve(undefined)),
					closeToolPanel: (appId) => devToolPanels.close(appId),
					// The RESET is owned by the sidebar provider (it reboots the
					// sidebar's own page last) — resolved lazily: the sidebar is
					// constructed after this registration.
					refreshTools: async () => sidebar?.refreshDevTools(),
					broadcast: (op, params) => busHost.broadcastEmitOp(op, params),
				});
				context.subscriptions.push(welcomePage, settingsPage, devTools, devToolPanels, devToolReadme);

				// Register unified project editor (canvas + status + trace)
				pipeline = new PipelineProvider(context, busHost);
				const pipelineEditorRegistration = vscode.window.registerCustomEditorProvider('rocketride.page.project', pipeline, {
					webviewOptions: {
						retainContextWhenHidden: true,
					},
					supportsMultipleEditorsPerDocument: false,
				});

				//-------------------------------------
				// Register utility commands
				//-------------------------------------
				logger.output(`${icons.info} Registering utility commands...`);
				progress.report({ increment: 70, message: 'Registering commands and components...' });
				registerUtilityCommands(context);

				//-------------------------------------
				//-------------------------------------

				//-------------------------------------
				// Set up event handlers
				//-------------------------------------
				logger.output(`${icons.info} Setting up event handlers...`);
				progress.report({ increment: 90, message: 'Setting up event handlers...' });
				setupConnectionEventHandlers();

				// Add all providers to context subscriptions for proper cleanup
				context.subscriptions.push(pipelineEditorRegistration, pipeline);

				//-------------------------------------
				// Initialize connection / welcome flow
				//-------------------------------------
				vscode.commands.executeCommand('setContext', 'rocketride.loaded', true);
				vscode.commands.executeCommand('setContext', 'rocketride.connected', false);

				logger.output(`${icons.info} Initializing status bar...`);
				progress.report({ increment: 120, message: 'Setup status bar' });
				barStatus.initializeConnectionManager();
				context.subscriptions.push(barStatus);

				// Welcome is DERIVED, not a setting: it shows only while no
				// connection has ever been configured (saving Welcome/Settings
				// writes development.connectionMode globally) and the user has
				// not dismissed it (a globalState flag — the old
				// rocketride.welcomeDismissed config key sits unread).
				const connectionConfigured = vscode.workspace.getConfiguration('rocketride').inspect('development.connectionMode')?.globalValue !== undefined;
				const welcomeDismissed = connectionConfigured || context.globalState.get<boolean>('rocketride.welcomeDismissed', false);
				if (!welcomeDismissed) {
					// First run: show welcome page, don't auto-connect — NO
					// engine/connection work happens until the user confirms
					// (host.settings.save{connect} runs initialize+reconcile).
					logger.output(`${icons.info} First run detected — showing welcome page`);
					progress.report({ increment: 110, message: 'Showing welcome...' });
					barStatus.setNeedsSetup();
					FrameworkProvider.openPage('welcome');
					// No first connect begins until the user confirms: the
					// webviews may read "disconnected" as it is (R526)
					busHost.settleFirstConnect();
				} else {
					// Normal flow: initialize CMs first so they validate credentials
					// and set their connection mode. This must happen BEFORE reconcile
					// because the reconciler reads CM config checksums to decide which
					// engines need (re)starting. CMs don't connect here — they wait
					// for the engine's 'ready' event emitted during reconcile.
					logger.output(`${icons.info} Initializing connections and reconciling engines...`);
					progress.report({ increment: 110, message: 'Starting engines...' });
					barStatus.setReady();
					await connectionManager.initialize();
					// No credentials: no first connect will begin, so the webviews
					// may read "disconnected" as it is (R526)
					if (!connectionManager.hasCredentials()) busHost.settleFirstConnect();
					await deployManager.initialize();
					// Reconcile kicks off engine downloads/starts. Engines emit 'ready'
					// events which handleEngineStatus() picks up to connect the WebSocket.
					// Once it has finished, the first connect has begun (its status
					// already ended the window) or will not begin from it (R526).
					engineRegistry
						.reconcile()
						.catch((err) => {
							getLogger().error(`[ROCKETRIDE] Initial engine reconcile failed: ${String(err)}`);
						})
						.finally(() => busHost.settleFirstConnect());
				}

				//-------------------------------------
				// Auto-install agent documentation (non-blocking). Docs come
				// from the connected server (/client/docs); with no
				// connection yet, existing workspace docs are kept and the
				// sync re-runs on shell:connected.
				//-------------------------------------
				const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
				if (workspaceFolder) {
					const agentMgr = new AgentManager();
					agentMgr.autoInstall(workspaceFolder.uri).catch((error) => {
						logger.output(`${icons.warning} Auto agent integration failed: ${error}`);
					});

					// Vendor the platform packages (shell + client SDK tgzs)
					// into .rocketride/ at BOOT — offline fallbacks included —
					// so agents and scripts always find them at the well-known
					// locations without waiting for an App Builder open.
					void ensureShell(context);
				}

				//-------------------------------------
				// And done...
				//-------------------------------------
				logger.output(`${icons.info} Completed initializing`);
				progress.report({ increment: 130, message: 'Complete' });
			}
		);

		logger.output(`${icons.success} RocketRide extension activated successfully`);
	} catch (error) {
		getLogger().error(`[ROCKETRIDE] Extension activation failed with error: ${String(error)}`);
		barStatus?.setError(String(error));
		logger.output(`${icons.warning} Extension activation failed: ${error}`);

		vscode.commands.executeCommand('setContext', 'rocketride.connected', false);
		throw error;
	}
}

/**
 * Simple sleep utility for activation delays
 */
function sleep(ms: number): Promise<void> {
	return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Creates a brand-new, NAMELESS untitled pipeline document and opens it in the
 * pipeline grid editor — the standard VS Code new-file lifecycle, shared by the
 * sidebar "New pipeline" action and the File ▸ New File… picker.
 *
 * The document is deliberately path-less. A path-bearing untitled URI is
 * treated by VS Code as already destined for that file, so it silent-saves with
 * no dialog (and errors "file already exists" when the file is present). A
 * nameless untitled defers everything to first save, which is handled by the
 * scoped Ctrl+S keybinding / webview Save button → {@link savePipelineDocument}.
 */
async function createUntitledPipeline(): Promise<void> {
	// step: require an open workspace — pipelines are rooted in it.
	if (!vscode.workspace.workspaceFolders?.length) {
		vscode.window.showErrorMessage('No workspace folder open');
		return;
	}

	try {
		// step: open a NAMELESS untitled document seeded with the empty-pipeline
		// template (born dirty), then show it in the pipeline grid editor.
		const doc = await vscode.workspace.openTextDocument({ language: 'json', content: JSON.stringify({ components: [], schema: PIPELINE_FORMAT_SCHEMA }, null, 2) });
		await vscode.commands.executeCommand('vscode.openWith', doc.uri, 'rocketride.page.project');
	} catch (error) {
		vscode.window.showErrorMessage(`Failed to create pipeline: ${error}`);
	}
}

/**
 * Registers utility commands that coordinate between providers
 */
function registerUtilityCommands(context: vscode.ExtensionContext): void {
	const agentManager = new AgentManager();

	const commands = [
		vscode.commands.registerCommand('rocketride.sidebar.documentation.open', () => {
			vscode.env.openExternal(vscode.Uri.parse('https://docs.rocketride.ai/'));
		}),
		vscode.commands.registerCommand('rocketride.sidebar.connection.connect', async () => {
			try {
				await connectionManager?.connect();
			} catch (error) {
				// Surface the failure as a readable notification instead of the
				// raw command-error toast; connect() has already published the
				// DISCONNECTED/AUTH_FAILED state to the status surfaces.
				const msg = error instanceof Error ? error.message : String(error);
				vscode.window.showErrorMessage(`RocketRide: failed to connect: ${msg}`);
			}
		}),
		vscode.commands.registerCommand('rocketride.sidebar.connection.disconnect', async () => {
			try {
				await connectionManager?.disconnect();
			} catch (error) {
				const msg = error instanceof Error ? error.message : String(error);
				vscode.window.showErrorMessage(`RocketRide: failed to disconnect: ${msg}`);
			}
		}),
		vscode.commands.registerCommand('rocketride.sidebar.connection.reconnect', async () => {
			try {
				await connectionManager?.disconnect();
				await connectionManager?.connect();
			} catch (error) {
				const msg = error instanceof Error ? error.message : String(error);
				vscode.window.showErrorMessage(`RocketRide: failed to reconnect: ${msg}`);
			}
		}),
		vscode.commands.registerCommand('rocketride.page.status.open', (projectId: string, sourceId: string, _displayName?: string, run?: { controlId?: string; address?: string }) => {
			// Readonly live-task viewer — the pipeline page served with a
			// task: doc (the StatusProvider replacement). `run` names the run
			// the sidebar's row is, when it knows it.
			pipeline?.openTaskStatus(projectId, sourceId, run);
		}),
		vscode.commands.registerCommand('rocketride.app.open', (appId: string) => {
			// Fire-and-forget: a rejection has no other surface here — say it.
			appScreen?.show(appId).catch((err) => vscode.window.showErrorMessage(`Failed to open app: ${err instanceof Error ? err.message : String(err)}`));
		}),
		// New App — the UNTITLED App Builder (the wizard is the unbound
		// builder's empty state). The command keeps its historic id.
		vscode.commands.registerCommand('rocketride.app.create', () => {
			appScreen?.showUntitled();
		}),
		vscode.commands.registerCommand('rocketride.refresh', () => {
			vscode.window.showInformationMessage('RocketRide views refreshed');
		}),
		vscode.commands.registerCommand('rocketride.agents.install', async () => {
			const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
			if (!workspaceFolder) {
				vscode.window.showWarningMessage('No workspace folder open. Open a folder first.');
				return;
			}
			try {
				await agentManager.installAll(workspaceFolder.uri);
				vscode.window.showInformationMessage('RocketRide agent documentation installed successfully.');
			} catch (err) {
				vscode.window.showErrorMessage(`Failed to install agent documentation: ${err}`);
			}
		}),
		vscode.commands.registerCommand('rocketride.agents.uninstall', async () => {
			const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
			if (!workspaceFolder) {
				vscode.window.showWarningMessage('No workspace folder open. Open a folder first.');
				return;
			}
			try {
				const leftInPlace = await agentManager.uninstallAll(workspaceFolder.uri);
				if (leftInPlace) {
					// The stubs went; the docs and catalog under .rocketride were not touched
					vscode.window.showWarningMessage(`RocketRide agent stubs removed; the documentation under .rocketride was left in place: ${leftInPlace}`);
				} else {
					vscode.window.showInformationMessage('RocketRide agent documentation removed.');
				}
			} catch (err) {
				vscode.window.showErrorMessage(`Failed to remove agent documentation: ${err}`);
			}
		}),

		// ── Pipeline file commands (previously in SidebarFilesProvider) ──────────
		// Both entry points — the sidebar "New pipeline" action and the
		// File ▸ New File… picker — mint a new untitled .pipe through the
		// standard VS Code document lifecycle (see createUntitledPipeline).
		vscode.commands.registerCommand('rocketride.sidebar.files.createFile', async () => {
			await createUntitledPipeline();
		}),

		vscode.commands.registerCommand('rocketride.pipeline.new', async () => {
			await createUntitledPipeline();
		}),

		// Ctrl+S inside the grid editor (contributes.keybindings, scoped to
		// activeCustomEditorId): resolve the active custom-editor tab to its
		// backing document and run the shared save flow — in place for titled
		// files, the native OS Save dialog (defaulted into the pipelines
		// directory) for untitled ones.
		vscode.commands.registerCommand('rocketride.pipeline.save', async () => {
			const input = vscode.window.tabGroups.activeTabGroup.activeTab?.input;
			if (!(input instanceof vscode.TabInputCustom) || input.viewType !== 'rocketride.page.project') return;
			const document = vscode.workspace.textDocuments.find((d) => d.uri.toString() === input.uri.toString());
			if (!document) return;
			try {
				await savePipelineDocument(document);
			} catch (error) {
				vscode.window.showErrorMessage(`Failed to save pipeline: ${error}`);
			}
		}),

		vscode.commands.registerCommand('rocketride.sidebar.files.openFileAtLine', async (filePath: string, lineNumber?: number) => {
			if (!filePath || typeof filePath !== 'string') return;
			const line = typeof lineNumber === 'number' && lineNumber > 0 ? lineNumber : 1;
			let uri: vscode.Uri;
			if (path.isAbsolute(filePath)) {
				uri = vscode.Uri.file(filePath);
			} else {
				const folders = vscode.workspace.workspaceFolders;
				uri = folders?.length ? vscode.Uri.joinPath(folders[0].uri, filePath) : vscode.Uri.file(filePath);
			}
			try {
				const doc = await vscode.workspace.openTextDocument(uri);
				const range = new vscode.Range(line - 1, 0, line - 1, 0);
				await vscode.window.showTextDocument(doc, { selection: range, preview: false });
			} catch (e) {
				vscode.window.showErrorMessage(`Could not open ${path.basename(filePath)}: ${e}`);
			}
		}),

		vscode.commands.registerCommand('rocketride.sidebar.files.refresh', async () => {
			vscode.window.showInformationMessage('Pipeline views refreshed');
		}),

		vscode.commands.registerCommand('rocketride.cloud.logout', async () => {
			const cloudAuth = CloudAuthProvider.getInstance();
			try {
				await cloudAuth.signOut();
			} catch (error) {
				// Naming the step matters here: the credential may still be
				// stored, so the user has to know the session did NOT end.
				const msg = error instanceof Error ? error.message : String(error);
				vscode.window.showErrorMessage(`RocketRide: failed to sign out of the cloud: ${msg}`);
				return;
			}
			// A direct sign-out applies immediately — take the live cloud
			// connection down with the credential so no surface keeps showing
			// a connected session that storage no longer backs.
			try {
				await disconnectCloudConnections();
			} catch (error) {
				const msg = error instanceof Error ? error.message : String(error);
				vscode.window.showErrorMessage(`RocketRide: signed out, but the cloud connection did not close: ${msg}`);
			}
		}),

	];

	commands.forEach((command) => context.subscriptions.push(command));
}

/**
 * Sets up event handlers for cross-provider communication
 */
function setupConnectionEventHandlers(): void {
	// Pipeline data changes are now handled by SidebarProvider's event listeners

	// Re-vendor the platform packages against the freshly connected server
	// — the boot pass may have used the offline fallbacks (or a previous
	// server's packages), and the session memo would otherwise keep them.
	connectionManager?.on('shell:connected', () => {
		const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
		if (!workspaceFolder || !extensionContext) return;
		void refreshVendoredPlatform(extensionContext);

		// Sync agent docs + stubs against the freshly connected server —
		// the boot pass may have run before any connection existed (docs
		// come from GET /client/docs, never from the vsix). Hash-stamped,
		// so an unchanged bundle is a no-op.
		const agentMgr = new AgentManager();
		agentMgr.autoInstall(workspaceFolder.uri).catch((error) => {
			const logger = getLogger();
			logger.output(`${icons.warning} Agent docs sync on connect failed: ${error}`);
		});
	});

	// Sync service catalog + schemas to .rocketride/ when services are fetched.
	//
	// The ONE place a catalogue problem is reported: this listener sees every
	// update exactly once, however many editors are open. See
	// catalogueDiagnostic for what is said and what is deliberately not.
	const reportCatalogue = createCatalogueReporter();
	connectionManager?.on('shell:servicesUpdated', (payload: { services: Record<string, unknown>; version?: number; session?: number; servicesError?: string }) => {
		const diagnostic = reportCatalogue(payload);
		if (diagnostic?.level === 'error') {
			getLogger().error(diagnostic.message);
		} else if (diagnostic) {
			getLogger().output(`${icons.warning} ${diagnostic.message}`);
		}

		// Not syncing is right — an empty catalogue must not overwrite a good
		// one on disk.
		if (payload.servicesError || !payload.services || Object.keys(payload.services).length === 0) {
			return;
		}
		const workspaceFolder = vscode.workspace.workspaceFolders?.[0];
		if (!workspaceFolder) return;
		// The connection that returned this list answers for each node: once it
		// is gone (a reconnect, the SDK's own included) no definition of another
		// connection is mixed in, and the new connection's list starts its own sync
		const manager = connectionManager;
		const client = manager?.getClient();
		if (!manager || !client || payload.session === undefined) return;
		const session = payload.session;
		const isCurrent = (): boolean => manager.currentSession() === session && manager.isConnected();

		syncServiceCatalog(workspaceFolder.uri, payload.services, client, payload.version, isCurrent).catch((err) => {
			const logger = getLogger();
			logger.output(`${icons.warning} Failed to sync service catalog: ${err}`);
		});
	});
}

/**
 * Extension deactivation cleanup
 */
export async function deactivate(): Promise<void> {
	if (_htmlPages) {
		try {
			_htmlPages.dispose();
		} catch (error: unknown) {
			if (!(error instanceof Error) || error.name !== 'Canceled') {
				getLogger().error(`[ROCKETRIDE] Error disposing html pages: ${String(error)}`);
			}
		}
	}

	// Dispose engine registry (stops all engines)
	if (engineRegistry) {
		try {
			await engineRegistry.disposeAll();
		} catch (error: unknown) {
			if (!(error instanceof Error) || error.name !== 'Canceled') {
				getLogger().error(`[ROCKETRIDE] Error disposing engine registry: ${String(error)}`);
			}
		}
	}

	// Dispose connection manager (disconnects WebSocket)
	if (connectionManager) {
		try {
			await connectionManager.stop();
		} catch (error: unknown) {
			// Silently ignore cancellation errors during shutdown
			if (!(error instanceof Error) || error.name !== 'Canceled') {
				getLogger().error(`[ROCKETRIDE] Error disposing connection manager: ${String(error)}`);
			}
		}
	}

	// Dispose config manager
	if (configManager) {
		try {
			configManager.dispose();
		} catch (error: unknown) {
			// Silently ignore cancellation errors during shutdown
			if (!(error instanceof Error) || error.name !== 'Canceled') {
				getLogger().error(`[ROCKETRIDE] Error disposing config manager: ${String(error)}`);
			}
		}
	}
}

// =========================================================================
// GLOBAL VERSION CACHES — populated by ConnectionMessageHandler, read by backends
// =========================================================================
//
// These module-level caches are the single source of truth for available
// engine versions and Docker image tags. ConnectionMessageHandler fetches
// them from GitHub/GHCR and writes via the setters. Engine backends read
// from the exported arrays when resolving "latest" or "prerelease" tags
// during install/pull operations. This avoids redundant API calls and
// ensures all consumers see the same data regardless of which webview
// triggered the fetch.
// =========================================================================

/** No-op sink kept so the ops-side setter contract stays stable (no reader remains). */
export const setCachedEngineVersions = (_v: Array<{ tag_name: string; prerelease: boolean }>) => {
};

/** Cached GHCR container tags (Docker images). Populated by ConnectionMessageHandler.fetchAndBroadcastDockerTags(). */
export let cachedDockerTags: string[] = [];
/** Replaces the cached Docker tag list. Called by ConnectionMessageHandler after a successful GHCR API fetch. */
export const setCachedDockerTags = (t: string[]) => {
	cachedDockerTags = t;
};

// Export getters for provider access
export const getExtensionContext = () => extensionContext;
export const getConnectionManager = () => connectionManager;
export const getEngineRegistry = () => engineRegistry;
export const getPipelineProvider = () => pipeline;
