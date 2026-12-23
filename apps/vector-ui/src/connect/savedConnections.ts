// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Saved connections: the user's vector store list.
 *
 * A connection is bound to a store node of a pipe the caller can reach, by
 * the pipe's address and the node's id. The list is the shared explorer
 * store, kept in the user's server store. A record holds no secret.
 */

import { createSavedConnectionsStore, endpointFromChoice } from 'shared/explorer';
import type { SavedConnectionBase } from 'shared/explorer';
import type { IPipeChoice } from 'shared/components/pipe-picker';

/** A connection bound to a store node: the address the call is made on and the node to call. */
export interface SavedVectorConnection extends SavedConnectionBase {
	/** The pipe address (`developerId.pipelineId`). */
	address: string;
	/** The store's component id inside the pipeline. */
	storeNodeId: string;
}

/**
 * The record of a node chosen in the picker.
 *
 * @param choice - The chosen store node.
 * @param id - The record's id.
 * @param name - The typed name; blank takes the node's.
 * @returns The record to save.
 */
export function connectionFromChoice(choice: IPipeChoice, id: string, name: string): SavedVectorConnection {
	const { address, nodeId, nodeName } = endpointFromChoice(choice);
	return { id, name: name.trim() || nodeName, address, storeNodeId: nodeId };
}

/** The app's one store. A stored record without an address or a node cannot be called, so it is dropped. */
const store = createSavedConnectionsStore<SavedVectorConnection>({
	storePath: '.workspace/rocketride.vector.json',
	logPrefix: '[vector-ui]',
	log: (message, ...detail) => console.warn(message, ...detail),
	accept: (conn) => typeof conn?.address === 'string' && conn.address !== '' && typeof conn.storeNodeId === 'string' && conn.storeNodeId !== '',
});

/** Reads the list from the connected server's user store and takes ownership of it. */
export const loadSavedConnections = store.load;
/** Resets the store on app unmount. */
export const resetSavedConnections = store.reset;
/** Inserts or replaces a connection by id; resolves once the write landed, rejects when it failed. */
export const upsertSavedConnection = store.upsert;
/** Removes a connection from the list. */
export const deleteSavedConnection = store.remove;
/** The current list. */
export const listSavedConnections = store.list;
/** Subscribes to the list. */
export const useSavedConnections = store.useList;
/** Subscribes to the list's load status. */
export const useSavedConnectionsStatus = store.useStatus;
