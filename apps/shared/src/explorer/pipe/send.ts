// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Sending files to a pipeline's source, one pipe per file: a file is streamed
 * in chunks, the way `client.sendFiles()` does, so its upload progress can be
 * shown. The pipe's SSE `message` events are its thinking rows.
 */

import type { ExplorerClient } from '../types';

/** What a request reports while it runs. */
export interface SendCallbacks {
	/** A thinking message from the pipe. */
	onThinking?: (text: string) => void;
	/** Bytes written so far (files only). */
	onProgress?: (sent: number) => void;
	/** The pipe is open (files only: the upload starts). */
	onOpened?: () => void;
}

/** How many files upload at once (`client.sendFiles()`'s default). */
export const FILE_CONCURRENCY = 5;

/**
 * The SSE handler a pipe takes: each `message` becomes a thinking row.
 *
 * @param onThinking - Receives each message.
 * @returns The handler.
 */
export function sseHandler(onThinking?: (text: string) => void): (type: string, data: Record<string, unknown>) => Promise<void> {
	return async (_type, data) => {
		const text = typeof data?.message === 'string' ? data.message.trim() : '';
		if (text) onThinking?.(text);
	};
}

/**
 * Closes a pipe that is still open after a failure, ignoring a second failure.
 *
 * @param pipe - The pipe.
 */
export async function closeQuietly(pipe: { isOpened: boolean; close: () => Promise<unknown> }): Promise<void> {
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

/**
 * Sends one file, streamed in chunks.
 *
 * @param client - The realm's client.
 * @param address - The source's address.
 * @param file - The file.
 * @param params - Settings values by public name, when any were changed.
 * @param callbacks - Opened, progress and thinking.
 * @param signal - Stops it. A cancel the server is too late for changes nothing: the file went through, and its result is returned.
 * @returns The close body. A request that failed, or was stopped, while the server worked on the whole file can end here too, with
 *          what went wrong as the body's `error`: look at that, and at `signal.aborted`, before taking it for a success.
 * @throws When it was stopped (`signal.aborted`) or failed while the file was being sent, or the server ends it with an error.
 */
export async function sendFile(client: Pick<ExplorerClient, 'pipe'>, address: string, file: File, params: Record<string, unknown> | undefined, callbacks: SendCallbacks, signal?: AbortSignal): Promise<Record<string, unknown>> {
	const throwIfStopped = (): void => {
		if (signal?.aborted) throw new Error('Cancelled.');
	};
	throwIfStopped();
	const mime = file.type || 'application/octet-stream';
	const pipe = await client.pipe(address, { name: file.name, size: file.size || 1 }, mime, undefined, sseHandler(callbacks.onThinking), undefined, params);
	// Also while the server works on the whole file: the close is then what fails.
	const stop = (): void => void cancelQuietly(pipe);
	try {
		await pipe.open();
		signal?.addEventListener('abort', stop);
		callbacks.onOpened?.();

		// step: the file's bytes, chunk by chunk, with the running total
		const reader = file.stream().getReader();
		let sent = 0;
		try {
			for (;;) {
				throwIfStopped();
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
		return (await pipe.close()) ?? {};
	} finally {
		signal?.removeEventListener('abort', stop);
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
