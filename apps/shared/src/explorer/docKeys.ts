// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer document keys — the editor docKey family and docKey routing.
 *
 * Hosts that mount each tool document as its own panel open them by docKey:
 * a saved connection's id, or `edit:<id>` (`edit:*new*` for the add form)
 * for the connection editor.
 */

// =============================================================================
// EDITOR DOCKEYS
// =============================================================================

/** The docKey prefix of the connection editor. */
const EDITOR_PREFIX = 'edit:';

/** The editor target that means "add a new connection". */
const NEW_TARGET = '*new*';

/**
 * The HOST-document key for the connection editor.
 *
 * @param connId - The connection being edited, or null for a new one.
 * @returns The docKey to pass to DevToolProps.documents.open.
 */
export function editorDocKey(connId: string | null): string {
	return `${EDITOR_PREFIX}${connId ?? NEW_TARGET}`;
}

/**
 * Parse a host docKey as a connection-editor key.
 *
 * @param docKey - A host-document key.
 * @returns The editing target ({ connId: null } = add), or null when the key
 *          names a connection workbench instead.
 */
export function parseEditorDocKey(docKey: string): { connId: string | null } | null {
	if (!docKey.startsWith(EDITOR_PREFIX)) return null;
	const rest = docKey.slice(EDITOR_PREFIX.length);
	return { connId: rest === NEW_TARGET ? null : rest };
}

// =============================================================================
// DOCKEY ROUTING
// =============================================================================

/** The parsers an app routes its tool-document keys with. */
export interface ExplorerDocKeyParsers {
	/** The app's editor-key parser ({ connId: null } = add; null = not an editor key). */
	parseEditor(docKey: string): { connId: string | null } | null;
	/** The app's node-key parser: the address and, when the key carries one, the node. */
	parseNode(docKey: string): { address: string; nodeId?: string } | null;
}

/** What a tool document with a given docKey renders. */
export type ExplorerDocRoute =
	| { kind: 'landing' }
	| { kind: 'editor'; docKey: string; connId: string | null }
	| { kind: 'node'; docKey: string; address: string; nodeId: string }
	| { kind: 'connection'; docKey: string; connId: string };

/**
 * Route a tool document's docKey. No key (or an empty one) is the tool's
 * generic document, the landing state. An editor key opens the connection
 * editor; otherwise a key the node parser reads WITH a node opens that node
 * (a node's Explore button); every other key, a bare address included, is a
 * saved connection's id. The node parser is not asked about an editor key.
 *
 * @param docKey - The host document key, if any.
 * @param parsers - The app's editor and node parsers.
 * @returns The route.
 */
export function routeDocKey(docKey: string | undefined, parsers: ExplorerDocKeyParsers): ExplorerDocRoute {
	if (!docKey) return { kind: 'landing' };
	const editor = parsers.parseEditor(docKey);
	if (editor) return { kind: 'editor', docKey, connId: editor.connId };
	const node = parsers.parseNode(docKey);
	if (node?.nodeId) return { kind: 'node', docKey, address: node.address, nodeId: node.nodeId };
	return { kind: 'connection', docKey, connId: docKey };
}
