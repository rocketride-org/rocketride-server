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
// The shell's DOM-free entry (see busHost.ts).
import { addModule, appPartition, readModuleList, removeModule, storeToolIds, writeModuleList } from 'shell/core';
import type { ModuleListStore, WorkspaceStore } from 'shell/core';
import { PIPE_BUILDER_APP_ID } from '../shared/types';

// The ONE module list (workspace/devToolPins): order AND module set in one
// array, `builtin.<id>` for what the bundle carries and a bare app id for a
// catalog module. This store speaks STORE TOOL IDS: it reads them out of the
// list through the list's one reader and changes the list only through its
// one writer (an install at the end, a removal), as Rocket Builder does.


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

	/** The whole module list (builtins included), as its reader answers it. */
	private readList(): string[] {
		return readModuleList(this.prefs.prefsFor(appPartition(PIPE_BUILDER_APP_ID)));
	}

	/**
	 * The Pipe Builder partition as the list's writer sees it: ready once the
	 * partition is in memory (its file read), so a write never replaces the
	 * stored list with one built from the empty bag.
	 */
	private listStore(): ModuleListStore {
		const partition = appPartition(PIPE_BUILDER_APP_ID);
		return {
			ready: this.prefs.ensurePartition(partition),
			snapshot: () => this.prefs.prefsFor(partition),
			set: (key, value) => this.prefs.setPref(partition, key, value),
		};
	}

	/**
	 * Installs a module at the end of the list (no change when it is in the
	 * list already). The write notifies the partition, which fires
	 * {@link onDidChange}.
	 *
	 * @param appId - The tool's app id.
	 */
	public add(appId: string): void {
		void writeModuleList(this.listStore(), addModule(appId));
	}

	/**
	 * Removes a module from the list. The write notifies the partition, which
	 * fires {@link onDidChange}.
	 *
	 * @param appId - The tool's app id.
	 */
	public remove(appId: string): void {
		void writeModuleList(this.listStore(), removeModule(appId));
	}

	/** Stops following the prefs and disposes the change emitter. */
	public dispose(): void {
		this.offPrefs();
		this.changeEmitter.dispose();
	}
}
