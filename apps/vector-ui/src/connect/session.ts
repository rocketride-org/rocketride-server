// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Session: the store's tools at a saved connection's address.
 *
 * Every call is a tool borrow through the shared explorer session. A
 * connection is always bound to a pipe, so there is no revival to retry.
 */

import { createExplorerSession, endpointKey } from 'shared/explorer';
import type { ExplorerClient, ExplorerEndpoint } from 'shared/explorer';
import type { SavedVectorConnection } from './savedConnections';
import type { VectorSession, VectorStats } from './types';

/** The catalog classType the picker lists: the vector store nodes. */
export const STORE_CLASS_TYPE = 'store';

/**
 * The endpoint of a saved connection.
 *
 * @param conn - The saved connection.
 * @returns The endpoint, keyed `${address}:${storeNodeId}`.
 */
export function endpointForConnection(conn: SavedVectorConnection): ExplorerEndpoint {
	return {
		key: endpointKey(conn.address, conn.storeNodeId),
		address: conn.address,
		pipelineName: conn.address,
		nodeId: conn.storeNodeId,
		nodeName: conn.name,
	};
}

/**
 * A session for one endpoint.
 *
 * @param client - The realm's client.
 * @param endpoint - The endpoint to talk to.
 * @returns The session.
 */
export function createVectorSession(client: ExplorerClient, endpoint: ExplorerEndpoint): VectorSession {
	const tools = createExplorerSession(client, endpoint);
	return {
		async stats() {
			// A refusal (the node's tools are off) comes back as a value, not as a thrown call.
			const answer = await tools.invoke<(VectorStats & { success: true }) | { success: false; error?: string }>('stats', {});
			if (!answer.success) throw new Error(answer.error || 'The store refused the call.');
			const { count, document_count, model, vector_size } = answer;
			return { count, document_count, model, vector_size };
		},
	};
}
