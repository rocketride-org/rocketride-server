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
 * Database API namespace for the RocketRide TypeScript SDK.
 *
 * Exposes `client.database.query(...)` for issuing raw SQL or Cypher directly
 * against a database pipeline node via the `execute` tool function, bypassing
 * the LLM translation layer that the default `client.chat(...)` flow uses.
 *
 * A statement sent with `query` is a standalone tool call: one unit that is
 * committed when it succeeds. A transaction belongs to one pipe:
 * `client.database.transaction(...)` opens a pipe on the control, sends
 * `begin` on it, runs each statement as a tool call on that pipe, and ends
 * with `commit` or `rollback` and the pipe's close.
 */

import type { DataPipe, RocketRideClient } from './client.js';
import { PipeException } from './exceptions/index.js';
import { createSequelize } from './database/sequelize/create-sequelize.js';
import type { SequelizeConstructor } from './database/sequelize/create-sequelize.js';

// =============================================================================
// MESSAGES
// =============================================================================

/** What every call that still uses a session id is refused with: the server keeps no session and refuses session_id. */
const SESSIONS_REMOVED =
	'Database transactions no longer take a sessionId: a transaction belongs to the one pipe it began on, and the ' +
	'server refuses session_id. Open one with client.database.transaction({ token, nodeId }) and run its statements ' +
	'with tx.query({ sql }), then tx.commit() or tx.rollback() (or pass a callback: client.database.transaction(' +
	'{ token, nodeId }, async (tx) => { ... }) commits when it resolves and rolls back when it rejects). Outside a ' +
	'transaction, client.database.query() runs one statement that is committed when it succeeds.';

/** What a call on a transaction that has already ended is refused with. */
const TRANSACTION_ENDED = 'This transaction has ended (committed, rolled back or closed); open another with client.database.transaction().';

/** What a statement in a transaction with named bind values is refused with: only SQL nodes hold transactions. */
const POSITIONAL_PARAMS_ONLY = 'params in a transaction must be an array of positional bind values ($1, $2, ...): only SQL nodes hold transactions, and they take no named parameters.';

/**
 * The MIME type a transaction's pipe opens with. The pipe carries no data,
 * only tool calls; text is the type the sources a pipe opens on (chat,
 * webhook, dropper) take.
 */
const TRANSACTION_PIPE_MIME = 'text/plain';

/**
 * The code a commit refusal carries only when the transaction wrote nothing,
 * so nothing of it can be in the database. Once anything ran in it, every
 * refusal carries none until the next begin: the outcome is unknown.
 */
const TRANSACTION_NOT_COMMITTED = 'TRANSACTION_NOT_COMMITTED';

/**
 * The code of a call on a pipe the server took back after it sat idle: the
 * call did not run, and the transaction the pipe held was rolled back.
 */
const PIPE_RECLAIMED = 'PIPE_RECLAIMED';

// =============================================================================
// TRANSACTION
// =============================================================================

/**
 * One database transaction on a pipe of its own, from
 * `client.database.transaction()`.
 *
 * `query` runs a statement inside it; `commit` or `rollback` ends it and
 * closes the pipe; `close` closes the pipe without a commit, which rolls the
 * transaction back. A failed statement leaves the transaction open, as the
 * node does: roll back, or `ROLLBACK TO SAVEPOINT <name>` after a
 * `SAVEPOINT <name>`, before sending more (on PostgreSQL the transaction stays
 * aborted until then and commit is refused).
 *
 * A rollback undoes only what the database can roll back. Work a statement
 * commits by itself (a COMMIT sent as SQL, DDL on MySQL and MariaDB) and
 * writes to a table engine or database without transactions (MySQL's MyISAM,
 * ClickHouse) stay committed: no rollback, close or reap undoes them, and a
 * rollback still answers `ok: true`.
 *
 * The server reaps a pipe that receives no call for 60 seconds and rolls its
 * transaction back. The SDK sends no keepalive: keep a transaction's
 * statements together, and do not hold one open across a wait for a person.
 * After a reap the next statement or commit fails with the code
 * `PIPE_RECLAIMED` and the transaction has ended: nothing of it is committed
 * but what no rollback undoes (above), and `rollback()` answers `ok: true`.
 */
export interface DatabaseTransaction {
	/** Whether the transaction still takes statements (no commit, rollback or close yet). */
	readonly isOpen: boolean;
	/**
	 * Run one statement inside the transaction; options as `DatabaseApi.query` takes them, without `token`/`nodeId`.
	 * `params` is a positional array only (`[7]` for `$1`): only SQL nodes hold transactions, and they take no
	 * named values, so every overload types it as an array and an object passed without the types is refused
	 * before anything is sent. Named binds for graph (Cypher) nodes go through `DatabaseApi.query`.
	 */
	query(options: { sql: string; params?: unknown[]; rowMode: 'array' }): Promise<{ rows: unknown[][]; affected_rows: number; truncated?: boolean }>;
	query(options: { sql: string; params?: unknown[]; rowMode?: 'object' }): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	query(options: { sql: string; params?: unknown[]; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	/**
	 * Commit and close the pipe, whatever the commit answers. Rejects once the
	 * transaction has ended. A refusal carries the PipeException `code`
	 * `TRANSACTION_NOT_COMMITTED` only when the transaction wrote nothing (no
	 * statement or insert batch ran in it, savepoint statements aside), so
	 * nothing of it can be in the database. The code `PIPE_RECLAIMED` says the
	 * pipe was reaped idle before the commit, which never ran (on MySQL a
	 * DDL statement in the transaction had already committed the work before
	 * it). Every other failure (any other
	 * refusal, the database failing the COMMIT, an answer that never came)
	 * leaves the outcome unknown: some or all of it may have been committed.
	 */
	commit(): Promise<{ ok: boolean }>;
	/**
	 * Roll back and close the pipe. Once the transaction has ended it never
	 * rejects, so a rollback in a `catch` never replaces the error it handles:
	 * `ok: true` only when it certainly ended without a commit (rolled back,
	 * closed, reaped idle, or a commit refused with `TRANSACTION_NOT_COMMITTED`), answered
	 * once the pipe has closed when another rollback or close is still under
	 * way; `ok: false` when it committed or when a commit's outcome is unknown
	 * (any other commit failure, or an answer that never came or has not come
	 * yet): the server may have applied it, so do not repeat its work then.
	 * `ok` speaks of the transaction's own end only: a rollback cannot undo work
	 * a statement committed by itself, or writes to a table engine or database
	 * without transactions (see {@link DatabaseTransaction}), and still answers
	 * `ok: true`.
	 */
	rollback(): Promise<{ ok: boolean }>;
	/** Close the pipe; a transaction not committed is rolled back by the server. Never rejects. */
	close(): Promise<void>;
}

/**
 * Close a transaction's pipe without rejecting.
 *
 * It runs where another outcome is already being reported (a commit's
 * result, a statement's error), so a failing close must not replace it.
 *
 * @param pipe - The transaction's open pipe.
 */
async function closeQuietly(pipe: DataPipe): Promise<void> {
	try {
		await pipe.close();
	} catch {
		// The server already let the pipe go (reaped idle, failed, the connection lost) or refused the close:
		// either way it rolled back what was not committed, and the caller's result or error is the story
	}
}

/** The {@link DatabaseTransaction} `DatabaseApi.transaction` hands out: an open pipe on which `begin` was sent. */
class PipeTransaction implements DatabaseTransaction {
	/** The transaction's pipe; undefined once it is closed. */
	private _pipe: DataPipe | undefined;

	/**
	 * 'open' until commit, rollback or close; 'committed' only after a commit the
	 * server confirmed; 'ended' once it ended without a commit (rolled back,
	 * closed, reaped idle, or a commit refused with `TRANSACTION_NOT_COMMITTED`: nothing of
	 * it can have been committed); 'unknown' while a commit is unanswered, and
	 * after any other commit failure: the server may have committed some or all
	 * of it.
	 */
	private _state: 'open' | 'committed' | 'ended' | 'unknown' = 'open';

	/**
	 * The `PIPE_RECLAIMED` error that ended the transaction, until the caller
	 * rolls back or closes it: a callback that caught it and went on must not
	 * resolve as if its work had been committed.
	 */
	private _reclaimed: PipeException | undefined;

	/** Settles `_closed`; called by the one release that closes the pipe. */
	private _markClosed: () => void = () => undefined;

	/**
	 * Settles once the pipe has closed. A rollback of a transaction that ended
	 * without a commit waits for it, so a rollback or close still under way is
	 * never reported done while the server may still hold the transaction.
	 */
	private readonly _closed = new Promise<void>((resolve) => {
		this._markClosed = resolve;
	});

	/**
	 * Hold an open pipe on which `begin` has been sent.
	 *
	 * @param pipe - The transaction's open pipe.
	 * @param nodeId - The database node every call targets ('' broadcasts).
	 */
	constructor(
		pipe: DataPipe,
		private readonly nodeId: string
	) {
		this._pipe = pipe;
	}

	/** Whether the transaction still takes statements. */
	get isOpen(): boolean {
		return this._state === 'open';
	}

	/**
	 * Run one statement inside the transaction, on its pipe.
	 *
	 * @param options.sql - Raw SQL statement.
	 * @param options.params - Positional values bound to it (`[7]` for `$1`), an array only: only SQL nodes hold transactions, and they take no named values.
	 * @param options.rowMode - `'array'` for positional rows.
	 * @returns `rows` and `affected_rows`.
	 * @throws Error if `sql` is empty, `params` is not an array, or the transaction has ended; PipeException if the server fails the statement (the transaction stays open for a rollback, unless the `code` is `PIPE_RECLAIMED`: the pipe was reaped idle and the transaction has ended, rolled back).
	 */
	async query(options: { sql: string; params?: unknown[]; rowMode: 'array' }): Promise<{ rows: unknown[][]; affected_rows: number; truncated?: boolean }>;
	async query(options: { sql: string; params?: unknown[]; rowMode?: 'object' }): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	async query(options: { sql: string; params?: unknown[]; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	async query(options: { sql: string; params?: unknown[]; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }> {
		// Step 1: the statement, its bind values and the transaction's state, checked before anything is sent; only a
		// SQL node holds a transaction, and it binds positional values only. The overloads type params as an array;
		// this check holds it for callers the types do not reach (plain JavaScript, a value typed `any`)
		if (typeof options.sql !== 'string' || options.sql.trim() === '') {
			throw new Error('sql must be a non-empty string');
		}
		if (options.params != null && !Array.isArray(options.params)) {
			throw new Error(POSITIONAL_PARAMS_ONLY);
		}
		const pipe = this.requireOpen();

		// Step 2: the tool input, with the bind values and the row shape only when asked for
		const input: Record<string, unknown> = { sql: options.sql };
		if (options.params) input.params = options.params;
		if (options.rowMode === 'array') input.row_mode = 'array';

		// Step 3: the statement runs on the transaction's pipe, so the node runs it inside the transaction
		try {
			return await pipe.tool('execute', this.nodeId, input);
		} catch (err) {
			// Step 4: the server had taken the pipe back and rolled the transaction back: it has ended
			if (err instanceof PipeException && err.code === PIPE_RECLAIMED) {
				await this.close();
				this._reclaimed = err;
			}
			throw err;
		}
	}

	/**
	 * Commit the transaction and close its pipe, whatever the commit answers.
	 *
	 * @returns `{ ok: true }` on success.
	 * @throws Error if the transaction has ended; PipeException if the server refuses or fails the commit (the commit surely did not happen only when its `code` is `TRANSACTION_NOT_COMMITTED`, which a refusal carries only when the transaction wrote nothing, or `PIPE_RECLAIMED`; otherwise the outcome is unknown); any other error (the connection lost, a timeout) leaves the outcome unknown.
	 */
	async commit(): Promise<{ ok: boolean }> {
		// Step 1: only an open transaction commits
		const pipe = this.requireOpen();

		// Step 2: from the moment the commit is sent its outcome is unknown, until the server answers it
		this._state = 'unknown';
		try {
			const result = await pipe.tool<{ ok: boolean }>('commit', this.nodeId, {});
			this._state = 'committed';
			return result;
		} catch (err) {
			// Step 3: only a refusal the server marks as committing nothing of the transaction, or a pipe reaped before
			// the commit reached it, ended it without a commit; any other failure keeps the outcome unknown
			if (err instanceof PipeException && (err.code === TRANSACTION_NOT_COMMITTED || err.code === PIPE_RECLAIMED)) {
				this._state = 'ended';
			}
			if (err instanceof PipeException && err.code === PIPE_RECLAIMED) {
				this._reclaimed = err;
			}
			throw err;
		} finally {
			// Step 4: one pipe per transaction: it closes with the transaction
			await this.release();
		}
	}

	/**
	 * Roll the transaction back and close its pipe; never rejects once the transaction has ended.
	 *
	 * @returns `{ ok }`: on an ended transaction, true only when it certainly ended without a commit (once its pipe has closed, when a rollback or close is still under way), false at once when it committed or a commit's outcome is unknown.
	 * @throws PipeException if the server refuses or fails the rollback of an open transaction (the pipe is closed, which rolls it back); not for a pipe reaped idle, which is `ok: true`.
	 */
	async rollback(): Promise<{ ok: boolean }> {
		// Step 0: the caller gives the work up, so the end of the callback has nothing left to report
		this._reclaimed = undefined;

		// Step 1: an ended transaction has nothing to roll back: say how it ended instead of rejecting; only an end
		// known to be without a commit is ok, and only once the pipe has closed, so a rollback or close another
		// caller still has under way is never reported done while the server may hold the transaction
		if (this._state !== 'open') {
			if (this._state === 'ended') await this._closed;
			return { ok: this._state === 'ended' };
		}

		// Step 2: roll back, and close the pipe whatever the rollback answers; the close rolls back in any case
		const pipe = this.requireOpen();
		this._state = 'ended';
		try {
			return await pipe.tool<{ ok: boolean }>('rollback', this.nodeId, {});
		} catch (err) {
			// The server reaped the idle pipe and rolled the transaction back already
			if (err instanceof PipeException && err.code === PIPE_RECLAIMED) return { ok: true };
			throw err;
		} finally {
			await this.release();
		}
	}

	/** Close the pipe; a transaction not committed is rolled back by the server. Never rejects; idempotent. */
	async close(): Promise<void> {
		// Step 1: closing without a commit ends the transaction: the node rolls it back with the pipe. The caller
		// gives the work up, so the end of the callback has nothing left to report
		this._reclaimed = undefined;
		if (this._state === 'open') {
			this._state = 'ended';
		}

		// Step 2: let the pipe go
		await this.release();
	}

	/**
	 * End the callback's form once the callback resolved: commit, unless the callback already ended the transaction.
	 *
	 * @throws PipeException if the commit fails, or if the callback caught a `PIPE_RECLAIMED` and neither rolled back nor closed: its statements were rolled back, so that error is thrown again.
	 */
	async finish(): Promise<void> {
		if (this._state === 'open') {
			await this.commit();
		} else if (this._reclaimed) {
			throw this._reclaimed;
		}
	}

	/**
	 * Return the pipe of an open transaction, or refuse a call on one that has ended.
	 *
	 * @returns The open pipe.
	 * @throws Error if the transaction was committed, rolled back or closed.
	 */
	private requireOpen(): DataPipe {
		if (this._state !== 'open' || !this._pipe) {
			throw new Error(TRANSACTION_ENDED);
		}
		return this._pipe;
	}

	/** Close the pipe once; later calls find nothing to close. The call that closes it settles `_closed`. */
	private async release(): Promise<void> {
		// Step 1: the handle forgets the pipe first, so a close that fails cannot be retried into a second close
		const pipe = this._pipe;
		this._pipe = undefined;

		// Step 2: the pipe is closed, whatever its close answered, and a rollback waiting for the end may say so
		if (pipe) {
			await closeQuietly(pipe);
			this._markClosed();
		}
	}
}

// =============================================================================
// DATABASE-LIKE INTERFACES (structural subsets used by the ORM drivers)
// =============================================================================

/**
 * Structural interface satisfied by `DatabaseApi` (and test doubles) for the
 * Sequelize pg-compatible shim.  The shim runs statements with `query` and
 * transactions with `transaction`, so the interface remains stable across
 * future `DatabaseApi` additions without forcing shim changes.
 *
 * This shape is part of the frozen SDK contract: consumers implement it, so
 * its requirements must never be strengthened. That is why `transaction` is
 * optional (a double without it cannot open a transaction, and the shim says
 * so) and why the session-id members `beginTransaction`, `commit` and
 * `rollback` are still required although nothing calls them: on `DatabaseApi`
 * they refuse. Drivers that need positional rows consume
 * {@link DrizzleDatabaseLike} instead.
 */
export interface DatabaseLike {
	/** Execute a raw SQL statement: a standalone tool call, committed when it succeeds. */
	query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[] }): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	/** Removed: a session-id transaction. Required by the frozen contract only; `DatabaseApi` refuses it. */
	beginTransaction(options: { token: string; nodeId?: string }): Promise<{ session_id: string }>;
	/** Removed: commit by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
	commit(options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }>;
	/** Removed: roll back by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
	rollback(options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }>;
	/** Begin a transaction on a pipe of its own, as `DatabaseApi.transaction` does. The shim needs it for `BEGIN`. */
	transaction?(options: { token: string; nodeId?: string }): Promise<DatabaseTransaction>;
}

/**
 * Structural interface satisfied by `DatabaseApi` (and test doubles),
 * consumed by the Drizzle-over-pipes driver (`rocketride/drizzle`).  Extends
 * the {@link DatabaseLike} transport with `rowMode: 'array'`, which Drizzle's
 * positional result mappers require (dict rows would silently collapse
 * duplicate column names in joins). Frozen like {@link DatabaseLike}, with
 * the same optional `transaction` and the same refusing session-id members.
 */
export interface DrizzleDatabaseLike {
	/** Execute a raw SQL statement. `rowMode: 'array'` returns positional rows. */
	query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[]; rowMode: 'array' }): Promise<{ rows: unknown[][]; affected_rows: number; truncated?: boolean }>;
	query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[]; rowMode?: 'object' }): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[]; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	/** Removed: a session-id transaction. Required by the frozen contract only; `DatabaseApi` refuses it. */
	beginTransaction(options: { token: string; nodeId?: string }): Promise<{ session_id: string }>;
	/** Removed: commit by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
	commit(options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }>;
	/** Removed: roll back by session id. Required by the frozen contract only; `DatabaseApi` refuses it. */
	rollback(options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }>;
	/** Begin a transaction on a pipe of its own, as `DatabaseApi.transaction` does. The driver needs it for `db.transaction()`. */
	transaction?(options: { token: string; nodeId?: string }): Promise<DatabaseTransaction>;
}

// =============================================================================
// DIALECT ENUM
// =============================================================================

/**
 * Underlying database engine a pipeline is connected to.
 *
 * Returned by `client.database.dialect(...)` so applications can branch on
 * dialect-specific behavior (e.g. SQL syntax differences, type coercion) and
 * detect when they're talking to a graph DB instead of a relational one.
 */
export enum DatabaseDialect {
	POSTGRES = 'postgres',
	MYSQL = 'mysql',
	NEO4J = 'neo4j',
}

/**
 * Call a node's `dialect` tool, after checking the token.
 *
 * A module function, not a method, so the class's declared surface gains nothing but
 * `dialectName`.
 *
 * @param client - The client the call goes through.
 * @param options.token - Pipeline token for authentication and resource access.
 * @param options.nodeId - Target database node ID, or empty to broadcast.
 * @returns The tool's answer, unchecked.
 */
async function askDialect(client: RocketRideClient, options: { token: string; nodeId?: string }): Promise<{ dialect?: unknown } | undefined> {
	if (typeof options.token !== 'string' || options.token.trim() === '') {
		throw new Error('token must be a non-empty string');
	}
	return client.tool<{ dialect?: unknown }>({
		token: options.token,
		tool: 'dialect',
		nodeId: options.nodeId,
	});
}

// =============================================================================
// DATABASE API CLASS
// =============================================================================

/**
 * Direct database-query namespace on RocketRideClient.
 *
 * Accessed via `client.database` — not instantiated directly. Statements
 * submitted through this namespace bypass the LLM translation layer and
 * safety checks, so the caller is responsible for the SQL/Cypher they pass.
 */
export class DatabaseApi {
	constructor(private readonly client: RocketRideClient) {}

	/**
	 * Execute a raw SQL or Cypher statement against a database pipeline node.
	 *
	 * Invokes the `execute` tool function on the target database node as a
	 * standalone tool call, bypassing LLM translation and SQL safety checks.
	 * The statement is committed when it succeeds and rolled back when it
	 * fails. To run statements inside one transaction, use `transaction()`.
	 *
	 * @param options.token - Pipeline token for authentication and resource access.
	 * @param options.sql - Raw SQL or Cypher statement to execute.
	 * @param options.nodeId - Target database node ID.  When empty the call
	 *   broadcasts to all tool-lane nodes; the first database node handles it.
	 * @param options.sessionId - Removed. Transactions no longer have a session
	 *   id: a non-empty value throws, naming `transaction()`. Kept in the
	 *   signature because the frozen contract requires it.
	 * @param options.params - Optional parameters bound to the statement: a
	 *   positional array for SQL nodes (e.g. `[1, 'foo']` for `$1`, `$2`), or an
	 *   object keyed by placeholder name for graph (Cypher) nodes (e.g.
	 *   `{ rows: [...] }` for `UNWIND $rows`). Graph nodes return row objects,
	 *   so named params pair with the default `rowMode: 'object'` only.
	 * @param options.rowMode - Row shape: `'object'` (default) returns rows as
	 *   objects keyed by column name; `'array'` returns positional arrays
	 *   (column order preserved, duplicate column names kept) — the shape ORM
	 *   drivers such as Drizzle require.
	 * @returns Object with `rows` (row objects, or positional arrays with `rowMode: 'array'`) and `affected_rows` (number); `graph_falkordb` adds `truncated: true` when it saved a write but cut its rows, at `max_execute_rows` or at the server's `RESULTSET_SIZE`.
	 * @throws Error if `token` or `sql` is empty, or a `sessionId` is given.
	 */
	async query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[]; rowMode: 'array' }): Promise<{ rows: unknown[][]; affected_rows: number; truncated?: boolean }>;
	async query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[] | Record<string, unknown>; rowMode?: 'object' }): Promise<{ rows: Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	async query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[]; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }>;
	async query(options: { token: string; sql: string; nodeId?: string; sessionId?: string; params?: unknown[] | Record<string, unknown>; rowMode?: 'object' | 'array' }): Promise<{ rows: unknown[][] | Record<string, unknown>[]; affected_rows: number; truncated?: boolean }> {
		// Step 1: the removed session id is refused here, before the server refuses it with less to go on
		if (options.sessionId) {
			throw new Error(SESSIONS_REMOVED);
		}

		// Step 2: the arguments the statement needs
		if (typeof options.token !== 'string' || options.token.trim() === '') {
			throw new Error('token must be a non-empty string');
		}
		if (typeof options.sql !== 'string' || options.sql.trim() === '') {
			throw new Error('sql must be a non-empty string');
		}

		// Step 3: the tool input, with the bind values and the row shape only when asked for
		const input: Record<string, unknown> = { sql: options.sql };
		if (options.params) input.params = options.params;
		if (options.rowMode === 'array') input.row_mode = 'array';

		// Step 4: a standalone tool call: its own binding, one committed unit
		return this.client.tool({
			token: options.token,
			tool: 'execute',
			nodeId: options.nodeId,
			input,
		});
	}

	/**
	 * Begin a database transaction on a pipe of its own.
	 *
	 * Opens a pipe on the control `token` names and sends `begin` on it; the
	 * transaction runs its statements on that pipe and closes it when it ends.
	 * A refused `begin` closes the pipe before the error is thrown.
	 *
	 * Without `fn` it returns the begun {@link DatabaseTransaction}: end it with
	 * `commit()` or `rollback()`, and call `close()` in a `finally` so the pipe
	 * is released on every path. With `fn` it runs the callback with the
	 * transaction, commits when the callback resolves, rolls back when it
	 * rejects (a failing rollback never replaces the callback's error), and
	 * closes the pipe either way.
	 *
	 * @param options.token - Pipeline token (control id or address) for the pipe.
	 * @param options.nodeId - Target database node ID. When empty, `begin`
	 *   broadcasts to the pipe's tool-lane nodes and the first database node
	 *   takes it; the transaction's later calls go to the node that answered
	 *   (`begin` names it), so no other node with an `execute` tool runs a
	 *   statement outside the transaction. A server whose `begin` names no node
	 *   leaves them broadcast: pin it then when the pipeline has more than one
	 *   node with an `execute` tool.
	 * @param fn - Optional callback that runs inside the transaction.
	 * @returns The transaction, or the callback's result.
	 * @throws Error if `token` is empty; PipeException if the pipe cannot be opened or `begin` is refused.
	 */
	async transaction(options: { token: string; nodeId?: string }): Promise<DatabaseTransaction>;
	async transaction<T>(options: { token: string; nodeId?: string }, fn: (tx: DatabaseTransaction) => Promise<T>): Promise<T>;
	async transaction<T>(options: { token: string; nodeId?: string }, fn?: (tx: DatabaseTransaction) => Promise<T>): Promise<DatabaseTransaction | T> {
		// Step 1: the control to open the pipe on
		if (typeof options.token !== 'string' || options.token.trim() === '') {
			throw new Error('token must be a non-empty string');
		}
		const nodeId = options.nodeId ?? '';

		// Step 2: the transaction's own pipe: the node keeps the database connection and the transaction on it
		const pipe = await this.client.pipe(options.token, {}, TRANSACTION_PIPE_MIME);
		await pipe.open();

		// Step 3: begin on that pipe; a refused begin must not leave the pipe held until the server reaps it
		let began: { ok?: boolean; nodeId?: unknown } | undefined;
		try {
			began = await pipe.tool<{ ok?: boolean; nodeId?: unknown }>('begin', nodeId, {});
		} catch (err) {
			await closeQuietly(pipe);
			throw err;
		}

		// Step 4: every later call of the transaction goes to the node that holds it: the one asked, else the one
		// begin names, so a broadcast never lands a statement on another node outside the transaction
		const heldBy = typeof began?.nodeId === 'string' ? began.nodeId : '';
		const tx = new PipeTransaction(pipe, nodeId || heldBy);
		if (!fn) {
			return tx;
		}

		// Step 5: the callback's form: roll back when it rejects, never replacing its error with the rollback's;
		// the rollback closes the pipe, and so does the close when the rollback itself fails
		let result: T;
		try {
			result = await fn(tx);
		} catch (err) {
			try {
				await tx.rollback();
			} catch {
				await tx.close();
			}
			throw err;
		}

		// Step 6: commit when it resolved, unless the callback already ended the transaction; the commit closes the
		// pipe. A callback that swallowed the error of a reaped pipe rejects: its work was rolled back
		await tx.finish();
		return result;
	}

	/**
	 * Removed: a transaction is no longer a session id. Always rejects, naming
	 * `transaction()`, which returns the transaction itself. Kept because the
	 * frozen contract requires the member.
	 *
	 * @param _options - Ignored.
	 * @returns Never resolves.
	 * @throws Error always.
	 */
	async beginTransaction(_options: { token: string; nodeId?: string }): Promise<{ session_id: string }> {
		throw new Error(SESSIONS_REMOVED);
	}

	/**
	 * Removed: commit the transaction itself with `tx.commit()`. Always
	 * rejects: a session id names no transaction any more. Kept because the
	 * frozen contract requires the member.
	 *
	 * @param _options - Ignored.
	 * @returns Never resolves.
	 * @throws Error always.
	 */
	async commit(_options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }> {
		throw new Error(SESSIONS_REMOVED);
	}

	/**
	 * Removed: roll the transaction itself back with `tx.rollback()`. Always
	 * rejects: a session id names no transaction any more. Kept because the
	 * frozen contract requires the member.
	 *
	 * @param _options - Ignored.
	 * @returns Never resolves.
	 * @throws Error always.
	 */
	async rollback(_options: { token: string; sessionId: string; nodeId?: string }): Promise<{ ok: boolean }> {
		throw new Error(SESSIONS_REMOVED);
	}

	/**
	 * Discover the underlying database engine for a pipeline node.
	 *
	 * Invokes the `dialect` tool function on the target database node.
	 *
	 * @param options.token - Pipeline token for authentication and resource access.
	 * @param options.nodeId - Target database node ID.  When empty the call
	 *   broadcasts to all tool-lane nodes; the first database node handles it.
	 * @returns The dialect reported by the node.
	 * @throws If `token` is empty or the response is not a recognized dialect. A node
	 *   that names a database this enum does not list (ArangoDB's `'arango'`, say) is
	 *   refused with a message that points to {@link DatabaseApi.dialectName}.
	 */
	async dialect(options: { token: string; nodeId?: string }): Promise<DatabaseDialect> {
		const result = await askDialect(this.client, options);
		const answer = result?.dialect;

		const known = Object.values(DatabaseDialect) as string[];
		if (typeof answer !== 'string' || !known.includes(answer)) {
			// A name outside the enum is a database this type cannot hold; dialectName() returns it as written
			const outside = typeof answer === 'string' && answer.trim() !== '';
			const hint = outside ? '; call dialectName() for the identifier of a database DatabaseDialect does not list' : '';
			throw new Error(`Unexpected dialect response from pipeline: ${JSON.stringify(result)}${hint}`);
		}
		return answer as DatabaseDialect;
	}

	/**
	 * The database a pipeline node reports, as the node names it.
	 *
	 * Invokes the same `dialect` tool function as {@link DatabaseApi.dialect}, but returns
	 * the node's identifier as a plain string rather than a member of `DatabaseDialect`:
	 * `'postgres'`, `'mysql'`, `'neo4j'`, `'arango'`, or whatever identifier a later
	 * database node reports. The type is a string so that a new database never needs
	 * the return type widened.
	 *
	 * @param options.token - Pipeline token for authentication and resource access.
	 * @param options.nodeId - Target database node ID.  When empty the call
	 *   broadcasts to all tool-lane nodes; the first database node handles it.
	 * @returns The identifier the node reported.
	 * @throws If `token` is empty, or the node answered no identifier (an empty or
	 *   non-string `dialect`, as from a node that is not a database).
	 */
	async dialectName(options: { token: string; nodeId?: string }): Promise<string> {
		const result = await askDialect(this.client, options);
		const name = result?.dialect;
		if (typeof name !== 'string' || name.trim() === '') {
			throw new Error(`Unexpected dialect response from pipeline: ${JSON.stringify(result)}`);
		}
		return name;
	}

	/**
	 * Build a Sequelize ORM instance that transports its SQL over this RocketRide
	 * pipe (via `query`, and `transaction` for a Sequelize transaction) instead of a TCP socket.
	 *
	 * @deprecated Prefer the Drizzle driver (`import { drizzle } from 'rocketride/drizzle'`),
	 * which has no Node built-in requirements and is browser-bundle safe. This surface is
	 * retained because it is part of the frozen SDK contract; it will be removed only with
	 * a coordinated major release.
	 *
	 * The `sequelize` package is a peer dependency, not a hard dependency: it pulls
	 * in Node built-ins (`util`, `debug`) that cannot be bundled for browser targets.
	 * Callers must import `Sequelize` themselves and pass the class in.
	 *
	 * @param options.Sequelize - The `Sequelize` class (`import { Sequelize } from 'sequelize'`).
	 * @param options.token - Pipeline token for authentication.
	 * @param options.nodeId - Target database node id (pins transactions to one node).
	 * @param options.sequelizeOptions - Extra Sequelize options merged over the defaults.
	 * @returns A configured `Sequelize` instance ready for model definition and queries.
	 */
	sequelize(options: { Sequelize: SequelizeConstructor; token: string; nodeId?: string; sequelizeOptions?: import('sequelize').Options }): import('sequelize').Sequelize {
		return createSequelize({ Sequelize: options.Sequelize, db: this, token: options.token, nodeId: options.nodeId, sequelizeOptions: options.sequelizeOptions });
	}
}
