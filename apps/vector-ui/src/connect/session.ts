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

/** Which documents to list; every one that is not in the trash when nothing is said. */
export interface DocumentFilter {
	/** Only those stored under exactly this path. */
	path?: string;
	/** Those in the trash instead of the others. */
	trashed?: boolean;
}

/** The paths a store's documents were stored under, as far as they were read. */
export interface PathList {
	/** The paths, each once. Documents without a path are not in it. */
	paths: string[];
	/** Whether the store may hold more. */
	more: boolean;
}

/** The paths asked for per call: the most the tool answers. */
export const PATHS_PER_CALL = 1000;

/** One piece of a document, as `get` answers it. */
export interface VectorChunk {
	/** Its text, as the pipeline stored it. */
	content: string;
	/** Its number in the document; null when it was stored without one. */
	chunkId: number | null;
}

/** One page of a document's chunks, in the order of their numbers. */
export interface ChunkPage {
	chunks: VectorChunk[];
	/** The chunks on all pages. */
	total: number;
	offset: number;
	/** Whether a page follows this one. */
	has_more: boolean;
	/** Whether the document has more chunks than the tool reads, so `total` is what it read. */
	truncated: boolean;
}

/** The chunks asked for per page: a chunk can be a page of text. */
export const CHUNKS_PER_PAGE = 20;

/** One chunk on a map, as `project` answers it. A type, not an interface, so the grid takes it as a row. */
export type MapPoint = {
	object_id: string;
	chunk_id: number;
	/** The path its document was stored under, or null. */
	parent: string | null;
	/** Its place: most lie between -1 and 1, and a few can lie beyond. */
	x: number;
	y: number;
};

/** A sample of a store's chunks, placed on two axes by the server. It holds no vector and no text. */
export interface VectorMap {
	points: MapPoint[];
	/** The chunks the sample was drawn from. */
	total: number;
	/** The chunks in the sample: fewer than asked for when the vectors are very wide. */
	sampled: number;
	/** Those of the sample that are not in `points`, because they have no usable vector. */
	skipped: number;
	/** The share of the variation between the vectors that the two axes show, from 0 to 1. */
	explained: number;
	/** Which sample it is. */
	seed: number;
}

/** Which sample to draw. The same one is drawn again for the same choice while the chunks stay the same. */
export interface MapChoice {
	/** Only chunks of documents stored under exactly this path. */
	path?: string;
	/** The most chunks to sample. */
	limit: number;
	seed: number;
}

/** The sample sizes to choose from: the tools' default first, the most they take last. */
export const SAMPLE_SIZES = [500, 1000, 2000, 5000];

/** A tool's refusal. */
interface Refusal {
	success: boolean;
	error?: string;
}

/** What a node says about a call it does not carry out, as opposed to a call that did not get through. */
class NodeRefusal extends Error {}

/** What to turn on, when the node offers no tool of the called name. */
class MissingTool extends NodeRefusal {}

/**
 * Whether a call failed because the node refused it, so what was read before no
 * longer holds.
 *
 * @param err - What the call threw.
 * @returns Whether it did; false when the call did not get through.
 */
export const isRefusal = (err: unknown): boolean => err instanceof NodeRefusal;

/**
 * What a call failed with, closed as a sentence, so that another can follow it.
 *
 * @param err - What the call threw.
 * @returns The sentence.
 */
export function failureSentence(err: unknown): string {
	const why = err instanceof Error ? err.message : String(err);
	return /[.!?]$/.test(why) ? why : `${why}.`;
}

/** How the server says a node offers no tool of the called name. */
const NO_SUCH_TOOL = /^No handler found for tool/;

/** How a node says its store cannot do what a tool is for. */
const NOT_THIS_STORE = /is not available: this store does not/;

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
 * Calls a tool that every node with the setting for it on offers.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param tool - The tool's name.
 * @param input - Its arguments.
 * @param setting - The setting that offers it, by its label.
 * @returns What it answered.
 * @throws The node's sentence when it refuses, what to turn on when it offers
 *         no such tool, or the call's own error.
 */
async function ask<T>(client: ExplorerClient, conn: SavedVectorConnection, tool: string, input: Record<string, unknown>, setting = 'Expose as tools'): Promise<T> {
	let answer: T & Refusal;
	try {
		answer = await sessionFor(client, conn).invoke(tool, input);
	} catch (err) {
		if (!isNoSuchTool(err)) throw err;
		throw new MissingTool(`This node offers no ${tool} tool. Turn on "${setting}" in its settings, publish the pipeline again, then try again.`);
	}
	// A tool's own refusal comes back as a value, not as a thrown call.
	if (!answer.success) throw new NodeRefusal(answer.error || 'The store refused the call.');
	return answer;
}

/**
 * Reads a connection's `stats`.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The collection's figures.
 * @throws As {@link ask}.
 */
export async function readStats(client: ExplorerClient, conn: SavedVectorConnection): Promise<VectorStats> {
	const answer = await ask<VectorStats>(client, conn, 'stats', {});
	// A node that says nothing of documents does not list them.
	return { ...answer, document_count: answer.document_count ?? null };
}

/**
 * Reads one page of a document's chunks. A document that is in the trash or no
 * longer in the store is refused by the node, in a sentence that says which.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param objectId - The document's id.
 * @param offset - The chunks before the page.
 * @returns The page.
 * @throws As {@link ask}.
 */
export function readChunks(client: ExplorerClient, conn: SavedVectorConnection, objectId: string, offset: number): Promise<ChunkPage> {
	return ask<ChunkPage>(client, conn, 'get', { object_id: objectId, offset, limit: CHUNKS_PER_PAGE });
}

/**
 * Reads one page of a connection's documents. This is the only place that says
 * how a page is asked for.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param offset - The documents before the page.
 * @param filter - Which documents.
 * @returns The page, or null when the store does not list documents.
 * @throws The node's sentence when it refuses, or the call's own error.
 */
export async function readDocuments(client: ExplorerClient, conn: SavedVectorConnection, offset: number, { path, trashed }: DocumentFilter = {}): Promise<DocumentPage | null> {
	let answer: DocumentPage & Refusal;
	try {
		answer = await sessionFor(client, conn).invoke('list_documents', { ...(path !== undefined && { parent: path }), ...(trashed && { deleted: true }), offset, limit: DOCUMENTS_PER_PAGE });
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
 * Reads the paths a connection's documents are stored under, from the first
 * one on. The tool does not say how many there are: a full answer means there
 * may be more.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param upTo - The paths wanted, in steps of {@link PATHS_PER_CALL}.
 * @returns The paths.
 * @throws As {@link ask}.
 */
export async function readPaths(client: ExplorerClient, conn: SavedVectorConnection, upTo: number): Promise<PathList> {
	const paths: string[] = [];
	for (let offset = 0; ; offset += PATHS_PER_CALL) {
		const found = Object.keys((await ask<{ paths: Record<string, string> }>(client, conn, 'objdir', { offset, limit: PATHS_PER_CALL })).paths);
		paths.push(...found.filter((path) => path !== ''));
		const more = found.length >= PATHS_PER_CALL;
		if (!more || offset + PATHS_PER_CALL >= upTo) return { paths, more };
	}
}

/**
 * Draws a sample of a connection's chunks and has the server place it on a map.
 * The sample comes first because it is cheap: it tells whether the node offers
 * a map and whether there is a chunk at all, before any vector is read.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param choice - Which sample.
 * @returns The map, without points when nothing is stored, or null when the node offers none.
 * @throws As {@link ask}.
 */
export async function readMap(client: ExplorerClient, conn: SavedVectorConnection, { path, limit, seed }: MapChoice): Promise<VectorMap | null> {
	const input = { ...(path !== undefined && { parent: path }), limit, seed };
	try {
		const { total } = await ask<{ total: number }>(client, conn, 'sample', input);
		if (total === 0) return { points: [], total, sampled: 0, skipped: 0, explained: 0, seed };
		return await ask<VectorMap>(client, conn, 'project', input);
	} catch (err) {
		if (!(err instanceof MissingTool) && !(isRefusal(err) && NOT_THIS_STORE.test((err as Error).message))) throw err;
		// A node whose tools are all off offers no map either: `stats` then says what to turn on.
		await readStats(client, conn);
		return null;
	}
}

/**
 * Asks whether a connection's node offers a tool that takes object ids, without
 * changing anything: it calls the tool with none. A node that offers it refuses
 * the empty list; another has no such tool.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param tool - The tool's name.
 * @returns Whether it does, null when that was not found out; never throws.
 */
async function offers(client: ExplorerClient, conn: SavedVectorConnection, tool: string): Promise<boolean | null> {
	let sentence: string;
	try {
		sentence = (await sessionFor(client, conn).invoke<Refusal>(tool, { object_ids: [] })).error ?? '';
	} catch (err) {
		sentence = err instanceof Error ? err.message : String(err);
	}
	// No code tells these apart, only the server's and the node's own sentences.
	if (sentence.includes('requires a non-empty "object_ids"')) return true;
	if (NO_SUCH_TOOL.test(sentence) || NOT_THIS_STORE.test(sentence) || sentence.includes('writes through tools are off')) return false;
	return null;
}

/**
 * Asks whether a connection's node takes writes, without writing.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The access; never throws.
 */
export async function readWriteAccess(client: ExplorerClient, conn: SavedVectorConnection): Promise<WriteAccess> {
	const offered = await offers(client, conn, 'soft_delete');
	if (offered === null) return 'unknown';
	return offered ? 'writable' : 'read-only';
}

/**
 * Asks whether a connection's node can remove trashed documents for good. A
 * node that takes no writes, a store that cannot and a server that predates the
 * tool all offer none.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns Whether it can, null when that was not found out; never throws.
 */
export function readPurgeOffer(client: ExplorerClient, conn: SavedVectorConnection): Promise<boolean | null> {
	return offers(client, conn, 'purge');
}

/**
 * Moves documents to the trash or out of it, in one call. The ids are sent as
 * they were listed.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param tool - `soft_delete` to the trash, `restore` out of it.
 * @param ids - The documents' ids.
 * @returns Whether the store found any of them; true too when it does not say.
 * @throws As {@link ask}.
 */
export async function moveDocuments(client: ExplorerClient, conn: SavedVectorConnection, tool: 'soft_delete' | 'restore', ids: string[]): Promise<boolean> {
	const answer = await ask<{ matched_chunks: number | null }>(client, conn, tool, { object_ids: ids }, 'Allow writes through tools');
	return answer.matched_chunks !== 0;
}

/**
 * Removes trashed documents for good, in one call. The node deletes only the
 * chunks that are in the trash when it gets the call, so a document that was
 * restored in the meantime stays. The ids are sent as they were listed.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @param ids - The documents' ids.
 * @returns The ids that are still stored. The node does not tell a document it
 *          removed from one that was gone already.
 * @throws As {@link ask}, and when the answer does not say what was kept: then
 *         nothing can be said of any of them.
 */
export async function purgeDocuments(client: ExplorerClient, conn: SavedVectorConnection, ids: string[]): Promise<string[]> {
	const { kept } = await ask<{ kept?: string[] }>(client, conn, 'purge', { object_ids: ids }, 'Allow writes through tools');
	if (!Array.isArray(kept)) throw new Error('The store did not say which documents it kept.');
	return kept;
}
