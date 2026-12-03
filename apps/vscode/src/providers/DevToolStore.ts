// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * DevToolStore — the pinned dev-tools list, per workspace.
 *
 * A thin wrapper over ONE key in the `shell` prefs partition: the ordered
 * app-id list a user has added to the sidebar's tool tabs. The host reads the
 * workspace manager directly (it IS the manager's process); webviews see the
 * same key through the mirror.
 */

import * as vscode from 'vscode';
// Deep import on purpose — ext-host-safe .ts leaf (see busHost.ts).
import { appPartition } from 'shell/src/workspace/workspaceStore';
import { PIPE_BUILDER_APP_ID } from '../shared/types';
import type { WorkspaceStore } from 'shell/src/workspace/workspaceStore';
import { readDevToolPinsOrDefault, storeToolIds, DEV_TOOL_PINS_KEY } from 'shell/src/workspace/devToolPins';
// The builtins' ids from their PURE leaf: this process cannot load the registry.
import { ALL_BUILTIN_PIN_IDS } from 'shared/tools/builtinIds';

// The ONE toolbar list (workspace/devToolPins): order AND tool set in one
// array, `builtin.<id>` for what the bundle carries and a bare app id for a
// store tool. This store speaks STORE TOOL IDS, so it reads the store
// entries out and writes them back into their slots.
//
// A workspace with no list yet reads as the default: every builtin, then the
// Playground (readDevToolPinsOrDefault). A list that exists is the builtins'
// allowlist, so every write here starts from a list that names them: the
// first install keeps Apps, Nodes and Pipelines on screen in both hosts, as
// Rocket Builder's install does.


export class DevToolStore {
	/** Fires whenever the pinned store tools change: an add/remove here, a
	 *  webview's write (a move, a builtin toggle) or the partition's load. */
	private changeEmitter = new vscode.EventEmitter<void>();
	public readonly onDidChange = this.changeEmitter.event;

	/** The pinned store tools last announced, so only a real change fires. */
	private announced: string;

	/** Stops following the partition's prefs. */
	private offPrefs: () => void;

	constructor(private prefs: WorkspaceStore) {
		// The partition loads after this store exists (its bag reads empty,
		// so as no list, until then): follow it, so the tabs built from the
		// default are rebuilt once the workspace's own list lands.
		this.announced = JSON.stringify(this.getAll());
		this.offPrefs = prefs.onPrefsChanged((partition) => {
			if (partition !== appPartition(PIPE_BUILDER_APP_ID)) return;
			const next = JSON.stringify(this.getAll());
			if (next === this.announced) return;
			this.announced = next;
			this.changeEmitter.fire();
		});
	}

	/** The pinned STORE tool app ids, in toolbar order. */
	public getAll(): string[] {
		return storeToolIds(this.readList());
	}

	/** The whole toolbar list (builtins included), the default while none is stored. */
	private readList(): string[] {
		return readDevToolPinsOrDefault(this.prefs.prefsFor(appPartition(PIPE_BUILDER_APP_ID)), ALL_BUILTIN_PIN_IDS);
	}

	/**
	 * Pins a tool (no-op when already pinned). The write notifies the
	 * partition, which fires {@link onDidChange}.
	 *
	 * @param appId - The tool's app id.
	 */
	public add(appId: string): void {
		const list = this.readList();
		if (list.includes(appId)) return;
		// A stored EMPTY list means "every builtin shows"; appending to it
		// would hide them all, so the builtins are named first (as Rocket
		// Builder's pin() and the strip's toggleBuiltin materialise them).
		const base = list.length === 0 ? [...ALL_BUILTIN_PIN_IDS] : list;
		this.prefs.setPref(appPartition(PIPE_BUILDER_APP_ID), DEV_TOOL_PINS_KEY, [...base, appId]);
	}

	/**
	 * Unpins a tool. The write notifies the partition, which fires
	 * {@link onDidChange}.
	 *
	 * @param appId - The tool's app id.
	 */
	public remove(appId: string): void {
		const list = this.readList();
		if (!list.includes(appId)) return;
		this.prefs.setPref(
			appPartition(PIPE_BUILDER_APP_ID),
			DEV_TOOL_PINS_KEY,
			list.filter((id) => id !== appId),
		);
	}

	/** Stops following the prefs and disposes the change emitter. */
	public dispose(): void {
		this.offPrefs();
		this.changeEmitter.dispose();
	}
}
