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

// =============================================================================
// TOOLS/CORE — a mounted dev tool's usePrefs, on its own app's partition
// =============================================================================
//
// A dev tool's frame and sidebar mount outside the full app, so the shell's
// accessor is either absent (VS Code webviews: usePrefs is a no-op) or
// pointed at whichever app is active (rocket-ui: the pipeline builder). This
// provider gives the tool the realm's mirrored store for `app:<appId>`, the
// same partition the full app reads and writes, so an entry written in one
// is read in the other.
// =============================================================================

import React, { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { ReactNode } from 'react';
import { appPartition, ConnectionManager, PrefsProvider, realmPrefsHub } from 'shell';
import type { IPrefsApi, PrefsStore } from 'shell';

/** Stores whose first snapshot has arrived, so a remount paints at once. */
const readyStores = new WeakSet<PrefsStore>();
const watchedStores = new WeakSet<PrefsStore>();

/**
 * Whether a store's first snapshot has arrived; starts watching on first ask.
 *
 * @param store - The mirrored store.
 * @returns True once `store.ready` has resolved.
 */
function isReady(store: PrefsStore): boolean {
	if (!watchedStores.has(store)) {
		watchedStores.add(store);
		void store.ready.then(() => readyStores.add(store));
	}
	return readyStores.has(store);
}

/**
 * The realm's mirrored prefs store for one tool's app partition.
 *
 * @param appId - The app whose partition the tool persists to.
 * @returns The store, shared through the realm's prefs hub.
 */
export function toolPrefsStore(appId: string): PrefsStore {
	return realmPrefsHub(ConnectionManager.getInstance()).partition(appPartition(appId));
}

/**
 * Provides a mounted tool's prefs from a mirrored store.
 *
 * The tool mounts only once the store holds the partition's first snapshot:
 * a history store hydrating before then would read an empty bag and its next
 * write would replace the stored one.
 *
 * @param props.store - The partition's mirrored store (see {@link toolPrefsStore}).
 * @param props.children - The tool.
 * @returns The provider element.
 */
export function ToolPrefsProvider({ store, children }: { store: PrefsStore; children: ReactNode }): React.ReactElement {
	// A new snapshot is a new accessor, so readers re-render as the shell's do.
	const snapshot = useSyncExternalStore(store.subscribe, store.snapshot, store.snapshot);
	const api = useMemo<IPrefsApi>(
		() => ({ getPref: (key) => store.get(key), setPref: (key, value) => store.set(key, value) }),
		// eslint-disable-next-line react-hooks/exhaustive-deps
		[store, snapshot],
	);

	const ready = isReady(store);
	const [, setArrived] = useState(0);
	useEffect(() => {
		if (ready) return;
		let alive = true;
		void store.ready.then(() => {
			if (alive) setArrived((n) => n + 1);
		});
		return () => {
			alive = false;
		};
	}, [store, ready]);

	return <PrefsProvider value={api}>{ready ? children : null}</PrefsProvider>;
}
