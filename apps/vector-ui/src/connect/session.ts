// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Session: tool calls on a saved connection's node, at its address.
 *
 * Every call is a tool borrow through the shared explorer session. A
 * connection is always bound to a pipe, so there is no revival to retry.
 */

import { createExplorerSession, endpointKey } from 'shared/explorer';
import type { ExplorerClient, ExplorerSession } from 'shared/explorer';
import type { SavedVectorConnection } from './savedConnections';

/** What a node's `stats` says of its collection, as the Overview shows it. */
export interface VectorStats {
	/** Rows in the collection, the store's own and the trash's included: above 0, something has been stored. */
	count: number;
	/** Documents that are not in the trash; null when the store does not list documents. */
	document_count: number | null;
	/** The embedding model; empty until something is stored, or when the store could not read its own record of it. */
	model: string;
	/** The size of each vector; 0 when `model` would be empty. */
	vector_size: number;
}

/** Whether a node's write tools may be called; `unknown` when the node could not be asked. */
export type WriteAccess = 'writable' | 'read-only' | 'unknown';

/** One document of a store, as `list_documents` answers it. A type, not an interface, so the grid takes it as a row. */
export type VectorDocument = {
	object_id: string;
	/** The path it was stored under, or null. */
	parent: string | null;
	chunk_count: number;
};

/** One page of a store's documents, in the order of their object ids. */
export interface DocumentPage {
	documents: VectorDocument[];
	/** The documents on all pages. */
	total: number;
	offset: number;
	/** Whether a page follows this one. */
	has_more: boolean;
}

/** The documents asked for per page. */
export const DOCUMENTS_PER_PAGE = 100;

/** A tool's refusal. */
interface Refusal {
	success: boolean;
	error?: string;
}

/** How the server says a node offers no tool of the called name. */
const NO_SUCH_TOOL = /^No handler found for tool/;

/**
 * Whether a call failed because the node offers no tool of that name.
 *
 * @param err - What the call threw.
 * @returns Whether it did.
 */
const isNoSuchTool = (err: unknown): boolean => NO_SUCH_TOOL.test(err instanceof Error ? err.message : '');

/**
 * The session of a connection's node.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The session.
 */
function sessionFor(client: ExplorerClient, conn: SavedVectorConnection): ExplorerSession {
	return createExplorerSession(client, {
		key: endpointKey(conn.address, conn.storeNodeId),
		address: conn.address,
		pipelineName: conn.address,
		nodeId: conn.storeNodeId,
		nodeName: conn.name,
	});
}

/**
 * Reads a connection's `stats`.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The collection's figures.
 * @throws The node's sentence when it refuses, what to turn on when it offers
 *         no `stats` tool, or the call's own error.
 */
export async function readStats(client: ExplorerClient, conn: SavedVectorConnection): Promise<VectorStats> {
	let answer: VectorStats & Refusal;
	try {
		answer = await sessionFor(client, conn).invoke('stats', {});
	} catch (err) {
		if (!isNoSuchTool(err)) throw err;
		throw new Error('This node offers no stats tool. Turn on "Expose as tools" in its settings, publish the pipeline again, then try again.');
	}
	// A tool's own refusal comes back as a value, not as a thrown call.
	if (!answer.success) throw new Error(answer.error || 'The store refused the call.');
	// A node that says nothing of documents does not list them.
	return { ...answer, document_count: answer.document_count ?? null };
}

/**
 * Reads one page of a connection's documents. This is the only place that says
 * how a page is asked for.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param offset - The documents before the page.
 * @returns The page, or null when the store does not list documents.
 * @throws The node's sentence when it refuses, or the call's own error.
 */
export async function readDocuments(client: ExplorerClient, conn: SavedVectorConnection, offset: number): Promise<DocumentPage | null> {
	let answer: DocumentPage & Refusal;
	try {
		answer = await sessionFor(client, conn).invoke('list_documents', { offset, limit: DOCUMENTS_PER_PAGE });
	} catch (err) {
		if (!isNoSuchTool(err)) throw err;
		// A store that cannot list offers no such tool, and neither does a node whose tools are off: `stats` tells which.
		if ((await readStats(client, conn)).document_count === null) return null;
		throw err;
	}
	if (answer.success) return answer;
	if (answer.error?.includes('does not list documents')) return null;
	throw new Error(answer.error || 'The store refused the call.');
}

/**
 * Asks whether a connection's node takes writes, without writing: it calls
 * `soft_delete` with no ids. A node that takes writes refuses the empty list;
 * one that does not has no such tool.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The access; never throws.
 */
export async function readWriteAccess(client: ExplorerClient, conn: SavedVectorConnection): Promise<WriteAccess> {
	let sentence: string;
	try {
		sentence = (await sessionFor(client, conn).invoke<Refusal>('soft_delete', { object_ids: [] })).error ?? '';
	} catch (err) {
		sentence = err instanceof Error ? err.message : String(err);
	}
	// No code tells these apart, only the server's and the node's own sentences.
	if (sentence.includes('requires a non-empty "object_ids"')) return 'writable';
	if (NO_SUCH_TOOL.test(sentence) || sentence.includes('writes through tools are off')) return 'read-only';
	return 'unknown';
}
