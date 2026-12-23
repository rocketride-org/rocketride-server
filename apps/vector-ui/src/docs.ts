// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The app's Documents instance and its two document families:
 * `connection:<endpointKey>` (one per open connection) and the shared
 * explorer's `edit:<id|*new*>` (the connection editor). Every document is
 * static, so the instance runs over NOOP_VFS.
 */

import { Documents, NOOP_VFS } from 'shell';
import { activeEndpointKey, editorDocKey } from 'shared/explorer';
import type { ActiveEditorState } from 'shared/explorer';
import { endpointForConnection } from './connect';
import type { SavedVectorConnection } from './connect';

/** The URI prefix of a connection document. */
const CONNECTION_PREFIX = 'connection:';

/** The app's Documents instance; VectorApp creates it on mount. */
let docs: Documents | null = null;

/**
 * Creates the app's Documents instance (once, on VectorApp mount).
 *
 * @returns The instance.
 */
export function createDocs(): Documents {
	docs = new Documents(NOOP_VFS);
	return docs;
}

/** Destroys the app's Documents instance (VectorApp unmount). */
export function destroyDocs(): void {
	docs?.destroy();
	docs = null;
}

/**
 * Opens a connection's document, or focuses it.
 *
 * @param conn - The saved connection.
 */
export function openConnection(conn: SavedVectorConnection): void {
	const endpoint = endpointForConnection(conn);
	docs?.openStaticDocument(`${CONNECTION_PREFIX}${endpoint.key}`, conn.name, endpoint);
}

/**
 * Opens the connection editor: one document per target, so a second open focuses the tab.
 *
 * @param editing - The connection to edit, or null to add one.
 */
export function openConnectionEditor(editing: SavedVectorConnection | null): void {
	docs?.openStaticDocument(editorDocKey(editing?.id ?? null), editing ? `Edit ${editing.name}` : 'New Connection');
}

/**
 * Closes every editor showing one document.
 *
 * @param uri - The document's URI.
 */
export function closeDocument(uri: string): void {
	if (!docs) return;
	for (const [editorId, editor] of Object.entries(docs.getState().editors)) {
		if (editor.documentUri === uri) docs.closeEditor(editorId);
	}
}

/**
 * The endpoint key of the active connection document.
 *
 * @param state - The Documents store state.
 * @returns The key, or null when another document, or none, is active.
 */
export function activeConnectionKey(state: ActiveEditorState): string | null {
	return activeEndpointKey(state, (uri) => (uri.startsWith(CONNECTION_PREFIX) ? uri.slice(CONNECTION_PREFIX.length) : null));
}
