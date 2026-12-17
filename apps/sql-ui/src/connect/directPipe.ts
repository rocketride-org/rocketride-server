// MIT License
//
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
// DIRECT PIPE — the names of a direct connection's temp pipeline
//
// A direct record's temp pipeline runs under a project id that names BOTH the
// record and the keyring connection it was started with:
// `sqlconn-<record id>-<connection id>`. Its run reads its connection choice
// under that id's dev key, and the resolver only ever chooses that very
// connection there, so any live control under the id, started from any realm,
// before a reload or left behind by a stop that failed, was started with that
// connection. A record that moves to another connection gets another project
// id, and `useExisting` can never reach a control still holding the old login.
//
// The cost is one choice and one recorded requirement per record and
// connection pair. When a pair is retired (its record deleted, or naming
// another connection), the owner realm forgets both: the choice is cleared and
// the pipeline is validated with no credentialed node, which removes the
// person's recorded requirements under that key from the Agent Connections
// listing. Both are best effort.
// =============================================================================

import { PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import type { RocketRideClient } from 'rocketride';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The source that hosts tool nodes without moving data. */
export const TOOLS_PROVIDER = 'rocketride.tools';
/** The source component id of a direct connection's temp pipeline. */
export const TOOLS_SOURCE_ID = 'tools_1';
/** Project-id prefix of the temp pipelines, and of a direct endpoint's key. */
export const DIRECT_PROJECT_PREFIX = 'sqlconn-';
/**
 * The prefix of the key an unpublished pipeline's run reads its connection
 * choices under: `dev:<project id>` (the server's `pipeline_key_for`). An
 * `appId` on the start never changes it.
 */
const DEV_AGENT_KEY_PREFIX = 'dev:';
/** One address segment, as the server's project-id grammar takes it. */
const SEGMENT = /^[A-Za-z0-9_-]+$/;

// =============================================================================
// TYPES
// =============================================================================

/** The record and connection a temp pipeline is started for. */
export interface DirectPair {
	/** The saved record's id. */
	recordId: string;
	/** The record's database provider, e.g. `rocketride.db_mysql`. */
	provider: string;
	/** The keyring connection the node logs in with. */
	connectionId: string;
}

/** What {@link retiredPairs} reads of a saved record (either mode). */
export interface ListedRecord {
	/** The record's id. */
	id: string;
	/** `direct` or `pipeline`. */
	mode: string;
	/** A direct record's provider. */
	provider?: string;
	/** A direct record's keyring connection. */
	connectionId?: string;
}

// =============================================================================
// NAMES
// =============================================================================

/**
 * The temp pipeline's project id for one record and connection.
 *
 * @param pair - The record and its connection.
 * @returns `sqlconn-<record id>-<connection id>`.
 * @throws When either id is not one address segment (letters, digits, `_`, `-`).
 */
export function directProjectId(pair: DirectPair): string {
	if (!SEGMENT.test(pair.recordId) || !SEGMENT.test(pair.connectionId)) {
		throw new Error('A saved connection or keyring connection id holds characters a pipeline id cannot carry');
	}
	return `${DIRECT_PROJECT_PREFIX}${pair.recordId}-${pair.connectionId}`;
}

/**
 * The database node id inside a direct connection's temp pipeline.
 *
 * @param provider - The record's provider.
 * @returns `<the provider's name without its namespace>_1`: a component id holds no dot. A node named `tools` gets `tools_2`.
 */
export function directNodeId(provider: string): string {
	const id = `${provider.slice(provider.lastIndexOf('.') + 1)}_1`;
	// A developer's database node may be named tools (acme.tools), and the engine refuses two components with one id
	return id === TOOLS_SOURCE_ID ? 'tools_2' : id;
}

/**
 * The agent key a temp pipeline reads its connection choices under: the dev
 * key of its project id.
 *
 * @param pair - The record and its connection.
 * @returns `dev:sqlconn-<record id>-<connection id>`.
 */
export function directAgentKey(pair: DirectPair): string {
	return `${DEV_AGENT_KEY_PREFIX}${directProjectId(pair)}`;
}

// =============================================================================
// FORGETTING A RETIRED PAIR
// =============================================================================

/**
 * Forget what a retired record and connection pair left in the keyring: the
 * person's choice for its node, then the requirements recorded for them
 * under its key (a validation of the pipeline with no credentialed node
 * records none, which removes them). Never throws; each step that fails is
 * logged and the next still runs.
 *
 * @param client - The owner realm's client.
 * @param pair - The retired pair.
 */
export async function forgetDirectPair(client: RocketRideClient, pair: DirectPair): Promise<void> {
	let projectId: string;
	try {
		projectId = directProjectId(pair);
	} catch {
		// No temp pipeline ever ran under ids that break the grammar
		return;
	}

	// Step 1: the choice, cleared at the person's own level, where the resolver made it
	try {
		await client.credentials.choose(`${DEV_AGENT_KEY_PREFIX}${projectId}`, directNodeId(pair.provider), [{ level: { kind: 'user' }, connectionId: null }]);
	} catch (err) {
		console.log('[sql-ui] could not clear the connection choice of a retired temp pipeline', projectId, err);
	}

	// Step 2: the recorded requirements, replaced by none
	try {
		await client.validate({
			pipeline: { schema: PIPELINE_FORMAT_SCHEMA, project_id: projectId, source: TOOLS_SOURCE_ID, components: [{ id: TOOLS_SOURCE_ID, provider: TOOLS_PROVIDER, config: {} }] },
			source: TOOLS_SOURCE_ID,
		});
	} catch (err) {
		console.log('[sql-ui] could not remove the recorded requirements of a retired temp pipeline', projectId, err);
	}
}

/**
 * The pairs a change to the saved list retires: each direct record naming a
 * connection that the new list deletes, turns into a pipeline-bound record,
 * or moves to another connection or provider.
 *
 * @param before - The list before the change.
 * @param after - The list after it.
 * @returns The retired pairs.
 */
export function retiredPairs(before: ReadonlyArray<ListedRecord>, after: ReadonlyArray<ListedRecord>): DirectPair[] {
	const retired: DirectPair[] = [];
	for (const old of before) {
		if (old.mode !== 'direct' || !old.connectionId || !old.provider) continue;
		const pair = { recordId: old.id, provider: old.provider, connectionId: old.connectionId };
		if (!isCurrentPair(pair, after)) retired.push(pair);
	}
	return retired;
}

/**
 * Whether a list still has a direct record on this pair: its record, direct,
 * naming the same connection and provider. A pair one write retired and a
 * later write brought back (a record moved A -> B -> A) is current again, and
 * its keyring choice must not be forgotten.
 *
 * @param pair - The pair.
 * @param list - The list.
 * @returns True when the list has the pair.
 */
export function isCurrentPair(pair: DirectPair, list: ReadonlyArray<ListedRecord>): boolean {
	return list.some((conn) => conn.id === pair.recordId && conn.mode === 'direct' && conn.connectionId === pair.connectionId && conn.provider === pair.provider);
}
