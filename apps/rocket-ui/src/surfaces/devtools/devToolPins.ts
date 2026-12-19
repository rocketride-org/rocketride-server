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
// DEV-TOOL PINS — the strip's membership and order, shell-partition backed
// =============================================================================
//
// THREE INDEPENDENT LAYERS (settled 2026-10-19; see
// shared/tools/core/devToolCatalog.ts for the full doctrine):
//
//   CATALOG  what the caller can reach  — rrext_app list, fetched here
//   DESKTOP  what the user has GOT      — the store surface's business,
//                                         never consulted by the strip
//   STRIP    this workspace's sidebar   — the pins + order below
//
// Pins and order live in the ACTIVE APP's partition of the workspace prefs
// (the toolbar is app state, workspace/devToolPins). Here that app is Rocket
// Builder itself, `rocketride.pipeBuilder`: the same bag VS Code's
// DevToolStore writes, so both hosts read one strip per server workspace.
//
// The pinned TABS still resolve against the login manifest (appManifest):
// a tab must be loadable this session, and the manifest is the loadable
// set. The PICKER list is the fetched catalog — a reachable tool that is
// not yet loadable may be pinned; its tab mounts once the manifest carries
// it (the same tolerance VS Code's bare-row fallback gives).
//
// The list is read through workspace/devToolPins' one reader (the default
// while it is empty or absent) and every change goes through its one writer,
// which waits for the workspace file to load before it reads and stores.
// =============================================================================

import { useCallback, useEffect, useMemo, useSyncExternalStore } from 'react';
import { ConnectionManager, addModule, appPartition, containerIdOf, moveModule, offerModule, pinIdOf, readModuleList, realmPrefsHub, registerSettings, removeModule, saveModuleList, storeToolIds, useWorkspace, writeModuleList } from 'shell';
import { TOOL_SETTINGS_GROUP } from 'shared/tools/toolSettings';
import type { AppManifestEntry, ModuleListEdit, PrefsStore } from 'shell';
import { fetchDevToolCatalog } from 'shared/tools/core/devToolCatalog';
import type { ToolTab } from 'shared/tools/core/chrome/types';


/** A manifest entry's dev-tool membership (`categories` contains 'devTool'). */
export function isDevTool(entry: AppManifestEntry): boolean {
	return (entry.categories ?? []).some((c) => String(c).toLowerCase() === 'devtool');
}

/** Maps a manifest/catalog entry to the shared sidebar's ToolTab row shape. */
export function toToolTab(entry: Pick<AppManifestEntry, 'id' | 'name' | 'icon' | 'version' | 'description' | 'moduleId' | 'registryVersion'>): ToolTab {
	return {
		id: entry.id,
		name: entry.name,
		...(entry.icon ? { iconUrl: entry.icon } : {}),
		...(entry.version ? { version: entry.version } : {}),
		...(entry.description ? { description: entry.description } : {}),
		moduleId: entry.moduleId,
		...(entry.registryVersion !== undefined ? { registryVersion: entry.registryVersion } : {}),
	};
}

// ── The strip's prefs ───────────────────────────────────────────────────────

/**
 * The ACTIVE APP's prefs store. The REALM's hub owns one mirrored store per
 * partition; the toolbar is app state, kept in that app's workspace file, not
 * in global.json (which is for what the shell itself is).
 *
 * @param appId - The active app's id.
 * @returns The app partition's mirrored prefs store.
 */
export function appPrefsStore(appId: string): PrefsStore {
	return realmPrefsHub(ConnectionManager.getInstance()).partition(appPartition(appId));
}

// ── The catalog: one page-level fetch, refreshed on account change ──────────
// A tiny external store rather than per-hook state so N consumers share one
// in-flight request and one entries array (stable identity between loads).
const catalogStore = {
	entries: null as AppManifestEntry[] | null,
	subs: new Set<() => void>(),
	inFlight: false,
	wired: false,
};

async function refreshCatalog(): Promise<void> {
	if (catalogStore.inFlight) return;
	const cm = ConnectionManager.getInstance();
	if (!cm.isConnected()) return;
	catalogStore.inFlight = true;
	try {
		// The realm's client — the real one here in the root, exactly the
		// call every webview realm makes on its realm client. One path.
		catalogStore.entries = await fetchDevToolCatalog(cm.getClient());
		for (const cb of [...catalogStore.subs]) cb();
	} catch {
		/* transient — the next connect/account event refetches */
	} finally {
		catalogStore.inFlight = false;
	}
}

/** Idempotent: the first caller wires the refresh triggers for the page. */
function wireCatalog(): void {
	if (catalogStore.wired) return;
	catalogStore.wired = true;
	const cm = ConnectionManager.getInstance();
	// Account changes move the reachable set (@me/@team rows, new publishes
	// pushed via apaevt_account); connects establish it.
	cm.on('shell:connected', () => void refreshCatalog());
	cm.on('shell:accountUpdate', () => void refreshCatalog());
	void refreshCatalog();
}

function subscribeCatalog(cb: () => void): () => void {
	catalogStore.subs.add(cb);
	return () => {
		catalogStore.subs.delete(cb);
	};
}
const catalogSnapshot = (): AppManifestEntry[] | null => catalogStore.entries;

/** What {@link useDevToolPins} returns. */
export interface DevToolPins {
	/** The module list as its reader answers it — order AND membership in one array. */
	list: string[];
	/** Applies one edit to the module list through its writer. */
	edit: (edit: ModuleListEdit) => void;
	/** Saves the list as read (the default while it is empty or absent), once the workspace file has loaded. */
	save: () => void;
	/** Adds a setting-controlled built-in at the end the first time its setting shows it (offeredKey records that). */
	offer: (pinId: string, offeredKey: string) => void;
	/** STORE tool app ids in the list, in order — what needs loading. */
	pins: string[];
	/** The same list as chrome container ids — the toolbar order. */
	tabOrder: string[];
	/** The reachable dev-tool catalog (rrext_app list), manifest-shaped;
	 *  null until the first fetch resolves (surfaces render Loading). */
	catalog: AppManifestEntry[] | null;
	/** Pinned tools resolved against the login manifest, as ToolTab rows. */
	pinnedTools: ToolTab[];
	/** Installs a module at the END of the list (no-op when already in it). */
	pin: (appId: string) => void;
	/** Removes a module from the list — the sidebar only; never a desktop verb. */
	unpin: (appId: string) => void;
	/** Moves one container's module beside another's (a strip drag). */
	moveTab: (dragId: string, targetId: string, after: boolean) => void;
}

/**
 * The module list, its pinned dev tools and the catalog — one hook. Every
 * consumer (sidebar content, rail containers, readme page) re-renders
 * through the shared stores when any of them changes the list.
 */
export function useDevToolPins(): DevToolPins {
	const { appManifest, activeAppId } = useWorkspace();
	wireCatalog();

	const store = appPrefsStore(activeAppId);
	const prefsSnap = useSyncExternalStore(store.subscribe, store.snapshot, store.snapshot);
	const catalog = useSyncExternalStore(subscribeCatalog, catalogSnapshot, catalogSnapshot);

	// ONE list: the toolbar order AND the module set (workspace/devToolPins).
	// Before the workspace file has loaded the bag is empty and this reads as
	// the default; RocketApp draws the rail only once the partition is ready.
	const list = useMemo<string[]>(() => readModuleList(prefsSnap), [prefsSnap]);
	const pins = useMemo<string[]>(() => storeToolIds(list), [list]);
	const tabOrder = useMemo<string[]>(() => list.map(containerIdOf), [list]);

	// Pins resolve against the manifest; an id the server no longer lists is
	// kept OUT of the rows (nothing to mount) but stays in the pin list so it
	// reappears if the server lists it again — same tolerance as VS Code's
	// meta-cache fallback, without the cache.
	const pinnedTools = useMemo<ToolTab[]>(() => {
		const byId = new Map(appManifest.map((a) => [a.id, a]));
		return pins.map((id) => byId.get(id)).filter((a): a is AppManifestEntry => !!a).map(toToolTab);
	}, [pins, appManifest]);

	// A pinned STORE tool with `configuration` contributes a settings section
	// WHILE pinned (builtins register their own at startup, for the host's
	// lifetime — registration follows the functionality's lifetime). Unpinning
	// disposes the registration, removing the section live; the tool's deltas
	// stay in its partition file and revive on re-pin.
	useEffect(() => {
		const offs = pins
			.map((id) => appManifest.find((a) => a.id === id))
			.filter((a): a is AppManifestEntry => !!a && !!a.configuration)
			.map((a) =>
				registerSettings({
					appId: a.id,
					name: a.name,
					...(a.shells ? { shells: a.shells } : {}),
					group: TOOL_SETTINGS_GROUP,
					configuration: a.configuration!,
				}),
			);
		return () => offs.forEach((off) => off());
	}, [pins, appManifest]);

	// Every change is an edit through the list's one writer: it reads the list
	// when the edit applies (after the workspace file has loaded), so two
	// edits made in one render both land and none replaces the stored list.
	const edit = useCallback((change: ModuleListEdit) => {
		void writeModuleList(store, change);
	}, [store]);
	const save = useCallback(() => {
		void saveModuleList(store);
	}, [store]);
	const offer = useCallback((pinId: string, offeredKey: string) => {
		void offerModule(store, pinId, offeredKey);
	}, [store]);
	const pin = useCallback((appId: string) => edit(addModule(appId)), [edit]);
	const unpin = useCallback((appId: string) => edit(removeModule(appId)), [edit]);
	const moveTab = useCallback((dragId: string, targetId: string, after: boolean) => edit(moveModule(pinIdOf(dragId), pinIdOf(targetId), after)), [edit]);

	return { list, edit, save, offer, pins, tabOrder, catalog, pinnedTools, pin, unpin, moveTab };
}
