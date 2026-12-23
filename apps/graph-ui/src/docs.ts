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
// GRAPH-UI DOCUMENTS — the app's Documents instance, URIs and docKeys
// =============================================================================
//
// Two in-app document families: `connection:<endpointKey>` (one per open
// connection) and `connedit:<id|*new*>` (the connection editor). Every
// document is static, so the instance runs over NOOP_VFS.
// =============================================================================

import { Documents, NOOP_VFS } from 'shell';
import { activeEndpointKey, parseEditorDocKey, routeDocKey } from 'shared/explorer';
import type { ActiveEditorState, ExplorerDocRoute } from 'shared/explorer';
import { parseToolDocKey } from 'shared/tools/pipelines/components/pipeline-actions/openTool';

/** The app's Documents instance. Set by GraphApp on mount. */
let _docs: Documents | null = null;

/** The app's Documents instance, or null before GraphApp mounts. */
export function getDocs(): Documents | null {
	return _docs;
}

/** Creates the app's Documents instance (once, on GraphApp mount). */
export function createDocs(): Documents {
	_docs = new Documents(NOOP_VFS);
	return _docs;
}

/** Destroys the app's Documents instance (GraphApp unmount). */
export function destroyDocs(): void {
	_docs?.destroy();
	_docs = null;
}

/**
 * Closes every editor showing one document URI.
 *
 * @param uri - The document URI to close.
 */
export function closeDocumentByUri(uri: string): void {
	const docs = _docs;
	if (!docs) return;
	for (const [editorId, editor] of Object.entries(docs.getState().editors)) {
		if (editor.documentUri === uri) docs.closeEditor(editorId);
	}
}

// =============================================================================
// DOCUMENT URIS
// =============================================================================

/**
 * The document URI of one connection.
 *
 * @param endpointKey - The endpoint's key.
 * @returns `connection:<endpointKey>`.
 */
export function connectionUri(endpointKey: string): string {
	return `connection:${endpointKey}`;
}

/**
 * The endpoint key of a connection URI.
 *
 * @param uri - A document URI.
 * @returns The key, or null for any other document.
 */
export function endpointKeyFromUri(uri: string): string | null {
	return uri.startsWith('connection:') ? uri.slice('connection:'.length) : null;
}

/**
 * The editor document URI: one per target, so a second open focuses the tab.
 *
 * @param connId - The connection being edited, or null for a new one.
 * @returns `connedit:<id|*new*>`.
 */
export function connectionEditorUri(connId: string | null): string {
	return `connedit:${connId ?? '*new*'}`;
}

/**
 * The editing target of an editor URI.
 *
 * @param uri - A document URI.
 * @returns `{ connId }` (null = add) for an editor URI, else null.
 */
export function connectionEditorTarget(uri: string): { connId: string | null } | null {
	if (!uri.startsWith('connedit:')) return null;
	const rest = uri.slice('connedit:'.length);
	return { connId: rest === '*new*' ? null : rest };
}

/**
 * Route a dev-tool frame's docKey: `edit:…` is the editor, `<address>/<nodeId>`
 * is a node's Explore button, any other key is a saved connection id, and no
 * key is the landing state.
 *
 * @param docKey - The frame's host document key, if any.
 * @returns The route.
 */
export function routeGraphDocKey(docKey: string | undefined): ExplorerDocRoute {
	return routeDocKey(docKey, { parseEditor: parseEditorDocKey, parseNode: parseToolDocKey });
}

/**
 * The endpoint key of the active editor's connection document.
 *
 * @param state - The Documents store state.
 * @returns The key, or null.
 */
export function activeGraphEndpointKey(state: ActiveEditorState): string | null {
	return activeEndpointKey(state, endpointKeyFromUri);
}
