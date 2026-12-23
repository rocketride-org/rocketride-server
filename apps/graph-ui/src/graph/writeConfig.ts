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
// GRAPH — WRITE HOOKS (execute on the shared statement runner)
// =============================================================================
//
// A write is one `execute` call, sent only after the user confirms it
// (requestWrite). `execute` throws every failure, the `allow_execute`
// refusal included, so a raised failure shows the node's own sentence, and a
// refusal teaches the connection's execute gate: the write button is then
// disabled with that sentence. A reply without its `rows` list or a numeric
// `affected_rows` is `malformed`, never shown as nothing changed; a write with
// no answer (`timeout`) says it may still have run. The AGE node counts no
// writes, so on AGE no changed count is shown (writeSummary). The runner
// for these hooks never supersedes: the replaced write could still commit.
// =============================================================================

import { ExplorerToolError, describeError, executeGate, learnExecuteOff } from 'shared/explorer';
import type { IBatchHooks, IRunTarget, IStatementRunBase } from 'shared/explorer';
import type { CypherDialect, ExecuteResult, GraphSession } from '../connect/types';
import { countText } from './results';
import { pendingRun } from './runConfig';
import type { IGraphFailureNotice } from './runConfig';

/** One execute run. */
export interface IWriteRun extends IStatementRunBase {
	/** The Cypher sent. */
	cypher: string;
	/** The node's answer, once it answered. */
	reply?: ExecuteResult;
}

/**
 * The shape check of an execute reply: a `rows` list and a numeric `affected_rows`.
 *
 * @param reply - The reply.
 * @returns The failure to throw, or null when the reply has both.
 */
function checkExecuteReply(reply: unknown): ExplorerToolError | null {
	const record = (reply ?? {}) as Partial<Record<'rows' | 'affected_rows', unknown>>;
	if (Array.isArray(record.rows) && typeof record.affected_rows === 'number') return null;
	return new ExplorerToolError({ kind: 'malformed', tool: 'execute', message: 'execute answered without its rows list or affected_rows count.' });
}

/**
 * The line that sums up an answered write. The AGE node has no write
 * counters and sends its returned-row count as `affected_rows`, so on AGE no
 * changed count is stated: a write without RETURN would read as one that
 * changed nothing, and sending it again would write twice.
 *
 * @param run - The answered write.
 * @param dialect - The node's dialect, or null while unknown.
 * @returns The line.
 */
export function writeSummary(run: Pick<IWriteRun, 'affected' | 'rowCount'>, dialect: CypherDialect | null): string {
	const returned = `${countText(run.rowCount ?? 0, 'row')} returned`;
	return dialect === 'age' ? `${returned} · this node does not count changed items` : `${run.affected ?? 0} affected · ${returned}`;
}

/**
 * The runner hooks for writes on one connection.
 *
 * @param session - The endpoint's session, or null while not connected.
 * @param key - The endpoint key whose execute gate a refusal closes.
 * @returns The hooks.
 */
export function writeRunHooks(session: Pick<GraphSession, 'execute'> | null, key: string): IBatchHooks<IWriteRun, ExecuteResult, IGraphFailureNotice> {
	return {
		initRun: (target, index) => pendingRun(target, index, 'write'),
		execute: async (run) => {
			if (!session) throw new Error('Not connected to a server.');
			const reply = await session.execute(run.cypher);
			const failure = checkExecuteReply(reply);
			if (failure) throw failure;
			return reply;
		},
		settle: (_run, reply) => ({ outcome: 'affected', affected: reply.affected_rows, rowCount: reply.rows.length, reply }),
		describeFailure: (message, error) => {
			const { kind, sentence } = describeError(error);
			const headline = kind === 'raised' ? message : kind === 'timeout' ? `${sentence} The write may still have run on the node.` : sentence;
			return { kind, headline, verbatim: message };
		},
		onFailure: (notice) => {
			learnExecuteOff(key, notice.verbatim);
		},
	};
}

/**
 * Send a write once the user confirms it. Nothing is asked or sent for an
 * empty statement, or while the connection's node refuses `execute`.
 *
 * @param key - The endpoint key.
 * @param cypher - The statement.
 * @param confirm - Shows the statement and resolves with the user's answer.
 * @param send - Runs the confirmed statement (the runner's `runTargets`).
 */
export async function requestWrite(key: string, cypher: string, confirm: (cypher: string) => Promise<boolean>, send: (targets: IRunTarget[]) => Promise<void>): Promise<void> {
	if (!cypher.trim() || executeGate(key).off) return;
	if (await confirm(cypher)) await send([{ text: cypher }]);
}
