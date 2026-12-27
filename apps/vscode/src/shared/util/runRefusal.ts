// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Where the extension host sends a run the server refused with
 * `TASK_AUTH_REQUIRED` (nodes that cannot run on the connection they name).
 *
 * - A Play from the pipeline editor: the run op answers the editor's webview
 *   with the refusal, and the webview shows the "Connections required"
 *   dialog and the connection pane. A refused op crosses the webview bridge
 *   as its message only, so the refusal rides the answer, as plain data.
 * - A run with no editor open (the file tree's Run): the native toast, with
 *   the one action "Open pipeline", which opens the pipeline's editor.
 *
 * Kept free of `vscode` so it is asserted directly (runRefusal.test.ts); the
 * callers keep the side effects.
 */

import type { ConsentQuestion, MissingCredential } from 'rocketride';
import { authRequiredText, consentQuestionOf, isAuthRequiredRefusal, missingNodesOf, OPEN_PIPELINE } from 'shared/tools/pipelines/authRequired';

// =============================================================================
// TYPES
// =============================================================================

/** A refused Play as the pipeline editor's webview receives it: plain data, nothing lost on the bridge. */
export interface IPlayRefusal {
	/** The server's code (`TASK_AUTH_REQUIRED`). */
	code: string;
	/** The server's message. */
	message: string;
	/** The nodes that cannot run, in the server's order. */
	missing: MissingCredential[];
	/** The consent question the refusal carries, for the editor's consent dialog; absent when it carries none. */
	consent?: ConsentQuestion;
}

/** What the run op answers for a refused Play. */
export interface IPlayRefused {
	/** The refusal the editor shows. */
	refusal: IPlayRefusal;
}

/**
 * How long the pipeline editor's webview waits for a run's answer: the host
 * saves first, and an untitled pipeline waits on the OS Save dialog, so the
 * answer can follow a person, not a round trip. A slower answer reads as not
 * started there.
 */
export const RUN_ANSWER_TIMEOUT_MS = 10 * 60_000;

/**
 * Whether a run's answer comes after the editor stopped waiting for it: a
 * refusal then reaches no dialog, so the host says it.
 *
 * @param askedAt - When the host took the request, in milliseconds.
 * @param now - Now, in milliseconds.
 * @returns True once the editor's wait is over.
 */
export function answerOutlivesWait(askedAt: number, now: number): boolean {
	return now - askedAt >= RUN_ANSWER_TIMEOUT_MS;
}

/** The native toast of a refused run with no editor open. */
export interface IFileRunToast {
	/** The sentence. */
	text: string;
	/** The one action: open the pipeline, whose editor shows the dialog. */
	action: string;
}

// =============================================================================
// RULES
// =============================================================================

/**
 * The answer a refused Play gives the pipeline editor, or null when the
 * refusal is not about connections (the host reports that one as before).
 *
 * @param err - What the refused `use()` threw.
 * @returns The refusal as plain data, or null.
 */
export function playRefusalOf(err: unknown): IPlayRefused | null {
	if (!isAuthRequiredRefusal(err)) return null;
	const message = err instanceof Error ? err.message : String((err as { message?: unknown }).message ?? '');
	const consent = consentQuestionOf(err);
	return { refusal: { code: (err as { code: string }).code, message, missing: missingNodesOf(err).map((entry) => ({ ...entry })), ...(consent ? { consent } : {}) } };
}

/**
 * The toast a refused run with no editor open shows, or null when the
 * refusal is not about connections.
 *
 * @param err - What the refused `use()` threw.
 * @param pipelineName - The pipeline's name.
 * @returns The sentence and its action, or null.
 */
export function fileRunToastOf(err: unknown, pipelineName: string): IFileRunToast | null {
	const text = authRequiredText(err, pipelineName);
	return text ? { text, action: OPEN_PIPELINE } : null;
}
