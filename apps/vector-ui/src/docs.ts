// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The app's Documents instance and its two document families:
 * `connection:<id>` (one per saved connection, so two bound to one node stay
 * apart) and the shared explorer's `edit:<id|*new*>` (the connection editor).
 * A document holds no content: its view reads the connection from the saved
 * list. Every document is static, so the instance runs over NOOP_VFS.
 */

import { Documents, NOOP_VFS } from 'shell';
import { activeEndpointKey, editorDocKey, parseEditorDocKey } from 'shared/explorer';
import type { ActiveEditorState } from 'shared/explorer';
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
 * The saved connection a connection document shows.
 *
 * @param uri - A document URI.
 * @returns The connection's id, or null for any other document.
 */
export function connectionIdFromUri(uri: string): string | null {
	return uri.startsWith(CONNECTION_PREFIX) ? uri.slice(CONNECTION_PREFIX.length) : null;
}

/** The tab title of a connection's editor. */
const editorTitle = (conn: SavedVectorConnection): string => `Edit ${conn.name}`;

/**
 * Opens a connection's document, or focuses it.
 *
 * @param conn - The saved connection.
 */
export function openConnection(conn: SavedVectorConnection): void {
	docs?.openStaticDocument(`${CONNECTION_PREFIX}${conn.id}`, conn.name);
}

/**
 * Opens the connection editor: one document per target, so a second open focuses the tab.
 *
 * @param editing - The connection to edit, or null to add one.
 */
export function openConnectionEditor(editing: SavedVectorConnection | null): void {
	docs?.openStaticDocument(editorDocKey(editing?.id ?? null), editing ? editorTitle(editing) : 'New Connection');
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
 * Brings the open tabs in line with the saved list: a renamed connection's
 * tabs take its name, and a deleted one's close.
 *
 * @param connections - The loaded list.
 */
export function syncDocuments(connections: SavedVectorConnection[]): void {
	if (!docs) return;
	for (const uri of Object.keys(docs.getState().documents)) {
		const openId = connectionIdFromUri(uri);
		const id = openId ?? parseEditorDocKey(uri)?.connId;
		if (!id) continue; // the add form
		const conn = connections.find((c) => c.id === id);
		if (!conn) closeDocument(uri);
		else docs.setLabel(uri, openId ? conn.name : editorTitle(conn));
	}
}

/**
 * The connection whose document is active.
 *
 * @param state - The Documents store state.
 * @returns Its id, or null when another document, or none, is active.
 */
export function activeConnectionId(state: ActiveEditorState): string | null {
	return activeEndpointKey(state, connectionIdFromUri);
}
