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
// of the caller's own control in the token slot. The node holds no login:
// before each start the record's keyring connection is made the person's own
// choice for it (`credentials.use`), under the key the temp pipeline's run
// reads it under. The project id names the record AND the connection
// (`sqlconn-<id>-<connection id>`, directPipe.ts), so a live control the
// start attaches to was started with that connection, whoever started it
// (R315). The run's reply names the connection its node resolved, and a run
// on any other connection is not used. That control id is what
// every tool call on the direct endpoint is made on (the slot `client.tool()`
// sends its `address` in); it is remembered per endpoint key
// along with the start procedure (revival) and a holder count, so the temp
// pipeline is torn down when its last document closes and revived if its
// idle ttl ended it between two statements.
// =============================================================================

import { PIPELINE_FORMAT_SCHEMA } from 'rocketride';
import type { RocketRideClient } from 'rocketride';
import type { SqlEndpoint } from './types';
import type { SavedSqlConnection } from './savedConnections';
import { getSavedConnection, noteDirectOpening } from './savedConnections';
import { isOldProfileForm, withoutLogin } from './keyring';
import { DIRECT_PROJECT_PREFIX, TOOLS_PROVIDER, TOOLS_SOURCE_ID, directAgentKey, directAppId, directNamespace, directNodeId, directProjectId } from './directPipe';
import type { DirectPair } from './directPipe';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Idle ttl of a direct connection's temp pipeline (seconds). */
const DIRECT_TTL_SECONDS = 15 * 60;

// =============================================================================
// KEYS
// =============================================================================

/**
 * The endpoint key a saved connection resolves to — derivable BEFORE anything
 * starts, so documents and history can be keyed by it. A direct record's key
 * names the record, never its connection: its documents and history stay its
 * own when it moves to another connection.
 *
 * @param conn - The saved connection.
 * @returns `${address}:${nodeId}` for a pipeline-bound connection,
 *          `sqlconn-<id>:<provider>_1` for a direct one.
 */
export function endpointKeyForConnection(conn: SavedSqlConnection): string {
	if (conn.mode === 'pipeline') return `${conn.address}:${conn.nodeId}`;
	return `${DIRECT_PROJECT_PREFIX}${conn.id}:${directNodeId(conn.provider)}`;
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
 * Direct endpoint key -> the project id its live temp pipeline was started
 * under, which names its connection. A live control keeps the credentials it
 * resolved when it started, so a start for a record now naming another
 * connection stops this realm's control of the old one at once; the ttl ends
 * one started elsewhere, which no start can reach (its project id differs).
 */
const startedAs = new Map<string, string>();

/**
 * Whether a `use()` reply attached to a live control that runs something
 * other than what the call asked: another node config (`pipeline`), which
 * `useExisting` keeps as it runs.
 *
 * @param started - The reply.
 * @returns True when the control runs other settings than the record's.
 */
function attachedToOtherSettings(started: Record<string, unknown>): boolean {
	const ignored = Array.isArray(started.ignored) ? started.ignored : [];
	return ignored.includes('pipeline');
}

/**
 * The connection a `use()` reply says a node of the run resolved: its
 * `credentials` maps each credentialed node id to that connection's id.
 *
 * @param started - The reply.
 * @param nodeId - The node.
 * @returns The connection id, or undefined when the reply names none for the node.
 */
function connectionOfNode(started: Record<string, unknown>, nodeId: string): string | undefined {
	const bound = started.credentials;
	if (!bound || typeof bound !== 'object') return undefined;
	const id = (bound as Record<string, unknown>)[nodeId];
	return typeof id === 'string' ? id : undefined;
}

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
		nodeId: directNodeId(conn.provider),
		nodeName: conn.name,
		provider: conn.provider,
	};
}

/**
 * Resolve a saved connection to a usable endpoint. A direct connection's
 * temp pipeline is started here (or re-attached with `useExisting`, under a
 * project id that names its connection), and the address it answers on
 * becomes the endpoint's address. A control attached to that runs other
 * settings than the record's is stopped and started once more; attached to
 * such a control again, the start is refused. A run whose reply does not
 * say its database node logs in with the record's connection is not used:
 * stopped when this call started it, left running when it was already live.
 *
 * @param client - The realm's client.
 * @param conn - The saved connection.
 * @returns The endpoint.
 * @throws When the record names no connection, the temp pipeline cannot
 *         start with the record's own settings, or its run would log in
 *         with another connection.
 */
export async function resolveEndpoint(client: RocketRideClient, conn: SavedSqlConnection): Promise<SqlEndpoint> {
	if (conn.mode === 'pipeline') {
		return endpointForConnection(conn);
	}
	const key = endpointKeyForConnection(conn);
	// The app at open time, not at revival: a revival after the shell switched
	// apps restarts the same connection, so it stays attributed to the app
	// that opened it, and its connection choice stays in that app's namespace.
	const appId = directAppId();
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

		// Step 2: a record the server would refuse is refused here, before
		// anything is chosen or started. One saved in the old profile form is
		// not started (a server that does not convert it refuses it) and is
		// left as it is: the editor cannot repair it either, so the person adds
		// it again
		if (isOldProfileForm(record.config)) {
			throw new Error(`${record.name} was saved by an older version and can no longer be opened: delete it and add the connection again`);
		}
		// Every direct record logs in through a connection, and the editor asks for it (connectionNeed)
		if (!record.connectionId) {
			throw new Error(`${record.name} names no connection: choose one for it, then open it again`);
		}
		const pair: DirectPair = { recordId: record.id, provider: record.provider, connectionId: record.connectionId };
		const projectId = directProjectId(pair);
		const nodeId = directNodeId(record.provider);
		// The namespace the run lives in, the app's or the account's: none refuses the start here
		const namespace = directNamespace(client, appId);

		// Step 3: this realm's live control started under another project id
		// (another connection or provider) is stopped at once; the ttl ends
		// any other, which this start cannot attach to
		const live = addresses.get(key);
		if (live && startedAs.get(key) !== projectId) {
			addresses.delete(key);
			startedAs.delete(key);
			try {
				await client.terminate(live);
			} catch (err) {
				// An idle ttl may have ended it already
				console.log('[sql-ui] could not stop a temp pipeline started with the previous connection', key, err);
			}
		}

		// Step 4: the record's connection, made the person's own choice for the
		// node before the run resolves it, under the key only this connection is
		// ever chosen under: the person's default for the type may be another of
		// their connections, so the choice is set on every start (choosing the
		// current default stores nothing, and the next start sets it again if the
		// default has moved). The record is read once more first, with nothing
		// awaited between that read and the choice: a commit that retired this
		// pair during the stop above (the record deleted, or moved to another
		// connection) refuses the start, and one that lands after the read
		// sends its clear after this choice, so the clear wins
		const now = getSavedConnection(conn.id);
		if (current && !(now?.mode === 'direct' && now.connectionId === pair.connectionId && now.provider === pair.provider)) {
			throw new Error(`${record.name} was deleted or moved to another connection while it was starting, so it is not started with the previous one`);
		}
		// The record keeps the app this pair is opened for before anything is
		// kept in its namespace, so a retirement under another app still
		// forgets the pair here
		noteDirectOpening(pair, appId);
		await client.credentials.use(directAgentKey(pair, namespace), nodeId, record.connectionId);

		// Step 5: the temp pipeline, its node config without any login field
		// an old record may still hold
		const spec = {
			pipeline: {
				schema: PIPELINE_FORMAT_SCHEMA,
				project_id: projectId,
				source: TOOLS_SOURCE_ID,
				components: [
					{ id: TOOLS_SOURCE_ID, provider: TOOLS_PROVIDER, config: {} },
					{ id: nodeId, provider: record.provider, config: withoutLogin(record.config), control: [{ classType: 'tool', from: TOOLS_SOURCE_ID }] },
				],
			},
			useExisting: true,
			ttl: DIRECT_TTL_SECONDS,
			name: `SQL: ${record.name}`,
			...(appId ? { appId } : {}),
		};
		let started = await client.use(spec);

		// Step 6: attached to a control of this connection that runs other
		// settings (the record's database edited, say): it is stopped and
		// started once more, and attached to one again, refused, so no
		// statement runs against the settings the record no longer holds
		if (attachedToOtherSettings(started)) {
			// The control may be the one this endpoint's holders already use:
			// its cached address goes first, so a restart that fails or is
			// refused leaves no holder on a stopped control (R352)
			if (addresses.get(key) === started.token) {
				addresses.delete(key);
				startedAs.delete(key);
			}
			try {
				await client.terminate(started.token);
			} catch (err) {
				console.log('[sql-ui] could not stop a temp pipeline running previous settings', key, err);
			}
			started = await client.use(spec);
			if (attachedToOtherSettings(started)) {
				// Stopped before the refusal: nothing else holds its id, so it
				// would run the previous settings until its ttl ended it
				try {
					await client.terminate(started.token);
				} catch (err) {
					console.log('[sql-ui] could not stop a temp pipeline still running previous settings', key, err);
				}
				throw new Error(`${record.name} is still running with its previous settings and could not be restarted with the new ones: close every query tab using it and open it again`);
			}
		}

		// Step 7: the run logs in with the record's connection, as its reply
		// says for the node, or it is not used. The choice above stores nothing
		// when the connection is the person's default, so a default that moved
		// (or the connection disabled or deleted) before the run read it binds
		// another connection, and the statements would run on another host. A
		// run this call started is stopped; one that was already live is left
		// running for whoever holds it
		const bound = connectionOfNode(started, nodeId);
		if (bound !== record.connectionId) {
			if (addresses.get(key) === started.token) {
				addresses.delete(key);
				startedAs.delete(key);
			}
			const unconfirmed = bound === undefined;
			if (started.converged !== 'started') {
				const what = unconfirmed ? 'did not say which connection it logs in with' : 'logs in with another connection than the one saved for it';
				throw new Error(`${record.name} is already open in a run that ${what}, so that run was not used and was left running: close every query tab using it, then open the connection again`);
			}
			try {
				await client.terminate(started.token);
			} catch (err) {
				console.log('[sql-ui] could not stop a temp pipeline started with another connection', key, err);
			}
			const what = unconfirmed ? 'did not say which connection it logs in with' : 'would log in with another connection than the one saved for it';
			throw new Error(`The run started for ${record.name} ${what}, so it was stopped before anything ran: open the connection again`);
		}

		// The token slot carries the control id (C.22); the direct endpoint's
		// "address" is that id, since tool() sends it in the same slot.
		addresses.set(key, started.token);
		startedAs.set(key, projectId);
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
	startedAs.delete(endpointKey);
	const address = addresses.get(endpointKey);
	addresses.delete(endpointKey);
	if (!address) return;
	try {
		await client.terminate(address);
	} catch (err) {
		console.log('[sql-ui] releaseDirectEndpoint failed', endpointKey, err);
	}
}
