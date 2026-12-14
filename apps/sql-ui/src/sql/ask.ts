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
// SQL — ASK (a question becomes SQL to review; nothing runs)
// =============================================================================
//
// The question goes to the database node's `get_sql` tool, which has the
// node's LLM write SQL and checks it with EXPLAIN without running it. Usable
// SQL opens in a new query marked generated; Run there applies the
// connection's safety level and the execute gate like any typed statement.
// Anything else is the node's own text, shown as is.
// =============================================================================

import { isDirectEndpointKey } from '../connect';
import type { SqlEndpoint, SqlGetSqlResult, SqlSession } from '../connect';
import type { SqlQuerySeed } from '../pageNav';

/** Characters a question may hold. */
export const MAX_QUESTION_CHARS = 1000;

/** Why Ask is off on a direct connection: its pipeline is the database node alone, with no LLM. */
export const ASK_DIRECT_TEXT = 'Ask needs a pipeline whose database node has an LLM connected; a direct connection has none.';

/** What goes to the model, and what does not happen. */
export const ASK_CONTEXT_TEXT = 'Your question goes to the LLM connected to this database node, with the node\'s schema (table and column names and types, keys). '
	+ 'No rows are sent. The node checks the SQL with EXPLAIN and does not run it; nothing runs until you press Run.';

/** What one question came back as. */
export type AskOutcome =
	| { kind: 'sql'; sql: string }
	| { kind: 'refused'; text: string }
	| { kind: 'answer'; text: string }
	| { kind: 'failed'; text: string };

/**
 * Map the node's answer: usable SQL, else the node's own text. SQL beside
 * `valid: false` is SQL the node refused, so it is never opened.
 *
 * @param result - What get_sql answered.
 * @returns The outcome.
 */
export function askOutcome(result: SqlGetSqlResult): AskOutcome {
	const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() !== '' ? value : null);
	const sql = result.valid === false ? null : text(result.sql);
	if (sql !== null) return { kind: 'sql', sql };
	const error = text(result.error);
	if (error !== null) return { kind: 'refused', text: error };
	const answer = text(result.answer);
	if (answer !== null) return { kind: 'answer', text: answer };
	if (result.valid === false && text(result.sql) !== null) return { kind: 'refused', text: 'The node marked its SQL invalid and gave no reason.' };
	return { kind: 'refused', text: 'The node returned no SQL and no answer.' };
}

/**
 * Ask one question. Only `getSql` is called; the SQL is handed back, never run.
 *
 * @param session - The connection's session.
 * @param question - The question.
 * @returns The outcome; a failed call (no LLM, no get_sql tool) is its message.
 */
export async function runAsk(session: Pick<SqlSession, 'getSql'>, question: string): Promise<AskOutcome> {
	try {
		return askOutcome(await session.getSql(question));
	} catch (error) {
		return { kind: 'failed', text: error instanceof Error ? error.message : String(error) };
	}
}

/**
 * The new query usable SQL opens in: the question as a one-line comment above
 * the SQL, marked generated so the editor says to review it before Run.
 *
 * @param question - The question asked.
 * @param sql - The SQL the node wrote.
 * @returns The page seed.
 */
export function askSeed(question: string, sql: string): SqlQuerySeed {
	const asked = Array.from(question.replace(/\s+/g, ' ').trim()).slice(0, 200).join('');
	return { sql: `-- Asked: ${asked}\n${sql.trim()}`, origin: 'generated' };
}

/**
 * Why Ask cannot be used on a connection, or null when it can.
 *
 * @param endpoint - The connection.
 * @param ready - Whether the engine is reachable.
 * @returns The reason, or null.
 */
export function askRefusal(endpoint: SqlEndpoint, ready: boolean): string | null {
	if (isDirectEndpointKey(endpoint.key)) return ASK_DIRECT_TEXT;
	if (!ready) return 'Not connected to the engine.';
	return null;
}
