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
// CONNECT — SAVED CONNECTIONS (the user's graph connection list)
// =============================================================================
//
// A saved connection is bound to a graph node of a pipe the caller can reach,
// by its address and node id; there are no direct connections. The list is
// the shared explorer store (one writer, the controller realm; documents hold
// a read-only replica), kept in the user's server store at
// `@me/.workspace/rocketride.graph.json`. A record holds no secret.
// =============================================================================

import { createSavedConnectionsStore } from 'shared/explorer';
import type { SavedConnectionBase, SavedConnectionsStatus } from 'shared/explorer';

export { newConnectionId } from 'shared/explorer';
export type { SavedConnectionsStatus };

/** A connection bound to a graph node: the ADDRESS the call is made on and the NODE to call. */
export interface SavedGraphConnection extends SavedConnectionBase {
	/** The pipe address (`developerId.pipelineId[.source]`). */
	address: string;
	/** Pipeline display name (the row's tooltip). */
	pipelineName: string;
	/** The graph component id inside the pipeline. */
	nodeId: string;
	/** Component provider when it was known at save time. */
	provider?: string;
}

/**
 * Whether a stored record can still be called: it needs a string address and
 * node id. Anything else is dropped from the loaded list.
 *
 * @param conn - One record from the file.
 * @returns False to drop it.
 */
function acceptGraphConnection(conn: SavedGraphConnection): boolean {
	return typeof conn?.address === 'string' && conn.address !== '' && typeof conn.nodeId === 'string' && conn.nodeId !== '';
}

/** The app's one store. */
export const savedConnectionsStore = createSavedConnectionsStore<SavedGraphConnection>({
	storePath: '.workspace/rocketride.graph.json',
	logPrefix: '[graph-ui]',
	log: (message, ...detail) => console.warn(message, ...detail),
	accept: acceptGraphConnection,
});

/** The OWNER realm's load (the realm that renders the sidebar list). */
export const loadSavedConnections = savedConnectionsStore.load;
/** Resets the store on app unmount, unless another consumer still renders the list. */
export const resetSavedConnections = savedConnectionsStore.reset;
/** Inserts or replaces a connection by id; resolves once the store write landed. */
export const upsertSavedConnection = savedConnectionsStore.upsert;
/** Removes a connection from the list. */
export const deleteSavedConnection = savedConnectionsStore.remove;
/** Looks a connection up by id. */
export const getSavedConnection = savedConnectionsStore.get;
/** Subscribes to the saved-connection list. */
export const useSavedConnections = savedConnectionsStore.useList;
/** Subscribes to the list's load lifecycle. */
export const useSavedConnectionsStatus = savedConnectionsStore.useStatus;
