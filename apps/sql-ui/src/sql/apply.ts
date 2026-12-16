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
// SQL — APPLY A STATEMENT BATCH
// =============================================================================
//
// A batch goes into one transaction only when the database can roll every
// statement of it back; otherwise its statements are sent one at a time. The
// table follows the engine's own auto-commit rules: MySQL and MariaDB (the
// node reports both as `mysql`) commit DDL and TRUNCATE by themselves, and
// ClickHouse has no transactions (db_clickhouse `_hasTransactions`). A
// dialect or statement kind the table does not list is sent one at a time.
//
// In a transaction, a failed statement or a wrong row count rolls it back and
// the whole batch is kept; a commit refused with TRANSACTION_NOT_COMMITTED
// saved nothing; any other commit failure leaves the outcome unknown, so
// nothing is cleared. One at a time, each applied statement leaves the batch
// and the first failure or wrong count stops it; one that got no readable
// answer may have run, so it stays in the batch and the outcome is unknown.
// Nothing is ever re-sent, and nothing here waits on a person: the server
// reaps a pipe silent for 60 s.
// =============================================================================

import type { SqlDialect, SqlSession } from '../connect';
import { describeError } from 'shared/explorer';
import type { RunOutcome } from './batch';
import { leadingVerb } from './batch';
import { classifyStatement } from './classify';
import type { StatementKind } from './classify';

// =============================================================================
// ATOMICITY
// =============================================================================

/** Statement kinds a transaction can roll back, per dialect; an unlisted dialect has none. */
const ATOMIC_KINDS: Partial<Record<SqlDialect, ReadonlySet<StatementKind>>> = {
	postgres: new Set<StatementKind>(['read', 'write', 'ddl']),
	mysql: new Set<StatementKind>(['read', 'write']),
};

/** MySQL writes that commit by themselves. */
const MYSQL_IMPLICIT_COMMIT = new Set(['TRUNCATE']);

/**
 * Whether one transaction can roll back every statement of a batch.
 *
 * @param statements - The batch.
 * @param dialect - The engine dialect.
 * @returns True when the batch may run in one transaction.
 */
function isAtomicBatch(statements: readonly ApplyStatement[], dialect: SqlDialect): boolean {
	const kinds = ATOMIC_KINDS[dialect];
	return statements.every(({ sql }) => {
		if (!kinds?.has(classifyStatement(sql, dialect))) return false;
		return !(dialect === 'mysql' && MYSQL_IMPLICIT_COMMIT.has(leadingVerb(sql, dialect)));
	});
}

// =============================================================================
// TYPES
// =============================================================================

/** One statement of a batch. */
export interface ApplyStatement {
	sql: string;
	/** Positional bind values for `$1..$n`. */
	params?: unknown[];
	/** The row count the statement must report; any other fails it. */
	expectedRows?: number;
}

/**
 * How a batch ended.
 *
 * - `applied` — every statement ran, and a transaction committed.
 * - `nothing-saved` — the transaction did not commit; the batch is kept whole.
 * - `unknown` — the commit failed without saying nothing was saved, or a statement sent by itself got no readable answer; nothing unsure is cleared.
 * - `stopped` — one at a time, a statement failed or reported another count; the ones before it are saved.
 */
export type ApplyOutcome = 'applied' | 'nothing-saved' | 'unknown' | 'stopped';

/** The result of an apply. */
export interface ApplyResult {
	outcome: ApplyOutcome;
	/** What is left to apply. */
	remaining: ApplyStatement[];
	/** One mark per statement of the batch. */
	marks: RunOutcome[];
	/** The sentence to show. */
	sentence: string;
	/** The failure's message, verbatim. */
	message?: string;
}

// =============================================================================
// APPLY
// =============================================================================

/** The SDK's commit refusal when nothing was written; database.ts keeps the constant private. */
const NOT_COMMITTED = 'TRANSACTION_NOT_COMMITTED';

/** What the person is told when a commit's outcome is unknown. */
const UNKNOWN_SENTENCE = 'The outcome is unknown: the commit may or may not have been saved. Nothing was cleared; check the data before applying again.';

/** The marks of a batch that stopped at `failedAt` (all `affected` when it equals the length). */
function marksTo(total: number, failedAt: number, at: RunOutcome = 'error'): RunOutcome[] {
	return Array.from({ length: total }, (_, i) => (i < failedAt ? 'affected' : i === failedAt ? at : 'skipped'));
}

/** The failure text of a reported row count the statement did not expect, or null. */
function countMismatch(statement: ApplyStatement, affected: number): string | null {
	if (statement.expectedRows === undefined || affected === statement.expectedRows) return null;
	return `The statement changed ${affected} rows, expected ${statement.expectedRows}.`;
}

/** A batch that ran whole. */
function applied(total: number): ApplyResult {
	return { outcome: 'applied', remaining: [], marks: marksTo(total, total), sentence: `Applied ${total} statement${total === 1 ? '' : 's'}.` };
}

/**
 * Run a batch in one transaction.
 *
 * @param statements - The batch.
 * @param session - Where the transaction opens.
 * @returns The result; the batch is kept whole unless it committed.
 */
async function applyInTransaction(statements: readonly ApplyStatement[], session: Pick<SqlSession, 'transaction'>): Promise<ApplyResult> {
	const kept = (outcome: ApplyOutcome, sentence: string, marks: RunOutcome[], message: string): ApplyResult => ({ outcome, remaining: [...statements], marks, sentence, message });

	let tx;
	try {
		tx = await session.transaction();
	} catch (err) {
		const marks = statements.map((): RunOutcome => 'pending');
		return kept('nothing-saved', 'Nothing was saved: the transaction could not be opened.', marks, describeError(err).message);
	}

	for (const [i, statement] of statements.entries()) {
		let failure: string | null;
		try {
			const result = await tx.query({ sql: statement.sql, params: statement.params });
			failure = countMismatch(statement, result.affected_rows);
		} catch (err) {
			failure = describeError(err).message;
		}
		if (failure !== null) {
			// A refused rollback still closes the pipe, and the server rolls back with it
			await tx.rollback().catch(() => undefined);
			return kept('nothing-saved', `Nothing was saved: statement ${i + 1} failed and the transaction was rolled back.`, marksTo(statements.length, i), failure);
		}
	}

	try {
		await tx.commit();
	} catch (err) {
		const failure = describeError(err);
		const all = marksTo(statements.length, statements.length);
		if (failure.code === NOT_COMMITTED) return kept('nothing-saved', failure.sentence, all, failure.message);
		return kept('unknown', UNKNOWN_SENTENCE, all, failure.message);
	}
	return applied(statements.length);
}

/**
 * Send a batch one statement at a time, each committed by itself.
 *
 * @param statements - The batch.
 * @param session - Where the statements run.
 * @returns The result; what was applied has left `remaining`.
 */
async function applyOneByOne(statements: readonly ApplyStatement[], session: Pick<SqlSession, 'execute'>): Promise<ApplyResult> {
	const stopped = (at: number, saved: number, message: string): ApplyResult => ({
		outcome: 'stopped',
		remaining: statements.slice(saved),
		marks: marksTo(statements.length, at),
		sentence: `Stopped at statement ${at + 1}: ${saved} saved and left the batch; the rest were not sent.`,
		message,
	});

	const unknown = (at: number, message: string): ApplyResult => ({
		outcome: 'unknown',
		remaining: statements.slice(at),
		marks: marksTo(statements.length, at, 'abandoned'),
		sentence: `Statement ${at + 1} got no answer, so it may have been saved: ${at} saved before it and left the batch, nothing after it was sent. Check the data before applying again.`,
		message,
	});

	for (const [i, statement] of statements.entries()) {
		let affected: unknown;
		try {
			affected = (await session.execute(statement.sql, { params: statement.params }))?.affected_rows;
		} catch (err) {
			const failure = describeError(err);
			if (failure.kind === 'timeout') return unknown(i, failure.message);
			return stopped(i, i, failure.message);
		}
		if (typeof affected !== 'number') return unknown(i, 'The answer did not say how many rows changed.');
		// It committed with the wrong count: it leaves the batch, and nothing after it is sent
		const mismatch = countMismatch(statement, affected);
		if (mismatch) return stopped(i, i + 1, mismatch);
	}
	return applied(statements.length);
}

/**
 * Apply a batch: in one transaction when the table above allows it for every
 * statement, otherwise one statement at a time.
 *
 * @param statements - The batch, in order.
 * @param dialect - The engine dialect.
 * @param session - The endpoint's session.
 * @returns How it ended, what is left, and one mark per statement.
 */
export async function applyBatch(statements: readonly ApplyStatement[], dialect: SqlDialect, session: Pick<SqlSession, 'transaction' | 'execute'>): Promise<ApplyResult> {
	if (statements.length === 0) return applied(0);
	return isAtomicBatch(statements, dialect) ? applyInTransaction(statements, session) : applyOneByOne(statements, session);
}
