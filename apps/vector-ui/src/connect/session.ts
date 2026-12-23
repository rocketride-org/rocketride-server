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
import type { ExplorerClient } from 'shared/explorer';
import type { SavedVectorConnection } from './savedConnections';

/**
 * Asks a connection's node for its `stats`.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns Resolves when the node answered.
 * @throws The node's sentence when it refuses, or the call's own error.
 */
export async function checkConnection(client: ExplorerClient, conn: SavedVectorConnection): Promise<void> {
	const session = createExplorerSession(client, {
		key: endpointKey(conn.address, conn.storeNodeId),
		address: conn.address,
		pipelineName: conn.address,
		nodeId: conn.storeNodeId,
		nodeName: conn.name,
	});
	// A refusal (the node's tools are off) comes back as a value, not as a thrown call.
	const answer = await session.invoke<{ success: boolean; error?: string }>('stats', {});
	if (!answer.success) throw new Error(answer.error || 'The store refused the call.');
}
