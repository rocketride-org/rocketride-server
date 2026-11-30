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
 * that pipe. A statement submitted before that open answers waits for it and
 * runs on the transaction, as a pg connection queues it behind `BEGIN`.
 * `COMMIT` and `ROLLBACK` end the transaction, which closes its pipe, and
 * clear `_tx`; `end()` closes a pipe still open (or still opening), which
 * rolls back.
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
	/** Callback form — calls cb() synchronously, returns undefined. */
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

/**
 * A savepoint statement in every form the database node maps: `SAVEPOINT x`, `RELEASE [SAVEPOINT] x` and
 * `ROLLBACK TO [SAVEPOINT] x`, its name quoted (group 2, as Sequelize writes every one) or not (group 3).
 */
const SAVEPOINT_STATEMENT =
	/^\s*(SAVEPOINT|RELEASE(?:\s+SAVEPOINT)?|ROLLBACK\s+TO(?:\s+SAVEPOINT)?)\s+(?:"((?:[^"]|"")+)"|([A-Za-z_\u0080-￿][A-Za-z0-9_$\u0080-￿]*))\s*;?\s*$/i;

/**
 * Rewrite a savepoint statement to the identifier the database node maps, one per distinct savepoint name.
 *
 * The node runs `SAVEPOINT x`, `RELEASE [SAVEPOINT] x` and `ROLLBACK TO
 * [SAVEPOINT] x` as nested transactions, the only form that recovers after a
 * failed statement; a quoted name falls through as raw SQL. The node matches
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
	return `${match[1].toUpperCase().replace(/\s+/g, ' ')} ${name}`;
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
	// Inner connection object — Sequelize hooks parameterStatus events on it
	// -----------------------------------------------------------------------
	const shimConnection: ShimConnection = {
		on(_event: string, _cb: unknown): typeof shimConnection {
			return shimConnection;
		},
		once(_event: string, _cb: unknown): typeof shimConnection {
			return shimConnection;
		},
		removeListener(_event: string, _cb: unknown): typeof shimConnection {
			return shimConnection;
		},
	};

	// -----------------------------------------------------------------------
	// Client class
	// -----------------------------------------------------------------------

	/**
	 * pg-compatible Client class.  Instances are created by Sequelize for each
	 * pooled connection.  All SQL is forwarded over `ctx.db`.
	 */
	class PgShimClientImpl implements PgShimClientInstance {
		/**
		 * The open transaction, or `undefined` when none is open. Set by
		 * `START TRANSACTION`/`BEGIN` interception once its open answers, and
		 * cleared by `COMMIT`/`ROLLBACK` interception or `end()`.
		 */
		_tx?: DatabaseTransaction;

		/**
		 * The open a `BEGIN` started that has not answered yet. A statement
		 * submitted meanwhile waits for it and runs on the transaction it opens;
		 * a `COMMIT`, `ROLLBACK` or `end()` submitted meanwhile takes it over and
		 * ends that transaction, so it is never installed on `_tx` afterwards.
		 */
		private _opening?: Promise<DatabaseTransaction>;

		/** Inner connection object — exposes parameterStatus event hooks. */
		connection: ShimConnection = shimConnection;

		constructor(_config: unknown) {}

		// ------------------------------------------------------------------
		// Lifecycle
		// ------------------------------------------------------------------

		/**
		 * Establish a connection.
		 *
		 * Dual-mode: if `cb` is supplied (callback form used by Sequelize's pool
		 * acquire path), calls `cb(null)` synchronously and returns `undefined`.
		 * Otherwise returns a resolved `Promise<void>`.
		 */
		connect(): Promise<void>;
		connect(cb: (err: Error | null) => void): undefined;
		connect(cb?: (err: Error | null) => void): Promise<void> | undefined {
			if (typeof cb === 'function') {
				cb(null);
				return undefined;
			}
			return Promise.resolve();
		}

		/**
		 * Release the connection.
		 *
		 * If a transaction is still open, closes its pipe first, which rolls it
		 * back, so nothing stays held until the server reaps the pipe. If a
		 * `BEGIN` is still opening one, waits for that open and closes the
		 * transaction it began; an open that fails leaves nothing to close. The
		 * release never rejects.
		 *
		 * Dual-mode: callback form closes the pipe async, calls `cb()` when
		 * done, and returns `undefined`; promise form awaits the close then
		 * resolves `Promise<void>`.
		 */
		end(): Promise<void>;
		end(cb: () => void): undefined;
		end(cb?: () => void): Promise<void> | undefined {
			// Step 1: nothing open or opening: the callback runs at once, as a pg client's end does with nothing to flush
			if (!this._tx && !this._opening) {
				if (typeof cb === 'function') {
					cb();
					return undefined;
				}
				return Promise.resolve();
			}

			// Step 2: the connection forgets its transaction first, so nothing more runs on that pipe, and one still
			// opening is waited for and closed, never left held; an open that fails has nothing to close, and a close
			// that rejects anyway (a DatabaseLike of the caller's own) must not keep the pool's callback waiting
			const release = this.takeTransaction()
				.then((tx) => tx?.close())
				.catch(() => undefined);

			// Step 3: the pg calling convention: a callback after the close, or its promise
			if (typeof cb === 'function') {
				const capturedCb = cb;
				void release.then(() => capturedCb());
				return undefined;
			}
			return release;
		}

		/**
		 * Take the connection's transaction away from it, open or still opening.
		 *
		 * Used by `COMMIT`, `ROLLBACK` and `end()`. The connection forgets the
		 * transaction before anything is awaited, so a statement submitted after
		 * the call runs standalone, as one sent after a `COMMIT` on a pg
		 * connection runs outside the transaction.
		 *
		 * @returns The transaction (once a pending open has answered), or `undefined` when none is open or opening.
		 * @throws The open's error when a pending open fails: no transaction was begun.
		 */
		private async takeTransaction(): Promise<DatabaseTransaction | undefined> {
			// Step 1: forget the transaction, open or opening, synchronously, so nothing submitted later joins it
			const tx = this._tx;
			const opening = this._opening;
			this._tx = undefined;
			this._opening = undefined;

			// Step 2: a pending open is waited for, so the transaction it begins is ended by the caller instead of
			// being left held on its pipe until the server reaps it
			return tx ?? (await opening);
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
		 * Transaction-control SQL is intercepted before forwarding:
		 * - `START TRANSACTION` / `BEGIN` → calls `db.transaction` (a pipe of its
		 *   own, begun) and pins the transaction on `this._tx` once it answers.
		 * - `COMMIT` → commits the open transaction (closing its pipe) then clears `_tx`.
		 * - `ROLLBACK` → rolls the open transaction back (closing its pipe) then clears `_tx`.
		 * - `SAVEPOINT`, `RELEASE [SAVEPOINT]`, `ROLLBACK TO [SAVEPOINT]` → run on the
		 *   transaction's pipe, the name (quoted or not) rewritten for the node ({@link nodeSavepoint}).
		 * - `SET TRANSACTION` and every other statement → run on the
		 *   transaction's pipe while one is open, standalone otherwise.
		 *
		 * A statement submitted while a `BEGIN` is still opening its transaction
		 * waits for that open, as a pg connection queues it, and runs on the
		 * transaction (a `COMMIT` or `ROLLBACK` ends it); when the open fails, the
		 * statement fails with the open's error instead of running standalone.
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

			// Intercept transaction-control SQL and drive the transaction's pipe.
			// Only START TRANSACTION / BEGIN / COMMIT / ROLLBACK are intercepted.
			// Anchored to the whole statement so only bare transaction control is
			// intercepted. Forms like `ROLLBACK TO SAVEPOINT x` / `RELEASE SAVEPOINT x`
			// must NOT match here — they run on the transaction's pipe as
			// statements, so nested savepoints keep working.
			const txMatch = /^\s*(START TRANSACTION|BEGIN|COMMIT|ROLLBACK)\s*;?\s*$/i.exec(sql);
			if (txMatch) {
				const kw = txMatch[1].toUpperCase();
				const intercept = async (): Promise<QueryResult> => {
					if (kw === 'START TRANSACTION' || kw === 'BEGIN') {
						// BEGIN: a pipe of its own for the transaction, begun, unless one is open or opening already
						if (this._tx || this._opening) throw new Error(ALREADY_IN_TRANSACTION);
						if (typeof ctx.db.transaction !== 'function') throw new Error(NO_TRANSACTION);

						// Until the open answers, statements submitted on this connection wait for it, so none runs
						// standalone, outside the transaction it was sent for
						const opening = ctx.db.transaction({ token: ctx.token, nodeId: ctx.nodeId });
						this._opening = opening;
						try {
							// Installed only while the connection still waits for it: a COMMIT, ROLLBACK or end()
							// submitted meanwhile took the transaction over and ends it
							const tx = await opening;
							if (this._opening === opening) this._tx = tx;
						} finally {
							// The open has answered, begun or failed: later statements choose their transport from _tx
							if (this._opening === opening) this._opening = undefined;
						}
					} else {
						// COMMIT / ROLLBACK: the connection forgets the transaction first, open or still opening (whose
						// failed open is this statement's error); either call closes its pipe
						const tx = await this.takeTransaction();
						if (tx) await (kw === 'COMMIT' ? tx.commit() : tx.rollback());
					}
					// A COMMIT or ROLLBACK with no transaction open has nothing to end
					return { rows: [], rowCount: 0, fields: [], command: kw };
				};

				if (typeof cb === 'function') {
					const capturedCb = cb;
					intercept()
						.then((result) => capturedCb(null, result))
						.catch((err: Error) => capturedCb(err, null as unknown as QueryResult));
					return undefined;
				}
				return intercept();
			}

			// Any other statement: on the transaction's pipe while one is open (a
			// savepoint name rewritten for the node), a standalone statement otherwise
			const params = values !== undefined && values.length > 0 ? { params: values } : {};
			const tx = this._tx;
			const opening = this._opening;
			let run: ReturnType<DatabaseLike['query']>;
			if (tx) {
				run = tx.query({ sql: nodeSavepoint(sql), ...params });
			} else if (opening) {
				// BEGIN is still opening the transaction: the statement waits for it and runs on it, as a pg
				// connection runs it after BEGIN; a failed open fails it rather than run it outside the transaction
				run = opening.then((opened) => opened.query({ sql: nodeSavepoint(sql), ...params }));
			} else {
				run = ctx.db.query({ token: ctx.token, sql, nodeId: ctx.nodeId, ...params });
			}

			if (typeof cb === 'function') {
				// Callback mode: run async, invoke cb, return undefined
				const capturedCb = cb;
				run
					.then((raw) => {
						capturedCb(null, mapResult(raw, sql));
					})
					.catch((err: Error) => {
						capturedCb(err, null as unknown as QueryResult);
					});
				return undefined;
			}

			// Promise mode
			return run.then((raw) => mapResult(raw, sql));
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
