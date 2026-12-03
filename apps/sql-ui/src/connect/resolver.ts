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
// RESOLVER — saved connection -> endpoint (plan 3.6)
//
// A PIPELINE-BOUND connection already is its endpoint: the address and the
// node it saved. A DIRECT connection has no pipe of its own, so this module
// starts one for it — a two-node spec (a `tools` source hosting the
// configured database node) through `client.use()`, which answers the id
// of the caller's @spec control in the token slot. The node holds no login:
// before each start the record's keyring connection is chosen for it at the
// person's own level, under the key the temp pipeline's run reads its
// choices under (`dev:sqlconn-<id>`). That control id is what
// every tool call on the direct endpoint is made on (the slot `client.tool()`
// sends its `address` in); it is remembered per endpoint key
// along with the start procedure (revival) and a holder count, so the temp
// pipeline is torn down when its last document closes and revived if its
// idle ttl ended it between two statements.
// =============================================================================

import type { RocketRideClient } from 'rocketride';
import type { SqlEndpoint } from './types';
import type { DirectConnection, SavedSqlConnection } from './savedConnections';
import { getSavedConnection } from './savedConnections';
import { withoutLogin } from './keyring';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Idle ttl of a direct connection's temp pipeline (seconds). */
const DIRECT_TTL_SECONDS = 15 * 60;
/** The source that hosts tool nodes without moving data. */
const TOOLS_PROVIDER = 'tools';
/** The source component id of a direct connection's temp pipeline. */
const TOOLS_SOURCE_ID = 'tools_1';
/** Project-id prefix of the temp pipelines (also what discovery skips). */
const DIRECT_PROJECT_PREFIX = 'sqlconn-';
/**
 * The prefix of the key an unpublished pipeline's run reads its connection
 * choices under: `dev:<project id>` (the server's `pipeline_key_for`). An
 * `appId` on the start never changes it.
 */
const DEV_AGENT_KEY_PREFIX = 'dev:';

// =============================================================================
// THE APP THE TEMP PIPELINES RUN FOR
// =============================================================================

/**
 * The shell's active app id in this realm, passed as `appId` when a temp
 * pipeline starts: the run is attributed to that app and lives in its
 * namespace, so a user whose organization has no developer id can open a
 * direct connection. Undefined until the realm's root says which app is
 * active; a temp pipeline then starts with no `appId`, as it always did.
 */
let activeAppId: string | undefined;

/**
 * Names the app this realm's temp pipelines run for: the app the user has
 * open in the shell. Called by the mount that knows it (`useWorkspace()`);
 * a realm that cannot know it never calls this.
 *
 * @param appId - The shell's active app id, or undefined to send none.
 */
export function setDirectAppId(appId: string | undefined): void {
	activeAppId = appId || undefined;
}

// =============================================================================
// KEYS
// =============================================================================

/**
 * The temp pipeline's project id for a direct connection.
 *
 * @param conn - The direct connection.
 * @returns `sqlconn-<id>`.
 */
function directProjectId(conn: DirectConnection): string {
	return `${DIRECT_PROJECT_PREFIX}${conn.id}`;
}

/**
 * The database node id inside a direct connection's temp pipeline.
 *
 * @param conn - The direct connection.
 * @returns `<provider>_1`.
 */
function directNodeId(conn: DirectConnection): string {
	return `${conn.provider}_1`;
}

/**
 * The agent key a direct connection's temp pipeline reads its connection
 * choices under: the dev key of its project id.
 *
 * @param conn - The direct connection.
 * @returns `dev:sqlconn-<id>`.
 */
function directAgentKey(conn: DirectConnection): string {
	return `${DEV_AGENT_KEY_PREFIX}${directProjectId(conn)}`;
}

/**
 * The endpoint key a saved connection resolves to — derivable BEFORE anything
 * starts, so documents and history can be keyed by it.
 *
 * @param conn - The saved connection.
 * @returns `${address}:${nodeId}` for a pipeline-bound connection,
 *          `sqlconn-<id>:<provider>_1` for a direct one.
 */
export function endpointKeyForConnection(conn: SavedSqlConnection): string {
	if (conn.mode === 'pipeline') return `${conn.address}:${conn.nodeId}`;
	return `${directProjectId(conn)}:${directNodeId(conn)}`;
}

/**
 * Whether an endpoint key names a direct connection's temp pipeline.
 *
 * @param key - An endpoint key.
 * @returns True for a direct connection.
 */
export function isDirectEndpointKey(key: string): boolean {
	return key.startsWith(DIRECT_PROJECT_PREFIX);
}

// =============================================================================
// DIRECT CONNECTION STATE (per realm)
// =============================================================================

/** Direct endpoint key -> the address its temp pipeline answers on. */
const addresses = new Map<string, string>();
/** Direct endpoint key -> how to start the temp pipeline again. */
const revivals = new Map<string, () => Promise<void>>();
/** Direct endpoint key -> open documents holding it. */
const holders = new Map<string, number>();
/**
 * Direct endpoint key -> the keyring connection its live temp pipeline was
 * started with. A live control keeps the credentials it resolved when it
 * started, so a start for a record now naming another connection stops it
 * first instead of attaching to it.
 */
const startedWith = new Map<string, string | undefined>();

/**
 * The revival procedure of a direct endpoint, when one is registered.
 *
 * @param key - The endpoint key.
 * @returns The start procedure, or undefined for a pipeline-bound endpoint.
 */
export function revivalFor(key: string): (() => Promise<void>) | undefined {
	return revivals.get(key);
}

/**
 * The control id a direct endpoint's temp pipeline answers on RIGHT NOW.
 *
 * A revival (by this document or another holding the same connection)
 * replaces the id after the idle ttl ended the control, so a session reads
 * it here before every call instead of keeping the id it was created with.
 *
 * @param key - The endpoint key.
 * @returns The current control id, or undefined for a pipeline-bound
 *          endpoint or a direct one that is not started.
 */
export function directAddressFor(key: string): string | undefined {
	return addresses.get(key);
}

// =============================================================================
// RESOLUTION
// =============================================================================

/**
 * The endpoint a node's Explore button opens (plan 3.6): the tool document
 * `tool:rocketride.sql/<address>/<nodeId>` binds to the running control's
 * address and the database node, with no saved connection behind it. Same
 * key shape as a pipeline-bound connection, so history and the schema tree
 * key on it the same way.
 *
 * @param address - The running control's address.
 * @param nodeId - The database node's component id.
 * @returns The endpoint, ready to query (a tool borrow by address).
 */
export function endpointForOpenTool(address: string, nodeId: string): SqlEndpoint {
	return {
		key: `${address}:${nodeId}`,
		address,
		pipelineName: address,
		nodeId,
		nodeName: nodeId,
	};
}

/**
 * The endpoint of a saved connection, without starting anything.
 *
 * @param conn - The saved connection.
 * @returns The endpoint; a direct connection's `address` is the control id
 *          its temp pipeline last answered with, or '' before it was started.
 */
export function endpointForConnection(conn: SavedSqlConnection): SqlEndpoint {
	if (conn.mode === 'pipeline') {
		return {
			key: endpointKeyForConnection(conn),
			address: conn.address,
			pipelineName: conn.pipelineName,
			nodeId: conn.nodeId,
			nodeName: conn.name,
			...(conn.provider ? { provider: conn.provider } : {}),
		};
	}
	const key = endpointKeyForConnection(conn);
	return {
		key,
		address: addresses.get(key) ?? '',
		pipelineName: `SQL: ${conn.name}`,
		nodeId: directNodeId(conn),
		nodeName: conn.name,
		provider: conn.provider,
	};
}

/**
 * Resolve a saved connection to a usable endpoint. A direct connection's
 * temp pipeline is started here (or re-attached with `useExisting`), and
 * the address it answers on becomes the endpoint's address.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The endpoint.
 * @throws When the temp pipeline cannot start.
 */
export async function resolveEndpoint(client: RocketRideClient, conn: SavedSqlConnection): Promise<SqlEndpoint> {
	if (conn.mode === 'pipeline') {
		return endpointForConnection(conn);
	}
	const key = endpointKeyForConnection(conn);
	const projectId = directProjectId(conn);
	const nodeId = directNodeId(conn);
	// The app at open time, not at revival: a revival after the shell switched
	// apps restarts the same connection, so it stays attributed to the app
	// that opened it.
	const appId = activeAppId;
	const start = async (revival: boolean): Promise<void> => {
		// Step 1: the record as it is NOW. A revival after the record was
		// edited or moved into a connection starts with its current config and
		// connection, never the copy this endpoint was first opened with; a
		// revival of a record deleted or no longer direct is refused. The
		// first start may use the record it was handed: a just-saved record
		// can be opened before its commit reaches this realm's list.
		const current = getSavedConnection(conn.id);
		if (revival && current?.mode !== 'direct') {
			throw new Error(`${conn.name} was deleted or is no longer a direct connection, so it is not started again`);
		}
		const record = current?.mode === 'direct' ? current : conn;

		// Step 2: a live control started with another connection is stopped,
		// so this start resolves the record's connection instead of
		// attaching to one still holding the previous connection's login
		const live = addresses.get(key);
		if (live && startedWith.get(key) !== record.connectionId) {
			addresses.delete(key);
			startedWith.delete(key);
			try {
				await client.terminate(live);
			} catch (err) {
				// An idle ttl may have ended it already
				console.log('[sql-ui] could not stop a temp pipeline started with the previous connection', key, err);
			}
		}

		// Step 3: the record's connection, chosen for the node before the run
		// reads its choices. A record naming none starts without a choice, and
		// the server refuses the run with TASK_AUTH_REQUIRED.
		if (record.connectionId) {
			await client.credentials.choose(directAgentKey(record), nodeId, [{ level: { kind: 'user' }, connectionId: record.connectionId }]);
		}

		// Step 4: the temp pipeline, its node config without any login field
		// an old record may still hold
		const started = await client.use({
			pipeline: {
				project_id: projectId,
				source: TOOLS_SOURCE_ID,
				components: [
					{ id: TOOLS_SOURCE_ID, provider: TOOLS_PROVIDER, config: {} },
					{ id: nodeId, provider: record.provider, config: withoutLogin(record.config), control: [{ classType: 'tool', from: TOOLS_SOURCE_ID }] },
				],
			},
			useExisting: true,
			ttl: DIRECT_TTL_SECONDS,
			name: `SQL: ${conn.name}`,
			...(appId ? { appId } : {}),
		});
		// The token slot carries the control id (C.22); the direct endpoint's
		// "address" is that id, since tool() sends it in the same slot.
		addresses.set(key, started.token);
		startedWith.set(key, record.connectionId);
	};
	await start(false);
	revivals.set(key, () => start(true));
	holders.set(key, (holders.get(key) ?? 0) + 1);
	return endpointForConnection(conn);
}

/**
 * Release one holder of a direct endpoint; the last one terminates its temp
 * pipeline. Pipeline-bound endpoints have nothing to release.
 *
 * @param client - The realm's client.
 * @param endpointKey - The endpoint key.
 */
export async function releaseDirectEndpoint(client: RocketRideClient, endpointKey: string): Promise<void> {
	if (!isDirectEndpointKey(endpointKey)) return;
	const remaining = (holders.get(endpointKey) ?? 1) - 1;
	if (remaining > 0) {
		holders.set(endpointKey, remaining);
		return;
	}
	holders.delete(endpointKey);
	revivals.delete(endpointKey);
	startedWith.delete(endpointKey);
	const address = addresses.get(endpointKey);
	addresses.delete(endpointKey);
	if (!address) return;
	try {
		await client.terminate(address);
	} catch (err) {
		console.log('[sql-ui] releaseDirectEndpoint failed', endpointKey, err);
	}
}
