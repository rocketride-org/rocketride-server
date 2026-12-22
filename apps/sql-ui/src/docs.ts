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
// SQL-UI DOCUMENTS INSTANCE
// =============================================================================
//
// App-owned Documents instance shared between SqlApp and SqlSidebar. Every
// SQL Explorer document is STATIC (databases landing, database workbench,
// and later query/designer/diagram docs) — nothing is VFS-backed, so the
// instance is created over the shared NOOP_VFS.
// =============================================================================

import { Documents } from 'shell';
import { NOOP_VFS } from 'shell';
import { activeEndpointKey, editorDocKey, parseEditorDocKey, routeDocKey } from 'shared/explorer';
import type { ActiveEditorState, ExplorerDocRoute } from 'shared/explorer';
import { parseToolDocKey } from 'shared/tools/pipelines/components/pipeline-actions/openTool';
import type { SqlEndpoint } from './connect';

/** The app's Documents instance. Set by SqlApp on mount. */
let _docs: Documents | null = null;

/**
 * Returns the app's Documents instance, or null if not yet initialised.
 *
 * @returns The Documents instance or null.
 */
export function getDocs(): Documents | null {
	return _docs;
}

/**
 * Creates and stores the app's Documents instance.
 * Called once by SqlApp on mount.
 *
 * @returns The created Documents instance.
 */
export function createDocs(): Documents {
	_docs = new Documents(NOOP_VFS);
	return _docs;
}

/**
 * Destroys the app's Documents instance.
 * Called by SqlApp on unmount.
 */
export function destroyDocs(): void {
	_docs?.destroy();
	_docs = null;
}

/**
 * Closes every editor showing one document URI (Documents has no close-by-uri
 * of its own — editors are the closable unit).
 *
 * @param uri - The document URI to close.
 */
export function closeDocumentByUri(uri: string): void {
	const docs = _docs;
	if (!docs) return;
	const state = docs.getState();
	for (const [editorId, editor] of Object.entries(state.editors)) {
		if (editor.documentUri === uri) docs.closeEditor(editorId);
	}
}

// =============================================================================
// DOCUMENT PAYLOADS
// =============================================================================

/**
 * What a query document carries as its static content.
 *
 * It lives here, beside the URI builders, because every producer of a query
 * document already imports this module and none of them should have to
 * import a VIEW to describe what they are handing it. Typing the payload at
 * the call site is what stops a generated query from quietly shipping a
 * misspelled field that the reader would never see.
 */
export interface QueryDocPayload {
	/** The database the document is pinned to for life. */
	endpoint: SqlEndpoint;
	/** Tab label ("Query 3"). */
	label: string;
	/** Text to seed the editor with. */
	initialSql?: string;
	/** `generated` marks SQL the app wrote rather than the user. */
	origin?: 'generated';
}

// =============================================================================
// DOCUMENT URIS
// =============================================================================

/**
 * Build the workbench document URI for one database.
 *
 * @param endpointKey - The endpoint's stable key.
 * @returns The document URI.
 */
export function databaseUri(endpointKey: string): string {
	return `database:${endpointKey}`;
}

/**
 * Extract the endpoint key from a database document URI.
 *
 * @param uri - A document URI.
 * @returns The endpoint key, or null when the URI is not a database doc.
 */
export function endpointKeyFromUri(uri: string): string | null {
	return uri.startsWith('database:') ? uri.slice('database:'.length) : null;
}

/**
 * Extract the endpoint key from ANY SQL Explorer document URI, so the sidebar
 * schema tree stays bound while a query/table/design/diagram tab is active.
 * connection:/diagram: carry the key verbatim; query:/table:/design: append
 * one `:segment` (seq, table, or draft name), and exactly that one is cut.
 *
 * That rule is only sound because every suffix is colon-free: query and
 * design-draft suffixes are generated counters, and table names are
 * percent-encoded by {@link tableDataUri} / {@link designUri}
 * (encodeURIComponent escapes ':' as '%3A').
 *
 * @param uri - A document URI of any scheme.
 * @returns The endpoint key, or null for non-endpoint documents (landing doc).
 */
export function endpointKeyFromAnyUri(uri: string): string | null {
	const m = /^(database|diagram|query|table|design):(.+)$/.exec(uri);
	if (!m || !m[1] || !m[2]) return null;
	// database:/diagram: carry the key verbatim.
	if (m[1] === 'database' || m[1] === 'diagram') return m[2];
	// query:/table:/design: append one `:segment` (seq, table, or draft name).
	const cut = m[2].lastIndexOf(':');
	return cut > 0 ? m[2].slice(0, cut) : null;
}

// Monotonic query-document counter — labels new query tabs Query 1, 2, ...
let querySeq = 0;

/**
 * Build the URI + label for a fresh query document on one database.
 *
 * @param endpointKey - The endpoint's stable key.
 * @returns The new document's uri and tab label.
 */
export function nextQueryDoc(endpointKey: string): { uri: string; label: string } {
	querySeq += 1;
	return { uri: `query:${endpointKey}:${querySeq}`, label: `Query ${querySeq}` };
}

/**
 * Check whether a document URI is a query document.
 *
 * @param uri - A document URI.
 * @returns True for query documents.
 */
export function isQueryUri(uri: string): boolean {
	return uri.startsWith('query:');
}

/**
 * Build the URI for a table's data-browser document. The table name is
 * percent-encoded so a name containing ':' cannot fake a scheme separator
 * (see {@link endpointKeyFromAnyUri}).
 *
 * @param endpointKey - The endpoint's stable key.
 * @param table - The table name.
 * @returns The document URI.
 */
export function tableDataUri(endpointKey: string, table: string): string {
	return `table:${endpointKey}:${encodeURIComponent(table)}`;
}

/**
 * Check whether a document URI is a table data-browser document.
 *
 * @param uri - A document URI.
 * @returns True for table data documents.
 */
export function isTableDataUri(uri: string): boolean {
	return uri.startsWith('table:');
}

// Monotonic create-table counter — each "+ Create Table" opens a fresh draft.
let designSeq = 0;

/**
 * Build the URI for a table-designer document. An existing table's name is
 * percent-encoded for the same reason as in {@link tableDataUri}; a draft's
 * `*new*N` suffix is generated here and needs no encoding.
 *
 * @param endpointKey - The endpoint's stable key.
 * @param table - The table to design, or null for a fresh create-table draft.
 * @returns The document URI.
 */
export function designUri(endpointKey: string, table: string | null): string {
	if (table === null) {
		designSeq += 1;
		return `design:${endpointKey}:*new*${designSeq}`;
	}
	return `design:${endpointKey}:${encodeURIComponent(table)}`;
}

/**
 * Check whether a document URI is a table-designer document.
 *
 * @param uri - A document URI.
 * @returns True for designer documents.
 */
export function isDesignUri(uri: string): boolean {
	return uri.startsWith('design:');
}

// =============================================================================
// DATABASE EDITOR (the add/edit form as a top-level document, not a modal)
// =============================================================================

/**
 * Build the in-app document URI for the database editor. One URI per
 * editing target, so re-invoking focuses the existing tab instead of
 * stacking a second form.
 *
 * @param databaseId - The database being edited, or null for a new one.
 * @returns The document URI.
 */
export function databaseEditorUri(databaseId: string | null): string {
	return `dbedit:${databaseId ?? '*new*'}`;
}

/**
 * Check whether a document URI is the database editor.
 *
 * @param uri - A document URI.
 * @returns True for database-editor documents.
 */
export function isDatabaseEditorUri(uri: string): boolean {
	return uri.startsWith('dbedit:');
}

/**
 * The editing target of a database-editor URI.
 *
 * @param uri - A database-editor document URI.
 * @returns The database id being edited, or null for the add form.
 */
export function databaseEditorIdFromUri(uri: string): string | null {
	const rest = uri.slice('dbedit:'.length);
	return rest === '*new*' ? null : rest;
}

/**
 * The HOST-document key for the database editor (VS Code mounts each tool
 * document as its own editor panel; saved-database ids are the other keys):
 * the shared `edit:` docKey family.
 */
export const databaseEditorDocKey = editorDocKey;

/**
 * Parse a host docKey as a database-editor key.
 *
 * @param docKey - A host-document key.
 * @returns The editing target ({ databaseId: null } = add), or null when the key
 *          names a database workbench instead.
 */
export function parseDatabaseEditorDocKey(docKey: string): { databaseId: string | null } | null {
	const editor = parseEditorDocKey(docKey);
	return editor ? { databaseId: editor.connId } : null;
}

/**
 * Route a dev-tool frame's docKey: the database editor rides its own
 * docKey family ('edit:…'); a node's Explore button opens
 * `<address>/<nodeId>` (address-shaped, which a saved database's UUID
 * never is); every other docKey is a saved database id (the route's
 * `connection` kind); no docKey is the landing state.
 *
 * @param docKey - The frame's host document key, if any.
 * @returns The route.
 */
export function routeSqlDocKey(docKey: string | undefined): ExplorerDocRoute {
	return routeDocKey(docKey, { parseEditor: parseEditorDocKey, parseNode: parseToolDocKey });
}

/**
 * The endpoint key of the active editor of the app's Documents, for any
 * database-scoped document (see {@link endpointKeyFromAnyUri}).
 *
 * @param state - The Documents store state.
 * @returns The key, or null.
 */
export function activeSqlEndpointKey(state: ActiveEditorState): string | null {
	return activeEndpointKey(state, endpointKeyFromAnyUri);
}

/**
 * Build the URI for a database's ER diagram document.
 *
 * @param endpointKey - The endpoint's stable key.
 * @returns The document URI.
 */
export function diagramUri(endpointKey: string): string {
	return `diagram:${endpointKey}`;
}

/**
 * Check whether a document URI is an ER diagram document.
 *
 * @param uri - A document URI.
 * @returns True for diagram documents.
 */
export function isDiagramUri(uri: string): boolean {
	return uri.startsWith('diagram:');
}
