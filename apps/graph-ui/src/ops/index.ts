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
// GRAPH-UI PROTOCOL — the ops a document frame calls on the controller
// =============================================================================
//
// The shared explorer bridge serves three ops per app. Graph connections are
// all pipeline-bound, so resolve only builds the endpoint and release does
// nothing; the op that matters is the save, which commits in the controller
// realm because it owns the list. Statement traffic runs on each frame's own
// realm client (graphEnv.ts).
// =============================================================================

import type { ToolChannel, ToolOpMap, ToolOpSpec } from 'shell';
import { createEndpointOpsClient, serveEndpointOps } from 'shared/explorer';
import type { EndpointOpNames, EndpointResolveReply, IEndpointOpsClient } from 'shared/explorer';
import { endpointForConnection, getSavedConnection, upsertSavedConnection } from '../connect';
import type { GraphEndpoint, SavedGraphConnection } from '../connect';

/** The graph tool's op map, private to this tool. */
export interface GraphOps extends ToolOpMap {
	/** Build a saved connection's endpoint (nothing is started). */
	'graph.resolveEndpoint': ToolOpSpec<{ connId: string }, EndpointResolveReply<GraphEndpoint>>;
	/** Release an endpoint: a no-op, as no graph endpoint holds a temp pipeline. */
	'graph.releaseEndpoint': ToolOpSpec<{ key: string }, void>;
	/** Commit an editor document's save; answers once the store write landed. */
	'graph.saveConnection': ToolOpSpec<{ conn: SavedGraphConnection }, void>;
}

/** The wire names of the controller ops, for the shared endpoint ops. */
export const GRAPH_ENDPOINT_OPS = {
	resolve: 'graph.resolveEndpoint',
	release: 'graph.releaseEndpoint',
	save: 'graph.saveConnection',
} as const satisfies EndpointOpNames & Record<keyof EndpointOpNames, keyof GraphOps>;

/**
 * Serves the graph tool's ops on the controller mount.
 *
 * @param channel - The mount's channel.
 * @returns Dispose.
 */
export function serveGraphOps(channel: ToolChannel): () => void {
	return serveEndpointOps(channel, GRAPH_ENDPOINT_OPS, {
		get: getSavedConnection,
		resolve: async (_client, conn) => endpointForConnection(conn),
		release: async () => undefined,
		save: upsertSavedConnection,
	});
}

/** The frame side of the graph tool's ops. */
export type IGraphOpsClient = IEndpointOpsClient<GraphEndpoint, SavedGraphConnection>;

/**
 * The client side of the graph tool's ops, for a frame mount.
 *
 * @param channel - The mount's channel.
 * @returns The typed calls.
 */
export function createGraphOpsClient(channel: ToolChannel): IGraphOpsClient {
	return createEndpointOpsClient<GraphEndpoint, SavedGraphConnection>(channel, GRAPH_ENDPOINT_OPS);
}
