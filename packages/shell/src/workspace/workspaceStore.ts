// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// WORKSPACE STORE — the host-agnostic workspace manager
// =============================================================================
//
// The single owner of workspace state: app slices, shell-wide prefs and
// setting overrides, loaded from and debounced back to the server file store
// through `client.fs*`.
//
// NO REACT. This is a plain class so EVERY host can run one:
//   - the browser shell drives it from `useWorkspaceState` (a thin subscriber)
//   - the VS Code extension host drives it directly and republishes the state
//     to its webview realms as retained topics
//
// There must be exactly ONE per host. Realms NEVER read or write the workspace
// files themselves — that is shared state, and direct access means lost
// updates (two realms read, both write, one silently wins). The store is the
// single writer; it debounces the dump.
//
// Partition model (one file per partition, so the write path stays dumb — no
// prefix filtering, no merge logic that could leak one side into the other):
//
//   shell:        -> <dir>/global.json
//   app:<id>      -> <dir>/<id>.workspace.json
//   preview:<id>  -> <dir>/<id>.preview.json
//
// Setting OVERRIDES live in their OWNING partition's file (a `settings`
// section beside prefs/appState; the shell partition's inside global.json).
// There is NO shared settings file — a legacy flat `settings.json` is never
// read nor written.
//
// =============================================================================

import { RocketRideClient } from 'rocketride';
import type { AppWorkspaceState, WorkspacePrefs, SettingValue } from '../components/workspace/types';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Milliseconds to wait after the last state change before writing to disk. */
const SAVE_DEBOUNCE_MS = 500;

/** Baseline preferences applied to every new app workspace session. */
const defaultPrefs: WorkspacePrefs = {
	activeView: 'welcome',
	activeActivity: 'explorer',
	sidePanelOpen: true,
	theme: 'rocketride-light',
};

/**
 * Creates a fresh `AppWorkspaceState` for an app with no saved state.
 *
 * @returns A complete state with default prefs and an empty appState.
 */
export function makeDefaultAppState(): AppWorkspaceState {
	// Theme survives unauthenticated sessions, before any workspace exists.
	// Guarded by globalThis rather than try/catch: this class also runs in the
	// VS Code extension host, which compiles without the DOM lib.
	const savedTheme = (() => {
		const ls = (globalThis as { localStorage?: { getItem(key: string): string | null } }).localStorage;
		try {
			return ls?.getItem('rr:theme') || '';
		} catch {
			return '';
		}
	})();
	return { prefs: { ...defaultPrefs, ...(savedTheme ? { theme: savedTheme } : {}) }, appState: {} };
}

/** Shape of the global workspace file — last active app + shell-wide prefs.
 *  `shellPrefs` IS the `shell` partition's bag: theme and sidePanelOpen (the
 *  two that must survive an app switch) plus every shell-owned chrome key
 *  (sidebarMode, devToolPins, theme, ...). */
interface GlobalFile {
	version: 3;
	activeAppId: string;
	shellPrefs?: Record<string, unknown>;
	/** Setting overrides the SHELL partition owns (store 'user' keys; deltas only). */
	settings?: Record<string, SettingValue>;
}

/**
 * True when the client exposes the filesystem JSON API. A minimal stub client
 * degrades gracefully: the shell runs, nothing persists.
 *
 * @param client - The client to inspect.
 * @returns Whether `fsReadJson`/`fsWriteJson` are available.
 */
function hasStoreApi(client: RocketRideClient): boolean {
	return typeof (client as unknown as { fsReadJson?: unknown }).fsReadJson === 'function';
}

/** Stable public routing and account metadata, excluding URL credentials and query parameters. */
function workspaceIdentity(client: RocketRideClient): string {
	const account = client.getAccountInfo?.();
	const uri = client.getConnectionInfo?.().uri;
	let route: string | undefined;
	if (uri) {
		try {
			const url = new URL(uri);
			route = url.origin + url.pathname;
		} catch {
			// An unavailable route is not an identity signal.
		}
	}
	return JSON.stringify([route, account?.userId, account?.organization?.id]);
}

// =============================================================================
// PARTITIONS
// =============================================================================

/** A partition name: `shell`, `app:<id>` or `preview:<id>`. */
export type Partition = string;

/** The shell's own cross-app partition (theme, sidePanelOpen). */
export const SHELL_PARTITION: Partition = 'shell';

/**
 * The partition an app's state lives in.
 *
 * @param appId - The app id.
 * @param preview - True when this is an App Builder preview of the app.
 * @returns The partition name.
 */
export function appPartition(appId: string, preview = false): Partition {
	return `${preview ? 'preview' : 'app'}:${appId}`;
}

/**
 * The file one partition persists to. ONE file per partition — the separation
 * is a file boundary, which a writer bug cannot cross.
 *
 * @param dir - The workspace directory.
 * @param partition - The partition name.
 * @returns The file path.
 */
export function partitionPath(dir: string, partition: Partition): string {
	if (partition === SHELL_PARTITION) return `${dir}/global.json`;
	const [kind, ...rest] = partition.split(':');
	const id = rest.join(':');
	return kind === 'preview' ? `${dir}/${id}.preview.json` : `${dir}/${id}.workspace.json`;
}

// =============================================================================
// SNAPSHOT
// =============================================================================

/** The immutable view subscribers read. Identity changes only on real change. */
export interface WorkspaceSnapshot {
	/** True once the initial disk read (or its no-op) has completed. */
	loaded: boolean;
	/** True once ANY state exists — pre-auth seed counts. */
	seeded: boolean;
	activeAppId: string;
	/** The active partition's prefs. */
	prefs: WorkspacePrefs;
	/** The active partition's opaque app-owned blob. */
	appState: Record<string, unknown>;
	/** Setting OVERRIDES (deltas only) — the MERGED view across the shell
	 *  partition and every loaded partition's own `settings` section. */
	settings: Record<string, SettingValue>;
}

/** Construction options. */
export interface WorkspaceStoreOptions {
	defaultAppId: string;
	/** Directory for all persistence files. */
	workspaceDir?: string;
	/** Overrides the saved active app on first load (URL deep-link). */
	startupAppId?: string;
	/** True when this host is an App Builder preview — every partition it
	 *  writes becomes `preview:<id>`, sealing it from the real app's files. */
	preview?: boolean;
	/** True for a host with NO app surface (the VS Code extension host):
	 *  `defaultAppId` is then only a constructor-required placeholder, so the
	 *  store never reads the "active" partition's file — `.workspace/` holds
	 *  one `<appId>.workspace.json` per real app, and a placeholder must
	 *  never probe for (or ever materialize) one. */
	headless?: boolean;
}

// =============================================================================
// STORE
// =============================================================================

/**
 * The workspace manager. One per host; the single writer of workspace files.
 */
export class WorkspaceStore {
	private readonly defaultAppId: string;
	private readonly workspaceDir: string;
	private readonly startupAppId: string | undefined;
	private readonly preview: boolean;
	private readonly headless: boolean;

	private client: RocketRideClient | null = null;
	private lastClient: RocketRideClient | null = null;
	private lastWorkspace: string | undefined;
	private isConnected = false;
	private connectionRevision = 0;
	private workspaceRevision = 0;

	/** In-memory state, keyed by PARTITION (not by app id). */
	private partitions: Record<Partition, AppWorkspaceState> = {};
	/** Changes to provisional slices, replayed only once a disk baseline is known. */
	private provisional = new Map<Partition, Array<(state: AppWorkspaceState) => AppWorkspaceState>>();
	private activeAppId: string;
	/** The app most recently asked for: the latest navigation wins (see switchApp). */
	private requestedAppId: string | null = null;
	/** True while a switch runs; a newer request is taken up when it settles. */
	private switching = false;
	/** The shell partition's setting overrides (persisted in global.json). */
	private shellSettings: Record<string, SettingValue> = {};
	/** The `shell` partition's bag (persisted in global.json). */
	private shellPrefs: Record<string, unknown> = {};

	private loaded = false;
	private seeded = false;
	private preAuthSeeded = false;
	private diskLoaded = false;

	/** Each edit is dirty until the write of that version succeeds. */
	private dirtyAppPartitions = new Map<Partition, symbol>();
	private appSaveTimers = new Map<Partition, ReturnType<typeof setTimeout>>();
	private appWrites = new Map<Partition, Promise<void>>();
	private globalSaveTimer: ReturnType<typeof setTimeout> | undefined;

	private listeners = new Set<() => void>();
	private snapshot: WorkspaceSnapshot;

	/**
	 * @param options - See {@link WorkspaceStoreOptions}.
	 */
	constructor(options: WorkspaceStoreOptions) {
		this.defaultAppId = options.defaultAppId;
		this.workspaceDir = options.workspaceDir ?? '.workspace';
		this.startupAppId = options.startupAppId;
		this.preview = options.preview === true;
		this.headless = options.headless === true;
		this.activeAppId = options.startupAppId ?? options.defaultAppId;
		this.snapshot = this.buildSnapshot();
	}

	/**
	 * Writes every pending debounced change immediately.
	 *
	 * For a LIVE page only — an app switch, a teardown the page outlives.
	 *
	 * NEVER call this from `pagehide`/`beforeunload`. These writes ride the
	 * engine socket, and a reload closes it mid-flight: the server has
	 * already opened the target file, never receives the body, and leaves a
	 * ZERO-BYTE file where the workspace used to be. Losing the last half
	 * second of a debounce is a nuisance; losing global.json is not. If a
	 * teardown-safe flush is ever needed it has to be a transport that
	 * survives unload (a keepalive beacon), not this one.
	 */
	public flushNow = (): void => {
		for (const partition of this.dirtyAppPartitions.keys()) this.flushAppWrite(partition);

		if (this.globalSaveTimer !== undefined) {
			clearTimeout(this.globalSaveTimer);
			this.globalSaveTimer = undefined;
			if (this.canSave()) {
				this.client!
					.fsWriteJson(partitionPath(this.workspaceDir, SHELL_PARTITION), this.globalFileBody())
					.catch(() => {});
			}
		}
	};

	// =========================================================================
	// SUBSCRIPTION
	// =========================================================================

	/**
	 * Subscribes to state changes.
	 *
	 * @param cb - Called after every committed change.
	 * @returns Unsubscribe.
	 */
	public subscribe = (cb: () => void): (() => void) => {
		this.listeners.add(cb);
		return () => {
			this.listeners.delete(cb);
		};
	};

	/**
	 * The current snapshot. Reference-stable until something actually changes,
	 * so `useSyncExternalStore` does not loop.
	 *
	 * @returns The snapshot.
	 */
	public getSnapshot = (): WorkspaceSnapshot => this.snapshot;

	/** The partition the active app currently reads and writes. */
	public get activePartition(): Partition {
		return appPartition(this.activeAppId, this.preview);
	}

	private buildSnapshot(): WorkspaceSnapshot {
		const slice = this.partitions[this.activePartition] ?? makeDefaultAppState();
		return {
			loaded: this.loaded,
			seeded: this.seeded,
			activeAppId: this.activeAppId,
			prefs: slice.prefs,
			appState: slice.appState,
			settings: this.mergedSettings(),
		};
	}

	/** Rebuilds the snapshot and notifies subscribers. */
	private commit(): void {
		this.snapshot = this.buildSnapshot();
		for (const cb of [...this.listeners]) cb();
	}

	// =========================================================================
	// CONNECTION — drives the load
	// =========================================================================

	/**
	 * Supplies (or updates) the live client. Pre-auth this seeds defaults so
	 * the shell can render unauthenticated apps; on first connect it loads.
	 *
	 * @param client - The client, or null while constructing.
	 * @param isConnected - Whether the socket is open.
	 */
	public setConnection(client: RocketRideClient | null, isConnected: boolean): void {
		// The hosts reuse their SDK client across reconnects. Compare only the
		// last authenticated scope, not the empty handshake state while offline.
		const workspace = client && isConnected ? workspaceIdentity(client) : undefined;
		const scopeChanged = workspace !== undefined && this.lastWorkspace !== undefined && workspace !== this.lastWorkspace;
		const replaced = !!client && ((this.lastClient !== null && client !== this.lastClient) || scopeChanged);
		const changed = client !== this.client || isConnected !== this.isConnected || replaced;
		// Only previously requested partitions need a fresh baseline. The headless
		// active partition is an in-memory placeholder, never a file to probe.
		const invalidated = replaced
			? [...new Set([...Object.keys(this.partitions), ...this.provisional.keys()])].filter(
				(partition) => !this.headless || partition !== this.activePartition
			)
			: [];
		if (changed) {
			this.connectionRevision++;
			this.partitionLoads.clear();
			for (const timer of this.appSaveTimers.values()) clearTimeout(timer);
			this.appSaveTimers.clear();
			if (!this.loaded) this.diskLoaded = false;
		}
		if (replaced) {
			this.workspaceRevision++;
			this.lastWorkspace = undefined;
			this.partitions = {};
			this.provisional.clear();
			this.dirtyAppPartitions.clear();
			this.appWrites.clear();
			clearTimeout(this.globalSaveTimer);
			this.globalSaveTimer = undefined;
			this.shellPrefs = {};
			this.shellSettings = {};
			this.activeAppId = this.startupAppId ?? this.defaultAppId;
			this.requestedAppId = null;
			this.preAuthSeeded = false;
			this.diskLoaded = this.loaded = false;
		}
		if (client) this.lastClient = client;
		if (workspace !== undefined) this.lastWorkspace = workspace;
		this.client = client;
		this.isConnected = isConnected;
		if (replaced) {
			this.commit();
			// Retained topics otherwise keep the former workspace's values until
			// a realm happens to attach again. Publish the cleared bags before
			// hydrating the same requested partitions against the replacement.
			this.notifyPrefs(SHELL_PARTITION);
			for (const partition of invalidated) this.notifyPrefs(partition);
			for (const partition of invalidated) void this.ensurePartition(partition);
		}
		if (!client) return;

		if (!isConnected) {
			// Pre-auth seed — does NOT set `loaded`, which means "read from disk".
			if (this.preAuthSeeded || this.diskLoaded || this.loaded) return;
			this.preAuthSeeded = true;
			if (!this.partitions[this.activePartition]) {
				if (!this.headless) this.provisional.set(this.activePartition, []);
				this.partitions = { ...this.partitions, [this.activePartition]: makeDefaultAppState() };
			}
			this.seeded = true;
			this.commit();
			return;
		}

		if (!this.diskLoaded) {
			this.diskLoaded = true;
			void this.load(this.connectionRevision);
		}
		if (changed) {
			// Old socket reads cannot settle a partition in the new revision.
			for (const partition of this.provisional.keys()) void this.ensurePartition(partition);
			for (const partition of this.dirtyAppPartitions.keys()) {
				if (!this.provisional.has(partition)) this.scheduleAppWrite(partition);
			}
		}
	}

	/** Whether writes are safe: a live client that exposes the store API. */
	private canSave(): boolean {
		return this.client != null && this.isConnected && hasStoreApi(this.client);
	}

	// =========================================================================
	// LOAD
	// =========================================================================

	private async load(revision: number): Promise<void> {
		const client = this.client;
		if (!client) return;

		if (hasStoreApi(client)) {
			const globalFile = await client.fsReadJson<GlobalFile>(partitionPath(this.workspaceDir, SHELL_PARTITION)).catch(() => null);
			if (revision !== this.connectionRevision) return;
			if (globalFile?.shellPrefs) this.shellPrefs = globalFile.shellPrefs;
			if (globalFile?.settings && typeof globalFile.settings === 'object') this.shellSettings = globalFile.settings;

			// A headless host's "active" partition is only a placeholder.
			if (!this.headless) await this.ensurePartition(this.activePartition);
		}

		if (revision !== this.connectionRevision) return;
		const partition = this.activePartition;
		this.partitions = { ...this.partitions, [partition]: this.withShellPrefs(this.partitions[partition] ?? makeDefaultAppState()) };
		this.notifyPrefs(SHELL_PARTITION);
		this.notifyPrefs(partition);
		this.seeded = true;
		this.loaded = true;
		this.commit();
	}

	/** Overlays the shell-wide prefs onto a slice, for visual consistency. */
	private withShellPrefs(slice: AppWorkspaceState): AppWorkspaceState {
		const sp = this.shellPrefs;
		return {
			...slice,
			appState: slice.appState ?? {}, // v2 files carry no appState
			prefs: {
				...slice.prefs,
				...(typeof sp.theme === 'string' ? { theme: sp.theme } : {}),
				...(typeof sp.sidePanelOpen === 'boolean' ? { sidePanelOpen: sp.sidePanelOpen } : {}),
			},
		};
	}

	// =========================================================================
	// WRITES — debounced; this store is the only writer
	// =========================================================================

	private scheduleAppWrite(partition: Partition): void {
		if (!this.canSave()) return;
		if (this.provisional.has(partition)) {
			void this.ensurePartition(partition);
			return;
		}
		clearTimeout(this.appSaveTimers.get(partition));
		const revision = this.connectionRevision;
		const timer = setTimeout(() => {
			if (revision === this.connectionRevision) this.flushAppWrite(partition);
		}, SAVE_DEBOUNCE_MS);
		this.appSaveTimers.set(partition, timer);
	}

	private flushAppWrite(partition: Partition): void {
		clearTimeout(this.appSaveTimers.get(partition));
		this.appSaveTimers.delete(partition);
		if (!this.canSave() || this.provisional.has(partition) || this.appWrites.has(partition)) return;
		this.writeAppPartition(partition, this.client!);
	}

	/**
	 * Starts one write of the partition's latest snapshot and keeps it in
	 * `appWrites` until it settles, so no other write to the same file can
	 * overlap it — including one queued from `dispose()`.
	 */
	private writeAppPartition(partition: Partition, client: RocketRideClient): void {
		const pending = this.dirtyAppPartitions.get(partition);
		const slice = this.partitions[partition];
		if (pending === undefined || !slice) return;

		const revision = this.connectionRevision;
		const write = client.fsWriteJson(partitionPath(this.workspaceDir, partition), slice);
		this.appWrites.set(partition, write);
		const finish = (succeeded: boolean) => {
			if (this.appWrites.get(partition) !== write) return; // workspace replaced
			this.appWrites.delete(partition);
			const latest = this.dirtyAppPartitions.get(partition);
			if (succeeded && latest === pending) {
				this.dirtyAppPartitions.delete(partition);
			} else if (latest !== undefined && !this.appSaveTimers.has(partition) && (latest !== pending || revision !== this.connectionRevision)) {
				// A newer edit or socket may have tried to flush while this write
				// was in flight. Failures on the same socket alone must not spin.
				this.scheduleAppWrite(partition);
			}
		};
		void write.then(() => finish(true), () => finish(false));
	}

	/** The global.json body: active app + shell prefs + shell-owned settings. */
	private globalFileBody(): GlobalFile {
		return {
			version: 3,
			activeAppId: this.activeAppId,
			shellPrefs: this.shellPrefs,
			settings: this.shellSettings,
		};
	}

	private scheduleGlobalWrite(): void {
		if (!this.canSave()) return;
		clearTimeout(this.globalSaveTimer);
		this.globalSaveTimer = setTimeout(() => {
			this.client!.fsWriteJson(partitionPath(this.workspaceDir, SHELL_PARTITION), this.globalFileBody()).catch(() => {});
		}, SAVE_DEBOUNCE_MS);
	}

	// =========================================================================
	// MUTATIONS
	// =========================================================================

	/**
	 * Switches the active app. The LATEST request wins: a switch awaits the
	 * server twice before it commits, and a request made meanwhile (Back, a
	 * second click) is recorded here and taken up when the running switch
	 * settles, so the store always ends on the app asked for last and an
	 * earlier target never commits over a later one.
	 *
	 * @param newAppId - The app to switch to.
	 */
	public switchApp = async (newAppId: string): Promise<void> => {
		// Recorded before any await: the running switch reads it when it settles
		this.requestedAppId = newAppId;
		if (this.switching) return;
		this.switching = true;
		try {
			while (this.requestedAppId !== null && this.requestedAppId !== this.activeAppId) {
				await this.switchTo(this.requestedAppId);
			}
		} finally {
			this.switching = false;
		}
	};

	/**
	 * One switch: flushes the outgoing partition immediately (no debounce),
	 * clears the outgoing app's server monitors, loads the incoming partition,
	 * then commits, unless another app was asked for meanwhile.
	 *
	 * A request for a THIRD app made during the awaits skips this commit (that
	 * app commits next, and this one never appears). A request for the
	 * OUTGOING app (Back) does not: its monitors are already cleared, so it is
	 * left and entered again, which mounts it afresh with its subscriptions.
	 *
	 * @param newAppId - The app to switch to.
	 */
	private async switchTo(newAppId: string): Promise<void> {
		// 1. Flush the outgoing partition, whether or not it had a live timer.
		this.flushAppWrite(this.activePartition);

		// 2. Clear the outgoing app's server monitors and re-identify.
		const client = this.client;
		const revision = this.connectionRevision;
		const workspaceRevision = this.workspaceRevision;
		if (client) {
			try {
				await client.clearAllMonitors();
			} catch (err) {
				console.error('[Workspace] Failed to clear monitors on app switch:', err);
			}
			if (workspaceRevision !== this.workspaceRevision) return;
			if (revision === this.connectionRevision) client.identify(`Cloud Shell-UI — ${newAppId}`).catch(() => {});
		}

		// 3. Load the incoming partition if it is not already authoritative.
		const nextPartition = appPartition(newAppId, this.preview);
		await this.ensurePartition(nextPartition);
		if (workspaceRevision !== this.workspaceRevision) return;

		// Superseded by a request for another app: that one commits, this one
		// never shows. (A request for the outgoing app still commits here; see
		// the method comment.)
		if (this.requestedAppId !== newAppId && this.requestedAppId !== this.activeAppId) return;

		this.partitions = { ...this.partitions, [nextPartition]: this.withShellPrefs(this.partitions[nextPartition] ?? makeDefaultAppState()) };
		this.activeAppId = newAppId;
		this.notifyPrefs(nextPartition);
		this.commit();
		this.scheduleGlobalWrite();
	}

	/** Keep explicit mutations, not the default values used to render an unloaded slice. */
	private updatePartition(partition: Partition, update: (prev: AppWorkspaceState) => AppWorkspaceState, replay = update): void {
		if (!this.partitions[partition] && !this.provisional.has(partition)) this.provisional.set(partition, []);
		const current = this.partitions[partition] ?? makeDefaultAppState();
		this.partitions = { ...this.partitions, [partition]: update(current) };
		this.provisional.get(partition)?.push(replay);
		this.dirtyAppPartitions.set(partition, Symbol());
		this.scheduleAppWrite(partition);
	}

	/** Applies an updater to the active partition's slice and schedules a write. */
	private updateActive(updater: (prev: AppWorkspaceState) => AppWorkspaceState, replay = updater): void {
		const partition = this.activePartition;
		this.updatePartition(partition, updater, replay);
		this.commit();
		// The mirror must see shell-driven changes too (a theme toggle in the
		// chrome is the same fact as a realm's setPref).
		this.notifyPrefs(partition);
	}

	/**
	 * Merges a preferences patch into the active partition.
	 *
	 * @param patch - Partial prefs to merge.
	 */
	public updatePrefs = (patch: Partial<WorkspacePrefs>): void => {
		const prefs = { ...patch };
		this.updateActive((s) => ({ ...s, prefs: { ...s.prefs, ...prefs } }));
		// theme and sidePanelOpen ALSO live in the shell partition so they
		// survive app switches — mirror them there.
		const shellPatch: Record<string, unknown> = {};
		if (patch.theme !== undefined) shellPatch.theme = patch.theme;
		if (patch.sidePanelOpen !== undefined) shellPatch.sidePanelOpen = patch.sidePanelOpen;
		if (Object.keys(shellPatch).length > 0) {
			this.shellPrefs = { ...this.shellPrefs, ...shellPatch };
			this.scheduleGlobalWrite();
			this.notifyPrefs(SHELL_PARTITION);
		}
	};

	/**
	 * Replaces the active partition's opaque appState.
	 *
	 * @param updater - Functional updater over the current appState.
	 */
	public updateAppState = (updater: (prev: Record<string, unknown>) => Record<string, unknown>): void => {
		const partition = this.activePartition;
		if (this.partitions[partition] && !this.provisional.has(partition)) {
			this.updateActive((s) => ({ ...s, appState: updater(s.appState) }));
			return;
		}

		// A caller's updater runs once. On hydration only keys changed in the
		// provisional view are applied, so unknown saved keys are not removed.
		const before = { ...this.appStateFor(partition) };
		const after = updater(this.appStateFor(partition));
		const changed = Object.fromEntries(Object.entries(after).filter(([key, value]) => !Object.prototype.hasOwnProperty.call(before, key) || !Object.is(before[key], value)));
		const deleted = Object.keys(before).filter((key) => !Object.prototype.hasOwnProperty.call(after, key));
		this.updateActive(
			(s) => ({ ...s, appState: after }),
			(s) => {
				const appState = { ...s.appState, ...changed };
				for (const key of deleted) delete appState[key];
				return { ...s, appState };
			},
		);
	};

	/**
	 * Sets or clears one setting override in its OWNING partition. `undefined`
	 * DELETES the key — overrides are deltas only, so "reset to default" and
	 * "set to the default value" both remove the entry rather than writing it.
	 *
	 * The caller resolves the partition from the registry (the entry's owner;
	 * SHELL_PARTITION for 'user'-store and shell-owned keys) — the store stays
	 * registry-blind and writes where it is told.
	 *
	 * @param partition - The owning partition.
	 * @param key - The dotted setting key.
	 * @param value - The override, or undefined to delete it.
	 */
	public updateSetting = (partition: Partition, key: string, value: SettingValue | undefined): void => {
		if (partition === SHELL_PARTITION) {
			const next = { ...this.shellSettings };
			if (value === undefined) delete next[key];
			else next[key] = value;
			this.shellSettings = next;
			this.scheduleGlobalWrite();
		} else {
			this.updatePartition(partition, (current) => {
				const settings = { ...(current.settings ?? {}) };
				if (value === undefined) delete settings[key];
				else settings[key] = value;
				return { ...current, settings };
			});
		}
		this.commit();
		this.notifyPrefs(partition);
	};

	/**
	 * The merged override view: the shell partition's settings overlaid with
	 * every loaded partition's own section. Owners are disjoint by the
	 * registry's first-wins rule, so merge order cannot matter.
	 */
	private mergedSettings(): Record<string, SettingValue> {
		const merged: Record<string, SettingValue> = { ...this.shellSettings };
		for (const slice of Object.values(this.partitions)) {
			if (slice.settings) Object.assign(merged, slice.settings);
		}
		return merged;
	}

	/**
	 * One partition's OWN setting overrides (not the merged view) — what the
	 * hosts publish on the partition's settings topic.
	 *
	 * @param partition - The partition name.
	 * @returns The partition's deltas (empty object when it owns none).
	 */
	public settingsFor(partition: Partition): Record<string, SettingValue> {
		if (partition === SHELL_PARTITION) return this.shellSettings;
		return this.partitions[partition]?.settings ?? {};
	}

	// =========================================================================
	// THE PREFS MIRROR SURFACE — partition-addressed, for the bus
	// =========================================================================
	//
	// The React view above reads the ACTIVE partition only. The mirror needs
	// any partition by name, because a realm hosts partitions this store may
	// never have activated (a dev tool's `app:<id>` bag while a different app
	// is active).

	/**
	 * One partition's prefs bag.
	 *
	 * @param partition - The partition name.
	 * @returns The bag (empty object when the partition holds nothing).
	 */
	public prefsFor(partition: Partition): Record<string, unknown> {
		if (partition === SHELL_PARTITION) return this.shellPrefs;
		return (this.partitions[partition]?.prefs ?? {}) as Record<string, unknown>;
	}

	/**
	 * Writes ONE key into ONE partition — the single-writer entry point every
	 * realm's `shell.setPref` lands on.
	 *
	 * @param partition - The partition to write.
	 * @param key - The key.
	 * @param value - The value, stored verbatim.
	 */
	public setPref(partition: Partition, key: string, value: unknown): void {
		if (partition === SHELL_PARTITION) {
			this.shellPrefs = { ...this.shellPrefs, [key]: value };
			this.scheduleGlobalWrite();
			// theme/sidePanelOpen are ALSO overlaid onto the active app slice,
			// so the React view re-renders with them.
			if (key === 'theme' || key === 'sidePanelOpen') this.commit();
		} else {
			this.updatePartition(partition, (current) => ({ ...current, prefs: { ...current.prefs, [key]: value } }));
			if (partition === this.activePartition) this.commit();
		}
		this.notifyPrefs(partition);
	}

	/**
	 * One partition's opaque appState blob.
	 *
	 * NOTE this is NOT mirrored, by design: appState is the Documents
	 * library's blob, the bulk of a workspace file, and opaque to the shell.
	 * A realm that needs part of it pulls that part through its own protocol
	 * (the pipeline editor pulls per-document view state with its load op).
	 *
	 * @param partition - The partition name.
	 * @returns The blob (empty object when the partition holds nothing).
	 */
	public appStateFor(partition: Partition): Record<string, unknown> {
		return this.partitions[partition]?.appState ?? {};
	}

	/**
	 * Writes ONE key into a partition's appState. Key-granular like
	 * {@link setPref}, so two writers touching different keys cannot drop
	 * each other's value.
	 *
	 * @param partition - The partition to write.
	 * @param key - The key (e.g. a document URI).
	 * @param value - The value, stored verbatim. `undefined` DELETES it.
	 */
	public setAppStateKey(partition: Partition, key: string, value: unknown): void {
		this.updatePartition(partition, (current) => {
			const appState = { ...current.appState };
			if (value === undefined) delete appState[key];
			else appState[key] = value;
			return { ...current, appState };
		});
		if (partition === this.activePartition) this.commit();
	}

	/**
	 * Loads a partition from disk if it is not already in memory, so its bag
	 * can be mirrored. Idempotent and best-effort: a partition with no file is
	 * a legitimate empty bag, not an error.
	 *
	 * @param partition - The partition to load.
	 */
	public ensurePartition(partition: Partition): Promise<void> {
		if (partition === SHELL_PARTITION || (this.partitions[partition] && !this.provisional.has(partition))) return Promise.resolve();
		if (!this.provisional.has(partition)) this.provisional.set(partition, []);
		if (!this.canSave()) {
			this.seedPartition(partition);
			return Promise.resolve();
		}
		const existing = this.partitionLoads.get(partition);
		if (existing) return existing;
		const pending = this.loadPartition(partition, this.client!, this.connectionRevision).finally(() => {
			if (this.partitionLoads.get(partition) === pending) this.partitionLoads.delete(partition);
		});
		this.partitionLoads.set(partition, pending);
		return pending;
	}

	/** In-flight {@link ensurePartition} reads, one per partition. */
	private partitionLoads = new Map<Partition, Promise<void>>();

	private seedPartition(partition: Partition): void {
		if (this.partitions[partition]) return;
		this.partitions = { ...this.partitions, [partition]: makeDefaultAppState() };
		this.commit();
		this.notifyPrefs(partition);
	}

	private async loadPartition(partition: Partition, client: RocketRideClient, revision: number): Promise<void> {
		const path = partitionPath(this.workspaceDir, partition);
		let slice: AppWorkspaceState | undefined;
		try {
			const raw = await client.fsReadJson<AppWorkspaceState>(path);
			if (raw?.prefs && typeof raw.prefs === 'object' && !Array.isArray(raw.prefs)) slice = { ...raw, appState: raw.appState ?? {} };
		} catch {
			if (revision !== this.connectionRevision) return;
			try {
				// A failed read does not mean the file is missing. Only a complete
				// parent listing with no matching entry establishes an empty baseline.
				const slash = path.lastIndexOf('/');
				const basename = path.slice(slash + 1).toLowerCase();
				const { entries, count } = await client.fsListDir(path.slice(0, slash));
				if (
					Array.isArray(entries) &&
					entries.length === count &&
					entries.every((entry) => typeof entry?.name === 'string' && entry.name.length > 0 && (entry.type === 'file' || entry.type === 'dir')) &&
					// A case variant may name the same file on the server's filesystem.
					!entries.some(({ name }) => name.toLowerCase() === basename)
				) {
					slice = makeDefaultAppState();
				}
			} catch {
				// Keep the provisional slice and retry on the next attach or edit.
			}
		}
		if (revision !== this.connectionRevision) return;
		if (!slice) {
			this.seedPartition(partition);
			return;
		}
		const updates = this.provisional.get(partition) ?? [];
		this.provisional.delete(partition);
		const hydrated = updates.reduce((state, update) => update(state), slice);
		this.partitions = { ...this.partitions, [partition]: partition === this.activePartition ? this.withShellPrefs(hydrated) : hydrated };
		if (updates.length) this.scheduleAppWrite(partition);
		this.commit();
		this.notifyPrefs(partition);
	}

	/**
	 * Watches per-partition pref changes, so a host can republish that
	 * partition's topic.
	 *
	 * @param cb - Receives the partition whose bag changed.
	 * @returns Unsubscribe.
	 */
	public onPrefsChanged(cb: (partition: Partition) => void): () => void {
		this.prefsListeners.add(cb);
		return () => {
			this.prefsListeners.delete(cb);
		};
	}

	private prefsListeners = new Set<(partition: Partition) => void>();

	private notifyPrefs(partition: Partition): void {
		for (const cb of [...this.prefsListeners]) cb(partition);
	}

	/**
	 * Flushes pending writes and clears timers. Flushing matters: the React
	 * host's cleanup also runs on a StrictMode effect replay, and cancelling
	 * the debounce timers without writing would silently drop any queued
	 * partition writes.
	 */
	public dispose(): void {
		// flushAppWrite skips a partition whose earlier write is still in
		// flight, and detaching would strand the newer edit. Queue one more
		// write per such partition behind the in-flight one — whether that one
		// succeeds or fails. The queued write is tracked in `appWrites` like
		// any other, so a reconnect serializes behind it instead of writing
		// the same file concurrently; the revision guard leaves a replacement
		// workspace untouched.
		const client = this.client;
		const revision = this.workspaceRevision;
		const stranded = [...this.dirtyAppPartitions.keys()]
			.filter((partition) => this.appWrites.has(partition))
			.map((partition) => [partition, this.appWrites.get(partition)!] as const);
		this.flushNow();
		for (const [partition, inFlight] of stranded) {
			if (!client) continue;
			const drain = () => {
				if (revision !== this.workspaceRevision) return;
				if (this.appWrites.has(partition)) return; // a reconnect already queued it
				this.writeAppPartition(partition, client);
			};
			void inFlight.then(drain, drain);
		}
		// Invalidate old reads, but allow the same store to be reattached after
		// a StrictMode effect replay.
		this.setConnection(null, false);
	}
}
