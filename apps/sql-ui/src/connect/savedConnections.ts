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
// CONNECT — SAVED CONNECTIONS (the user's connection list, two modes)
// =============================================================================
//
// A saved connection is one of two records:
//  - 'pipeline': bound to a database node of a pipe the caller can reach,
//    by its address and node id.
//  - 'direct': owns its node config (the database, table and execution
//    settings) and names the keyring connection the node logs in with
//    (`connectionId`); the resolver materialises a temporary tool pipeline on
//    demand and chooses that connection for its node first (see resolver.ts).
//
// The list is the shared explorer saved-connections store (one writer, the
// controller realm; documents hold a read-only replica), kept in the user's
// server store at `@me/.workspace/rocketride.sql.json`. This module creates
// the app's one instance and keeps the names the rest of the app imports.
//
// Every app the user runs can read that store, so a record holds no secret:
// the host, user and password live in the keyring connection, which keeps
// them encrypted. A record saved before that may still hold its node's old
// login fields; keyring.ts moves it.
// =============================================================================

import { createSavedConnectionsStore } from 'shared/explorer';
import type { SavedConnectionBase, SavedConnectionsStatus } from 'shared/explorer';
import { forgetDirectPair, isCurrentPair, retiredPairs } from './directPipe';

export { newConnectionId } from 'shared/explorer';
export type { SavedConnectionsStatus };

// =============================================================================
// TYPES
// =============================================================================

/**
 * A connection bound to a database node of a pipe the caller can reach
 * (plan 3.6): the ADDRESS the tool call is made on and the NODE to call.
 */
export interface PipelineBoundConnection extends SavedConnectionBase {
	mode: 'pipeline';
	/** The pipe address (`developerId.pipelineId[.source]`). */
	address: string;
	/** Pipeline display name (shown as the row's detail line). */
	pipelineName: string;
	/** The database component id inside the pipeline. */
	nodeId: string;
	/** Component provider when it was known at save time (a node found by classType has none). */
	provider?: string;
}

/** A connection that owns its node config (temp tool pipeline on open). */
export interface DirectConnection extends SavedConnectionBase {
	mode: 'direct';
	/** Component provider, e.g. 'rocketride.db_mysql'. */
	provider: string;
	/**
	 * The node configuration (NodeConfigForm output). It holds no login
	 * field; a record saved before keyring connections may still hold the
	 * old ones until it is moved (keyring.ts).
	 */
	config: Record<string, unknown>;
	/**
	 * The keyring connection the node logs in with: one of the person's own,
	 * chosen for the temp pipeline's node before it starts. Absent on a
	 * record saved before keyring connections.
	 */
	connectionId?: string;
}

/** One saved connection. */
export type SavedSqlConnection = PipelineBoundConnection | DirectConnection;

// =============================================================================
// STORE
// =============================================================================

/**
 * The app's one store. A pipeline-bound record from before addresses
 * (projectId + source, no address) cannot be reached any more: there is no
 * developer id to build its address from. It is dropped from the loaded list
 * and said so; the next commit writes the list without it.
 */
export const savedConnectionsStore = createSavedConnectionsStore<SavedSqlConnection>({
	storePath: '.workspace/rocketride.sql.json',
	logPrefix: '[sql-ui]',
	log: (message, ...detail) => console.log(message, ...detail),
	accept: (conn) => {
		if (conn.mode !== 'pipeline' || typeof conn.address === 'string') return true;
		console.log('[sql-ui] dropped a saved connection without an address (pre-address record)', conn.id, conn.name);
		return false;
	},
	// Once the list without them is durable, the pairs it retired (a direct
	// record deleted, or naming another connection) are forgotten in the
	// keyring, one after another; a write that failed retires nothing. A pair
	// a later change brought back by then (A -> B -> A within one write) is
	// current again and keeps its choice
	afterCommit: async (previous, next, client) => {
		for (const pair of retiredPairs(previous, next)) {
			if (!isCurrentPair(pair, savedConnectionsStore.list())) await forgetDirectPair(client, pair);
		}
	},
});

/** The OWNER realm's load (the realm that renders the sidebar list). */
export const loadSavedConnections = savedConnectionsStore.load;
/** Resets the store on app unmount, unless another consumer still renders the list. */
export const resetSavedConnections = savedConnectionsStore.reset;
/** Applies the controller's published list as a read-only replica. */
export const applySavedConnections = savedConnectionsStore.apply;
/** Plain subscription to the list; returns unsubscribe. */
export const subscribeSavedConnections = savedConnectionsStore.subscribe;
/** The current list. */
export const getSavedConnections = savedConnectionsStore.list;
/** The store's load status. */
export const getSavedConnectionsStatus = savedConnectionsStore.status;
/**
 * Inserts or replaces a connection by id; queued until the owner load.
 * Resolves once the store write landed; rejects when it failed.
 */
export const upsertSavedConnection = savedConnectionsStore.upsert;
/**
 * Replaces a record with its rewrite only while the list still holds it
 * unchanged, durable before it resolves: the commit of a move into a keyring
 * connection (keyring.ts).
 */
export const replaceSavedConnectionIfUnchanged = savedConnectionsStore.replaceIfUnchanged;
/** Removes a connection from the list. */
export const deleteSavedConnection = savedConnectionsStore.remove;
/** Looks a connection up by id. */
export const getSavedConnection = savedConnectionsStore.get;
/** Subscribes to the saved-connection list. */
export const useSavedConnections = savedConnectionsStore.useList;
/** Subscribes to the list's load lifecycle. */
export const useSavedConnectionsStatus = savedConnectionsStore.useStatus;
