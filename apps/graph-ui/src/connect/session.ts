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
// SESSION — graph endpoints and their tool surface, by address
//
// The shared pipe picker lists nodes by catalog classType and turns a choice
// into an endpoint (endpointFromChoice). Every call is a tool borrow on the
// endpoint's address through the shared explorer session, on the client of
// the realm that made the session. Graph endpoints are always pipeline-bound,
// so there is no revival to retry.
// =============================================================================

import { createExplorerSession, endpointKey } from 'shared/explorer';
import type { ExplorerClient } from 'shared/explorer';
import type { SavedGraphConnection } from './savedConnections';
import type { CypherDialect, ExecuteResult, GetQueryResult, GraphEndpoint, GraphProbe, GraphSession, ReadQueryResult } from './types';

/** The dialects whose nodes run Cypher through `read_query`. */
const CYPHER_DIALECTS: ReadonlySet<string> = new Set<CypherDialect>(['neo4j', 'falkordb', 'age']);

// =============================================================================
// ENDPOINTS
// =============================================================================

/**
 * The catalog classType the picker lists (Neo4j, FalkorDB, AGE, Arango,
 * HydraDB). Whether a node under it runs Cypher is learned on connect.
 */
export const GRAPH_CLASS_TYPE = 'graph';

/**
 * The endpoint of a saved connection.
 *
 * @param conn - The saved connection.
 * @returns The endpoint, keyed `${address}:${nodeId}`.
 */
export function endpointForConnection(conn: SavedGraphConnection): GraphEndpoint {
	return {
		key: endpointKey(conn.address, conn.nodeId),
		address: conn.address,
		pipelineName: conn.pipelineName,
		nodeId: conn.nodeId,
		nodeName: conn.name,
		...(conn.provider ? { provider: conn.provider } : {}),
	};
}

/**
 * The endpoint of a node's Explore button: the running control's address and
 * the node, keyed as a saved connection to the same node would be.
 *
 * @param address - The control's address.
 * @param nodeId - The node's component id.
 * @returns The endpoint.
 */
export function endpointForOpenTool(address: string, nodeId: string): GraphEndpoint {
	return { key: endpointKey(address, nodeId), address, pipelineName: address, nodeId, nodeName: nodeId };
}

// =============================================================================
// SESSION
// =============================================================================

/**
 * A session for one endpoint.
 *
 * @param client - The realm's client.
 * @param endpoint - The endpoint to talk to.
 * @returns The session.
 */
export function createGraphSession(client: ExplorerClient, endpoint: GraphEndpoint): GraphSession {
	const tools = createExplorerSession(client, endpoint);
	return {
		endpoint,
		readQuery: (query, opts) =>
			tools.invoke<ReadQueryResult>('read_query', {
				query,
				...(opts?.limit !== undefined ? { limit: opts.limit } : {}),
				...(opts?.params ? { params: opts.params } : {}),
			}),
		dialect: async () => {
			const answer = await tools.invoke<{ dialect?: unknown } | null>('dialect', {});
			return typeof answer?.dialect === 'string' ? answer.dialect : null;
		},
		getSchema: () => tools.invoke<unknown>('get_schema', {}),
		getQuery: (question) => tools.invoke<GetQueryResult>('get_query', { question }),
		execute: (query) => tools.invoke<ExecuteResult>('execute', { query }),
	};
}

/** The engine's sentence when the targeted node has no such tool (data_conn.py `_tool_exec`; no stable code). */
const NO_HANDLER = /No handler found for tool/i;

/**
 * Learn on connect whether a node runs Cypher. A `dialect` answer outside the
 * Cypher dialects means it does not (Arango answers `arango`). A node without
 * the `dialect` tool (HydraDB) fails that call with the engine's no-handler
 * sentence, so `get_schema` is asked once: an answer means the node is
 * reachable but runs no Cypher, and its failure is the error shown. Any other `dialect`
 * failure (a timeout, a stopped pipeline) is an error, so a Cypher node is
 * never shown as one without Cypher.
 *
 * @param session - The endpoint's session.
 * @returns The outcome, never thrown.
 */
export async function probeGraphEndpoint(session: GraphSession): Promise<GraphProbe> {
	let dialect: string | null;
	try {
		dialect = await session.dialect();
	} catch (err) {
		const message = err instanceof Error ? err.message : String(err);
		if (!NO_HANDLER.test(message)) return { kind: 'error', message };
		try {
			await session.getSchema();
			return { kind: 'not-cypher', dialect: null };
		} catch (schemaErr) {
			return { kind: 'error', message: schemaErr instanceof Error ? schemaErr.message : String(schemaErr) };
		}
	}
	return dialect !== null && CYPHER_DIALECTS.has(dialect)
		? { kind: 'cypher', dialect: dialect as CypherDialect }
		: { kind: 'not-cypher', dialect };
}
