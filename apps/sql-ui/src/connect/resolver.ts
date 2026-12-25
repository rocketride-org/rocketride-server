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
// RESOLVER — saved database -> endpoint (plan 3.6)
//
// A PIPELINE-BOUND database already is its endpoint: the address and the
// node it saved. A DIRECT database has no pipe of its own, so this module
// starts one for it — a two-node spec (a `tools` source hosting the database
// node, which names the record's keyring connection; directPipe.ts) through
// `client.use()`, which answers the id of the caller's own control in the
// token slot. The server looks the name up for the person when the run
// starts, and the reply says, for the database node, which connection it got
// and whose it is. A run whose connection is not of the owner the record was
// saved with (the person deleted their own and the name now finds their
// team's, say) is not used: it is stopped when this call started it, and the
// open is refused with what changed, so the person continues on that
// connection or picks another. That control id is what every tool call on
// the direct endpoint is made on (the slot `client.tool()` sends its
// `address` in); it is remembered per endpoint key along with the start
// procedure (revival) and a holder count, so the temp pipeline is torn down
// when its last document closes and revived if its idle ttl ended it between
// two statements.
// =============================================================================

import type { ConsentQuestion, MissingCredential, RocketRideClient } from 'rocketride';
import { consentQuestionOf, refusalDialogOf, TASK_AUTH_REQUIRED } from 'shared/tools/pipelines/authRequired';
import type { SqlEndpoint } from './types';
import type { ConnectionLevel, SavedDatabase } from './savedDatabases';
import { getSavedDatabase } from './savedDatabases';
import { DIRECT_PROJECT_PREFIX, databaseSettingOf, directAppId, directNodeId, directPipeline } from './directPipe';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Idle ttl of a direct database's temp pipeline (seconds). */
const DIRECT_TTL_SECONDS = 15 * 60;

/** The code of an open refused because the record's connection name now finds another owner's connection. */
export const LEVEL_CHANGED = 'SQL_CONNECTION_LEVEL_CHANGED';

/** The levels a start reply may name. */
const LEVELS: readonly ConnectionLevel[] = ['user', 'team', 'org'];

// =============================================================================
// TYPES
// =============================================================================

/** The connection one node of a run uses, as the start reply names it. */
export interface RunConnection {
	/** The connection's id. */
	id: string;
	/** Its name. */
	name: string;
	/** Whose it is. */
	level: ConnectionLevel;
}

/** What changed between a record and the run started for it: whose connection its name finds. */
export interface LevelChange {
	/** Whose the connection was when the record was saved. */
	saved: ConnectionLevel;
	/** The connection the run got. */
	found: RunConnection;
}

// =============================================================================
// WORDS
// =============================================================================

/**
 * Whose a connection is, in the words the server's refusals use.
 *
 * @param level - The connection's level.
 * @returns `yours`, `your team's` or `the organization's`.
 */
export function whoseWords(level: ConnectionLevel): string {
	if (level === 'user') return 'yours';
	return level === 'team' ? 'your team\'s' : 'the organization\'s';
}

/**
 * What a level change reads as: the name, whose it finds now, and whose it
 * found when the record was saved.
 *
 * @param label - The record's label.
 * @param change - The change.
 * @returns One short paragraph.
 */
export function levelChangeText(label: string, change: LevelChange): string {
	return `The name "${change.found.name}" now finds ${whoseWords(change.found.level)} connection; when ${label} was saved it found ${whoseWords(change.saved)}. Nothing was run.`;
}

// =============================================================================
// REFUSALS
// =============================================================================

/**
 * Why the database node's connection cannot serve it: the node's entry of a
 * `TASK_AUTH_REQUIRED` refusal, as the server sent it but for its node. Its
 * reason code (`name_not_found`, `connection_disabled`, `not_allowed`, ...),
 * connection type and sentence are always there.
 */
export type MissingConnection = Omit<Partial<MissingCredential>, 'node' | 'reason' | 'type' | 'text'> & { reason: string; type: string; text: string };

/** Why a saved database did not open, as plain data that crosses the tool channel. */
export interface OpenRefusal {
	/** What to show: the server's sentence for the node when it gave one, else the error's words. */
	message: string;
	/** The refusal's code, when it has one. */
	code?: string;
	/** For `TASK_AUTH_REQUIRED`: the database node's entry. */
	missing?: MissingConnection;
	/** For {@link LEVEL_CHANGED}: whose connection the name finds now. */
	levelChange?: LevelChange;
	/** For a `TASK_AUTH_REQUIRED` refusal that waits only for its uses' answers: the question the consent dialog asks. */
	consent?: ConsentQuestion;
}

/**
 * Whether a value is a plain object.
 *
 * @param value - Any value.
 * @returns True for a non-array object.
 */
function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * The entry of a refusal's `missing` for one node: that node's, else the
 * first well-formed one, kept whole but for its node. The SDK carries a
 * list; an open refusal that crossed the tool channel carries the one entry.
 *
 * @param missing - The refusal's `missing` (anything).
 * @param nodeId - The database node's id, when known.
 * @returns The entry, or undefined when it holds none.
 */
function missingEntryOf(missing: unknown, nodeId: string | undefined): MissingConnection | undefined {
	const list = Array.isArray(missing) ? missing : isObject(missing) ? [missing] : [];
	const entries: Array<MissingConnection & { node?: unknown }> = [];
	for (const raw of list) {
		if (!isObject(raw) || typeof raw.reason !== 'string' || typeof raw.type !== 'string' || typeof raw.text !== 'string') continue;
		entries.push({ ...raw, reason: raw.reason, type: raw.type, text: raw.text });
	}
	const picked = entries.find((entry) => entry.node === nodeId) ?? entries[0];
	if (!picked) return undefined;
	const { node: _node, ...entry } = picked;
	return entry;
}

/**
 * A level change as an error or a channel reply carries it, when well formed.
 *
 * @param value - The carried value.
 * @returns The change, or undefined.
 */
function levelChangeOf(value: unknown): LevelChange | undefined {
	if (!isObject(value) || !LEVELS.includes(value.saved as ConnectionLevel) || !isObject(value.found)) return undefined;
	const { id, name, level } = value.found;
	if (typeof id !== 'string' || typeof name !== 'string' || !LEVELS.includes(level as ConnectionLevel)) return undefined;
	return { saved: value.saved as ConnectionLevel, found: { id, name, level: level as ConnectionLevel } };
}

/**
 * Why an open failed, read from what it threw: the refusal's code, the
 * database node's entry of a `TASK_AUTH_REQUIRED` refusal (the SDK's
 * `missing`, else the packet it keeps), the question of such a refusal that
 * waits only for its uses' answers (the shared `refusalDialogOf` decides), or
 * a level change.
 *
 * @param err - What the open threw.
 * @param nodeId - The database node's id, when known.
 * @returns The refusal as plain data.
 */
export function openRefusalOf(err: unknown, nodeId?: string): OpenRefusal {
	const words = err instanceof Error ? err.message : String(err);
	if (!isObject(err)) return { message: words };
	const carrier = err as { code?: unknown; missing?: unknown; dapResult?: { missing?: unknown }; levelChange?: unknown };
	const code = typeof carrier.code === 'string' ? carrier.code : undefined;
	const missing = code === TASK_AUTH_REQUIRED ? missingEntryOf(carrier.missing, nodeId) ?? missingEntryOf(carrier.dapResult?.missing, nodeId) : undefined;
	const consent = refusalDialogOf(err) === 'consent' ? consentQuestionOf(err) : null;
	const levelChange = code === LEVEL_CHANGED ? levelChangeOf(carrier.levelChange) : undefined;
	return {
		message: missing?.text ?? words,
		...(code ? { code } : {}),
		...(missing ? { missing } : {}),
		...(consent ? { consent } : {}),
		...(levelChange ? { levelChange } : {}),
	};
}

// =============================================================================
// KEYS
// =============================================================================

/**
 * The endpoint key a saved database resolves to — derivable BEFORE anything
 * starts, so documents and history can be keyed by it. A direct record's key
 * names the record, never its connection: its documents and history stay its
 * own when it moves to another connection.
 *
 * @param db - The saved database.
 * @returns `${address}:${nodeId}` for a pipeline-bound database,
 *          `sqldb-<id>:<provider>_1` for a direct one.
 */
export function endpointKeyForDatabase(db: SavedDatabase): string {
	if (db.mode === 'pipeline') return `${db.address}:${db.nodeId}`;
	return `${DIRECT_PROJECT_PREFIX}${db.id}:${directNodeId(db.provider)}`;
}

/**
 * Whether an endpoint key names a direct database's temp pipeline.
 *
 * @param key - An endpoint key.
 * @returns True for a direct database.
 */
export function isDirectEndpointKey(key: string): boolean {
	return key.startsWith(DIRECT_PROJECT_PREFIX);
}

// =============================================================================
// DIRECT DATABASE STATE (per realm)
// =============================================================================

/** Direct endpoint key -> the address its temp pipeline answers on. */
const addresses = new Map<string, string>();
/** Direct endpoint key -> how to start the temp pipeline again. */
const revivals = new Map<string, () => Promise<void>>();
/** Direct endpoint key -> open documents holding it. */
const holders = new Map<string, number>();
/** Direct endpoint key -> the open documents told when a revival finds its name moved to another owner. */
const levelWatchers = new Map<string, Set<(err: Error) => void>>();

/**
 * Watches a direct endpoint for a level change found while it is open: a
 * revival (its run ended and started again between two statements) whose
 * fresh start got another owner's connection is refused with
 * {@link LEVEL_CHANGED}, and the document holding it is told, so it can offer
 * what the open-time stop offers. Nothing is told in a realm that does not
 * revive (a dev-tool frame: the controller owns the revival).
 *
 * @param key - The endpoint key.
 * @param listener - Told the refusal (its `code` and `levelChange`).
 * @returns Stops watching.
 */
export function watchLevelChange(key: string, listener: (err: Error) => void): () => void {
	const watchers = levelWatchers.get(key) ?? new Set();
	watchers.add(listener);
	levelWatchers.set(key, watchers);
	return () => {
		watchers.delete(listener);
		if (watchers.size === 0 && levelWatchers.get(key) === watchers) levelWatchers.delete(key);
	};
}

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
 * The connection a `use()` reply says a node of the run uses: its
 * `credentials` maps each node that takes a connection to its id, name and
 * whose it is.
 *
 * @param started - The reply.
 * @param nodeId - The node.
 * @returns The connection, or undefined when the reply names none for the node.
 */
function connectionOfNode(started: Record<string, unknown>, nodeId: string): RunConnection | undefined {
	const bound = started.credentials;
	if (!bound || typeof bound !== 'object') return undefined;
	const entry = (bound as Record<string, unknown>)[nodeId];
	if (!entry || typeof entry !== 'object') return undefined;
	const { id, name, level } = entry as Record<string, unknown>;
	if (typeof id !== 'string' || typeof name !== 'string' || !LEVELS.includes(level as ConnectionLevel)) return undefined;
	return { id, name, level: level as ConnectionLevel };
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
 * A revival (by this document or another holding the same database)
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
 * address and the database node, with no saved database behind it. Same
 * key shape as a pipeline-bound database, so history and the schema tree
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
 * The endpoint of a saved database, without starting anything.
 *
 * @param db - The saved database.
 * @returns The endpoint; a direct database's `address` is the control id
 *          its temp pipeline last answered with, or '' before it was started.
 */
export function endpointForDatabase(db: SavedDatabase): SqlEndpoint {
	if (db.mode === 'pipeline') {
		return {
			key: endpointKeyForDatabase(db),
			address: db.address,
			pipelineName: db.pipelineName,
			nodeId: db.nodeId,
			nodeName: db.name,
			...(db.provider ? { provider: db.provider } : {}),
		};
	}
	const key = endpointKeyForDatabase(db);
	return {
		key,
		address: addresses.get(key) ?? '',
		pipelineName: `SQL: ${db.name}`,
		nodeId: directNodeId(db.provider),
		nodeName: db.name,
		provider: db.provider,
	};
}

/**
 * Resolve a saved database to a usable endpoint. A direct database's
 * temp pipeline is started here (or re-attached with `useExisting`, under
 * the record's project id), and the address it answers on becomes the
 * endpoint's address. A control attached to that runs other settings than
 * the record's (its connection name or database edited) is stopped and
 * started once more; attached to such a control again, the start is
 * refused. The run's reply must name the database node's connection, and
 * that connection must be of the owner the record was saved with: a run
 * that does not say, or got another owner's, is not used, stopped when this
 * call started it and left running when it was already live.
 *
 * @param client - The realm's client.
 * @param db - The saved database.
 * @returns The endpoint.
 * @throws When the temp pipeline cannot start with the record's own
 *         settings, its reply names no connection for the node, or the
 *         connection is another owner's: that refusal carries
 *         {@link LEVEL_CHANGED} as its `code` and the {@link LevelChange}
 *         as its `levelChange`. A refusal of the server (a connection that
 *         cannot serve the node) is thrown as the client raised it.
 */
export async function resolveEndpoint(client: RocketRideClient, db: SavedDatabase): Promise<SqlEndpoint> {
	if (db.mode === 'pipeline') {
		return endpointForDatabase(db);
	}
	const key = endpointKeyForDatabase(db);
	// The app at open time, not at revival: a revival after the shell switched
	// apps restarts the same database, so it stays attributed to the app
	// that opened it.
	const appId = directAppId();
	const start = async (revival: boolean): Promise<void> => {
		// Step 1: the record as it is NOW. A revival after the record was
		// edited starts with its current connection and database, never the
		// copy this endpoint was first opened with; a revival of a record
		// deleted or no longer direct is refused. The first start may use the
		// record it was handed: a just-saved record can be opened before its
		// commit reaches this realm's list.
		const current = getSavedDatabase(db.id);
		if (revival && current?.mode !== 'direct') {
			throw new Error(`${db.name} was deleted or is no longer opened directly, so it is not started again`);
		}
		const record = current?.mode === 'direct' ? current : db;
		const nodeId = directNodeId(record.provider);

		// Step 2: the temp pipeline, its database node naming the record's
		// connection and holding the database in the setting its schema gives.
		// A node with no such setting opens the database its connection names,
		// and its record names none (the editor saves it so); a record that
		// does not match its node is refused, never run without its database
		const setting = databaseSettingOf(await client.getService(record.provider));
		if (setting && !record.database) throw new Error(`${record.name} names no database, and its database node needs one: edit it and name the database`);
		if (!setting && record.database) throw new Error(`${record.name} names the database ${record.database}, but its database node opens the database its connection names: edit it and save it again`);
		const spec = {
			pipeline: directPipeline(record, setting),
			useExisting: true,
			ttl: DIRECT_TTL_SECONDS,
			name: `SQL: ${record.name}`,
			...(appId ? { appId } : {}),
		};
		let started = await client.use(spec);

		// Step 3: attached to a control of this record that runs other
		// settings (the record's connection or database edited, say): it is
		// stopped and started once more, and attached to one again, refused,
		// so no statement runs against the settings the record no longer holds
		if (attachedToOtherSettings(started)) {
			// The control may be the one this endpoint's holders already use:
			// its cached address goes first, so a restart that fails or is
			// refused leaves no holder on a stopped control
			if (addresses.get(key) === started.token) addresses.delete(key);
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

		// Step 4: the run's connection, of the owner the record was saved
		// with, or the run is not used. A run this call started is stopped;
		// one that was already live is left running for whoever holds it
		const bound = connectionOfNode(started, nodeId);
		if (!bound || bound.level !== record.connection.level) {
			if (addresses.get(key) === started.token) addresses.delete(key);
			const live = started.converged !== 'started';
			let stopped = false;
			if (!live) {
				try {
					await client.terminate(started.token);
					stopped = true;
				} catch (err) {
					console.log('[sql-ui] could not stop a temp pipeline whose connection was not used', key, err);
				}
			}
			if (!bound) {
				throw new Error(live
					? `${record.name} is already open in a run that did not say which connection it logs in with, so that run was not used and was left running: close every query tab using it, then open the database again`
					: stopped
						? `The run started for ${record.name} did not say which connection it logs in with, so it was stopped before anything ran: open the database again`
						: `The run started for ${record.name} did not say which connection it logs in with, and stopping it failed: close every query tab using it, then open the database again`);
			}
			const levelChange: LevelChange = { saved: record.connection.level, found: bound };
			throw Object.assign(new Error(levelChangeText(record.name, levelChange)), { code: LEVEL_CHANGED, levelChange });
		}

		// The token slot carries the control id (C.22); the direct endpoint's
		// "address" is that id, since tool() sends it in the same slot.
		addresses.set(key, started.token);
	};
	await start(false);
	// A revival that finds the name moved to another owner tells the documents holding the endpoint
	revivals.set(key, () =>
		start(true).catch((err: unknown) => {
			if (err instanceof Error && (err as Error & { code?: unknown }).code === LEVEL_CHANGED) for (const listener of [...(levelWatchers.get(key) ?? [])]) listener(err);
			throw err;
		})
	);
	holders.set(key, (holders.get(key) ?? 0) + 1);
	return endpointForDatabase(db);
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
	const address = addresses.get(endpointKey);
	addresses.delete(endpointKey);
	if (!address) return;
	try {
		await client.terminate(address);
	} catch (err) {
		console.log('[sql-ui] releaseDirectEndpoint failed', endpointKey, err);
	}
}
