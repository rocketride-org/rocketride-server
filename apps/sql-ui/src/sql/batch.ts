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
// SQL — BATCH RUN MODEL (per-statement outcomes and their wording)
// =============================================================================
//
// Running N statements produces N outcomes, and the node runs each one in its
// OWN transaction (db_instance_base's plain execute wraps a single
// `engine.begin()`), so a batch that fails on statement 3 leaves 1 and 2
// COMMITTED and 4 onward not run. That is the single most important thing the
// UI has to say out loud, so the wording for it lives here, next to the data,
// and is unit-tested rather than assembled inline in a component.
//
// Elapsed time is always called ROUND TRIP: it measures the tool call leaving
// the browser and coming back, which includes queueing and transport. It is
// not the database's execution time and must never be labelled as such.
// =============================================================================

import type { SqlDialect } from '../connect';
import type { StatementKind } from './classify';
import { CTE_WRITE_WORDS, selectsInto } from './classify';
import { codeOnly, codeWithOperands, keywordSites, stripSqlComments } from './split';

// =============================================================================
// TYPES
// =============================================================================

/**
 * How one statement of a batch ended.
 *
 * - `pending` — queued, not started.
 * - `running` — sent, no answer yet.
 * - `rows` — returned a result set.
 * - `affected` — reported an affected-row count.
 * - `error` — the node or the database rejected it.
 * - `abandoned` — the user stopped waiting; it MAY still be running remotely.
 * - `skipped` — an earlier statement failed, so this one was never sent.
 */
export type RunOutcome = 'pending' | 'running' | 'rows' | 'affected' | 'error' | 'abandoned' | 'skipped';

/** One statement of a batch, with whatever is known about it so far. */
export interface StatementRun {
	/** Zero-based position in the batch. */
	index: number;
	/** The statement as sent (before the row limit is appended). */
	sql: string;
	/** Statement kind, by pattern. */
	kind: StatementKind;
	/** Leading keyword, for the strip label. */
	verb: string;
	/** Start offset in the editor buffer, when the statement came from one. */
	start?: number;
	/** End offset in the editor buffer, when the statement came from one. */
	end?: number;
	/**
	 * One-based first line in the editor buffer. ABSENT for a statement that
	 * did not come from the editor — a history rerun has no position, and
	 * inventing line 1 would decorate and name unrelated text.
	 */
	startLine?: number;
	/** One-based last line in the editor buffer; absent with {@link startLine}. */
	endLine?: number;
	/** Current outcome. */
	outcome: RunOutcome;
	/** Returned rows, when the outcome is `rows`. */
	rows?: Record<string, unknown>[];
	/** Affected-row count, when the outcome is `affected`. */
	affected?: number;
	/** Round-trip milliseconds, once an answer (or an abandonment) landed. */
	ms?: number;
	/** Verbatim failure text, when the outcome is `error`. */
	error?: string;
	/** Row limit appended to this statement, or null when none was. */
	limitApplied?: number | null;
	/** How the row limit came about — decides which meta wording applies. */
	limitState?: LimitState;
}

// =============================================================================
// WHAT IS AT THE DATABASE
// =============================================================================

/**
 * Whether one of these statements is at the database right now.
 *
 * Not "is the batch running": a run counts only once its outcome is `running`
 * (sent, not answered), so "Stop waiting" is offered only for a request that
 * was actually made.
 *
 * @param runs - The batch's statements, in order.
 * @returns True when one of them has been sent and has not answered yet.
 */
export function hasStatementInFlight(runs: StatementRun[]): boolean {
	return runs.some((run) => run.outcome === 'running');
}

// =============================================================================
// WORDING
// =============================================================================

/**
 * The leading keyword of a statement, for the status strip's label.
 *
 * @param sql - The statement text.
 * @param dialect - The engine dialect (comment syntax).
 * @returns The keyword in upper case, or 'SQL' when there is none.
 */
export function leadingVerb(sql: string, dialect: SqlDialect = 'unknown'): string {
	const match = /[A-Za-z_][A-Za-z0-9_]*/.exec(stripSqlComments(sql, dialect).replace(/^[\s(]+/, ''));
	return match ? match[0].toUpperCase() : 'SQL';
}

/**
 * Format a round-trip duration.
 *
 * @param ms - Milliseconds measured in the browser.
 * @returns e.g. `round trip 0.031 s`.
 */
export function formatElapsed(ms: number): string {
	return `round trip ${(ms / 1000).toFixed(3)} s`;
}

/** The words a batch position can be described with. */
type OutcomeGroup = 'ran' | 'committed' | 'failed' | 'not run' | 'abandoned';

/**
 * Which word describes a finished statement.
 *
 * A read `ran`; anything else `committed`, the word that says a change is
 * durable, so it is kept off SELECTs. Anything not clearly read-only is called
 * committed, the safe direction.
 *
 * @param run - The statement.
 * @returns The group, or null for a statement that has not resolved.
 */
function groupOf(run: StatementRun): OutcomeGroup | null {
	if (run.outcome === 'rows' || run.outcome === 'affected') return run.kind === 'read' ? 'ran' : 'committed';
	if (run.outcome === 'error') return 'failed';
	if (run.outcome === 'abandoned') return 'abandoned';
	if (run.outcome === 'skipped' || run.outcome === 'pending') return 'not run';
	return null;
}

/**
 * Summarise a finished batch in one line, e.g.
 * `1 ran · 2 committed · 3 failed · 4–5 not run`.
 *
 * Positions are one-based and consecutive positions in the same group collapse
 * into a range. A statement still running contributes nothing, so the line is
 * only complete once the batch is.
 *
 * @param runs - The batch's statements, in order.
 * @returns The summary line ('' when there is nothing to say).
 */
export function formatBatchOutcome(runs: StatementRun[]): string {
	const parts: string[] = [];
	let groupStart = -1;
	let groupName: OutcomeGroup | null = null;

	/**
	 * Close the open range and push its phrase.
	 *
	 * @param endIndex - One-based position of the range's last statement.
	 */
	const flush = (endIndex: number): void => {
		if (groupName === null || groupStart < 0) return;
		const span = groupStart === endIndex ? `${groupStart}` : `${groupStart}–${endIndex}`;
		parts.push(`${span} ${groupName}`);
	};

	for (let i = 0; i < runs.length; i++) {
		const group = groupOf(runs[i]);
		if (group === groupName) continue;
		flush(i);
		groupName = group;
		groupStart = group === null ? -1 : i + 1;
	}
	flush(runs.length);
	return parts.join(' · ');
}

/**
 * What the failure banner says about the statements BEFORE the one that
 * failed — the sentence that has to stop a reader assuming a failed batch
 * rolled back.
 *
 * @param runs - The batch, in order.
 * @param failedIndex - Zero-based index of the statement that failed.
 * @returns The sentence, or '' when nothing ran before the failure.
 */
export function formatPriorStatements(runs: StatementRun[], failedIndex: number): string {
	const prior = runs.slice(0, Math.max(0, failedIndex));
	if (prior.length === 0) return '';
	const span = prior.length === 1 ? 'Statement 1' : `Statements 1\u2013${prior.length}`;
	// One write or DDL before the failure is enough: something is durable.
	const changed = prior.some((run) => run.kind !== 'read');
	return changed
		? `${span} already committed (each statement runs in its own autocommit transaction).`
		: `${span} already ran.`;
}

/**
 * The status strip's label for one statement, e.g.
 * `2 UPDATE · 3 affected · round trip 0.012 s`.
 *
 * The full text is in the label rather than carried by colour, so the strip's
 * buttons have complete accessible names.
 *
 * @param run - The statement.
 * @returns The label.
 */
export function formatRunLabel(run: StatementRun): string {
	const head = `${run.index + 1} ${run.verb}`;
	const elapsed = run.ms === undefined ? '' : ` · ${formatElapsed(run.ms)}`;
	switch (run.outcome) {
		case 'rows':
			return `${head} · ${(run.rows?.length ?? 0).toLocaleString()} rows${elapsed}`;
		case 'affected':
			return `${head} · ${(run.affected ?? 0).toLocaleString()} affected${elapsed}`;
		case 'error':
			return `${head} · error${elapsed}`;
		case 'abandoned':
			return `${head} · abandoned${elapsed}`;
		case 'running':
			return `${head} · running…`;
		case 'skipped':
			return `${head} · not run`;
		default:
			return `${head} · queued`;
	}
}

// =============================================================================
// ROW LIMIT
// =============================================================================

/**
 * Row-returning statements: SELECT, a parenthesised set expression, and
 * read-only WITH chains. A data-modifying CTE (`WITH ... INSERT/UPDATE/DELETE`)
 * is NOT one — appending LIMIT there is invalid SQL. Whether a chain modifies
 * is decided on code, by {@link CTE_WRITE_WORDS}, exactly as the statement's
 * kind is.
 */
const RETURNS_ROWS = /^select\b/i;

/**
 * The head of a locking clause — the part that identifies it as one.
 *
 * PostgreSQL spells it `FOR UPDATE`, `FOR NO KEY UPDATE`, `FOR SHARE` or
 * `FOR KEY SHARE`; MySQL 8.0 adds the older `LOCK IN SHARE MODE`. Matching
 * the bare keyword would be wrong in both directions: `LOCK` is NON-RESERVED
 * in PostgreSQL, so `SELECT * FROM lock` is an ordinary unbounded read that
 * must still be bounded, and `FOR` alone would also catch a `FOR SYSTEM_TIME`
 * that sits in the middle of a statement.
 */
const LOCKING_CLAUSE_HEAD = /^(?:for\s+(?:no\s+key\s+update|key\s+share|update|share)|lock\s+in\s+share\s+mode)(?![\w$])/i;

/**
 * What may FOLLOW that head and still leave the clause LAST: its optional
 * `OF table[, ...]` list, `NOWAIT`, `SKIP LOCKED`, a second locking clause, a
 * trailing `;`, and the whitespace a masked comment leaves behind. Anything
 * else — a parenthesis, an operator, a comparison — means the statement goes
 * on, so the match was not the trailing clause.
 */
const LOCKING_CLAUSE_TAIL = /^[\w$.,;\s]*$/;

/**
 * A limit clause of the user's own in that tail. PostgreSQL also accepts
 * `... FOR UPDATE OFFSET 5`; inserting a `LIMIT` before the lock there would
 * give `LIMIT 200 FOR UPDATE OFFSET 5`, which does not parse, so such a
 * statement keeps the plain append at the end.
 */
const LOCKING_CLAUSE_LIMIT_TAIL = /\b(?:offset|fetch)\b/i;

/**
 * Where the statement's trailing locking clause begins, or -1 when it has none.
 *
 * Read on masked text at parenthesis depth 0, so a `for update` in a literal,
 * a comment, a quoted identifier or a subquery is not one. Two stacked clauses
 * (`FOR UPDATE OF a FOR SHARE OF b`) report the first.
 *
 * @param sql - The statement.
 * @param dialect - The engine dialect.
 * @returns The index the clause starts at, or -1 when none closes the
 *          statement.
 */
function trailingLockingClauseAt(sql: string, dialect: SqlDialect): number {
	const masked = codeOnly(sql, dialect);
	for (const site of keywordSites(sql, ['for', 'lock'], dialect)) {
		if (site.depth !== 0) continue;
		const rest = masked.slice(site.index);
		const head = LOCKING_CLAUSE_HEAD.exec(rest);
		if (head === null) continue;
		const tail = rest.slice(head[0].length);
		if (!LOCKING_CLAUSE_TAIL.test(tail) || LOCKING_CLAUSE_LIMIT_TAIL.test(tail)) continue;
		return site.index;
	}
	return -1;
}

/**
 * Whether inserting the limit at `lockingAt` would split a `#` line comment.
 *
 * {@link codeOnly} masks `#` comments on MySQL (and ClickHouse's `# ` and
 * `#!`) only. Elsewhere, `unknown` included (where a failed dialect probe
 * lands), `SELECT * FROM t # for update` reads as ending in a lock, and
 * splicing the limit in front would move `for update` out of the comment, so
 * a MySQL server would take row locks the user had commented out.
 *
 * Deliberately blunt: any unmasked `#` between the start of the clause's line
 * and the clause sends the statement untouched with `none`. The cost is that a
 * PostgreSQL `#` operator on that line loses its limit.
 *
 * @param sql - The statement.
 * @param lockingAt - Index the trailing locking clause starts at.
 * @param dialect - The engine dialect.
 * @returns True when the limit must not be inserted there.
 */
function hashCommentPrecedesClause(sql: string, lockingAt: number, dialect: SqlDialect): boolean {
	if (dialect === 'mysql') return false;
	const masked = codeOnly(sql, dialect);
	return masked.slice(masked.lastIndexOf('\n', lockingAt) + 1, lockingAt).includes('#');
}

/**
 * The head of the SQL standard's row limit, `FETCH { FIRST | NEXT } [n]
 * { ROW | ROWS } { ONLY | WITH TIES }`, tested against the text starting at a
 * `fetch` site; only `first`/`next` decide whether one is present.
 */
const FETCH_LIMIT_HEAD = /^fetch\s+(?:first|next)(?![\w$])/i;

/**
 * ClickHouse's per-group `LIMIT n BY expr` (also `LIMIT m, n BY` and
 * `LIMIT n OFFSET m BY`): not the statement's row limit.
 */
const LIMIT_BY_HEAD = /^limit\s+[^\s,()]+(?:\s*,\s*[^\s,()]+)?(?:\s+offset\s+[^\s,()]+)?\s+by(?![\w$])/i;

/**
 * Whether the dialect may be ClickHouse (or was not probed), where `LIMIT n
 * BY`, `SETTINGS` and `FORMAT` exist.
 *
 * @param dialect - The engine dialect.
 * @returns True on ClickHouse and an unprobed dialect.
 */
function mayLimitByGroup(dialect: SqlDialect): boolean {
	return dialect === 'clickhouse' || dialect === 'unknown';
}

/**
 * ClickHouse's trailing `SETTINGS name = value` and `FORMAT Name` clauses,
 * which must follow every LIMIT. FORMAT must end the statement (apart from a
 * trailing SETTINGS, a `;` and `#` comments, which an unprobed dialect leaves
 * unmasked).
 */
const SETTINGS_CLAUSE_HEAD = /^settings\s+[a-z_][\w]*\s*=/i;
const FORMAT_CLAUSE = /^format\s+[a-z_][\w]*(?:\s+settings\s+[a-z_][\w]*\s*=[\s\S]*?)?\s*;?\s*(?:#[^\n]*\s*)*$/i;

/**
 * Text before a `settings`/`format` site that still expects an operand (a
 * comma, `(`, a dot, an operator, or a keyword such as BY or FROM): there the
 * word is a name, not the clause. No lookbehind (Safari 13).
 */
const EXPECTS_OPERAND = /(?:[,(.=<>+\-/%|&^~!]|(?:^|[^A-Za-z0-9_$\u0080-\uffff])(?:by|from|join|select|distinct|where|prewhere|having|on|using|and|or|not|in|is|like|ilike|between|as|case|when|then|else))\s*$/i;

/**
 * Where a trailing ClickHouse `SETTINGS` or `FORMAT` clause starts (the first
 * of them when both are present), or -1.
 *
 * @param sql - The statement.
 * @param dialect - The engine dialect.
 * @returns The clause's start index, or -1.
 */
function trailingClickHouseClauseAt(sql: string, dialect: SqlDialect): number {
	if (!mayLimitByGroup(dialect)) return -1;
	const masked = codeOnly(sql, dialect);
	// Keeps literals as operands, so `kind = 'click' SETTINGS ...` is complete.
	const operands = codeWithOperands(sql, dialect);
	for (const site of keywordSites(sql, ['settings', 'format'], dialect)) {
		if (site.depth !== 0 || EXPECTS_OPERAND.test(operands.slice(0, site.index))) continue;
		const rest = masked.slice(site.index);
		if (site.keyword === 'settings' ? SETTINGS_CLAUSE_HEAD.test(rest) : FORMAT_CLAUSE.test(rest)) return site.index;
	}
	return -1;
}

/**
 * Where the statement's own outermost row-limit clause starts — `LIMIT` or
 * the standard `FETCH { FIRST | NEXT } ... ONLY` — or -1 when it has none.
 * Both share `LIMIT`'s grammar slot: PostgreSQL admits one limit clause
 * however it is spelled, and MySQL does not accept `FETCH` at all, so a
 * statement bounded by either must never also receive the header's `LIMIT`.
 *
 * Sites come from {@link keywordSites} (masked code, so literals, comments
 * and quoted identifiers cannot forge one); only depth 0 counts, since a
 * clause inside a subquery, CTE or set member bounds that member only. A
 * `fetch` site also needs {@link FETCH_LIMIT_HEAD}, which keeps `fetch_count`
 * or `prefetch` from matching.
 *
 * The caller runs {@link hashCommentPrecedesClause} on the index: on
 * `unknown` (where a failed probe lands, possibly in front of MySQL) an
 * unmasked `#` on the clause's line may make it a comment, so the bound may
 * not exist.
 *
 * A cursor's `FETCH NEXT FROM <cursor>` also matches, but never reaches here:
 * it fails the caller's `returnsRows` gate.
 *
 * @param sql - The statement.
 * @param dialect - The engine dialect.
 * @returns The clause's start index, or -1 when none is present.
 */
function inStatementLimitAt(sql: string, dialect: SqlDialect): number {
	const masked = codeOnly(sql, dialect);
	for (const site of keywordSites(sql, ['limit', 'fetch'], dialect)) {
		if (site.depth !== 0) continue;
		if (site.keyword === 'limit') {
			// A per-group `LIMIT n BY` is not the bound; a real LIMIT may follow it.
			if (mayLimitByGroup(dialect) && LIMIT_BY_HEAD.test(masked.slice(site.index))) continue;
			return site.index;
		}
		if (FETCH_LIMIT_HEAD.test(masked.slice(site.index))) return site.index;
	}
	return -1;
}

/**
 * How a result's row limit came about.
 *
 * - `applied` — the app added the header's limit: appended at the end, or
 *   inserted before a trailing locking clause or, on ClickHouse and an
 *   unprobed dialect, before a trailing `SETTINGS` or `FORMAT` clause.
 * - `in-statement` — the statement carried its own LIMIT, so the app added
 *   none and the row count is the STATEMENT's bound, not the table's size.
 * - `none` — no limit is in play at all.
 */
export type LimitState = 'applied' | 'in-statement' | 'none';

/**
 * Add the header's row limit to a statement that returns rows.
 *
 * The limit is APPENDED at the end, except on a statement whose last clause is
 * a lock, where it is INSERTED before that clause — the one placement both
 * MySQL and PostgreSQL accept — or before a trailing ClickHouse `SETTINGS` or
 * `FORMAT` clause.
 *
 * A statement that already carries its own LIMIT is left alone: the user's
 * limit governs, and the meta line reports that none was applied by the app.
 * Nothing is added to writes, DDL, SHOW, EXPLAIN or DESCRIBE, where the clause
 * is either invalid or silently changes what the statement does, nor to a
 * `SELECT ... INTO`, where it would truncate what is written.
 *
 * @param sql - The statement.
 * @param limit - The header selection ('200', '1000' or 'All').
 * @param dialect - The engine dialect (comment syntax).
 * @returns The statement to send and the limit that was added (null when none
 *          was).
 */
export function applyRowLimit(sql: string, limit: string, dialect: SqlDialect = 'unknown'): { sql: string; limit: number | null; state: LimitState } {
	const stripped = stripSqlComments(sql, dialect).replace(/;\s*$/, '').trim();
	const bare = stripped.replace(/^[\s(]+/, '');
	// The WITH test uses the same masked text and word list as
	// `classifyStatement`, so the two cannot disagree about whether a chain writes.
	const returnsRows = RETURNS_ROWS.test(bare)
		|| stripped.startsWith('(')
		|| (/^with\b/i.test(bare) && keywordSites(bare, CTE_WRITE_WORDS, dialect).length === 0);
	// A SELECT ... INTO returns no rows: sent as typed, with no limit reported.
	if (returnsRows && selectsInto(sql, dialect)) return { sql, limit: null, state: 'none' };
	// Checked before the header selection, so `All` on a statement that limits
	// itself still reports the statement's limit. Only a clause bounding the
	// outermost query counts (see `inStatementLimitAt`). Such a statement is
	// left untouched and reported `in-statement`, never as an app cap: `WITH
	// TIES` can return more rows than the number named.
	const ownLimitAt = returnsRows ? inStatementLimitAt(sql, dialect) : -1;
	if (ownLimitAt >= 0) {
		// Same ruling as the locking-clause guard below: behind an unmasked `#`
		// on its own line the clause may be a comment, so the SQL goes out
		// unchanged and the meta line says `none` rather than `in-statement`.
		if (hashCommentPrecedesClause(sql, ownLimitAt, dialect)) return { sql, limit: null, state: 'none' };
		return { sql, limit: null, state: 'in-statement' };
	}
	if (limit === 'All' || !returnsRows) return { sql, limit: null, state: 'none' };
	const value = Number(limit);
	if (!Number.isFinite(value) || value <= 0) return { sql, limit: null, state: 'none' };
	// A statement ending in a locking clause takes the limit inserted before
	// it: MySQL rejects a LIMIT after the lock, and PostgreSQL accepts either.
	const lockingAt = trailingLockingClauseAt(sql, dialect);
	if (lockingAt >= 0) {
		// Unless the clause sits behind an unmasked `#`, where it may be text
		// the user commented out on a dialect that does not mask `#`: breaking
		// the line would revive it. Such a statement goes out untouched.
		if (hashCommentPrecedesClause(sql, lockingAt, dialect)) return { sql, limit: null, state: 'none' };
		return { sql: `${sql.slice(0, lockingAt).trimEnd()}\nLIMIT ${value}\n${sql.slice(lockingAt)}`, limit: value, state: 'applied' };
	}
	// A LIMIT after ClickHouse's SETTINGS or FORMAT does not parse.
	const trailingAt = trailingClickHouseClauseAt(sql, dialect);
	if (trailingAt >= 0) {
		if (hashCommentPrecedesClause(sql, trailingAt, dialect)) return { sql, limit: null, state: 'none' };
		return { sql: `${sql.slice(0, trailingAt).trimEnd()}\nLIMIT ${value}\n${sql.slice(trailingAt)}`, limit: value, state: 'applied' };
	}
	// The clause is joined with a NEWLINE, not a space: the checks above run on
	// comment-stripped text but the statement is sent RAW, so appending after a
	// trailing `-- ...` comment would put LIMIT inside that comment and send an
	// unbounded SELECT while the meta line reported a limit.
	return { sql: `${sql.replace(/;\s*$/, '').trimEnd()}\nLIMIT ${value}`, limit: value, state: 'applied' };
}
