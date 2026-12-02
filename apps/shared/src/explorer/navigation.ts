// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer navigation — which endpoint's document has focus.
 *
 * The shell mounts an app's App and Sidebar as siblings, so the active key
 * lives in a store both read: the app sets it when the active editor
 * changes, and the sidebar reads it to decide whose tree to show. Each app
 * creates one store at module scope.
 */

import { useSyncExternalStore } from 'react';

/** The active endpoint key of one app. */
export interface IActiveKeyStore {
	/** Record which endpoint's document is active (null = none). */
	set(key: string | null): void;
	/** The current active key. */
	get(): string | null;
	/** Plain subscription (called on every change, not with the value); returns unsubscribe. */
	subscribe(cb: () => void): () => void;
	/** React hook: the current active key. */
	useActiveKey(): string | null;
}

/**
 * Creates an active-key store.
 *
 * @returns The store, holding null.
 */
export function createActiveKeyStore(): IActiveKeyStore {
	let activeKey: string | null = null;
	const listeners = new Set<() => void>();
	const subscribe = (cb: () => void): (() => void) => {
		listeners.add(cb);
		return () => { listeners.delete(cb); };
	};
	return {
		set(key) {
			if (activeKey === key) return;
			activeKey = key;
			listeners.forEach((fn) => fn());
		},
		get: () => activeKey,
		subscribe,
		useActiveKey: () => useSyncExternalStore(subscribe, () => activeKey),
	};
}
