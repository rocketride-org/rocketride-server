// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Sending to an agent: every request is one pipe, opened on the
 * agent's source address. A question is written once, the way
 * `client.chat()` builds it; a file is streamed in chunks, the way
 * `client.sendFiles()` does, so its upload progress can be shown. The pipe's
 * SSE `message` events are the thinking rows.
 */

import { Question, QuestionType } from 'rocketride';
import type { ConsentQuestion } from 'rocketride';
import type { MissingEntry } from 'shared/tools/pipelines/authRequired';
import type { RocketRideClient } from 'shell';
import { consentQuestionOf, missingNodesOf, TASK_AUTH_REQUIRED } from 'shared/tools/pipelines/authRequired';
import type { AgentInfo, AgentSource, ResultBody, TypedLane } from './model';
import { TYPED_MIME } from './sources';

// =============================================================================
// TYPES
// =============================================================================

/** One earlier turn, for a question's history. */
export interface HistoryTurn {
	role: 'user' | 'assistant';
	content: string;
}

/** What a request reports while it runs. */
export interface SendCallbacks {
	/** A thinking message from the pipe. */
	onThinking?: (text: string) => void;
	/** Bytes written so far (files only). */
	onProgress?: (sent: number) => void;
	/** The pipe is open (files only: the upload starts). */
	onOpened?: () => void;
}

/** A failed request, as the Playground shows it. */
export interface SendFailure {
	message: string;
	code?: string;
	/** For a `TASK_AUTH_REQUIRED` refusal: the nodes that have no connection they may use. */
	missing?: MissingEntry[];
	/** For a `TASK_AUTH_REQUIRED` refusal whose uses wait for their owner's answer: the question, as plain data. */
	consent?: ConsentQuestion;
}

// =============================================================================
// CONSTANTS
// =============================================================================

/** How many earlier turns ride a question (the shell chat widget's number). */
export const HISTORY_TURNS = 6;

/** How many files upload at once (`client.sendFiles()`'s default). */
export const FILE_CONCURRENCY = 5;

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The SSE handler a pipe takes: each `message` becomes a thinking row.
 *
 * @param onThinking - Receives each message.
 * @returns The handler.
 */
function sseHandler(onThinking?: (text: string) => void): (type: string, data: Record<string, unknown>) => Promise<void> {
	return async (_type, data) => {
		const text = typeof data?.message === 'string' ? data.message.trim() : '';
		if (text) onThinking?.(text);
	};
}

/**
 * A thrown error as the Playground shows it: its message and, for a typed
 * SDK exception, the server's code, the nodes a refusal names and the
 * consent question it carries.
 *
 * @param err - Anything thrown.
 * @returns The failure.
 */
export function failureOf(err: unknown): SendFailure {
	const code = typeof (err as { code?: unknown })?.code === 'string' ? ((err as { code: string }).code as string) : undefined;
	const message = err instanceof Error ? err.message : String(err);
	const missing = missingNodesOf(err);
	const consent = consentQuestionOf(err);
	return { message, ...(code ? { code } : {}), ...(missing.length > 0 ? { missing } : {}), ...(consent ? { consent } : {}) };
}

/**
 * Closes a pipe that is still open after a failure, ignoring a second failure.
 *
 * @param pipe - The pipe.
 */
async function closeQuietly(pipe: { isOpened: boolean; close: () => Promise<unknown> }): Promise<void> {
	if (!pipe.isOpened) return;
	try {
		await pipe.close();
	} catch {
		// the first failure is the one reported
	}
}

/**
 * Cancels the request of a pipe that is still open, ignoring a failure. A
 * cancelled request refuses its END and never flushes held text, so the
 * close that follows releases the pipe without the server taking the part
 * that arrived for the whole input.
 *
 * @param pipe - The pipe.
 */
async function cancelQuietly(pipe: { isOpened: boolean; cancel: () => Promise<void> }): Promise<void> {
	if (!pipe.isOpened) return;
	try {
		await pipe.cancel();
	} catch {
		// the close still releases the pipe; the first failure is the one reported
	}
}

// =============================================================================
// QUESTIONS
// =============================================================================

/**
 * Sends typed input on the source's typed lane: a question with its
 * history, plain text, or JSON as typed.
 *
 * @param client - The realm's client.
 * @param address - The source's address.
 * @param lane - The typed lane the source takes.
 * @param text - What the caller typed.
 * @param history - Earlier turns, oldest first (questions only).
 * @param params - Settings values by public name, when any were changed.
 * @param callbacks - Thinking rows.
 * @returns The close body.
 */
export async function sendTyped(client: RocketRideClient, address: string, lane: TypedLane, text: string, history: HistoryTurn[], params: Record<string, unknown> | undefined, callbacks: SendCallbacks): Promise<ResultBody> {
	// step: the bytes for the lane
	let bytes: Uint8Array;
	if (lane === 'questions') {
		const question = new Question({ type: QuestionType.PROMPT, expectJson: false });
		question.addQuestion(text);
		for (const turn of history.slice(-HISTORY_TURNS)) question.addHistory(turn);
		question.checkTurn();
		bytes = new TextEncoder().encode(JSON.stringify(question.toDict()));
	} else {
		bytes = new TextEncoder().encode(text);
	}

	// step: one pipe, written once
	const pipe = await client.pipe(address, { name: 'Question', size: bytes.length || 1 }, TYPED_MIME[lane], undefined, sseHandler(callbacks.onThinking), undefined, params);
	try {
		await pipe.open();
		await pipe.write(bytes);
		return ((await pipe.close()) ?? {}) as ResultBody;
	} finally {
		await closeQuietly(pipe);
	}
}

// =============================================================================
// OPENING
// =============================================================================

/** One opening's start on a page: what the start refused for, and whether a pane has asked it. */
export interface Opening {
	/** The start's refusal, or null once the run started (askOnOpen). */
	result: Promise<SendFailure | null>;
	/** True once a pane showed what it asked. */
	asked: boolean;
}

/**
 * The opening of an agent on this page: one start per agent. A pane that is
 * replaced before the start answers (an agent opened from a list is opened
 * again under its source's address) leaves it to the pane that replaced it,
 * which gets the same opening; once a pane asked it, a later opening on the
 * page asks nothing again. A start whose question was cancelled is removed by
 * the caller, so the next opening asks again.
 *
 * @param openings - The page's openings, by agent pipe.
 * @param pipe - The agent's pipe.
 * @param start - Starts the run (askOnOpen).
 * @returns The opening to ask, or null when it was asked already.
 */
export function openingFor(openings: Map<string, Opening>, pipe: string, start: () => Promise<SendFailure | null>): Opening | null {
	const known = openings.get(pipe);
	if (known) return known.asked ? null : known;
	const opening: Opening = { result: start(), asked: false };
	openings.set(pipe, opening);
	return opening;
}

/** What opening an agent needs to know of it: where it answers from, and its source. */
export type OpenedAgent = Pick<AgentInfo, 'rung' | 'version'> & { source: Pick<AgentSource, 'address' | 'typed'> | null };

/**
 * Starts the run of a published agent as it is opened (a team's, the
 * organization's, the person's own, or one from the store), so what the
 * server asks at a run's start (a connection the person lacks, then consent
 * for an agent of another organization) is asked now rather than after the
 * first question. A pipe opened on the source's address starts the run the
 * way a first request would; nothing is written, and the empty request is
 * cancelled, then closed. A refusal at the start for the agent's
 * connections (`TASK_AUTH_REQUIRED`: one it lacks, or its consent) returns
 * that refusal; any other outcome returns nothing, and the first request
 * reports a failure as it does today. The person's own Play run is not
 * started on opening.
 *
 * @param client - The realm's client.
 * @param agent - The agent as read.
 * @returns The refusal at the start, or null.
 */
export async function askOnOpen(client: RocketRideClient, agent: OpenedAgent): Promise<SendFailure | null> {
	// step: every publication; the person's own Play run (`me` with no version) is theirs to start
	const source = agent.source;
	if (!source || (agent.rung === 'me' && agent.version === null)) return null;

	// step: the run starts as the pipe opens; nothing is sent on it
	const mime = source.typed ? TYPED_MIME[source.typed] : 'application/octet-stream';
	try {
		const pipe = await client.pipe(source.address, { name: 'Opening', size: 1 }, mime);
		await pipe.open();
		try {
			await pipe.cancel();
		} finally {
			await pipe.close().catch(() => undefined);
		}
		return null;
	} catch (err) {
		const failure = failureOf(err);
		return failure.code === TASK_AUTH_REQUIRED ? failure : null;
	}
}

// =============================================================================
// FILES
// =============================================================================

/**
 * Sends one file, streamed in chunks.
 *
 * @param client - The realm's client.
 * @param address - The source's address.
 * @param file - The file.
 * @param params - Settings values by public name, when any were changed.
 * @param callbacks - Opened, progress and thinking.
 * @returns The close body.
 */
export async function sendFile(client: RocketRideClient, address: string, file: File, params: Record<string, unknown> | undefined, callbacks: SendCallbacks): Promise<ResultBody> {
	const mime = file.type || 'application/octet-stream';
	const pipe = await client.pipe(address, { name: file.name, size: file.size || 1 }, mime, undefined, sseHandler(callbacks.onThinking), undefined, params);
	try {
		await pipe.open();
		callbacks.onOpened?.();

		// step: the file's bytes, chunk by chunk, with the running total
		const reader = file.stream().getReader();
		let sent = 0;
		try {
			for (;;) {
				const { done, value } = await reader.read();
				if (done) break;
				await pipe.write(value);
				sent += value.length;
				callbacks.onProgress?.(sent);
			}
		} catch (err) {
			// step: a file that did not go through whole is cancelled before the pipe is released
			await cancelQuietly(pipe);
			throw err;
		} finally {
			reader.releaseLock();
		}
		return ((await pipe.close()) ?? {}) as ResultBody;
	} finally {
		await closeQuietly(pipe);
	}
}

/**
 * Runs `task` over every item with at most `limit` in flight, in order of
 * starting. Each task settles on its own; nothing here rejects.
 *
 * @param items - The work.
 * @param limit - The most in flight at once.
 * @param task - One item's work.
 */
export async function runLimited<T>(items: T[], limit: number, task: (item: T, index: number) => Promise<void>): Promise<void> {
	let next = 0;
	const worker = async (): Promise<void> => {
		while (next < items.length) {
			const index = next++;
			await task(items[index], index).catch(() => undefined);
		}
	};
	await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
}
