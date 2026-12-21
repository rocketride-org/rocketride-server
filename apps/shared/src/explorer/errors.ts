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
// EXPLORER — ERRORS (one kind and one sentence per failed call)
// =============================================================================
//
// A tool call fails by throwing (the SDK's CommandException or PipeException,
// carrying the server's `code`), or by answering a value the app's check
// refuses (`{valid: false, error}`). Either way an app gets one kind from a
// closed set, and one sentence for it. `code` is copied from the thrown
// value, never parsed out of its message. A request that got no answer (a
// timeout, a lost or missing connection) the SDK rejects with a bare
// `Error` (DAPClient.ts, DAPBase.ts), so that class is `timeout`. A call to a
// tool the node does not have fails with the engine's 'No handler found for
// tool' (data_conn.py), which has no code, so that message is `upgrade`.
// =============================================================================

/**
 * How a tool call failed.
 *
 * - `raised`         — the call threw: a database error, a refusal, a bad argument.
 * - `invalid`        — the answer was `{valid: false}` with an `error`, or with
 *                      neither an `error` nor an `answer`.
 * - `store`          — `{success: false, error}` (store and vector tools).
 * - `error-envelope` — `{error, columns: [], rows: []}` (FalkorDB's legacy `query`).
 * - `malformed`      — the answer is not the shape the tool documents.
 * - `timeout`        — no answer came back: the wait ran out, or the connection
 *                      was lost or never made; the server may still be working.
 * - `upgrade`        — the server or node does not offer the call.
 * - `unavailable`    — no running task answers for the endpoint.
 * - `stale`          — the answer belongs to a superseded request; it is dropped.
 */
export type ExplorerErrorKind = 'raised' | 'invalid' | 'store' | 'error-envelope' | 'malformed' | 'timeout' | 'upgrade' | 'unavailable' | 'stale';

/** The sentence an app shows for each kind. */
const KIND_SENTENCES: Readonly<Record<ExplorerErrorKind, string>> = {
	raised: 'The server refused the call.',
	invalid: 'The node refused the query.',
	store: 'The store reported a failure.',
	'error-envelope': 'The node answered with an error.',
	malformed: 'The node sent an answer this tool cannot read.',
	timeout: 'The server did not answer: the connection failed or the wait ran out.',
	upgrade: 'The server does not offer this call; it needs an upgrade.',
	unavailable: 'The pipeline is not running, so the node cannot answer.',
	stale: 'A newer request replaced this one.',
};

/** Server codes whose kind is not `raised` (TaskError, packages/ai/src/ai/modules/task/types.py). */
const CODE_KINDS: ReadonlyMap<string, ExplorerErrorKind> = new Map([
	['TASK_NOT_REGISTERED', 'unavailable'],
	['TASK_COMPLETED', 'unavailable'],
	['TASK_STOPPED', 'unavailable'],
	['TASK_ENGINE_UNAVAILABLE', 'unavailable'],
	['TASK_ENGINE_START_FAILED', 'unavailable'],
	['TASK_VERSION_MISMATCH', 'upgrade'],
]);

/**
 * Messages a pending SDK request is rejected with when no answer comes
 * (client-typescript DAPClient, DAPBase, TransportWebSocket, and the reasons
 * client.ts passes when it drops a transport), and the apps' own 'Not
 * connected to a server.'. A server's own close-frame reason is free text and
 * is not listed, so it shows as raised.
 */
const NO_ANSWER = /^(Request timed out after|Server is not connected|Could not send request|Connection (lost|closed|timeout after|failed:|setup failed:|attempt (superseded|cancelled))|Disconnected|Detached|Transport (replaced|endpoint replaced|discarded)|WebSocket (error|not connected)|Failed to connect to|Anonymous attachment (replaced|became stale)|Login (failed|superseded)|Authenticated connection superseded|Attach superseded login|Logout cancelled login|Not connected to a server)/;

/** The engine's refusal of a tool the node does not offer (packages/ai data_conn.py). */
const NO_TOOL = /\bNo handler found for tool "/;

/** Codes that say more than their kind's sentence. */
const CODE_SENTENCES: ReadonlyMap<string, string> = new Map([
	// The SDK's commit refusal when the transaction wrote nothing (client-typescript database.ts).
	['TRANSACTION_NOT_COMMITTED', 'Nothing was saved: the transaction was not committed.'],
]);

/** What to build an {@link ExplorerToolError} from. */
export interface IExplorerToolErrorInit {
	kind: ExplorerErrorKind;
	/** The tool that was called. */
	tool: string;
	/** The full message, verbatim. */
	message: string;
	/** The server's code, when there is one. */
	code?: string;
}

/** The error an app throws for a failure it found in an answer. */
export class ExplorerToolError extends Error {
	readonly kind: ExplorerErrorKind;
	readonly tool: string;
	readonly code?: string;

	/**
	 * @param init - What failed and how.
	 */
	constructor(init: IExplorerToolErrorInit) {
		super(init.message);
		this.name = 'ExplorerToolError';
		this.kind = init.kind;
		this.tool = init.tool;
		if (init.code) this.code = init.code;
		Object.setPrototypeOf(this, ExplorerToolError.prototype);
	}
}

/** A failure as an app shows it. */
export interface IExplorerFailure {
	kind: ExplorerErrorKind;
	/** The one sentence for the kind (or for the code, when it says more). */
	sentence: string;
	/** The thrown message, verbatim. */
	message: string;
	code?: string;
}

/**
 * Whether a caught value is a dropped-result marker, which callers ignore.
 *
 * @param error - Anything thrown.
 * @returns True for a `stale` ExplorerToolError.
 */
export function isStaleError(error: unknown): error is ExplorerToolError {
	return error instanceof ExplorerToolError && error.kind === 'stale';
}

/**
 * The server's code on whatever was thrown.
 *
 * @param error - The thrown value.
 * @returns The code, or undefined when there is none.
 */
function readErrorCode(error: unknown): string | undefined {
	if (error === null || typeof error !== 'object') return undefined;
	const code = (error as { code?: unknown }).code;
	return typeof code === 'string' && code !== '' ? code : undefined;
}

/**
 * The kind of a thrown value that is not an ExplorerToolError.
 *
 * @param error - The thrown value.
 * @param code - Its server code, if any.
 * @returns The kind.
 */
function kindOf(error: unknown, code: string | undefined): ExplorerErrorKind {
	const coded = code ? CODE_KINDS.get(code) : undefined;
	if (coded) return coded;
	if (error instanceof Error && NO_TOOL.test(error.message)) return 'upgrade';
	if (code) return 'raised';
	// The SDK's transport failures are bare Errors with these messages; other
	// bare Errors (a failed server-info call, a bad argument) are raised.
	if (error instanceof Error && Object.getPrototypeOf(error) === Error.prototype && NO_ANSWER.test(error.message)) return 'timeout';
	return 'raised';
}

/**
 * The kind and sentence of whatever a call threw.
 *
 * @param error - The thrown value.
 * @returns The failure.
 */
export function describeError(error: unknown): IExplorerFailure {
	const message = error instanceof Error ? error.message : String(error);
	const code = readErrorCode(error);
	const kind = error instanceof ExplorerToolError ? error.kind : kindOf(error, code);
	const sentence = (code && CODE_SENTENCES.get(code)) || KIND_SENTENCES[kind];
	return { kind, sentence, message, ...(code ? { code } : {}) };
}

/**
 * A thrown error as an app shows it: its message, the server's code for a
 * typed SDK exception, and its kind and sentence.
 *
 * @param err - Anything thrown.
 * @returns The failure.
 */
export function failureOf(err: unknown): IExplorerFailure {
	return describeError(err);
}

/**
 * The `valid` flag check of get_data, get_query and read_query: `{valid:
 * false}` with an `error` fails, and so does one with neither an `error` nor
 * an `answer`; `{valid: false, answer}` is a prose answer and passes. A blank
 * string counts as absent.
 *
 * @param value - What the call resolved with.
 * @param tool - The tool that was called.
 * @returns The failure to throw, or null when the answer passes.
 */
export function checkValidFlag(value: unknown, tool: string): ExplorerToolError | null {
	if (typeof value !== 'object' || value === null || Array.isArray(value)) {
		const type = value === null ? 'null' : Array.isArray(value) ? 'array' : typeof value;
		return new ExplorerToolError({ kind: 'malformed', tool, message: `${tool} answered with ${type} instead of an object.` });
	}
	const record = value as { valid?: unknown; error?: unknown; answer?: unknown };
	if (record.valid !== false) return null;
	const present = (field: unknown): field is string => typeof field === 'string' && field.trim() !== '';
	if (present(record.error)) return new ExplorerToolError({ kind: 'invalid', tool, message: record.error });
	if (present(record.answer)) return null;
	return new ExplorerToolError({ kind: 'invalid', tool, message: `${tool} reported valid: false without saying why.` });
}
