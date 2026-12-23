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

import { useSyncExternalStore } from 'react';
import { createSavedConnectionsStore, endpointFromChoice } from 'shared/explorer';
import type { SavedConnectionBase } from 'shared/explorer';
import type { IPipeChoice } from 'shared/components/pipe-picker';
import { forgetConnection } from './history';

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

/** The app's one store. A stored record missing any field cannot be listed or called, so it is dropped. */
const store = createSavedConnectionsStore<SavedVectorConnection>({
	storePath: '.workspace/rocketride.vector.json',
	logPrefix: '[vector-ui]',
	log: (message, ...detail) => console.warn(message, ...detail),
	accept: (conn) => [conn?.id, conn?.name, conn?.address, conn?.storeNodeId].every((field) => typeof field === 'string' && field !== ''),
});

/** Reads the list from the connected server's user store and takes ownership of it. */
export const loadSavedConnections = store.load;
/** Inserts or replaces a connection by id; resolves once the write landed, rejects when it failed. */
export const upsertSavedConnection = store.upsert;
/** Subscribes to the list. */
export const useSavedConnections = store.useList;
/** Subscribes to the list's load status. */
export const useSavedConnectionsStatus = store.useStatus;

/** The deletes on their way, by connection id. Replaced, never changed, so a subscriber sees each change. */
let deletes: ReadonlyMap<string, Promise<void>> = new Map();
const deletesListeners = new Set<() => void>();

/** Replaces the deletes on their way and tells the subscribers. */
function setDeletes(next: ReadonlyMap<string, Promise<void>>): void {
	deletes = next;
	for (const listener of deletesListeners) listener();
}

/**
 * Removes a connection, and its history once it is gone. A delete already on its way is not sent again.
 *
 * @param id - The connection's id.
 * @returns Resolves once the write landed; rejects, with the list unchanged, when it failed.
 */
export function deleteSavedConnection(id: string): Promise<void> {
	const sent = deletes.get(id);
	if (sent) return sent;
	const written = store.remove(id).then(() => forgetConnection(id)).finally(() => {
		if (deletes.get(id) === written) setDeletes(new Map([...deletes].filter(([other]) => other !== id)));
	});
	setDeletes(new Map(deletes).set(id, written));
	return written;
}

const subscribeDeletes = (listener: () => void): (() => void) => {
	deletesListeners.add(listener);
	return () => { deletesListeners.delete(listener); };
};

/** Subscribes to the deletes on their way, by connection id. */
export const useDeletingConnections = (): ReadonlyMap<string, unknown> => useSyncExternalStore(subscribeDeletes, () => deletes);

/** Resets the store on app unmount. */
export function resetSavedConnections(): void {
	store.reset();
	setDeletes(new Map());
}
