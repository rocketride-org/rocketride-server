/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Minimal `pg`-compatible shim that transports SQL over a RocketRide
 * `DatabaseLike` (e.g. `DatabaseApi`), so Sequelize v6 can use it as a
 * `dialectModule` for the Postgres dialect without requiring a real `pg`
 * connection.
 *
 * Transaction handling: one pipe per transaction. `START TRANSACTION` and
 * `BEGIN` call `db.transaction`, which opens a pipe and sends `begin` on it,
 * and pin the transaction on the client (`_tx`); subsequent queries run on
 * that pipe. `COMMIT` and `ROLLBACK` end the transaction, which closes its
 * pipe, and clear `_tx`; `end()` closes a pipe still open, which rolls back.
 *
 * Order: like a pg connection, a client runs what it is given one at a time,
 * in the order it was submitted. A statement sent while `BEGIN` is opening
 * runs on the transaction, one sent after `COMMIT` runs after the commit, and
 * `end()` releases the connection after everything sent before it; nothing
 * is taken after `end()`. A `BEGIN` whose open fails leaves the block failed,
 * as PostgreSQL leaves an aborted transaction: every statement fails with the
 * open's error until `COMMIT` or `ROLLBACK`, so none sent for the transaction
 * runs outside it.
 *
 * Nested transactions: Sequelize takes a savepoint (`SAVEPOINT "<uuid>-sp-<n>"`)
 * and rolls back to it (`ROLLBACK TO SAVEPOINT "..."`), always quoting the
 * name. The database node maps savepoint statements onto nested transactions
 * only for an unquoted identifier, so the shim rewrites every savepoint name,
 * quoted or not, to one identifier per distinct name (see
 * {@link nodeSavepoint}). `SET TRANSACTION` runs as an ordinary statement
 * inside the transaction.
 */

import type { DatabaseLike, DatabaseTransaction } from '../../database.js';

// =============================================================================
// CONTEXT
// =============================================================================

/**
 * Context supplied to {@link makePgShim}.  Captured by closure and threaded
 * through every `Client` instance created from the returned constructor.
 */
export interface ShimContext {
	/** A `DatabaseLike` (e.g. `client.database`) to forward SQL through. */
	db: DatabaseLike;
	/** Pipeline token passed to every `db.query` call. */
	token: string;
	/** Optional target database node ID; forwarded as-is. */
	nodeId?: string;
}

// =============================================================================
// PUBLIC TYPES
// =============================================================================

/** Shape of a normalised pg query result. */
export interface QueryResult {
	rows: Record<string, unknown>[];
	rowCount: number;
	fields: never[];
	command: string;
}

/** The inner connection object exposed on each client instance. */
export interface ShimConnection {
	on(event: string, cb: unknown): this;
	once(event: string, cb: unknown): this;
	removeListener(event: string, cb: unknown): this;
}

/** The pg-compatible types object returned by {@link makePgShim}. */
export interface ShimTypes {
	getTypeParser(oid: unknown): (v: unknown) => unknown;
	setTypeParser(): void;
	arrayParser: { create(str: unknown): { parse(v: unknown): unknown } };
}

/** The full pg-compatible module object returned by {@link makePgShim}. */
export interface PgShim {
	Client: new (config: unknown) => PgShimClientInstance;
	types: ShimTypes;
	defaults: Record<string, never>;
	escapeIdentifier(s: string): string;
	escapeLiteral(s: string): string;
}

/** Public interface for instances created from the shim `Client` constructor. */
export interface PgShimClientInstance {
	/** The transaction `BEGIN` opened on this connection, until `COMMIT`, `ROLLBACK` or `end()`. */
	_tx?: DatabaseTransaction;
	/** Inner connection object exposing parameterStatus event hooks. */
	connection: ShimConnection;
	/** Promise form. */
	connect(): Promise<void>;
	/** Callback form — calls cb(null) synchronously, returns undefined. */
	connect(cb: (err: Error | null) => void): undefined;
	/** Promise form. */
	end(): Promise<void>;
	/** Callback form — calls cb() once the connection is released (at once when nothing is running and no transaction is open), returns undefined. */
	end(cb: () => void): undefined;
	on(event: string, cb: unknown): this;
	once(event: string, cb: unknown): this;
	removeListener(event: string, cb: unknown): this;
	emit(event: string, ...args: unknown[]): this;
	/** Promise form — no callback. */
	query(textOrConfig: string | { text: string; values?: unknown[] }, values?: unknown[]): Promise<QueryResult>;
	/** Callback form — callback as second arg. */
	query(sql: string, cb: (err: Error | null, result: QueryResult) => void): undefined;
	/** Callback form — values array + callback. */
	query(sql: string, values: unknown[], cb: (err: Error | null, result: QueryResult) => void): undefined;
	/** Config-object callback form. */
	query(config: { text: string; values?: unknown[] }, cb: (err: Error | null, result: QueryResult) => void): undefined;
}

// =============================================================================
// INTERNAL HELPERS
// =============================================================================

/** Extract the leading SQL verb (uppercased) from a statement. */
function commandOf(sql: string): string {
	const m = /^\s*(\w+)/.exec(sql);
	return m ? m[1].toUpperCase() : '';
}

/**
 * Standard pg literal quoting: wrap in single-quotes, escape embedded
 * single-quotes by doubling them, and handle backslashes with `E'...'` syntax.
 */
function escapeLiteral(s: string): string {
	const hasBackslash = s.includes('\\');
	const escaped = s.replace(/\\/g, '\\\\').replace(/'/g, "''");
	return hasBackslash ? `E'${escaped}'` : `'${escaped}'`;
}

/** Double-quote an identifier, escaping internal double-quotes by doubling. */
function escapeIdentifier(s: string): string {
	return '"' + s.replace(/"/g, '""') + '"';
}

/** What `BEGIN` answers when the `DatabaseLike` handed to the shim cannot open a transaction. */
const NO_TRANSACTION =
	'This database transport has no transaction(): a transaction runs on a pipe of its own, which ' +
	'client.database.transaction() opens. Pass client.database to createSequelize({ db }).';

/** What a second `BEGIN` on one connection answers: Sequelize nests with a savepoint, never a second begin. */
const ALREADY_IN_TRANSACTION = 'A transaction is already open on this connection: nest with a savepoint.';

/** What a statement submitted after `end()` answers, as a closed pg connection refuses one. */
const CONNECTION_ENDED = 'This connection has ended (end() was called): it takes no more statements.';

/**
 * Bare transaction control, the only statements the shim runs itself: `START TRANSACTION`, and `BEGIN`, `COMMIT`
 * and `ROLLBACK` with PostgreSQL's optional `WORK` or `TRANSACTION`, with `END` and `ABORT`, PostgreSQL's other
 * names for `COMMIT` and `ROLLBACK` (group 1; none for `START TRANSACTION`). Anchored to the whole statement, so
 * `ROLLBACK TO SAVEPOINT x` and `RELEASE SAVEPOINT x` run as statements on the transaction's pipe.
 */
const TRANSACTION_CONTROL = /^\s*(?:START\s+TRANSACTION|(BEGIN|COMMIT|END|ROLLBACK|ABORT)(?:\s+(?:WORK|TRANSACTION))?)\s*;?\s*$/i;

/** What each transaction-control word does, as PostgreSQL runs it: `END` commits and `ABORT` rolls back. */
const TRANSACTION_VERB: Record<string, 'BEGIN' | 'COMMIT' | 'ROLLBACK'> = { BEGIN: 'BEGIN', COMMIT: 'COMMIT', END: 'COMMIT', ROLLBACK: 'ROLLBACK', ABORT: 'ROLLBACK' };

/**
 * A savepoint statement in every form PostgreSQL takes: `SAVEPOINT x`, `RELEASE [SAVEPOINT] x` and
 * `ROLLBACK [WORK | TRANSACTION] TO [SAVEPOINT] x`, its name quoted (group 2, as Sequelize writes every one) or
 * not (group 3).
 */
const SAVEPOINT_STATEMENT =
	/^\s*(SAVEPOINT|RELEASE(?:\s+SAVEPOINT)?|ROLLBACK(?:\s+(?:WORK|TRANSACTION))?\s+TO(?:\s+SAVEPOINT)?)\s+(?:"((?:[^"]|"")+)"|([A-Za-z_\u0080-￿][A-Za-z0-9_$\u0080-￿]*))\s*;?\s*$/i;

/** The one form the shim sends each savepoint statement in, by its first word: a form the database node maps. */
const SAVEPOINT_VERB: Record<string, string> = { SAVEPOINT: 'SAVEPOINT', RELEASE: 'RELEASE SAVEPOINT', ROLLBACK: 'ROLLBACK TO SAVEPOINT' };

/**
 * Rewrite a savepoint statement to the identifier the database node maps, one per distinct savepoint name.
 *
 * The node runs `SAVEPOINT x`, `RELEASE [SAVEPOINT] x` and `ROLLBACK TO
 * [SAVEPOINT] x` as nested transactions, the only form that recovers after a
 * failed statement; a quoted name, or a form such as `ROLLBACK WORK TO x`,
 * falls through as raw SQL. The statement is therefore sent in one canonical
 * form (`SAVEPOINT`, `RELEASE SAVEPOINT`, `ROLLBACK TO SAVEPOINT`). The node matches
 * names ignoring case and resolves the newest of a name, so two distinct
 * names must never become one (`"a-b"` and `"a_b"` merged, or `"a"` and an
 * unquoted `sp_a`, would roll back to the wrong savepoint). So every name is
 * rewritten, quoted or not, one-to-one: an unquoted name is first folded to
 * lower case as PostgreSQL folds it (so `A`, `a` and `"a"` stay one
 * savepoint), then lowercase letters and digits stay as they are and every
 * other character (an uppercase letter, `_`, `-`, anything) becomes `_` and
 * its code point as six hex digits. The `sp_` prefix makes the identifier
 * start with a letter.
 *
 * @param sql - A statement inside a transaction.
 * @returns The statement with its savepoint name rewritten, or the statement unchanged.
 */
function nodeSavepoint(sql: string): string {
	// Step 1: only a savepoint statement is rewritten
	const match = SAVEPOINT_STATEMENT.exec(sql);
	if (!match) {
		return sql;
	}

	// Step 2: the name as the database reads it: a quoted name as written, an unquoted one folded to lower case
	const written = match[2] !== undefined ? match[2].replace(/""/g, '"') : match[3].replace(/[A-Z]/g, (letter) => letter.toLowerCase());

	// Step 3: the same name always maps to the same identifier, so SAVEPOINT, RELEASE and ROLLBACK TO agree, and
	// two names map to one only when they are the same name
	let name = 'sp_';
	for (const char of written) {
		name += /^[a-z0-9]$/.test(char) ? char : '_' + (char.codePointAt(0) ?? 0).toString(16).padStart(6, '0');
	}

	// Step 4: the statement in its one canonical form, whatever optional words it was written with, so a form the
	// node does not read never reaches the database as raw SQL naming a savepoint it does not have
	return `${SAVEPOINT_VERB[match[1].split(/\s+/)[0].toUpperCase()]} ${name}`;
}

// =============================================================================
// SHIM FACTORY
// =============================================================================

/**
 * Build a pg-compatible module object that Sequelize v6 accepts as
 * `dialectModule`.
 *
 * @param ctx - Shim context: db handle, token, and optional nodeId.
 * @returns Object with `Client` constructor, `types`, `defaults`,
 *   `escapeIdentifier`, and `escapeLiteral` — the subset Sequelize reads.
 *
 * @example
 * ```ts
 * const shim = makePgShim({ db: client.database, token: myToken });
 * const sequelize = new Sequelize({ dialect: 'postgres', dialectModule: shim });
 * ```
 */
export function makePgShim(ctx: ShimContext): PgShim {
	// -----------------------------------------------------------------------
	// Client class
	// -----------------------------------------------------------------------

	/**
	 * pg-compatible Client class.  Instances are created by Sequelize for each
	 * pooled connection.  All SQL is forwarded over `ctx.db`.
	 *
	 * Every statement and `end()` joins one queue and runs once everything
	 * submitted before it has settled, as a pg connection runs its queries.
	 */
	class PgShimClientImpl implements PgShimClientInstance {
		/**
		 * The open transaction, or `undefined` when none is open. Set when a
		 * `START TRANSACTION`/`BEGIN` opens one, and cleared by `COMMIT`,
		 * `ROLLBACK` or `end()`.
		 */
		_tx?: DatabaseTransaction;

		/**
		 * Set by `end()`: the connection takes no more statements. Named as pg
		 * names it, since Sequelize reads it to keep an ended connection out of
		 * its pool.
		 */
		_ending = false;

		/**
		 * Why the last `BEGIN` failed to open its transaction, until `COMMIT` or
		 * `ROLLBACK` closes the block it began. Every statement meanwhile fails
		 * with it, as PostgreSQL refuses statements in an aborted transaction.
		 */
		private _failed?: Error;

		/** The last operation submitted, settled or not: the next one starts once it has settled. */
		private _queue: Promise<unknown> = Promise.resolve();

		/** How many submitted operations have not settled yet. */
		private _pending = 0;

		/** Listeners hooked onto `this.connection` (e.g. Sequelize's `parameterStatus` hook). */
		private _connListeners = new Map<string, Set<{ cb: (msg: unknown) => void; once: boolean }>>();

		/** Inner connection object — exposes parameterStatus event hooks. */
		connection: ShimConnection;

		constructor(_config: unknown) {
			const listeners = this._connListeners;
			const add = (event: string, cb: unknown, once: boolean): ShimConnection => {
				if (typeof cb === 'function') {
					let set = listeners.get(event);
					if (!set) {
						set = new Set();
						listeners.set(event, set);
					}
					set.add({ cb: cb as (msg: unknown) => void, once });
				}
				return conn;
			};
			const conn: ShimConnection = {
				on: (event: string, cb: unknown) => add(event, cb, false),
				once: (event: string, cb: unknown) => add(event, cb, true),
				removeListener: (event: string, cb: unknown) => {
					const set = listeners.get(event);
					if (set) {
						for (const entry of set) {
							if (entry.cb === cb) set.delete(entry);
						}
					}
					return conn;
				},
			};
			this.connection = conn;
		}

		// ------------------------------------------------------------------
		// Lifecycle
		// ------------------------------------------------------------------

		/**
		 * Establish a connection.
		 *
		 * Emits `parameterStatus` for `standard_conforming_strings=on` as pg does
		 * during startup so Sequelize does not issue `SET standard_conforming_strings=on;`.
		 *
		 * Dual-mode: if `cb` is supplied (callback form used by Sequelize's pool
		 * acquire path), calls `cb(null)` synchronously and returns `undefined`.
		 * Otherwise returns a resolved `Promise<void>`.
		 */
		connect(): Promise<void>;
		connect(cb: (err: Error | null) => void): undefined;
		connect(cb?: (err: Error | null) => void): Promise<void> | undefined {
			const set = this._connListeners.get('parameterStatus');
			if (set) {
				const msg = { parameterName: 'standard_conforming_strings', parameterValue: 'on' };
				for (const entry of [...set]) {
					if (entry.once) set.delete(entry);
					entry.cb(msg);
				}
			}
			if (typeof cb === 'function') {
				cb(null);
				return undefined;
			}
			return Promise.resolve();
		}

		/**
		 * Release the connection.
		 *
		 * The connection takes no statement after this call. The release runs
		 * after everything submitted before it (a `BEGIN` still opening, a
		 * `COMMIT` still answering), then closes the pipe of a transaction still
		 * open, which rolls it back, so nothing stays held until the server
		 * reaps the pipe. The release never rejects.
		 *
		 * Dual-mode: callback form calls `cb()` once released and returns
		 * `undefined`; promise form resolves `Promise<void>` once released. With
		 * nothing running and no transaction open, both complete at once.
		 */
		end(): Promise<void>;
		end(cb: () => void): undefined;
		end(cb?: () => void): Promise<void> | undefined {
			// Step 1: nothing submitted from here on runs, so no BEGIN can open a transaction the release would miss
			this._ending = true;

			// Step 2: nothing running and no transaction open: the callback runs at once, as a pg client's end does
			// with nothing to flush
			if (this._pending === 0 && !this._tx) {
				if (typeof cb === 'function') {
					cb();
					return undefined;
				}
				return Promise.resolve();
			}

			// Step 3: in its turn, close the transaction still open (an open that failed left none); a close that
			// rejects anyway (a DatabaseLike of the caller's own) must not keep the pool's callback waiting
			const release = this.enqueue(async () => {
				const tx = this._tx;
				this._tx = undefined;
				await tx?.close();
			}).catch(() => undefined);

			// Step 4: the pg calling convention: a callback after the release, or its promise
			if (typeof cb === 'function') {
				const capturedCb = cb;
				void release.then(() => capturedCb());
				return undefined;
			}
			return release;
		}

		/**
		 * Run an operation once every operation submitted before it has settled.
		 *
		 * @param operation - The work, started only when its turn comes.
		 * @returns What the operation answers.
		 */
		private enqueue<T>(operation: () => Promise<T>): Promise<T> {
			// Step 1: its turn comes when the one submitted before it settles, answered or failed: one statement's
			// failure does not stop the next, as on a pg connection
			const run = this._queue.then(operation);

			// Step 2: the next operation waits for this one to settle, never for its answer, and the count lets end()
			// see a connection with nothing left to run
			this._pending += 1;
			const settled = (): void => {
				this._pending -= 1;
			};
			this._queue = run.then(settled, settled);
			return run;
		}

		// ------------------------------------------------------------------
		// Event emitter stubs (no-op — shim has no actual socket)
		// ------------------------------------------------------------------

		/** No-op; returns `this` for chaining. */
		on(_event: string, _cb: unknown): this {
			return this;
		}

		/** No-op; returns `this` for chaining. */
		once(_event: string, _cb: unknown): this {
			return this;
		}

		/** No-op; returns `this` for chaining. */
		removeListener(_event: string, _cb: unknown): this {
			return this;
		}

		/** No-op; returns `this` for chaining. */
		emit(_event: string, ..._args: unknown[]): this {
			return this;
		}

		// ------------------------------------------------------------------
		// Query — supports all four pg calling conventions
		// ------------------------------------------------------------------

		/**
		 * Execute a SQL statement via the RocketRide database transport.
		 *
		 * The statement runs once everything submitted on this connection before
		 * it has settled ({@link PgShimClientImpl}); after `end()` it is refused.
		 * Transaction-control SQL is intercepted before forwarding:
		 * - `START TRANSACTION` / `BEGIN [WORK | TRANSACTION]` → calls `db.transaction`
		 *   (a pipe of its own, begun) and pins the transaction on `this._tx`.
		 * - `COMMIT` / `END [WORK | TRANSACTION]` → commits the open transaction (closing its pipe) then clears `_tx`.
		 * - `ROLLBACK` / `ABORT [WORK | TRANSACTION]` → rolls the open transaction back (closing its pipe) then clears `_tx`.
		 * - `SAVEPOINT`, `RELEASE [SAVEPOINT]`, `ROLLBACK [WORK | TRANSACTION] TO [SAVEPOINT]` → run on the
		 *   transaction's pipe in canonical form, the name (quoted or not) rewritten for the node ({@link nodeSavepoint}).
		 * - `SET TRANSACTION` and every other statement → run on the
		 *   transaction's pipe while one is open, standalone otherwise.
		 *
		 * A `BEGIN` whose open fails leaves the block failed: every statement up
		 * to `COMMIT` or `ROLLBACK` fails with the open's error (a `COMMIT` too,
		 * since nothing was committed), so none sent for the transaction runs
		 * standalone.
		 *
		 * Interception honours the dual callback/promise calling convention:
		 * callback form calls `cb(null, result)` and returns `undefined`;
		 * promise form resolves the result.
		 *
		 * Supported calling conventions (mirroring the `pg` module):
		 * - `query(sql)` → `Promise<QueryResult>`
		 * - `query(sql, values[])` → `Promise<QueryResult>`
		 * - `query(sql, cb)` → `undefined` (callback receives `(null, result)`)
		 * - `query(sql, values[], cb)` → `undefined`
		 * - `query({text, values?}, cb?)` → Promise or callback
		 *
		 * @param textOrConfig - SQL string or config object `{ text, values? }`.
		 * @param valuesOrCb - Positional bind values **or** a callback function.
		 * @param maybeCb - Callback when `valuesOrCb` is the bind-values array.
		 */
		query(textOrConfig: string | { text: string; values?: unknown[] }, values?: unknown[]): Promise<QueryResult>;
		query(sql: string, cb: (err: Error | null, result: QueryResult) => void): undefined;
		query(sql: string, values: unknown[], cb: (err: Error | null, result: QueryResult) => void): undefined;
		query(config: { text: string; values?: unknown[] }, cb: (err: Error | null, result: QueryResult) => void): undefined;
		query(textOrConfig: string | { text: string; values?: unknown[] }, valuesOrCb?: unknown[] | ((err: Error | null, result: QueryResult) => void), maybeCb?: (err: Error | null, result: QueryResult) => void): Promise<QueryResult> | undefined {
			// Normalise sql, values, and callback from the overloaded arguments
			let sql: string;
			let values: unknown[] | undefined;
			let cb: ((err: Error | null, result: QueryResult) => void) | undefined;

			if (typeof textOrConfig === 'string') {
				sql = textOrConfig;
				if (typeof valuesOrCb === 'function') {
					cb = valuesOrCb as (err: Error | null, result: QueryResult) => void;
					values = undefined;
				} else {
					values = valuesOrCb as unknown[] | undefined;
					cb = maybeCb;
				}
			} else {
				// Config object form
				sql = textOrConfig.text;
				values = textOrConfig.values;
				if (typeof valuesOrCb === 'function') {
					cb = valuesOrCb as (err: Error | null, result: QueryResult) => void;
				} else {
					cb = maybeCb;
				}
			}

			// A connection end() was called on refuses the statement, as a closed pg connection does; any other
			// statement waits its turn behind everything submitted before it
			const run: Promise<QueryResult> = this._ending ? Promise.reject(new Error(CONNECTION_ENDED)) : this.enqueue(() => this.execute(sql, values));

			// Callback mode: invoke cb once with the result or the error, return undefined
			if (typeof cb === 'function') {
				const capturedCb = cb;
				run.then((result) => capturedCb(null, result), (err: Error) => capturedCb(err, null as unknown as QueryResult));
				return undefined;
			}

			// Promise mode
			return run;
		}

		/**
		 * Run one statement in its turn on the queue.
		 *
		 * @param sql - The statement.
		 * @param values - Its positional bind values.
		 * @returns The statement's result in pg's shape.
		 * @throws The statement's error; inside a block whose `BEGIN` failed, the open's error.
		 */
		private async execute(sql: string, values: unknown[] | undefined): Promise<QueryResult> {
			// Step 1: bare transaction control only, so ROLLBACK TO SAVEPOINT x runs as a statement on the pipe
			const control = TRANSACTION_CONTROL.exec(sql);
			const verb = control ? TRANSACTION_VERB[(control[1] ?? 'BEGIN').toUpperCase()] : undefined;

			// Step 2: COMMIT and ROLLBACK close the block, whether a transaction is open (its commit or rollback closes
			// its pipe) or a failed BEGIN left it; a COMMIT of a transaction that never opened fails with why, since
			// nothing was committed, and with neither there is nothing to end
			if (verb === 'COMMIT' || verb === 'ROLLBACK') {
				const tx = this._tx;
				const failed = this._failed;
				this._tx = undefined;
				this._failed = undefined;
				if (failed && verb === 'COMMIT') throw failed;
				if (tx) await (verb === 'COMMIT' ? tx.commit() : tx.rollback());
				return { rows: [], rowCount: 0, fields: [], command: verb };
			}

			// Step 3: inside a block whose BEGIN failed nothing runs, as PostgreSQL refuses statements in an aborted
			// transaction, so a statement sent for the transaction never runs standalone, outside it
			if (this._failed) throw this._failed;

			// Step 4: BEGIN opens a pipe of its own for the transaction, unless one is open; an open that fails leaves
			// the block failed until COMMIT or ROLLBACK
			if (verb === 'BEGIN') {
				if (this._tx) throw new Error(ALREADY_IN_TRANSACTION);
				try {
					if (typeof ctx.db.transaction !== 'function') throw new Error(NO_TRANSACTION);
					this._tx = await ctx.db.transaction({ token: ctx.token, nodeId: ctx.nodeId });
				} catch (err) {
					this._failed = err instanceof Error ? err : new Error(String(err));
					throw this._failed;
				}
				return { rows: [], rowCount: 0, fields: [], command: verb };
			}

			// Step 5: any other statement: on the transaction's pipe while one is open (a savepoint statement rewritten
			// for the node), standalone otherwise
			const params = values !== undefined && values.length > 0 ? { params: values } : {};
			const raw = this._tx ? await this._tx.query({ sql: nodeSavepoint(sql), ...params }) : await ctx.db.query({ token: ctx.token, sql, nodeId: ctx.nodeId, ...params });
			return mapResult(raw, sql);
		}
	}

	// -----------------------------------------------------------------------
	// Module-level exports (Sequelize reads these off the dialectModule object)
	// -----------------------------------------------------------------------

	const types: ShimTypes = {
		/** Return an identity parser for every OID — no type coercion. */
		getTypeParser: (_oid: unknown) => (v: unknown) => v,
		/** No-op — shim does not need to override pg type parsers. */
		setTypeParser: () => {},
		/** Minimal array-parser stub. */
		arrayParser: {
			create: (_str: unknown) => ({
				parse: (v: unknown) => v,
			}),
		},
	};

	return {
		Client: PgShimClientImpl,
		types,
		defaults: {},
		escapeIdentifier,
		escapeLiteral,
	};
}

// =============================================================================
// PRIVATE MODULE HELPERS
// =============================================================================

function mapResult(raw: { rows: Record<string, unknown>[]; affected_rows: number }, sql: string): QueryResult {
	return {
		rows: raw.rows,
		rowCount: raw.affected_rows || raw.rows.length,
		fields: [],
		command: commandOf(sql),
	};
}
