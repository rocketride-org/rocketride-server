// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A conversation's rows as they are shown, sent as history and stored. Pure
 * functions over plain data, so node:test drives them directly.
 */

import type { ChatMessage } from 'shell';
import { redactSecrets } from 'shared/modules/agent/toolkits/common';
import { BODY_ANSWER, BODY_UPLOAD } from './model';
import type { AnswerBodyData, ResultBody, UploadBodyData } from './model';
import { plainTextOf } from './results';
import type { HistoryTurn } from './send';

// =============================================================================
// SHOWN
// =============================================================================

/** How often a page says, in the stored row, that a request of its own still runs. */
export const BEAT_MS = 30_000;

/** How long after its last beat a stored request reads as interrupted. A hidden tab's timers run once a minute at worst. */
export const STALE_MS = 120_000;

/** Whether a stored row's request runs: in this page, or in another that said so lately. */
function runs(row: ChatMessage, live: ReadonlySet<number>, now: number): boolean {
	return live.has(row.id) || now - ((row.body?.data as { beatAt?: number } | undefined)?.beatAt ?? 0) < STALE_MS;
}

/**
 * A stored row whose request was still running when it was saved, and which no
 * page has said runs since, is shown as interrupted: nothing is listening for it.
 *
 * @param row - The row as stored.
 * @param live - The rows whose request runs in this page.
 * @param now - Epoch ms.
 * @returns The row as shown.
 */
function settleStale(row: ChatMessage, live: ReadonlySet<number>, now: number): ChatMessage {
	if (!row.body || runs(row, live, now)) return row;
	if (row.body.kind === BODY_ANSWER) {
		const data = row.body.data as AnswerBodyData;
		return data?.state === 'running' ? { ...row, body: { ...row.body, data: { ...data, state: 'interrupted' } } } : row;
	}
	if (row.body.kind === BODY_UPLOAD) {
		const data = row.body.data as UploadBodyData;
		const files = (data?.files ?? []).map((f) => (f.state === 'waiting' || f.state === 'uploading' ? { ...f, state: 'failed' as const, reason: 'Interrupted before it finished.' } : f));
		return { ...row, body: { ...row.body, data: { ...data, files } } };
	}
	return row;
}

/**
 * Whether a pane shows an answer another page is still waiting for: only the
 * store says when that one settles.
 *
 * @param rows - The rows the pane shows.
 * @param live - The rows whose request runs in this page.
 * @returns True when there is one.
 */
export function waitsElsewhere(rows: readonly ChatMessage[], live: ReadonlySet<number>): boolean {
	return rows.some((row) => row.body?.kind === BODY_ANSWER && (row.body.data as AnswerBodyData).state === 'running' && !live.has(row.id));
}

/**
 * The rows a pane shows once it has read what is stored: the stored rows in
 * their order, its own rows as it holds them (they are ahead of the store
 * while a request runs), then its own rows not stored yet.
 *
 * @param stored - The conversation as stored.
 * @param shown - The rows the pane shows now.
 * @param own - The ids of the rows this pane wrote.
 * @param live - The rows whose request runs in this page.
 * @param now - Epoch ms.
 * @returns The rows to show.
 */
export function shownRows(stored: readonly ChatMessage[], shown: readonly ChatMessage[], own: ReadonlySet<number>, live: ReadonlySet<number>, now = Date.now()): ChatMessage[] {
	const mine = new Map(shown.filter((row) => own.has(row.id)).map((row) => [row.id, row]));
	const known = new Set(stored.map((row) => row.id));
	return [...stored.map((row) => mine.get(row.id) ?? settleStale(row, live, now)), ...[...mine.values()].filter((row) => !known.has(row.id))];
}

// =============================================================================
// HISTORY
// =============================================================================

/**
 * The earlier turns of a conversation, for a question's history: questions
 * as the caller's turns, answers' text as the agent's.
 *
 * @param messages - The rows before the question.
 * @returns The turns, oldest first.
 */
export function historyOf(messages: readonly ChatMessage[]): HistoryTurn[] {
	const turns: HistoryTurn[] = [];
	for (const m of messages) {
		if (m.sender === 'user' && !m.body) turns.push({ role: 'user', content: m.text });
		else if (m.sender === 'bot' && m.body?.kind === BODY_ANSWER) {
			const text = plainTextOf((m.body.data as AnswerBodyData)?.result);
			if (text) turns.push({ role: 'assistant', content: text });
		}
	}
	return turns;
}

// =============================================================================
// STORED
// =============================================================================

/** A result with the values of its secret-named fields hidden, a lane so named included; `result_types` stays, so it still draws. */
function storedResult(result: ResultBody): ResultBody {
	const stored = redactSecrets(result);
	return result.result_types === undefined ? stored : { ...stored, result_types: result.result_types };
}

/**
 * A row as it goes to the store: an answer's results lose the values of
 * fields named for a secret. The session store redacts what looks like a
 * secret in any text; only the results are read by field name here, since a
 * refusal's own fields (`credentialId`) are names, not secrets.
 *
 * @param row - The row.
 * @returns The row to store.
 */
export function storedRow(row: ChatMessage): ChatMessage {
	if (row.body?.kind !== BODY_ANSWER) return row;
	const data = row.body.data as AnswerBodyData;
	const result = data.result && storedResult(data.result);
	return {
		...row,
		// the row's text is a copy of the result's, so it is taken from the result as stored
		...(result && row.text ? { text: plainTextOf(result) } : {}),
		body: {
			...row.body,
			data: {
				...data,
				...(result ? { result } : {}),
				...(data.files ? { files: data.files.map((f) => (f.result ? { ...f, result: storedResult(f.result) } : f)) } : {}),
			},
		},
	};
}
