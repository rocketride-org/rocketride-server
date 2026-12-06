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

/** The slice of a Documents store's state the active key is derived from. */
export interface ActiveEditorState {
	/** The focused editor group. */
	activeGroupId: string;
	/** Editor groups by id. */
	groups: Readonly<Record<string, { editorIds: readonly string[]; activeEditorIndex: number }>>;
	/** Open editors by id. */
	editors: Readonly<Record<string, { documentUri: string }>>;
}

/**
 * The endpoint key of the active group's active editor, for any
 * endpoint-scoped document, so the sidebar's tree stays bound while a
 * query, table, design or diagram tab is active.
 *
 * @param state - The app's Documents store state.
 * @param readKey - The app's endpoint-key reader for a document URI.
 * @returns The key, or null when no editor is active or its document has no endpoint.
 */
export function activeEndpointKey(state: ActiveEditorState, readKey: (uri: string) => string | null): string | null {
	const group = state.groups[state.activeGroupId];
	const editorId = group?.editorIds[group.activeEditorIndex];
	const editor = editorId ? state.editors[editorId] : undefined;
	return editor ? readKey(editor.documentUri) : null;
}
