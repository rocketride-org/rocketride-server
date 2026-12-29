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
 * ConnectionManager — centralized connection manager for the RocketRide VS Code
 * extension.
 *
 * Owns a single persistent RocketRideClient (created once, never destroyed
 * except at dispose). The SDK's persist mode handles all reconnection and
 * monitor resubscription automatically.
 *
 * Delegates backend lifecycle to a BaseManager subclass per mode:
 *   LocalManager  — install/start engine, connect client with retries
 *   RemoteManager — validate credentials, connect client
 *
 * Subclass pattern:
 *   DeployManager extends this class with its own singleton, overriding the
 *   getEffective*() config accessors to read deploy-specific settings
 *   (deployTargetMode, deployHostUrl, deployApiKey, etc.).  Both singletons
 *   coexist — one for the dev connection, one for the deploy connection.
 *
 * Members marked `protected` are intended for DeployManager overrides.
 * Members marked `private` are internal implementation details.
 */

import * as vscode from 'vscode';
import { EventEmitter } from 'events';
import { RocketRideClient, DAPMessage, TraceType, AuthenticationException, LoginAttemptCancelledError } from 'rocketride';
import { ConfigManager, type ConnectionMode, type ConnectionGroup, type ConnectionGroupConfig } from '../config';
import { EngineRegistry, EngineManager, type EngineStatusEvent } from '../engine';
import { getUserConfigDir, getSystemInstallDir } from '../engine/config/config-migration';
import { getLogger, safeJSONStringify } from '../shared/util/output';
import { icons } from '../shared/util/icons';
import { ConnectionStatus, ConnectionState } from '../shared/types';
import { connectionModeRequiresApiKey, connectionModeUsesOAuth, credentialRefused } from '../shared/util/connectionModeAuth';
import { applyManagedComments, envKeysForGroup, mergeEnvText, resolveConnectionEnv } from '../shared/util/envFile';
import { getIdeName } from '../shared/util/ide';
import { CloudAuthProvider } from '../auth/CloudAuthProvider';
import { CONTAINER_APIKEY } from '../engine/docker/docker-manager';
import { engineReadyWithoutAddressStatus, engineStartEndStatus } from './engineStartFailure';
import { PresentedCredential } from './presentedCredential';
import { ConnectionGenerationController, GenerationOwnedOperationSlot } from 'shared/utils/connectionGeneration';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Foreground connect timeout — applied to the transport dial AND the auth
 *  request (the SDK uses the caller timeout for both), replacing the SDK's
 *  180s transport default and unbounded auth request. */
const CONNECT_TIMEOUT_MS = 30_000;

/** Retry backoff for failed connect attempts: doubles per failure up to the cap. */
const RETRY_BASE_DELAY_MS = 2_000;
const RETRY_MAX_DELAY_MS = 30_000;

export class ConnectionManager extends EventEmitter {
	private static instance: ConnectionManager;

	// Core connection components
	protected client!: RocketRideClient;
	protected engineRegistry?: EngineRegistry;
	/** URI provided by engine when ready. */
	protected engineUri?: string;
	/** The engine mode we're currently connected to (set on connect, cleared on disconnect). */
	protected connectedMode?: ConnectionMode;
	protected configManager = ConfigManager.getInstance();
	protected logger = getLogger();

	// Connection state tracking
	protected connectionStatus: ConnectionStatus = {
		state: ConnectionState.DISCONNECTED,
		connectionMode: 'local',
		hasCredentials: false,
	};

	// Retry scheduling for failed connect attempts. Non-auth failures retry
	// with backoff until superseded (config change, explicit disconnect,
	// engine event, success); auth failures stop and open the settings page.
	private retryTimer?: NodeJS.Timeout;
	private retryDelayMs = RETRY_BASE_DELAY_MS;
	// True once the saturated-backoff notice has been written for this retry
	// regime, so the steady-state cycle logs once instead of every round.
	private retrySaturatedLogged = false;

	// Debounce timer for configuration changes
	private configChangeTimeout?: NodeJS.Timeout;
	private engineStatusHandler?: (event: EngineStatusEvent & { mode?: ConnectionMode }) => void;
	private connectionGeneration = new ConnectionGenerationController();
	/** The credential the live connection presented, with its attempt: what resolveAuthCredential answers. */
	private readonly presentedCredential = new PresentedCredential();
	// The credential of the newest connect attempt, and the one the server last
	// refused. A refusal is a fact about that credential: it ends when a
	// connection succeeds, and it no longer describes a session that has since
	// been replaced or removed (see isCredentialRefused).
	private attemptedCredential = '';
	private rejectedCredential = '';

	// Resource cleanup tracking
	protected disposables: vscode.Disposable[] = [];
	protected isDisposing: boolean = false;

	// Services list cache (summaries + the deduplicated icon table that
	// each summary's `icon` id points into — cached together because the
	// ids are only meaningful within the response they arrived in)
	private cachedServices: Record<string, unknown> | null = null;
	private cachedIcons: Record<string, string> | null = null;
	private cachedServicesError: string | null = null;
	private servicesRefresh = new GenerationOwnedOperationSlot();
	// Counts every connect and disconnect the SDK reports, the ones of its own
	// reconnects included: work bound to one connection (the workspace catalog
	// sync) compares it to know the connection it started on is still the one
	private sessionCount = 0;

	/** Which settings group this connection reads from. */
	public readonly group: ConnectionGroup;

	protected constructor(group: ConnectionGroup = 'development') {
		super();
		this.group = group;
		this.client = this.createClient();
		this.setupConfigurationListener();
		this.setupCloudAuthListener();
	}

	/**
	 * Keeps hasCredentials truthful when the stored cloud session changes
	 * outside a config write (sign-in committed on save, sign-out, staged
	 * changes) — token storage is not part of VS Code configuration, so the
	 * config-change listener never sees it.
	 */
	private setupCloudAuthListener(): void {
		const cloudAuth = CloudAuthProvider.getInstance();
		const handler = () => {
			this.updateCredentialsStatus().catch(() => {
				/* best effort */
			});
			void this.blankEnvOnSignOut();
		};
		cloudAuth.onDidChange.on('changed', handler);
		this.disposables.push({ dispose: () => cloudAuth.onDidChange.removeListener('changed', handler) });
	}

	/**
	 * Blanks this group's `.env` credential when its cloud session ends — a
	 * dead-but-plausible token on disk is an agent trap, while an empty value
	 * fails honestly. The URI line stays (it still names the intended server),
	 * and groups whose mode does not use OAuth are untouched.
	 *
	 * @param modeOverride - The mode to judge OAuth-ness by; defaults to this
	 *                       group's own resolved mode (the shared-mode deploy
	 *                       manager passes the DEV mode, since its pair mirrors
	 *                       the dev session).
	 */
	protected async blankEnvOnSignOut(modeOverride?: ConnectionMode): Promise<void> {
		try {
			const mode = modeOverride ?? this.getResolvedConnectionMode();
			if (!connectionModeUsesOAuth(mode)) return;
			if (await CloudAuthProvider.getInstance().getToken()) return;

			const workspaceRoot = vscode.workspace.workspaceFolders?.[0]?.uri;
			if (!workspaceRoot) return;
			await ConnectionManager.runExclusiveEnvWrite(async () => {
				const envUri = vscode.Uri.joinPath(workspaceRoot, '.env');
				let existing = '';
				try {
					existing = Buffer.from(await vscode.workspace.fs.readFile(envUri)).toString('utf8');
				} catch {
					return; // no .env — nothing to blank
				}

				const { apiKeyKey } = envKeysForGroup(this.group);
				const merged = mergeEnvText(existing, { [apiKeyKey]: '' });
				if (merged !== existing) {
					await vscode.workspace.fs.writeFile(envUri, Buffer.from(merged, 'utf8'));
					this.logger.output(`${icons.info} Cleared ${apiKeyKey} in .env (signed out)`);
				}
			});
		} catch {
			// Best-effort — sign-out handling must never throw.
		}
	}

	/**
	 * Whether the server refused the credential this connection would present
	 * now (the cloud session, the API key, or the key the mode connects with):
	 * the connection presented it and was rejected, and no connection has
	 * succeeded since. False once that credential is replaced or removed.
	 *
	 * @returns True while the current credential is one the server refused.
	 */
	public async isCredentialRefused(): Promise<boolean> {
		if (!this.rejectedCredential) return false;
		let current: string;
		try {
			current = await this.credentialToPresent();
		} catch {
			// Nothing to present (signed out): no credential is refused
			return false;
		}
		return credentialRefused({ refused: this.rejectedCredential, current });
	}

	/** This group's resolved connection mode ('local' when unset/shared). */
	public getResolvedConnectionMode(): ConnectionMode {
		return this.getGroupConfig().connectionMode ?? 'local';
	}

	public static getInstance(): ConnectionManager {
		if (!ConnectionManager.instance) {
			ConnectionManager.instance = new ConnectionManager('development');
		}
		return ConnectionManager.instance;
	}

	/**
	 * Sets the shared engine registry. Called by extension activation.
	 */
	public setEngineRegistry(registry: EngineRegistry): void {
		this.engineRegistry = registry;
		// Listen for engine status events from any engine in the registry
		this.engineStatusHandler = (event: EngineStatusEvent & { mode?: ConnectionMode }) => {
			this.handleEngineStatus(event);
		};
		this.engineRegistry.on('status', this.engineStatusHandler);
	}

	/**
	 * Tears down and disconnects. Called on extension deactivation.
	 */
	public async stop(): Promise<void> {
		await this.disconnect();
		// Registry disposal is handled by extension.ts, not here
	}

	/**
	 * Whether this manager should react to engine status events.
	 * Overridden by DeployManager to return false in shared mode.
	 */
	protected shouldHandleEngineStatus(): boolean {
		return true;
	}

	/** The engine mode this manager connects to: its group's mode, else the development mode, else 'local'. */
	private targetEngineMode(): ConnectionMode {
		return this.getGroupConfig().connectionMode ?? this.configManager.getConfig().development.connectionMode ?? 'local';
	}

	/**
	 * Handles status events from EngineManager.
	 * When engine is 'ready', initiates WebSocket connection.
	 * When engine errors or goes idle, updates connection status.
	 */
	private handleEngineStatus(event: EngineStatusEvent & { mode?: ConnectionMode }): void {
		if (this.isDisposing) return;
		if (!this.shouldHandleEngineStatus()) return;

		switch (event.phase) {
			case 'working': {
				// Show engine progress (downloading, extracting, starting) in connection status.
				// Only for events targeting this CM's configured mode.
				const targetMode = this.getGroupConfig().connectionMode ?? this.configManager.getConfig().development.connectionMode ?? 'local';
				if (event.mode === targetMode) {
					this.updateConnectionStatus({
						state: ConnectionState.CONNECTING,
						progressMessage: event.message,
						progressLogLine: event.logLine,
					});
				}
				break;
			}

			case 'idle':
			case 'error':
				// Nothing connected yet: a start for this manager's mode that ended
				// without a connection (a FIRST start that failed) settles the status
				// instead of leaving the start's 'connecting' for good
				if (!this.connectedMode) {
					const ended = engineStartEndStatus({ phase: event.phase === 'error' ? 'error' : 'idle', mode: event.mode, error: event.error, message: event.message }, { targetMode: this.targetEngineMode(), state: this.connectionStatus.state });
					if (ended) this.updateConnectionStatus({ ...ended, state: ConnectionState.DISCONNECTED, progressMessage: undefined, progressLogLine: undefined });
					return;
				}
				// Only act if this event is for the engine we're currently connected to.
				// Ignore events from other modes (e.g., docker event while connected to local).
				if (event.mode !== this.connectedMode) return;

				{
					// Invalidate BEFORE tearing down so an in-flight connect attempt
					// cannot publish through the connection this event just retired.
					const generation = this.invalidateConnectionAttempts();
					// The engine is gone — retrying the WebSocket is pointless
					// until the registry reports 'ready' again.
					this.cancelConnectRetry();
					this.connectedMode = undefined;
					this.engineUri = undefined;
					this.client?.disconnect().catch(() => {
						/* best effort */
					});
					if (event.phase === 'error') {
						this.updateConnectionStatus({
							state: ConnectionState.DISCONNECTED,
							lastError: event.error ?? event.message,
							progressLogLine: undefined,
						});
					} else {
						this.updateConnectionStatus({
							state: ConnectionState.DISCONNECTED,
							progressLogLine: undefined,
						});
					}
					if (this.isCurrentConnectionGeneration(generation)) {
						this.emit('shell:disconnected');
					}
				}
				break;

			case 'ready': {
				// Only connect if this 'ready' event is for the engine mode we're
				// configured to use. The registry may manage multiple engines but
				// each CM only cares about its own group's active mode.
				const rawMode = this.getGroupConfig().connectionMode;
				const effectiveMode = rawMode ?? this.configManager.getConfig().development.connectionMode ?? 'local';

				if (event.mode !== effectiveMode) return;
				if (!event.uri) {
					// No address to connect to: settle the start's 'connecting' rather than leave it
					const ended = engineReadyWithoutAddressStatus(event, { targetMode: effectiveMode, connectedMode: this.connectedMode, state: this.connectionStatus.state });
					if (ended) this.updateConnectionStatus({ ...ended, state: ConnectionState.DISCONNECTED, progressMessage: undefined, progressLogLine: undefined });
					return;
				}

				// Already connected to this URI — no-op. Connected means signed
				// in (isConnected()), not merely that the client's socket is
				// open: after a refused login the persistent client keeps an
				// unauthenticated socket open, and treating that as connected
				// left a saved fresh sign-in with no connect attempt at all.
				if (this.engineUri === event.uri && this.isConnected()) return;

				const generation = this.beginConnectionAttempt();
				this.connectedMode = event.mode;
				this.engineUri = event.uri;
				this.connectToEngine(event.uri, generation).catch((err) => {
					// A superseded/cancelled attempt must not publish its failure.
					if (!this.isCurrentConnectionAttempt(generation) || err instanceof LoginAttemptCancelledError) return;
					const msg = err instanceof Error ? err.message : String(err);
					this.logger.output(`${icons.error} Failed to connect to engine: ${msg}`);
					this.connectedMode = undefined;
					// A foreground auth rejection surfaces here (the SDK only
					// routes BACKGROUND rejections through onConnectError) —
					// publish AUTH_FAILED and open the settings page, same as
					// the background path. Non-auth failures retry with backoff.
					if (err instanceof AuthenticationException) {
						this.rejectedCredential = this.attemptedCredential;
						this.updateConnectionStatus({ state: ConnectionState.AUTH_FAILED, lastError: msg });
						vscode.commands.executeCommand('rocketride.page.settings.open', this.group);
					} else {
						this.updateConnectionStatus({ state: ConnectionState.DISCONNECTED, lastError: msg });
						this.scheduleConnectRetry(generation);
					}
				});
				break;
			}
		}
	}

	/**
	 * Connects the WebSocket client to the engine at the given URI.
	 *
	 * Auth resolution strategy (in priority order):
	 *   1. Cloud mode -> OAuth token from CloudAuthProvider
	 *   2. On-prem mode -> API key from secure storage
	 *   3. Docker -> always CONTAINER_APIKEY, the key the extension starts the container with (docker mode has no key setting)
	 *   4. Local/service -> configured API key, else the default key MYAPIKEY (self-hosted, loopback only)
	 *
	 * @param uri - The WebSocket URI to connect to (from EngineManager 'ready' event).
	 * @throws If cloud mode and no token is available (user must sign in).
	 */
	private async connectToEngine(uri: string, generation = this.beginConnectionAttempt()): Promise<void> {
		if (!this.isCurrentConnectionAttempt(generation)) return;
		this.updateConnectionStatus({ state: ConnectionState.CONNECTING, progressMessage: 'Connecting...' });

		const mode = this.getGroupConfig().connectionMode ?? 'local';
		const auth = await this.credentialToPresent();
		// Credential resolution awaited — a newer attempt may have started since.
		if (!this.isCurrentConnectionAttempt(generation)) return;

		// Hand callback publication rights to this attempt immediately before
		// the SDK call so stale onConnected/onDisconnected callbacks go silent.
		if (!this.connectionGeneration.activateAttemptCallbacks(generation)) return;
		// Hold the credential with this attempt BEFORE the SDK call: the
		// connected event fires inside it, and whoever answers on that event
		// must get this connection's credential, not the store's
		this.presentedCredential.present(generation, auth);
		this.attemptedCredential = auth;
		await this.client.connect(auth, { uri, timeout: CONNECT_TIMEOUT_MS });
		if (!this.isCurrentConnectionAttempt(generation)) return;
		// onConnected callback in createClient() handles state update

		// Persist the resolved engine URI + key to the workspace .env so the
		// RocketRide SDK/CLI can drive the same (self-hosted) engine. Best-effort:
		// a failure here must never break an otherwise-successful connection.
		await this.syncEnvFile(mode, auth, generation);
	}

	/**
	 * Schedules a retry after a failed connect attempt. Bound to the failed
	 * attempt's generation: any newer lifecycle (config change, explicit
	 * disconnect, engine event, manual connect) supersedes the pending retry.
	 * The newest failure always owns the retry slot.
	 */
	private scheduleConnectRetry(generation: number): void {
		if (this.isDisposing) return;
		this.cancelConnectRetry();
		const delay = this.retryDelayMs;
		const saturated = delay >= RETRY_MAX_DELAY_MS;
		this.retryDelayMs = Math.min(this.retryDelayMs * 2, RETRY_MAX_DELAY_MS);
		// Retrying indefinitely is deliberate: an engine started AFTER the
		// extension must be picked up without the user reconnecting by hand.
		// The log line is what needs bounding — once the backoff saturates,
		// say so once rather than writing the same line every 30 seconds for
		// as long as the window stays open.
		if (!saturated) {
			this.logger.output(`${icons.info} Retrying connection in ${Math.round(delay / 1000)}s...`);
		} else if (!this.retrySaturatedLogged) {
			this.retrySaturatedLogged = true;
			this.logger.output(`${icons.info} Still retrying every ${Math.round(delay / 1000)}s — this continues until the server answers.`);
		}
		this.retryTimer = setTimeout(() => {
			this.retryTimer = undefined;
			if (this.isDisposing || !this.isCurrentConnectionGeneration(generation)) return;
			// connect() publishes its own failure state and schedules the next
			// retry, so a rejection here needs no additional handling.
			this.connect().catch(() => {
				/* published by connect() */
			});
		}, delay);
	}

	/** Cancels any pending connect retry. */
	private cancelConnectRetry(): void {
		if (this.retryTimer) {
			clearTimeout(this.retryTimer);
			this.retryTimer = undefined;
		}
	}

	/** Start a new connection attempt generation (invalidates older attempts). */
	protected beginConnectionAttempt(): number {
		return this.connectionGeneration.beginAttempt();
	}

	/** Invalidate ALL attempts (disconnect/dispose/config change paths); the presented credential goes with them. */
	private invalidateConnectionAttempts(): number {
		this.presentedCredential.clear();
		return this.connectionGeneration.invalidateAttempts();
	}

	/** True while `generation` is still the active connection attempt. */
	private isCurrentConnectionAttempt(generation: number | undefined): boolean {
		return this.connectionGeneration.isCurrentAttempt(generation) && !this.isDisposing;
	}

	/** True while `generation` is the newest lifecycle generation of any kind. */
	private isCurrentConnectionGeneration(generation: number): boolean {
		return this.connectionGeneration.isCurrentGeneration(generation) && !this.isDisposing;
	}

	/**
	 * The live connection's auth credential: the one this connection
	 * presented at connect, held with the attempt that presented it. It
	 * serves as the session handoff for embedded previews (the App Builder
	 * passes it into the preview shell so apps that require authentication
	 * render with a real signed-in session + live connection), the dev-tool
	 * README fetch, and the shared-mode deploy mirror.
	 *
	 * Never read from the stored sign-in: during an account switch the
	 * store already holds the next account's token while this connection is
	 * still the previous account's, and the identity every caller pairs this
	 * with is the connection's. A reconnect presents, and so replaces, both.
	 *
	 * @throws When there is no live connection (none is answered, not the stored token).
	 */
	public async resolveAuthCredential(): Promise<string> {
		const credential = this.presentedCredential.of({
			attempt: this.isDisposing ? undefined : this.connectionGeneration.activeGeneration,
			// This manager's OWN connection (isConnected() is proxied to the
			// dev connection by a shared-mode DeployManager)
			connected: this.connectionStatus.state === ConnectionState.CONNECTED && this.client?.isConnected() === true,
		});
		if (!credential) throw new Error('Not connected to RocketRide: there is no live connection credential.');
		return credential;
	}

	/**
	 * Resolves the credential a connect presents — the OAuth token for cloud
	 * modes, the configured API key otherwise (default key for self-hosted).
	 * Read from the stored sign-in and settings, so it is used only to
	 * connect; answers go through {@link resolveAuthCredential}.
	 *
	 * @throws If cloud mode and no token is available (user must sign in).
	 */
	private async credentialToPresent(): Promise<string> {
		const groupConfig = this.getGroupConfig();
		const mode = groupConfig.connectionMode ?? 'local';

		// Resolve auth credential — each mode has different auth requirements
		if (connectionModeUsesOAuth(mode)) {
			const cloudAuth = CloudAuthProvider.getInstance();
			const token = await cloudAuth.getToken();
			if (!token) throw new Error('Please sign in to RocketRide Cloud to connect.');
			return token;
		}
		if (connectionModeRequiresApiKey(mode) && groupConfig.apiKey) {
			return groupConfig.apiKey;
		}
		// Docker: the extension creates the container with CONTAINER_APIKEY and owns it
		// (docker-manager.ts publishes it on 127.0.0.1 only). Docker mode has no key
		// setting, so a groupConfig.apiKey seen here is left over from onprem mode and
		// would not match the container.
		if (mode === 'docker') return CONTAINER_APIKEY;
		// Local, service: use default key
		return groupConfig.apiKey || 'MYAPIKEY';
	}

	/**
	 * Writes this group's `.env` pair — ROCKETRIDE_URI/ROCKETRIDE_APIKEY for
	 * the development connection, ROCKETRIDE_DEPLOY_URI/ROCKETRIDE_DEPLOY_APIKEY
	 * for the deployment target — preserving existing comments and user
	 * variables, and maintaining the managed doctrine comment above each pair.
	 *
	 * Every mode writes, cloud included: the cloud credential is the same
	 * persistent rr_* key this connection just authenticated with, so the
	 * SDK/CLI can drive the same server. Uses the resolved engine URI
	 * (getHttpUrl() — the real, possibly dynamic local port) unless
	 * `httpUrlOverride` is given (shared-mode deploy mirroring). No-op when no
	 * workspace is open; skips the write when the file already matches, so
	 * reconnects don't churn `.env`.
	 */
	protected async syncEnvFile(mode: ConnectionMode, apiKey: string, generation: number, httpUrlOverride?: string): Promise<void> {
		const updates = resolveConnectionEnv({
			group: this.group,
			mode,
			httpUrl: httpUrlOverride ?? this.getHttpUrl(),
			apiKey,
		});
		if (!updates) return;
		await this.writeEnvUpdates(updates, generation);
	}

	/**
	 * Serializes EVERY `.env` read-merge-write across ALL connection manager
	 * instances. The dev manager and the deploy manager are separate
	 * singletons syncing the same file around the same connection moments —
	 * without one shared lock, one manager's write can be based on a stale
	 * read and silently drop the other's freshly written pair.
	 */
	private static envWriteChain: Promise<unknown> = Promise.resolve();
	private static runExclusiveEnvWrite<T>(fn: () => Promise<T>): Promise<T> {
		const run = ConnectionManager.envWriteChain.then(fn, fn);
		ConnectionManager.envWriteChain = run.catch(() => undefined);
		return run;
	}

	/**
	 * The one writer for this instance's `.env` updates: per-generation
	 * serialization (an older sync never overwrites a newer attempt's view)
	 * wrapped in the cross-instance lock above, preserving user comments and
	 * unrelated variables, and maintaining the managed doctrine comments.
	 */
	protected async writeEnvUpdates(updates: Record<string, string>, generation: number): Promise<void> {
		await this.connectionGeneration.serializeAttemptPublication(generation, async (isCurrent) => {
			await ConnectionManager.runExclusiveEnvWrite(async () => {
				try {
					if (!isCurrent()) return;
					const workspaceRoot = vscode.workspace.workspaceFolders?.[0]?.uri;
					if (!workspaceRoot) return;

					const envUri = vscode.Uri.joinPath(workspaceRoot, '.env');
					let existing = '';
					try {
						existing = Buffer.from(await vscode.workspace.fs.readFile(envUri)).toString('utf8');
					} catch (err) {
						if (!(err instanceof vscode.FileSystemError && err.code === 'FileNotFound')) {
							throw err;
						}
						// .env doesn't exist yet — it will be created.
					}
					if (!isCurrent()) return;

					const merged = applyManagedComments(mergeEnvText(existing, updates));
					if (merged === existing) {
						return;
					}

					await vscode.workspace.fs.writeFile(envUri, Buffer.from(merged, 'utf8'));
					if (isCurrent()) {
						this.logger.output(`${icons.success} Synced ${Object.keys(updates).join('/')} to .env`);
					}
				} catch (err) {
					if (isCurrent()) this.logger.error(`Failed to sync .env: ${err}`);
				}
			});
		});
	}

	// =========================================================================
	// CONFIGURATION
	// =========================================================================

	protected setupConfigurationListener(): void {
		const disposable = this.configManager.onConfigurationChanged((_config) => {
			if (this.isDisposing) {
				return;
			}

			// Debounce: handles direct settings.json edits or individual
			// config changes from outside the Settings UI.
			if (this.configChangeTimeout) {
				clearTimeout(this.configChangeTimeout);
			}
			this.configChangeTimeout = setTimeout(() => {
				this.configChangeTimeout = undefined;
				void this.handleConfigurationChanged();
			}, 300);
		});

		this.disposables.push(disposable);
	}

	protected async handleConfigurationChanged(): Promise<void> {
		if (this.isDisposing) {
			return;
		}

		// A config change retires every older connection lifecycle first, so a
		// half-finished connect can't publish into the reconfigured connection.
		const generation = this.invalidateConnectionAttempts();
		this.cancelConnectRetry();
		this.retryDelayMs = RETRY_BASE_DELAY_MS;
		this.retrySaturatedLogged = false;
		this.logger.output(`${icons.info} Configuration changed, reconnecting...`);
		await this.updateCredentialsStatus(generation);
		if (!this.isCurrentConnectionGeneration(generation)) return;

		// Full cycle: disconnect old manager → validate config → reconcile
		if (!(await this.disconnectForGeneration(generation))) return;
		await this.initializeForGeneration(generation);
		if (!this.isCurrentConnectionGeneration(generation)) return;

		// Ask the registry to reconcile — for config-only changes (e.g.,
		// rotating credentials) the engine may already be 'ready' and will
		// re-emit its status, triggering handleEngineStatus → connectToEngine.
		if (this.engineRegistry) {
			await this.engineRegistry.reconcile();
		}
	}

	/**
	 * Applies a configuration change NOW: cancels any debounced handler and
	 * runs the transition directly.
	 *
	 * The Settings save path MUST call this (on the DeployManager): its
	 * batched write suppresses every config-change event, so the debounced
	 * handler never schedules and the shared↔independent deploy transition
	 * would silently not happen. (It historically rode the post-batch
	 * `welcomeDismissed` config write — gone since Welcome dismissal moved
	 * to globalState — leaving a disconnected engine's client reconnecting
	 * to a dead port forever.)
	 */
	public async applyConfigurationChange(): Promise<void> {
		this.cancelPendingConfigChange();
		await this.handleConfigurationChanged();
	}

	/**
	 * Cancels any pending debounced config-change handler.
	 *
	 * Called by the settings save op (ops/settingsOps.ts) after
	 * applyAllSettings() but before reconcile, so any debounced handler a
	 * config write queued doesn't race with the reconciler's engine restart
	 * and CM reconnection sequence.
	 */
	public cancelPendingConfigChange(): void {
		if (this.configChangeTimeout) {
			clearTimeout(this.configChangeTimeout);
			this.configChangeTimeout = undefined;
		}
	}

	// =========================================================================
	// CONFIG ACCESSORS (reads from this.group — no overrides needed)
	// =========================================================================

	/** Returns the per-group config for this connection. */
	public getGroupConfig(): ConnectionGroupConfig {
		return this.configManager.getConfig()[this.group];
	}

	/** Returns the connection mode for this connection's group. */
	public getConnectionMode(): ConnectionMode | null {
		return this.getGroupConfig().connectionMode;
	}

	// =========================================================================
	// INITIALIZATION
	// =========================================================================

	/**
	 * Validates config and updates credential status.
	 * Does NOT start engines or connect — the EngineRegistry reconciler
	 * handles engine lifecycle, and handleEngineStatus() connects the
	 * WebSocket when an engine emits 'ready'.
	 */
	public async initialize(): Promise<void> {
		await this.initializeForGeneration();
	}

	/** initialize() body, skippable when a newer generation took over mid-await. */
	private async initializeForGeneration(generation?: number): Promise<void> {
		if (this.isDisposing) return;
		if (generation !== undefined && !this.isCurrentConnectionGeneration(generation)) return;

		await this.updateCredentialsStatus(generation);
		if (generation !== undefined && !this.isCurrentConnectionGeneration(generation)) return;

		const errors = this.configManager.validateGroupConfig(this.group);
		if (errors.length > 0) {
			this.logger.output(`${icons.error} Configuration errors: ${errors.join(', ')}`);
			this.updateConnectionStatus({
				state: ConnectionState.DISCONNECTED,
				lastError: errors.join(', '),
			});
			return;
		}

		this.updateConnectionStatus({
			connectionMode: this.getConnectionMode() ?? 'local',
		});
	}

	// =========================================================================
	// CLIENT (created once, lives forever, persist: true)
	// =========================================================================

	protected createClient(): RocketRideClient {
		const client = new RocketRideClient({
			persist: true,
			module: 'CONN-EXT',
			clientName: getIdeName(),
			clientVersion: vscode.extensions.getExtension('rocketride.rocketride')?.packageJSON?.version,
			onTrace: (traceType: number, message: any) => {
				if (traceType === TraceType.Request) {
					this.logger.output(`${icons.send} ${message.command} ${safeJSONStringify(message.arguments ?? {})}`);
				} else if (traceType === TraceType.Success) {
					this.logger.output(`${icons.receive} ${message.command} ${safeJSONStringify(message.body ?? {})}`);
				} else {
					this.logger.output(`${icons.error} ${message.command} ${message.message ?? 'failed'}`);
				}
			},
			onEvent: async (message: DAPMessage) => {
				const generation = this.connectionGeneration.callbackGeneration;
				if (!this.connectionGeneration.isCurrentCallback(generation) || this.isDisposing) return;

				// Server output events are NOT mirrored into an output channel:
				// the task's Log pane (fed by the same events via shell:event)
				// is the console now — a second copy in the Output panel was
				// redundant. Non-output apaevt_* still log as diagnostics.
				if (message.event?.startsWith('apaevt_')) {
					this.logger.output(`${icons.info} ${message.event}: ${safeJSONStringify(message.body)}`);
				}

				// Transform apaext_account into a dedicated shell:accountUpdate
				// event — don't also emit it as a generic shell:event to avoid
				// duplicate handling downstream
				if (message.event === 'apaext_account' && message.body) {
					this.emit('shell:accountUpdate', message.body);
					return;
				}

				// The user's default org changed — a pure notification: the
				// server never swaps a live connection's identity in place, so
				// adopting the new org requires a fresh login handshake.
				// Reconnect; the new session resolves the new default org and
				// the CONNECTED status fan-out re-syncs every provider.
				if (message.event === 'apaext_org_changed') {
					this.logger.output(`${icons.info} Default org changed — reconnecting to adopt the new org`);
					// Deferred: disconnect() tears down the client that is
					// dispatching this very callback.
					setTimeout(() => {
						this.reconnectForOrgChange().catch((err) => {
							this.logger.error(`Reconnect after org change failed: ${err}`);
						});
					}, 0);
					return;
				}

				this.emit('shell:event', message);
			},
			onConnected: async () => {
				this.sessionCount++;
				const generation = this.connectionGeneration.callbackGeneration;
				if (!this.connectionGeneration.isCurrentCallback(generation) || this.isDisposing) return;
				// Success ends the retry regime and re-arms the backoff.
				this.cancelConnectRetry();
				this.retryDelayMs = RETRY_BASE_DELAY_MS;
				this.retrySaturatedLogged = false;
				this.rejectedCredential = '';
				this.updateConnectionStatus({
					state: ConnectionState.CONNECTED,
					lastError: undefined,
					progressMessage: undefined,
					progressLogLine: undefined,
				});
				this.logger.output(`${icons.success} Connected to RocketRide server`);
				this.emit('shell:connected');

				// Fetch and cache services list
				this.refreshServices(generation).catch((err) => {
					this.logger.error(`Failed to fetch services on connect: ${err}`);
				});
			},
			onDisconnected: async (reason?: string, hasError?: boolean) => {
				this.sessionCount++;
				const generation = this.connectionGeneration.callbackGeneration;
				if (!this.connectionGeneration.isCurrentCallback(generation) || this.isDisposing) return;
				this.logger.output(`${icons.warning} WebSocket disconnected (reason: ${reason ?? 'unknown'}, error: ${hasError ?? false})`);
				this.clearServicesCache();
				// Don't overwrite AUTH_FAILED — the user needs to see the sign-in prompt,
				// not a misleading "Connecting..." spinner.
				if (this.connectionStatus.state !== ConnectionState.AUTH_FAILED) {
					this.updateConnectionStatus({ state: ConnectionState.CONNECTING });
				}
				this.emit('shell:disconnected');
			},
			onConnectError: async (error: Error) => {
				const generation = this.connectionGeneration.callbackGeneration;
				if (!this.connectionGeneration.isCurrentCallback(generation) || this.isDisposing || error instanceof LoginAttemptCancelledError) return;
				// Auth rejection: stop retrying and open the auth page so the
				// user can fix credentials.
				if (error instanceof AuthenticationException) {
					this.logger.output(`${icons.error} Authentication failed: ${error.message}`);

					// Stop the client's auto-reconnect loop so it doesn't keep
					// retrying with stale credentials. The reconcile path will
					// call connectToEngine() with fresh credentials after the
					// user fixes them in Settings and saves.
					this.client.disconnect().catch(() => {
						/* best effort */
					});

					// The stored cloud session is deliberately KEPT: a rejection
					// can be transient (server restart, auth backend hiccup,
					// per-socket attempt cap) and the token slot is shared by
					// both connection groups — deleting it here signed the user
					// out of everything on any hiccup. Recovery is a fresh
					// sign-in from Settings, which stages a new session and
					// reconnects on Save.

					this.rejectedCredential = this.attemptedCredential;
					this.updateConnectionStatus({
						state: ConnectionState.AUTH_FAILED,
						lastError: error.message,
						progressMessage: undefined,
						progressLogLine: undefined,
					});

					// Open the settings page focused on the failing group so the user can fix credentials
					vscode.commands.executeCommand('rocketride.page.settings.open', this.group);
					return;
				}
				this.logger.output(`${icons.info} Reconnect attempt failed: ${error.message}`);
				this.updateConnectionStatus({
					progressMessage: 'Reconnecting...',
				});
			},
		});

		return client;
	}

	// =========================================================================
	// CONNECT / DISCONNECT
	// =========================================================================

	/**
	 * Connects the WebSocket to the engine if a URI is available.
	 * Does NOT start engines — that's the EngineRegistry's responsibility.
	 * If no engine URI is set, this is a no-op; handleEngineStatus() will
	 * call connectToEngine() automatically when it receives a 'ready' event.
	 */
	public async connect(): Promise<void> {
		// Not connected means not signed in: an open, unauthenticated socket
		// (see the 'ready' handler) still needs the connect.
		if (this.engineUri && !this.isConnected()) {
			const generation = this.beginConnectionAttempt();
			try {
				await this.connectToEngine(this.engineUri, generation);
			} catch (error) {
				// Swallow failures of a superseded/cancelled attempt — its
				// replacement owns error reporting for the live connection.
				if (!this.isCurrentConnectionAttempt(generation) || error instanceof LoginAttemptCancelledError) return;
				// A manual attempt owns its own state publication: connectToEngine
				// set CONNECTING before resolving credentials, and without this
				// reset a failure would strand the status surfaces on an
				// unclickable "Connecting..." forever.
				const msg = error instanceof Error ? error.message : String(error);
				if (error instanceof AuthenticationException) {
					this.rejectedCredential = this.attemptedCredential;
					this.updateConnectionStatus({
						state: ConnectionState.AUTH_FAILED,
						lastError: msg,
						progressMessage: undefined,
						progressLogLine: undefined,
					});
					vscode.commands.executeCommand('rocketride.page.settings.open', this.group);
				} else {
					this.updateConnectionStatus({
						state: ConnectionState.DISCONNECTED,
						lastError: msg,
						progressMessage: undefined,
						progressLogLine: undefined,
					});
					this.scheduleConnectRetry(generation);
				}
				throw error;
			}
		}
	}

	/**
	 * Disconnects the WebSocket client. Does NOT stop engines.
	 * Does NOT clear the engine URI — the engine is still running,
	 * so connect() or handleEngineStatus() can reconnect to it.
	 */
	public async disconnect(): Promise<void> {
		const generation = this.invalidateConnectionAttempts();
		this.cancelConnectRetry();
		await this.disconnectForGeneration(generation);
	}

	/**
	 * Full re-auth cycle after an org switch. `apaext_org_changed` is a pure
	 * notification — the server deliberately leaves the live connection's
	 * identity on the old org — so the client re-logs-in to receive a session
	 * stamped to the new default org.
	 */
	private async reconnectForOrgChange(): Promise<void> {
		if (this.isDisposing) return;
		await this.disconnect();
		await this.connect();
	}

	/**
	 * disconnect() body bound to a generation: publishes the DISCONNECTED state
	 * and event only while that generation is still the newest.
	 *
	 * @returns True when this generation still owned the lifecycle at the end.
	 */
	private async disconnectForGeneration(generation: number): Promise<boolean> {
		this.logger.output(`${icons.warning} Disconnecting WebSocket...`);

		// Always disconnect (not just when isConnected()) so a mid-handshake
		// SDK operation is cancelled rather than left to complete stale.
		if (this.client) {
			await this.client.disconnect();
		}
		if (!this.isCurrentConnectionGeneration(generation)) return false;

		this.clearServicesCache();

		this.updateConnectionStatus({
			state: ConnectionState.DISCONNECTED,
			progressMessage: undefined,
			progressLogLine: undefined,
		});
		this.emit('shell:disconnected');
		return true;
	}

	// =========================================================================
	// STATIC ENGINE STATUS — queries state without needing a connection
	// =========================================================================

	/**
	 * Queries the actual state of the specified engine mode.
	 * Static — no instance or active connection needed. Directly checks
	 * the OS service manager, Docker daemon, filesystem, or probes a remote server.
	 *
	 * @param mode - Which engine mode to query.
	 * @param hostUrl - Host URL for cloud/onprem probe (optional).
	 */
	static async getEngineStatus(mode: ConnectionMode, hostUrl?: string): Promise<import('../engine/engine-backend').EngineBackendStatus> {
		return EngineManager.getEngineStatus(
			mode,
			{
				localParentDir: getUserConfigDir(),
				serviceInstallDir: getSystemInstallDir(),
			},
			hostUrl
		);
	}

	// Engine lifecycle operations (install, start, stop, remove) are managed
	// by the EngineRegistry directly — ConnectionManager doesn't start or stop
	// engines. It only connects/disconnects the WebSocket when the registry
	// emits 'ready' or 'idle' events.

	// =========================================================================
	// PUBLIC ACCESSORS
	// =========================================================================

	public getClient(): RocketRideClient | undefined {
		return this.client;
	}

	public isConnected(): boolean {
		return this.connectionStatus.state === 'connected' && this.client?.isConnected() === true;
	}

	public isConnecting(): boolean {
		return this.connectionStatus.state === 'starting-engine' || this.connectionStatus.state === 'connecting';
	}

	public isDisconnected(): boolean {
		return this.connectionStatus.state === ConnectionState.DISCONNECTED || this.connectionStatus.state === ConnectionState.ENGINE_STARTUP_FAILED;
	}

	public hasCredentials(): boolean {
		return this.connectionStatus.hasCredentials;
	}

	public getConnectionStatus(): ConnectionStatus {
		return { ...this.connectionStatus };
	}

	/**
	 * Returns the HTTP/HTTPS URL for this connection's server.
	 * Local mode uses the actual engine port; remote modes derive
	 * the URL from the group's configured hostUrl.
	 */
	/**
	 * Returns the HTTP/HTTPS URL for this connection's server.
	 * Uses the engine URI provided by EngineManager when available,
	 * otherwise derives from the group's configured hostUrl.
	 */
	public getHttpUrl(): string {
		if (this.engineUri) {
			const normalized = RocketRideClient.normalizeUri(this.engineUri);
			const url = new URL(normalized);
			const httpProtocol = url.protocol === 'wss:' ? 'https:' : url.protocol === 'ws:' ? 'http:' : url.protocol;
			return `${httpProtocol}//${url.hostname}:${url.port || (httpProtocol === 'https:' ? '443' : '80')}`;
		}
		const hostUrl = this.getGroupConfig().hostUrl;
		if (!hostUrl) return 'http://localhost:5565';
		const url = new URL(RocketRideClient.normalizeUri(hostUrl));
		const port = url.port || (url.protocol === 'https:' ? '443' : '80');
		return `${url.protocol}//${url.hostname}:${port}`;
	}

	/**
	 * Returns the WebSocket URL for this connection's DAP service.
	 * Derives from the engine URI or the group's configured hostUrl.
	 */
	public getWebSocketUrl(): string {
		if (this.engineUri) {
			const url = new URL(this.engineUri);
			const wsProtocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
			const port = url.port || (url.protocol === 'https:' ? '443' : '80');
			return `${wsProtocol}//${url.hostname}:${port}/task/service`;
		}
		const hostUrl = this.getGroupConfig().hostUrl;
		if (!hostUrl) return 'ws://localhost:5565/task/service';
		const url = new URL(RocketRideClient.normalizeUri(hostUrl));
		const wsProtocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
		const port = url.port || (url.protocol === 'https:' ? '443' : '80');
		return `${wsProtocol}//${url.hostname}:${port}/task/service`;
	}

	// =========================================================================
	// SERVICES CACHE
	// =========================================================================

	/**
	 * The connection a list of services was fetched on: a value that changes
	 * with every connect and disconnect, the SDK's own reconnects included.
	 *
	 * @returns The current connection's identity.
	 */
	public currentSession(): number {
		return this.sessionCount;
	}

	public getCachedServices(): { services: Record<string, unknown>; icons: Record<string, string>; servicesError?: string } {
		if (!this.isConnected()) {
			return { services: {}, icons: {}, servicesError: 'Not connected' };
		}
		if (this.cachedServicesError) {
			return { services: this.cachedServices ?? {}, icons: this.cachedIcons ?? {}, servicesError: this.cachedServicesError };
		}
		return { services: this.cachedServices ?? {}, icons: this.cachedIcons ?? {} };
	}

	public async refreshServices(generation = this.connectionGeneration.callbackGeneration): Promise<void> {
		// Ownership: publish only while `generation` still owns callbacks and
		// the connection is live — a stale refresh never touches the cache.
		const ownsGeneration = () => this.connectionGeneration.isCurrentCallback(generation) && !this.isDisposing;
		const isCurrent = () => ownsGeneration() && this.isConnected();
		if (!ownsGeneration()) return;
		if (!this.isConnected() || !this.client) {
			this.clearServicesCache();
			this.emit('shell:servicesUpdated', { services: {}, icons: {}, servicesError: 'Not connected' });
			return;
		}

		// The connection this list is fetched on, carried with it to the catalog sync
		const session = this.sessionCount;
		await this.servicesRefresh.run(
			generation,
			isCurrent,
			() => this.client!.getServices(),
			(outcome) => {
				if (outcome.status === 'fulfilled') {
					const services: Record<string, unknown> = outcome.value.services ?? {};
					const icons: Record<string, string> = (outcome.value as { icons?: Record<string, string> }).icons ?? {};
					this.cachedServices = services;
					this.cachedIcons = icons;
					this.cachedServicesError = null;
					// version: the list's engine services version, which the workspace catalog sync records
					this.emit('shell:servicesUpdated', { services, icons, version: outcome.value.version, session, servicesError: undefined });
					return;
				}
				const msg = outcome.reason instanceof Error ? outcome.reason.message : String(outcome.reason);
				this.cachedServices = null;
				this.cachedIcons = null;
				this.cachedServicesError = msg;
				this.emit('shell:servicesUpdated', { services: {}, icons: {}, servicesError: msg });
			}
		);
	}

	protected clearServicesCache(): void {
		this.cachedServices = null;
		this.cachedIcons = null;
		this.cachedServicesError = null;
		this.servicesRefresh.clear();
	}

	// =========================================================================
	// HELPERS
	// =========================================================================

	protected updateConnectionStatus(updates: Partial<ConnectionStatus>): void {
		if (this.isDisposing) {
			return;
		}
		Object.assign(this.connectionStatus, updates);
		this.emit('shell:statusChange', this.connectionStatus);

		// Also emit the simple status message for UI consumers that don't
		// need the full ConnectionStatus object
		const message = this.connectionStatus.progressMessage ?? null;
		this.emit('shell:statusMessage', { message });
	}

	protected async updateCredentialsStatus(generation?: number): Promise<void> {
		if (this.isDisposing) {
			return;
		}
		if (generation !== undefined && !this.isCurrentConnectionGeneration(generation)) return;
		const gc = this.getGroupConfig();
		const mode = gc.connectionMode ?? 'local';
		let hasCredentials: boolean;

		if (connectionModeUsesOAuth(mode)) {
			// Cloud mode: check if we have a stored cloud token
			hasCredentials = await CloudAuthProvider.getInstance().isSignedIn();
		} else if (connectionModeRequiresApiKey(mode)) {
			// On-prem: need both API key and host URL
			hasCredentials = !!(gc.apiKey && gc.hostUrl);
		} else if (mode === 'onprem') {
			// On-prem without required key: just need host URL
			hasCredentials = !!gc.hostUrl;
		} else {
			// Docker, service, local: always have credentials
			hasCredentials = true;
		}

		// The awaits above can lose the lifecycle to a newer generation.
		if (generation !== undefined && !this.isCurrentConnectionGeneration(generation)) return;
		this.updateConnectionStatus({ hasCredentials });
	}

	// =========================================================================
	// DISPOSAL
	// =========================================================================

	public async dispose(): Promise<void> {
		this.isDisposing = true;
		// Retire every in-flight lifecycle so late completions go silent.
		const generation = this.invalidateConnectionAttempts();
		this.cancelConnectRetry();

		if (this.configChangeTimeout) {
			clearTimeout(this.configChangeTimeout);
			this.configChangeTimeout = undefined;
		}

		if (this.engineRegistry && this.engineStatusHandler) {
			this.engineRegistry.removeListener('status', this.engineStatusHandler);
			this.engineStatusHandler = undefined;
		}

		// Always disconnect (not just when isConnected()) so a mid-handshake
		// SDK operation is cancelled rather than left to complete stale.
		if (this.client) {
			await this.client.disconnect();
		}
		if (this.connectionGeneration.isCurrentGeneration(generation)) {
			this.emit('shell:disconnected');
		}
		if (this.engineRegistry) {
			await this.engineRegistry.disposeAll();
		}
		this.clearServicesCache();

		this.disposables.forEach((d) => d.dispose());
		this.disposables = [];
		this.configManager.dispose();
		this.removeAllListeners();
	}
}

// =============================================================================
// CLOUD CONNECTION HELPER
// =============================================================================

/**
 * Returns whichever connection (dev or deploy) is in cloud mode and connected.
 * Used for account/billing operations where either cloud connection works.
 */
export function getCloudConnection(): ConnectionManager | undefined {
	// Import lazily to avoid circular dependency
	const { DeployManager } = require('./deploy-manager');
	const dev = ConnectionManager.getInstance();
	if (dev.getConnectionMode() === 'cloud' && dev.isConnected()) return dev;
	const deploy = DeployManager.getDeployInstance();
	if (!deploy.isSharedMode() && deploy.getConnectionMode() === 'cloud' && deploy.isConnected()) return deploy;
	return undefined;
}

/**
 * Returns true if at least one connection is in cloud mode and connected.
 */
export function isCloudConnected(): boolean {
	return getCloudConnection() !== undefined;
}

/**
 * Disconnects every connection currently configured for cloud mode (dev, and
 * deploy when independent). Called after the STORED cloud session changes
 * (direct sign-out, or a save-time credential commit) so no live connection
 * keeps riding a credential that storage no longer backs — the follow-up
 * reconcile() reconnects with the fresh state.
 */
export async function disconnectCloudConnections(): Promise<void> {
	// Import lazily to avoid circular dependency
	const { DeployManager } = require('./deploy-manager');
	const dev = ConnectionManager.getInstance();
	if (dev.getConnectionMode() === 'cloud') {
		await dev.disconnect();
	}
	const deploy = DeployManager.getDeployInstance();
	if (!deploy.isSharedMode() && deploy.getConnectionMode() === 'cloud') {
		await deploy.disconnect();
	}
}

/**
 * Commits staged cloud auth changes against the just-saved configuration.
 * Shared by the Settings and Welcome save flows:
 *
 *   1. Valid targets = resolved hostUrls of every saved group in cloud mode.
 *   2. commitPendingChanges() stores/deletes the session accordingly; a
 *      staged session minted by a server no saved connection targets is
 *      dropped (and surfaced), never stored.
 *   3. When the stored session changed, cloud connections are torn down so
 *      the caller's reconcile() reconnects with the new credential state.
 */
export async function commitStagedCloudCredentials(): Promise<void> {
	const cloudAuth = CloudAuthProvider.getInstance();
	const cfg = ConfigManager.getInstance().getConfig();
	const cloudTargets = [cfg.development, cfg.deployment].filter((group) => group.connectionMode === 'cloud').map((group) => group.hostUrl);

	const result = await cloudAuth.commitPendingChanges(cloudTargets);
	if (result.droppedMismatch) {
		vscode.window.showWarningMessage(`The signed-in session for ${result.droppedMismatch} was discarded because no saved connection targets that server. Sign in again from the Cloud panel.`);
	}
	if (result.committed) {
		await disconnectCloudConnections();
	}
}
