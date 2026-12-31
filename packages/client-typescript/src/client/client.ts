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

import { normalizeSignupProperties } from './signup.js';
import type { PkceCredential } from './types/signup.js';
import { TransportWebSocket, WS_MAX_MESSAGE_BYTES } from './core/TransportWebSocket.js';
import { redactProtocolMessage } from './core/TransportBase.js';
import { DAPClient } from './core/DAPClient.js';
import { observeRejection } from './core/DAPBase.js';
import { DAPMessage, EventCallback, RocketRideClientConfig, ConnectCallback, DisconnectCallback, ConnectErrorCallback, ConnectResult, ServerInfoResult, TraceType } from './types/index.js';
import type { ConnectionUse, UnavailableUse } from './types/index.js';
import { TASK_STATUS, UPLOAD_RESULT, PIPELINE_RESULT, SUBMIT_RESULT, NodeConnection, AppPipeRef,PipelineConfig, PipelineTraceLevel, PipeInterfaces, DashboardResponse, ListPageRequest, ListConnectionsResponse, ListTasksResponse, ServicesResponse, ServiceDefinition, ValidationResult, CProfileStatusResponse, CProfileStopResponse, CProfileReportResponse, CProfileReportTreeResponse, CProfileThreadsResponse } from './types/index.js';
import { CONST_DEFAULT_WEB_CLOUD, CONST_DEFAULT_WEB_PROTOCOL, CONST_DEFAULT_WEB_PORT, FEATURE_ONE_FRAME, FEATURE_STREAM, STREAM_ACKS_OUTSTANDING, STREAM_CHUNK, STREAM_EVENT, STREAM_WINDOW, SUBMIT_INLINE_MAX, WIRE_PROTOCOL } from './constants.js';
import { Question, isMediaItem } from './schema/Question.js';
import { ATTACHMENT_FOLDER, MEDIA_EXTENSIONS, checkLocalFile, fileExtension, tmpFileName } from './tmpFiles.js';
import { AccountApi } from './account.js';
import { BillingApi } from './billing.js';
import { ConsentApi } from './consent.js';
import { CredentialsApi } from './credentials.js';
import { DatabaseApi } from './database.js';
import { DeployApi } from './deploy.js';
import { refuseNonFinite, refuseUnsafeIntegers } from './json-integers.js';
import { guessMimeType } from './mime.js';
import { LogApi } from './log.js';
import { AuthenticationException, CommandException, ConnectionException, DAPException, LoginAttemptCancelledError, type LoginAttemptCancellationReason, PipeException } from './exceptions/index.js';

// Exact text the server sends when it receives an empty credential.
const NO_AUTH_MESSAGE = 'No authorization provided';
const NO_AUTH_HINT =
	'No API key was sent. Set ROCKETRIDE_APIKEY or pass auth when you create the client. ' +
	'A local engine accepts any non-empty value unless RR_APIKEY is set on the engine. ' +
	'RocketRide Cloud needs a key: run `rocketride login`.';

// Global counter for generating unique client IDs
let clientId = 0;

/**
 * Per-client SSE pipe session generation: bumped whenever callbacks are cleared
 * (logout, detach, disconnect, transport replacement) so an in-flight `DataPipe.open()`
 * from an earlier session cannot re-insert stale callbacks after cleanup.
 */
const ssePipeSessions = new WeakMap<RocketRideClient, number>();

/** The first wait before a refused monitor restore is asked for again (R403); it doubles on each refusal. */
const MONITOR_RESTORE_RETRY_FIRST_MS = 1000;

/** Bytes per file-upload write chunk in `sendFiles()` (1 MiB, matching Python `send_files()`). */
const UPLOAD_CHUNK_SIZE = 1024 * 1024;

/** The longest wait between two asks for a refused monitor restore (R403). */
const MONITOR_RESTORE_RETRY_MAX_MS = 30_000;

/** How many times a refused monitor restore is asked for again before the SDK gives up until the next login (R403): after 1, 2, 4, 8, 16 and 30 s. */
const MONITOR_RESTORE_RETRY_ATTEMPTS = 6;

/**
 * The refusal codes that asking again cannot change (R403): the caller may not
 * watch what the key names (TASK_PERMISSION_DENIED, F67: no such control, not
 * the caller's, a team or org it may not watch, a missing task.monitor), the
 * key names no registered run (TASK_NOT_REGISTERED), or the key itself is
 * malformed (TASK_INVALID_ARGUMENT). Any other refusal is told from a passing
 * failure only by the attempt limit. TASK_PERMISSION_DENIED counts only for a
 * key whose token is a control id (MONITOR_CONTROL_KEY_PREFIX).
 */
const MONITOR_RESTORE_FINAL_CODES: ReadonlySet<string> = new Set(['TASK_PERMISSION_DENIED', 'TASK_NOT_REGISTERED', 'TASK_INVALID_ARGUMENT']);

/**
 * The registry string of a key whose token is a control id. Control ids are random and never reused,
 * so a permission refusal for one never changes on that connection. Any other key (an address in the token
 * slot, the wildcard, a project key) resolves afresh each time, and its permission refusal can pass: the run
 * that answers may change, as when the caller's own run starts. Its refusal is asked for again within the
 * attempt limit, then reported as one that ran out.
 */
const MONITOR_CONTROL_KEY_PREFIX = 't:=control/';

/** Widest request-tree id a pipe's open answers with, as the JSON upload budget counts it. */
const WRITE_HEADER_TRACE_ID_BYTES = 64;

/** Widest token a JSON upload's write header carries (a control id is 41), as the budget counts it. */
const WRITE_HEADER_TOKEN_BYTES = 64;

/**
 * Whether two monitor type lists hold the same types, in any order.
 *
 * @param a - One list.
 * @param b - The other.
 * @returns True when they hold the same types.
 */
function sameMonitorTypes(a: readonly string[], b: readonly string[]): boolean {
	return a.length === b.length && a.every((type) => b.includes(type));
}

const MONITOR_TOKEN_KEYS = new Set(['token']);
const MONITOR_PROJECT_KEYS = new Set(['projectId', 'source', 'pipeId', 'teamId', 'runKind', 'version']);
const MONITOR_KEY_HINTS: Record<string, string> = {
	pipe_id: 'pipeId',
	project_id: 'projectId',
	team_id: 'teamId',
	run_kind: 'runKind',
};

/** What changed one key while a setEvents replacement of it was in flight; a refused replacement replays it. */
interface SetEventsJournal {
	/** Each remove's type, the add call whose reference it gave up (or undefined), and whether that add had landed. */
	removals: Array<{ type: string; given: number | undefined; landed: boolean }>;
	/** addMonitor calls refused, and calls answered with success, since the replacement began. */
	refused: Set<number>;
	landed: Set<number>;
	/** A clearAllMonitors ran: the found subscription is gone for good. */
	cleared: boolean;
}

/** One key's pending restore retry (R403): its timer while it waits, which retry it is (1 to MONITOR_RESTORE_RETRY_ATTEMPTS), and the restore generation it belongs to. */
interface MonitorRetry {
	timer?: ReturnType<typeof setTimeout>;
	attempt: number;
	generation: number;
}

/** The refusal of the retired per-call `team` option (plan 11.1 B44); the server words it the same way. */
const TEAM_OPTION_RETIRED = 'team= is retired: write a rooted address, @<team>/... or =team/<tid>/...';

/** The same refusal for `use()`, which takes no address itself: `submit()` does. */
const TEAM_OPTION_RETIRED_START = `${TEAM_OPTION_RETIRED}, with submit(); a run started here is your own`;

/** The same refusal for `getTaskToken()`, which takes no address: its `teamId` names the team. */
const TEAM_OPTION_RETIRED_TOKEN = 'team= is retired: pass teamId (=team/<tid>, as a deployment row carries it)';

/**
 * Refuse the retired per-call `team` option.
 *
 * The positional `team` parameter of `pipe()`, `send()` and the `DataPipe`
 * constructor stays in the signature until the 2.0 floors let it go; a rooted
 * address names the rung now (`@<team>/...`, `=team/<tid>/...`), so any value
 * is a caller still writing the old form and is told what to write instead.
 * `submit()`, `tool()` and `interfaces()` lost the option from their types,
 * and refuse it too when an untyped caller still sends it, rather than drop
 * it and land on another rung; `use()` and `getTaskToken()` never had it and
 * refuse it for the same reason.
 *
 * @param team - What the caller passed in the retired slot
 * @param message - What to write instead, for a call that takes no address itself
 * @throws Error when `team` is anything but `undefined`, `null` or `''`
 */
function refuseTeamOption(team: unknown, message: string = TEAM_OPTION_RETIRED): void {
	if (team !== undefined && team !== null && team !== '') {
		throw new Error(message);
	}
}

/**
 * The wire form of an app's own pipe, named by reference: `{ appId, pipe, version }`, all three.
 *
 * Who supplies them varies (an app's client on the shell fills them only for
 * an app loaded from a deployed version; a dev preview has no version, and a
 * `local.*` preview no registry name), so the refusal says what to pass and
 * makes no claim about who fills it. One missing is said here rather than
 * refused by the server with less to go on.
 *
 * @param app - The call's `app` option
 * @returns The `app` argument the server takes
 * @throws Error when `pipe` is empty, or `appId` or `version` is missing
 */
function appArgument(app: AppPipeRef): { appId: string; pipe: string; version: number } {
	const { appId, pipe, version } = app;
	if (typeof pipe !== 'string' || pipe === '') {
		throw new Error("app.pipe is required: the path of one of the app's .pipe files");
	}
	// The version is a registry version, an integer (as the Python client requires)
	if (typeof appId !== 'string' || appId === '' || typeof version !== 'number' || !Number.isInteger(version)) {
		throw new Error("app needs appId and version (an integer): pass the app's registry name (developerId.slug) and a deployed version the server serves you; a dev preview has no version unless the app names one, so for a local preview pass the pipeline body as `pipeline` instead of `app`");
	}
	return { appId, pipe, version };
}

/**
 * Refuse what never rides beside `app`: the pipe is the app's version's, so neither renamed (`token`) nor named for another app (`appId`).
 *
 * @param options - The call's `token` and `appId` options
 * @throws Error naming the first one set
 */
function refuseBesideApp(options: { token?: string; appId?: string }): void {
	for (const [key, value] of Object.entries(options)) {
		if (value !== undefined) {
			throw new Error(`An app's own pipe (app) takes no ${key}: the server loads it from the app's version, under the app named in app`);
		}
	}
}

/**
 * Refuse what never rides beside a `token` on `submit()`: the token names a pipeline already
 * running, so nothing that names, starts or attributes one applies to it.
 *
 * @param options - The call's `source`, `threads`, `args`, `ttl`, `appId` and `sentFrom` options
 * @throws Error naming the first one set
 */
function refuseBesideToken(options: Record<string, unknown>): void {
	for (const [key, value] of Object.entries(options)) {
		if (value !== undefined) {
			throw new Error(`submit() with a token sends to a pipeline already running, so it takes no ${key}: pass the pipeline's name instead`);
		}
	}
}

/**
 * The error a cancelled call fails with when the SDK itself ends it (its signal fired, its cancel
 * answered or not): the class and code a cancel the server accepted answers with, so a caller
 * classifies every cancel alike.
 *
 * @param unconfirmed - The server did not answer the cancel in time (`CANCEL_ANSWER_MS`, or the client's `requestTimeout`): the message says so
 * @returns A PipeException whose `code` is `TASK_CANCELLED`
 */
function cancelledException(unconfirmed = false): PipeException {
	const message = unconfirmed ? 'The request was cancelled; the server did not confirm the cancel' : 'The request was cancelled';
	return new PipeException({ success: false, code: 'TASK_CANCELLED', message });
}

/**
 * How long, in ms, a cancelled call waits for the server's answer to its cancel when the client has no
 * `requestTimeout` (one set bounds it instead); after it the call ends `TASK_CANCELLED`, saying the
 * server did not confirm the cancel. The Python SDK's has the same name and value.
 */
const CANCEL_ANSWER_MS = 30_000;

/** How the server answered a cancel: it landed, it was refused (too late), or no answer came in time. */
type CancelOutcome = 'landed' | 'refused' | 'unanswered';

/**
 * Per client, the timeout its cancels are sent with: read by DataPipe, inside this module only, so the
 * bound adds nothing to the SDK's public surface.
 */
const CANCEL_TIMEOUTS = new WeakMap<RocketRideClient, () => number>();

/**
 * Per pipe, the numbers of its writes and close still out: read by the client when a cancelled call
 * drops them, inside this module only, so this adds nothing to the SDK's public surface.
 */
const PIPE_REQUESTS = new WeakMap<DataPipe, Set<number>>();

/** The MIME type a serialised Question travels as: it routes the data down the `questions` lane. */
const QUESTION_MIMETYPE = 'application/rocketride-question';

/**
 * A file the SDK can upload to the caller's file space.
 *
 * - In a browser (and in Node): a `File` or `Blob`, bytes (`Uint8Array`, a Node `Buffer`, an
 *   `ArrayBuffer`), or a `ReadableStream` of bytes.
 * - In Node only: a local file's path (a `string`), or any async iterable of bytes, such as a
 *   Node `Readable` stream.
 */
export type UploadSource = Blob | Uint8Array | ArrayBuffer | string | ReadableStream<Uint8Array> | AsyncIterable<Uint8Array>;

/**
 * What `submit()` takes: exactly one of `name`, `pipeline`, `filepath`, `app` or `token`, the
 * payload, and the per-call options. Each option is described on `submit()`.
 */
export interface SubmitOptions {
	/** The control id of a pipeline already running, or its address (XOR): the data is sent to it as `send()` sends it. */
	token?: string;
	name?: string;
	pipeline?: PipelineConfig;
	filepath?: string;
	source?: string;
	params?: Record<string, unknown>;
	data?: string | Uint8Array;
	objinfo?: Record<string, unknown>;
	mimetype?: string;
	onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
	threads?: number;
	args?: string[];
	ttl?: number;
	pipelineTraceLevel?: PipelineTraceLevel;
	/** The app the spec is run for (`developerId.slug`); spec calls only, a name call lists it in `ignored`. */
	appId?: string;
	/** An app's own pipe, by reference (XOR with name/pipeline/filepath): the server loads it from a version of the app it serves you. */
	app?: AppPipeRef;
	/** The app whose code sent this run (`developerId.slug`; spec and `app` calls only): set by the shell for an app's client; leave it unset outside the shell. */
	sentFrom?: string;
	/** Cancels the request when it aborts, on every form: one cancel goes and its answer is awaited, not the request's; the call then rejects with PipeException code `TASK_CANCELLED` (also when the cancel is not answered within the client's `requestTimeout`, or 30 s without one: the error then says the server did not confirm the cancel), unless the cancel is refused because the request had already gone too far to stop, and the request answers with its result. */
	signal?: AbortSignal;
}

/**
 * What `chat()` takes beside its question: where to send it and the per-call options of `submit()`.
 *
 * Exactly one of `token` and `name`.
 */
export interface ChatOptions {
	/** The control id of a pipeline already running (a `use()`/`submit()` result's `token`), or its address, which the open resolves. */
	token?: string;
	/** The pipeline's address, `[<root>/]developerId.pipelineId[.source]`, resolved as `submit()` resolves a name. */
	name?: string;
	/** The question. Its attachments are uploaded before it is sent (see `resolveAttachments()`). */
	question: Question;
	/** Callback for the request's SSE events. */
	onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
	/** The entry component; overrides the address's third segment (`name` calls only). */
	source?: string;
	/** Per-call parameter values by public name, such as `{ model: 'gpt-5' }`. */
	params?: Record<string, unknown>;
	/** Trace level for this request. */
	pipelineTraceLevel?: PipelineTraceLevel;
	/** Engine threads (`name` calls only; listed in `ignored` where not applied). */
	threads?: number;
	/** Engine arguments (`name` calls only; listed in `ignored` where not applied). */
	args?: string[];
	/** Cancels the request when it aborts, by `token` or by `name`, as on `submit()`; aborted while the attachments upload, no further one starts and nothing is sent. */
	signal?: AbortSignal;
}

/** The part of a Node `fs/promises` FileHandle an upload of a local path reads with. */
interface NodeFileHandle {
	read(buffer: Uint8Array, offset: number, length: number, position: number | null): Promise<{ bytesRead: number }>;
	close(): Promise<void>;
}

/** The part of Node's `fs/promises` the client uses, loaded at run time (see `_loadNodeFsPromises`). */
interface NodeFsPromises {
	readFile: (path: string) => Promise<Uint8Array>;
	stat: (path: string) => Promise<{ size: number }>;
	open: (path: string, flags: string) => Promise<NodeFileHandle>;
}

/**
 * Decode inline media `data`: base64, or a `data:` URL holding base64.
 *
 * @param data - The base64 text
 * @returns The bytes
 * @throws Error when the text is not base64
 */
function decodeBase64(data: string): Uint8Array {
	const comma = data.startsWith('data:') ? data.indexOf(',') : -1;
	const text = comma >= 0 ? data.slice(comma + 1) : data;
	let binary: string;
	try {
		binary = atob(text.replace(/\s+/g, ''));
	} catch (err) {
		throw new Error(`Inline media data is not base64: ${err instanceof Error ? err.message : String(err)}`);
	}
	const bytes = new Uint8Array(binary.length);
	for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
	return bytes;
}

/**
 * Regroup a stream of byte pieces of any size into chunks of exactly `size` bytes (the last may be shorter).
 *
 * Each chunk is a buffer of its own: the caller may still hold the one before.
 *
 * @param source - The pieces
 * @param size - The chunk size
 * @returns The chunks
 * @throws Error when a piece is not bytes
 */
async function* rechunk(source: AsyncIterable<unknown>, size: number): AsyncGenerator<Uint8Array> {
	let pending = new Uint8Array(size);
	let filled = 0;
	for await (const piece of source) {
		if (!(piece instanceof Uint8Array)) {
			throw new Error('An upload stream must yield bytes (Uint8Array or Buffer), not text');
		}
		let offset = 0;
		while (offset < piece.length) {
			const take = Math.min(size - filled, piece.length - offset);
			pending.set(piece.subarray(offset, offset + take), filled);
			filled += take;
			offset += take;
			if (filled === size) {
				yield pending;
				pending = new Uint8Array(size);
				filled = 0;
			}
		}
	}
	if (filled > 0) {
		yield pending.subarray(0, filled);
	}
}

/**
 * True for a value `for await` can read, such as a Node `Readable` or an async generator.
 *
 * @param value - The value
 * @returns Whether it has an async iterator
 */
function isAsyncIterable(value: unknown): value is AsyncIterable<unknown> {
	return typeof value === 'object' && value !== null && Symbol.asyncIterator in value && typeof value[Symbol.asyncIterator] === 'function';
}

/**
 * The pieces of a `ReadableStream`, as an async iterable (not every runtime makes one iterable).
 *
 * @param stream - The stream
 * @returns Its pieces
 */
async function* readableStreamPieces(stream: ReadableStream<Uint8Array>): AsyncGenerator<Uint8Array> {
	const reader = stream.getReader();
	let done = false;
	try {
		while (true) {
			const next = await reader.read();
			if (next.done) {
				done = true;
				return;
			}
			if (next.value) yield next.value;
		}
	} finally {
		// Stopped early (the upload failed or was abandoned): the stream is released, and a
		// failing cancel is dropped so the upload's own error is the one the caller sees
		if (!done) await reader.cancel().catch(() => undefined);
		reader.releaseLock();
	}
}

/**
 * Streaming data pipe for sending large datasets to RocketRide pipelines.
 *
 * DataPipe provides a stream-like interface for uploading data to an RocketRide
 * pipeline. It handles the low-level protocol details of opening, writing to,
 * and closing data pipes on the server.
 *
 * Usage pattern:
 * 1. Create pipe using client.pipe()
 * 2. Call open() to establish the pipe
 * 3. Call write() multiple times with data chunks
 * 4. Call close() to finalize and get results
 *
 * A request runs until the pipeline answers: neither the SDK nor the server
 * adds a deadline of its own (a `requestTimeout` configured on the client still
 * applies, as the caller's own bound). To stop one, call cancel() from another
 * task; the write in flight then rejects with code `TASK_CANCELLED` at the next
 * node boundary and close() still runs.
 *
 * @example
 * ```typescript
 * const pipe = await client.pipe(token, { filename: 'data.json' }, 'application/json');
 * await pipe.open();
 * await pipe.write(new TextEncoder().encode('{"data": "value"}'));
 * const result = await pipe.close();
 * ```
 */
export class DataPipe {
	private _client: RocketRideClient;
	private _token: string;
	private _objinfo: Record<string, unknown>;
	private _mimeType: string;
	private _provider?: string;
	private _pipeId?: number;
	private _traceId?: string;
	private _opened = false;
	private _closed = false;
	/** True while this pipe holds the SSE subscription a server without one-frame requests needs. */
	private _subscribed = false;
	/** The next frame's place in this pipe's stream (writeStreamed). */
	private _streamSeq = 0;
	/** The pipe's last write, settled or not: the next one starts after it (_oneWrite). */
	private _writes: Promise<void> = Promise.resolve();
	/** A cancel of the pipe's request has gone: a streamed write that fails after it sends no second one. */
	private _cancelSent = false;
	/** The cancel request still out: a cancel() called meanwhile waits for its answer, and sends no second frame. */
	private _cancelOut?: Promise<void>;
	private _onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
	private _params?: Record<string, unknown>;
	private _pipelineTraceLevel?: PipelineTraceLevel;

	/**
	 * Creates a new DataPipe instance.
	 *
	 * @param client - The RocketRideClient instance managing this pipe
	 * @param token - The control id (a `use()`/`submit()` result's `token`) of the control receiving the data, or an
	 *                address the open resolves (its answer's control id then names the pipe on every later frame)
	 * @param objinfo - Metadata about the object being sent (e.g., filename, size)
	 * @param mimeType - MIME type of the data being sent (default: 'application/octet-stream')
	 * @param provider - Optional provider name for the data source
	 * @param onSSE - Optional async callback invoked for each SSE event emitted by
	 *                the pipeline node for this specific pipe
	 * @param team - Retired: pass `undefined`. A rooted address in `token` names the rung
	 *               (`@<team>/...`, `=team/<tid>/...`); any value throws
	 * @param params - Per-call parameter values by public name; they ride the open,
	 *                 the one door every per-call value enters by
	 * @param pipelineTraceLevel - The trace level of this pipe's transaction (open,
	 *                 writes, close): 'none' | 'metadata' | 'summary' | 'full'. It rides
	 *                 the open and the engine binds the pipe at it, so the request's flow
	 *                 events follow it even on an engine shared by every caller of a
	 *                 published pipeline. Omitted, the control's own level applies.
	 * @throws Error if `team` is passed (the per-call team option is retired)
	 */
	constructor(client: RocketRideClient, token: string, objinfo: Record<string, unknown> = {}, mimeType = 'application/octet-stream', provider?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, pipelineTraceLevel?: PipelineTraceLevel) {
		refuseTeamOption(team);
		this._client = client;
		this._token = token;
		this._objinfo = objinfo;
		this._mimeType = mimeType;
		this._provider = provider;
		this._onSSE = onSSE;
		this._params = params && Object.keys(params).length > 0 ? { ...params } : undefined;
		this._pipelineTraceLevel = pipelineTraceLevel;
	}

	/**
	 * Check if the pipe is currently open for writing.
	 *
	 * @returns true if the pipe has been opened and not yet closed
	 */
	get isOpened(): boolean {
		return this._opened;
	}

	/**
	 * Get the unique ID assigned to this pipe by the server.
	 *
	 * This ID is assigned when the pipe is opened and is used for subsequent
	 * write operations. It remains undefined until open() is called successfully.
	 *
	 * @returns The server-assigned pipe ID, or undefined if not yet opened
	 */
	get pipeId(): number | undefined {
		return this._pipeId;
	}

	/**
	 * The request tree this pipe started, as the wire names it (`nodeId.engineId.n`).
	 *
	 * Never reused: every event of this request (flow, SSE) carries it. Opaque
	 * to callers.
	 *
	 * @returns The wire traceId, or undefined before open()
	 */
	get traceId(): string | undefined {
		return this._traceId;
	}

	/**
	 * Open the pipe for data transmission.
	 *
	 * Establishes a data pipe on the server for streaming data to the pipeline.
	 * Must be called before any write() operations. The server will assign a
	 * unique pipe ID that is used for subsequent operations.
	 *
	 * @returns This DataPipe instance (for method chaining)
	 * @throws Error if the pipe is already opened
	 * @throws PipeException if the server rejects the open request
	 */
	async open(): Promise<DataPipe> {
		if (this._opened) {
			throw new Error('Pipe already opened');
		}

		const pipeSession = ssePipeSessions.get(this._client) ?? 0;
		const request = this._client.buildRequest('rrext_process', {
			arguments: {
				subcommand: 'open',
				object: this._objinfo,
				mimeType: this._mimeType,
				provider: this._provider,
				...(this._params ? { params: this._params } : {}),
				...(this._pipelineTraceLevel !== undefined ? { pipelineTraceLevel: this._pipelineTraceLevel } : {}),
			},
			token: this._token,
		});

		const response = await this._client.request(request);

		if (this._client.didFail(response)) {
			// The server's message stays the message: an application may show it to
			// an end user. The developer checklist rides along as `hint`
			// (PipeException.hint), and `code` classifies the failure.
			const hint = 'Common causes:\n' + "- Pipeline isn't running (wrong token or task terminated)\n" + '- Pipeline source must be chat, webhook, or dropper\n' + "- MIME type doesn't match the source lane (try mimeType='text/plain')\n";
			throw new PipeException({ ...response, message: response.message || 'Failed to open a data pipe.', hint });
		}

		this._pipeId = response.body?.pipeId as number | undefined;
		this._traceId = response.body?.traceId as string | undefined;

		// The open answers with the control it opened on: a pipe opened by an
		// address names that control's id on every later frame (the server
		// takes a control id only once the pipe is open)
		const controlId = response.body?.controlId;
		if (typeof controlId === 'string' && controlId) {
			this._token = controlId;
		}

		// If an SSE callback was provided, register it under the request tree:
		// the slot is reused by the next binding once this pipe closes, the
		// traceId never is. A server that names one-frame requests delivers a
		// tree's events to the connection that opened it, whatever that
		// connection subscribed to, so no subscription is sent; any other
		// server narrows a subscription by slot
		if (this._onSSE !== undefined && this._pipeId !== undefined && this._traceId !== undefined) {
			if (!this._client._oneFrame) {
				try {
					// Set before the await: the server can have stored the entry even when the request fails or times out
					this._subscribed = true;
					await this._client.setEvents(this._token, ['SSE'], this._pipeId);
				} catch (err) {
					// Roll back: don't leave the pipe half-open on the server.
					try {
						await this.close();
					} catch {
						// Best-effort cleanup
					}
					const errMsg = err instanceof Error ? err.message : String(err);
					const msg = `Failed to subscribe to SSE events for this data pipe.\n\n${errMsg}`;
					throw new PipeException({ message: msg });
				}
			}
			if ((ssePipeSessions.get(this._client) ?? 0) === pipeSession) {
				this._client._ssePipeCallbacks.set(this._pipeId, this._onSSE);
				this._client._sseTraceCallbacks.set(this._traceId, this._onSSE);
			}
		}

		// Only mark opened after the server-side pipe is fully consistent (including SSE setup).
		this._opened = true;

		return this;
	}

	/**
	 * Write data to the pipe.
	 *
	 * Sends a chunk of data through the pipe to the server pipeline. Can be called
	 * multiple times to stream large datasets. The pipe must be opened first.
	 *
	 * @param buffer - Data to write, must be a Uint8Array
	 * @throws Error if the pipe is not opened or buffer is invalid
	 * @throws PipeException if the server reports a write failure
	 */
	async write(buffer: Uint8Array): Promise<void> {
		if (!this._opened) {
			throw new Error('Pipe not opened');
		}

		if (!(buffer instanceof Uint8Array)) {
			throw new Error('Buffer must be Uint8Array');
		}
		if (this._closed) {
			throw new Error('Pipe is closed');
		}

		const request = this._client.buildRequest('rrext_process', {
			arguments: {
				subcommand: 'write',
				pipeId: this._pipeId,
				// The request tree the open answered with: a slot is handed out again once its pipe ends, a tree never is
				...(this._traceId !== undefined ? { traceId: this._traceId } : {}),
				data: buffer,
			},
			token: this._token,
		});

		// After the pipe's earlier writes: a streamed write still sending its frames ends first
		const response = await this._oneWrite(() => this._sendTracked(request));

		if (this._client.didFail(response)) {
			const msg = response.message || 'Failed to write to a data pipe.';
			throw new PipeException({ ...response, message: msg });
		}
	}

	/**
	 * Write data to the pipe as a stream: frames sent one after another, acknowledged by the window.
	 *
	 * The buffer goes out in frames of `STREAM_CHUNK` bytes. `STREAM_WINDOW` of
	 * them travel as `rrext_write_stream` events, which have no response; the
	 * next is an ordinary acknowledged `write`; and so on, the last frame always
	 * a `write`. Every frame names its place in the pipe's stream (`streamSeq`),
	 * so the task puts them in order whatever order they arrive in. A `write` is
	 * answered once every frame before it has reached the pipeline, with the
	 * first error any of them hit. The last `write` says the streamed write ends
	 * with it (`streamEnd`): a lane that takes one value per write (JSON, a
	 * question) gets the buffer as one value then, so each call is one write to
	 * the pipeline and keeps its place among the pipe's other writes.
	 *
	 * The sender does not stop at a window's edge: it sends the `write` and goes
	 * on with the next window, and waits only while `STREAM_ACKS_OUTSTANDING`
	 * writes are unanswered. Every acknowledgement is in before this resolves.
	 *
	 * Only for a server that names `FEATURE_STREAM` in its `serverFeatures`.
	 *
	 * One write of a pipe runs at a time: a call made while another write of the
	 * pipe is still out starts when that one has settled, so two streamed writes
	 * never mix their frames.
	 *
	 * A stream that does not finish (a refused frame, a timeout) leaves frames
	 * that are part of an object, not the object. The server finishes no such
	 * object: a `close()` on a streamed write it did not take whole fails. The
	 * SDK also asks it to cancel the pipe's request, as a best effort: a refusal
	 * of the cancel is ignored, and no cancel goes when one of the pipe has
	 * already gone (a `cancel()`, or the call's signal). The write rejects once
	 * the cancel has answered (within the client's `requestTimeout`).
	 *
	 * @param buffer - Data to send, must be a Uint8Array
	 * @throws Error if the pipe is not opened or buffer is invalid
	 * @throws PipeException if the server reports a write failure, for any frame
	 */
	async writeStreamed(buffer: Uint8Array): Promise<void> {
		if (!this._opened) {
			throw new Error('Pipe not opened');
		}
		if (!(buffer instanceof Uint8Array)) {
			throw new Error('Buffer must be Uint8Array');
		}
		if (this._closed) {
			throw new Error('Pipe is closed');
		}

		return this._oneWrite(() => this._streamFrames(buffer));
	}

	/**
	 * Run one write of the pipe after the writes called before it have settled.
	 *
	 * A pipe's writes reach the pipeline in the order they were called. Two
	 * calls that overlap (`Promise.all` over one pipe) would otherwise
	 * interleave: the frames of two streamed writes share the pipe's numbering,
	 * so the frame that ends one would end a value holding frames of both. The
	 * close takes its turn here too, so it is sent after every write called
	 * before it.
	 *
	 * @param work - The write: its frames, and their answers; or the close's request
	 * @returns What the write resolves to
	 */
	private _oneWrite<T>(work: () => Promise<T>): Promise<T> {
		const run = this._writes.then(work);
		// The next write waits for this one whether it resolved or rejected
		this._writes = run.then(
			() => undefined,
			() => undefined
		);
		return run;
	}

	/**
	 * Send one request of the pipe's writes or its close, noted as out until it settles (`PIPE_REQUESTS`), so
	 * a cancelled call can stop waiting for it.
	 *
	 * @param request - The request, built and not yet sent
	 * @returns The server's answer
	 */
	private _sendTracked(request: DAPMessage): Promise<DAPMessage> {
		const pending = this._client.request(request);
		// Numbered by request() as it is sent
		const seq = request.seq;
		const out = PIPE_REQUESTS.get(this) ?? new Set<number>();
		PIPE_REQUESTS.set(this, out);
		out.add(seq);
		const settled = (): void => {
			out.delete(seq);
		};
		pending.then(settled, settled);
		return pending;
	}

	/**
	 * Send one buffer as the frames of a streamed write (`writeStreamed`, in its turn).
	 *
	 * @param buffer - Data to send
	 * @throws PipeException if the server reports a write failure, for any frame
	 */
	private async _streamFrames(buffer: Uint8Array): Promise<void> {
		const chunk = Math.max(1, STREAM_CHUNK);
		const window = Math.max(0, STREAM_WINDOW);
		const outstanding = Math.max(1, STREAM_ACKS_OUTSTANDING);

		const check = (response: DAPMessage): void => {
			if (this._client.didFail(response)) {
				throw new PipeException({ ...response, message: response.message || 'Failed to write to a data pipe.' });
			}
		};

		// The binding every frame after the open names: the slot, and the request tree the open answered with
		const binding = {
			pipeId: this._pipeId,
			...(this._traceId !== undefined ? { traceId: this._traceId } : {}),
		};

		const total = buffer.length;
		const acks: Promise<DAPMessage>[] = [];
		try {
			let sinceAck = 0;
			for (let offset = 0; offset < Math.max(total, 1); offset += chunk) {
				// A view of the caller's buffer: nothing is copied to cut it
				const piece = buffer.subarray(offset, offset + chunk);
				const seq = this._streamSeq++;
				const last = offset + chunk >= total;

				if (last || sinceAck >= window) {
					// The acknowledged write of this window: sent, and answered later. The last one
					// says the streamed write ends with it
					const request = this._client.buildRequest('rrext_process', {
						arguments: {
							subcommand: 'write',
							...binding,
							streamSeq: seq,
							...(last ? { streamEnd: true } : {}),
							data: piece,
						},
						token: this._token,
					});
					const ack = this._sendTracked(request);
					// Observed when it is awaited below; a rejection meanwhile is not an unhandled one
					ack.catch(() => undefined);
					acks.push(ack);
					sinceAck = 0;
					// Wait only while too many acknowledgements are out
					while (acks.length >= outstanding && !last) {
						check(await (acks.shift() as Promise<DAPMessage>));
					}
				} else {
					const event = this._client.buildEvent(STREAM_EVENT, {
						body: { token: this._token, ...binding, streamSeq: seq, data: piece },
					});
					await this._client._sendFrame(event);
					sinceAck += 1;
				}
			}

			// Every acknowledgement, in order: the first failure is the stream's
			while (acks.length > 0) {
				check(await (acks.shift() as Promise<DAPMessage>));
			}
		} catch (error) {
			// What arrived is part of the object, not the object: the request is cancelled, so
			// the close that releases the pipe commits nothing. Once only: a cancel of the pipe
			// that has already gone (the caller's signal) is the one. Its answer is awaited
			// (within the client's requestTimeout); the stream's own error is the one thrown,
			// whatever the cancel answers
			// A cancel still out (the caller's signal, a cancel() of the caller's) is joined: cancel() sends no
			// second frame, and its answer is waited for as this one's would be
			if (!this._cancelSent || this._cancelOut !== undefined) {
				try {
					await this.cancel();
				} catch {
					// The pipe may already have ended; the stream's own error is what the caller gets
				}
			}
			throw error;
		}
	}

	/**
	 * Cancel the request this pipe is running.
	 *
	 * Sets a flag on the pipe inside the engine. The write (or tool call) in flight
	 * fails at the next node boundary with a PipeException whose `code` is
	 * `TASK_CANCELLED`; a node in the middle of its own work finishes that step
	 * first. The pipe stays open: call close() afterwards to release it. After an
	 * accepted cancel, close() finishes nothing (what the pipe still held is
	 * dropped, and no node's close-time work completes the object) and rejects
	 * with a PipeException whose `code` is `TASK_CANCELLED`. A cancel is accepted
	 * until the engine's close pass begins: while close() frames the end of the
	 * object and while the nodes' flush pass runs (where a text body is worked on,
	 * and the nodes finish their output), it still lands. A cancel sent once the
	 * close pass has begun is refused with a PipeException saying it is too late,
	 * because a node may already have committed the object, and close() then
	 * returns the object's result as usual. Work a node finished before the cancel
	 * landed is not undone.
	 * Cancelling a pipe with nothing in flight makes its next write fail at once. This is how a caller stops a request:
	 * neither the SDK nor the server adds a deadline of its own (a `requestTimeout`
	 * configured on the client still applies, as the caller's own bound).
	 * Cancellation is cooperative: a node in the middle of its step finishes it
	 * first, and a cancel that arrives while the LAST node runs lets that write
	 * complete. A cancel() called while another cancel of the pipe is still out
	 * sends no second frame: it waits for that cancel's answer and ends as it does.
	 * The answer is waited for within the client's `requestTimeout`, or 30 s
	 * (`CANCEL_ANSWER_MS`) when it has none; past it the cancel rejects with a timeout.
	 *
	 * @throws Error if the pipe is not open
	 * @throws PipeException if the server refuses the cancel, among others because it is too late: the engine's close pass has begun (the flush pass before it still takes a cancel)
	 *
	 * @example
	 * ```typescript
	 * const timer = setTimeout(() => {
	 *   pipe.cancel().catch((err) => console.warn('cancel refused', err));
	 * }, 60_000);
	 * try {
	 *   await pipe.write(data);
	 * } finally {
	 *   clearTimeout(timer);
	 *   await pipe.close();
	 * }
	 * ```
	 */
	async cancel(): Promise<void> {
		if (!this._opened || this._closed) {
			throw new Error('Pipe is not open');
		}

		// A cancel of this pipe still out is the one: this call waits for its answer, and no second frame goes
		if (this._cancelOut === undefined) {
			// From here the cancel goes: a streamed write of this pipe that fails sends no second one
			this._cancelSent = true;
			const request = this._client.buildRequest('rrext_process', {
				arguments: {
					subcommand: 'cancel',
					pipeId: this._pipeId,
					// The request tree the open answered with: a slot is handed out again once its pipe ends, a tree never is
					...(this._traceId !== undefined ? { traceId: this._traceId } : {}),
				},
				token: this._token,
			});
			// Its answer is waited for within the client's requestTimeout, or CANCEL_ANSWER_MS without one
			this._cancelOut = this._client
				.request(request, CANCEL_TIMEOUTS.get(this._client)?.())
				.then((response) => {
					if (this._client.didFail(response)) {
						const msg = response.message || 'Failed to cancel a data pipe.';
						throw new PipeException({ ...response, message: msg });
					}
				})
				.finally(() => {
					// Answered: a later cancel() sends a frame of its own
					this._cancelOut = undefined;
				});
		}
		return this._cancelOut;
	}

	/**
	 * Close the pipe and get the processing results.
	 *
	 * Finalizes the data stream and signals the server that no more data will be sent.
	 * The server processes any buffered data and returns the final result. After an
	 * accepted cancel(), close() rejects with PipeException code `TASK_CANCELLED`
	 * instead of returning a result; it still releases the pipe. After closing, the pipe
	 * cannot be reopened or written to again.
	 *
	 * The close takes its turn among the pipe's writes: called while a write of the
	 * pipe is still out (one not awaited, or one of a `Promise.all`), it is sent once
	 * that write has settled, so it never reaches the server ahead of the write's
	 * data. It waits for as long as the write does; cancel() is how a caller ends a
	 * write that does not return. When that write failed, the close is still sent,
	 * to release the pipe, and answers as the server left the object: a streamed
	 * write that did not finish has cancelled the pipe's request, so the close
	 * rejects with PipeException code `TASK_CANCELLED`; the write's own error goes
	 * to whoever awaits the write.
	 *
	 * @returns The processing result from the server, or undefined if already closed
	 * @throws PipeException if the server reports a failure while finalizing the pipe; its `code` is `TASK_CANCELLED` after an accepted cancel (the object counts as failed), which includes the cancel a failed streamed write sends
	 */
	async close(): Promise<PIPELINE_RESULT | undefined> {
		// Allow closing after a failed open() path where the server assigned a pipeId
		// but we never flipped _opened=true (e.g., SSE subscription failure).
		if (this._closed || (this._pipeId === undefined && !this._opened)) {
			return;
		}

		try {
			const request = this._client.buildRequest('rrext_process', {
				arguments: {
					subcommand: 'close',
					pipeId: this._pipeId,
					// The request tree the open answered with: a slot is handed out again once its pipe ends, a tree never is
					...(this._traceId !== undefined ? { traceId: this._traceId } : {}),
				},
				token: this._token,
			});

			// After the pipe's writes: a close sent while a write is still out would reach the
			// server before the write's data, which answers it for an object with nothing in it
			const response = await this._oneWrite(() => this._sendTracked(request));

			if (this._client.didFail(response)) {
				const msg = response.message || 'Failed to close a data pipe.';
				throw new PipeException({ ...response, message: msg });
			}

			return response.body as PIPELINE_RESULT;
		} finally {
			this._closed = true;
			this._opened = false;

			// Unregister the SSE callback, and the subscription an older server needed
			if (this._onSSE !== undefined && this._pipeId !== undefined && this._traceId !== undefined) {
				if (this._client._ssePipeCallbacks.get(this._pipeId) === this._onSSE) {
					this._client._ssePipeCallbacks.delete(this._pipeId);
				}
				this._client._sseTraceCallbacks.delete(this._traceId);
				if (this._subscribed) {
					this._subscribed = false;
					try {
						await this._client.setEvents(this._token, [], this._pipeId);
					} catch {
						// Best-effort cleanup
					}
				}
			}
		}
	}

	/**
	 * Invoke a @tool_function on a pipeline node using this pipe.
	 *
	 * The call reuses this pipe's existing pipeline instance, avoiding the
	 * overhead of borrowing a new one from the pool.
	 *
	 * @param tool - Name of the @tool_function to invoke
	 * @param nodeId - Target node ID.  When empty the call broadcasts to all
	 *                 tool-lane nodes; the first node that owns the tool handles it.
	 * @param input - Arguments forwarded to the tool function
	 * @returns The tool's return value (typically a record/object)
	 * @throws Error if the pipe is not open or no node handles the tool
	 */
	async tool<T = any>(tool: string, nodeId = '', input: Record<string, unknown> = {}): Promise<T> {
		if (!this._opened) {
			throw new Error('Pipe is not open');
		}

		const request = this._client.buildRequest('rrext_process', {
			arguments: {
				subcommand: 'tool',
				tool,
				nodeId,
				input,
				pipeId: this._pipeId,
				// The request tree the open answered with: a slot is handed out again once its pipe ends, a tree never is
				...(this._traceId !== undefined ? { traceId: this._traceId } : {}),
			},
			token: this._token,
		});

		const response = await this._client.request(request);

		if (this._client.didFail(response)) {
			const msg = response.message || `Tool "${tool}" invocation failed.`;
			throw new PipeException({ ...response, message: msg });
		}

		return (response.body as any)?.result as T;
	}
}

/**
 * Main RocketRide client for connecting to RocketRide servers and services.
 *
 * This client provides a comprehensive API for interacting with RocketRide services,
 * including connection management, pipeline execution, data operations, AI chat,
 * event handling, and server connectivity testing.
 *
 * Key features:
 * - Single shared WebSocket connection for all operations
 * - Connection management (connect/disconnect) with optional persistence
 * - Automatic reconnection when persist mode is enabled
 * - Pipeline execution (use, terminate, getTaskStatus)
 * - Data operations (send, sendFiles, pipe)
 * - AI chat functionality (chat)
 * - Event handling (setEvents, event callbacks)
 * - Server connectivity testing (ping)
 * - Full TypeScript type safety
 */

// =============================================================================
// MONITOR TYPES
// =============================================================================

/**
 * Identifies a monitor subscription key.
 *
 * - `{ token }` — monitors one control by its control id (a `use()`/`submit()`
 *   result's `token`); a restart keeps the id, so the subscription stays.
 * - `{ projectId, source }` — monitors the CALLER's own run of a pipeline
 *   they sent for the project/source (runKind `'dev'`; the server binds the
 *   connection's user identity).
 * - `{ teamId, projectId, source }` — monitors the team's DEPLOYED run.
 * - `{ runKind: 'deploy', projectId, source }` — monitors the CALLER's own
 *   PERSONAL (@me) deploy run: deploy-kind but user-owned, the one case
 *   teamId-presence cannot express.
 *
 * teamId present always addresses the team's deploy continuum (runKind is
 * ignored there); absent, the optional runKind selects between your run of
 * a pipeline you sent (`'dev'`, the default) and your personal deploy run.
 * teamId also takes a row's
 * audience as the server returned it (`=org/<oid>` watches the org's run).
 * `version` subscribes a PINNED run (a version other than its rung's
 * published one), which publishes under its own key.
 */
export type MonitorKey = { token: string } | { teamId?: string; projectId: string; source: string; pipeId?: number; runKind?: 'dev' | 'deploy'; version?: number };

type LifecyclePriority = 'foreground' | 'background';

interface LoginLifecycleOperation {
	readonly generation: number;
	readonly endpoint: string;
	readonly credentialKey: string;
	pkce?: PkceCredential;
	readonly priority: LifecyclePriority;
	readonly promise: Promise<ConnectResult>;
	resolve: (result: ConnectResult) => void;
	reject: (error: unknown) => void;
	transport?: TransportWebSocket;
	authRequestSent: boolean;
	cancellationReason?: LoginAttemptCancellationReason;
	unexpectedDisconnectError?: ConnectionException;
	outcome?: { result: ConnectResult } | { error: unknown };
	settled: boolean;
	accepted: boolean;
	onConnectedPublished: boolean;
	/**
	 * The caller's side of the connect: true once the SDK's own listeners are
	 * done and the caller's onConnected is told (or would be, with none set).
	 * onDisconnected is told only after it: a listener that ends the login
	 * must not give the caller a disconnect with no connect before it.
	 */
	callerConnected: boolean;
	onDisconnectedPublished: boolean;
}

export class RocketRideClient extends DAPClient {
	private _uri!: string;
	private _apikey?: string;
	/** The newest account pushed while a login waits for its answer, applied once that login stores it. */
	private _loginPush?: ConnectResult;
	private _wsPath?: string;
	private _env: Record<string, string>;
	private _setEnvKey?: string;
	private _callerOnEvent?: EventCallback;
	/** The SDK's own listeners for server events (DVR sessions), heard before the caller's `onEvent`. */
	private _eventSubscribers = new Set<(message: DAPMessage) => void>();
	/** The SDK's own listeners for a completed login (DVR sessions), called before the caller's `onConnected`. */
	private _connectSubscribers = new Set<() => void>();
	private _callerOnConnected?: ConnectCallback;
	private _callerOnDisconnected?: DisconnectCallback;
	private _callerOnConnectError?: ConnectErrorCallback;
	private _dapAttempted = false;
	private _dapSend?: (event: unknown) => void;
	private _nextChatId = 1;
	/**
	 * SSE callbacks by pipe slot. A slot is reused by the next binding once a
	 * pipe closes, so delivery also checks the event's `traceId` against
	 * `_sseTraceCallbacks` (the member types are part of the append-only shell
	 * contract, so the map keeps its key).
	 */
	readonly _ssePipeCallbacks = new Map<number, (type: string, data: Record<string, unknown>) => Promise<void>>();

	/**
	 * SSE callbacks by the request tree's wire `traceId`: the key delivery
	 * uses. A slot number is engine-local and reused, so two open pipes on two
	 * engines can share one; a traceId names its server and launch and is never
	 * reused. `_ssePipeCallbacks` keeps its frozen type and is no longer read.
	 */
	readonly _sseTraceCallbacks = new Map<string, (type: string, data: Record<string, unknown>) => Promise<void>>();

	/**
	 * SSE callbacks by a one-frame request's own number (its DAP `seq`). Such a
	 * request is answered only when it has run, so its traceId is not known
	 * while its events arrive: the server stamps this connection's copy of each
	 * with the number the request was sent under (`requestSeq`).
	 */
	private readonly _sseRequestCallbacks = new Map<number, (type: string, data: Record<string, unknown>) => Promise<void>>();

	/**
	 * Whether the connected server runs a whole small request in one `process`
	 * frame. It says so in its login answer (`serverFeatures`). Such a server
	 * numbers its request trees and delivers a tree's SSE events to the
	 * connection that opened it, stamped with the request's own number. A
	 * server that does not say so gets a pipe (open, write, close) and the
	 * pipe's own SSE subscription.
	 *
	 * @returns True when the server named the feature at this login
	 */
	get _oneFrame(): boolean {
		return (this._connectResult?.serverFeatures ?? []).includes(FEATURE_ONE_FRAME);
	}

	/**
	 * Whether the connected server takes streamed writes (`DataPipe.writeStreamed`).
	 *
	 * @returns True when the server named `FEATURE_STREAM` at this login
	 */
	get _streams(): boolean {
		return (this._connectResult?.serverFeatures ?? []).includes(FEATURE_STREAM);
	}

	/** The bound on the wait for a cancel's answer without a `requestTimeout`: `CANCEL_ANSWER_MS`, read at each cancel. */
	private _cancelAnswerMs = CANCEL_ANSWER_MS;

	/**
	 * How long, in ms, the SDK waits for the server's answer to a cancel.
	 *
	 * @returns The client's `requestTimeout`, or `CANCEL_ANSWER_MS` when it has none
	 */
	private _cancelTimeout(): number {
		return this._requestTimeout ?? this._cancelAnswerMs;
	}

	/**
	 * Send a message that has no response (the event of a stream frame) as it is.
	 *
	 * @param message - The event to send
	 * @throws Error if the client is not connected
	 */
	async _sendFrame(message: DAPMessage): Promise<void> {
		await this._send(message);
	}

	// Desired state model — replaces old flag soup
	private _desiredState: 'detached' | 'attached' | 'authenticated' = 'detached';
	private _authenticated: boolean = false;
	private _persist: boolean = false;
	private _reconnectTimer?: ReturnType<typeof setTimeout>;
	private _currentReconnectDelay: number = 250;
	private _lifecycleGeneration = 0;
	private _lifecycleOperation?: LoginLifecycleOperation;

	private _isDetached(): boolean {
		return this._desiredState === 'detached';
	}

	/** Reference-counted monitor subscriptions: keyString → Map<eventType, refCount> */
	private _monitorKeys = new Map<string, Map<string, number>>();

	/**
	 * Which addMonitor call each of a key's references belongs to, per type,
	 * oldest first (F77): a removeMonitor gives up the oldest reference whose
	 * add landed (the oldest of all only when none has), and a refused
	 * addMonitor takes back only its own, if a remove has not already. So a
	 * refusal takes back its own reference, never one a later add holds, and
	 * a remove never strands one. keyString → type → call ids.
	 */
	private _monitorAdds = new Map<string, Map<string, number[]>>();

	/** The addMonitor calls (in `_monitorAdds`) whose request was answered with success (F77). */
	private _monitorAddsLanded = new Set<number>();

	/** The last addMonitor call id (F77). */
	private _monitorAddId = 0;

	/**
	 * The tail of each key's setEvents replacements: one runs at a time per key, starting from what the one
	 * before it left, so a refused one puts back the subscription accepted before it.
	 */
	private _setEventsTails = new Map<string, Promise<void>>();

	/** The journal of the setEvents replacement of each key in flight (`SetEventsJournal`). */
	private _setEventsJournals = new Map<string, SetEventsJournal>();

	/**
	 * The monitor keys whose restore the server refused after a login, each
	 * waiting to be asked for again (R403): keyString → its retry. One entry
	 * per key, so a key never has two retries; a retry whose entry is gone or
	 * replaced stops.
	 */
	private _monitorRetries = new Map<string, MonitorRetry>();

	/** Moved on by every monitor restore and every disconnect; a retry from an older one stops (R403). */
	private _monitorRestoreGeneration = 0;

	/**
	 * The monitor session (R403): moved on by logout, the start of a login,
	 * a detach and a replaced or lost transport. An answer counts only in
	 * the session its request was sent in.
	 */
	private _monitorSession = 0;

	/**
	 * Whether the server accepted this monitor session's login: set when the auth is answered with
	 * success, before the login replay, and cleared whenever the session ends (logout, the start of a
	 * login, a detach, a lost or replaced transport). While it is clear, no monitor request goes out: an
	 * explicit call records in the registry only, as it does while disconnected, and the next accepted
	 * login's replay sends the set. The server ends an unauthenticated socket that sends one.
	 */
	private _monitorSessionLive = false;

	/**
	 * How many monitor requests each key has sent and not yet had answered in this session, of any kind:
	 * an explicit call's (addMonitor, removeMonitor, clearAllMonitors), a restore, a retry or a resync.
	 * When the count comes back to zero the key's requests have drained, and _monitorDrained checks it.
	 */
	private _monitorInFlight = new Map<string, number>();

	/**
	 * The keys that had two or more requests in flight together since they last drained, in this session.
	 * The server may answer such requests in another order than it commits them, so at the drain the last
	 * answered set is not trusted and the registry's set goes once (_monitorDrained).
	 */
	private _monitorOverlapped = new Set<string>();

	/**
	 * The type set of the last monitor request each key had answered with success in this session, of
	 * any kind: what the server holds for the key, as far as the answers tell. A key with no entry holds
	 * nothing; an answer that carried `[]` removes the entry.
	 *
	 * It records the last ANSWER, not the last commit: two requests for one key in flight together could
	 * be committed in one order and answered in the other. So it is read only when the key's requests have
	 * drained (_monitorDrained), and only when no two of them overlapped since the last drain: a lone
	 * request's answer is its commit. After an overlap the drain does not trust it (_monitorOverlapped).
	 */
	private _monitorAcked = new Map<string, string[]>();

	/** Lazily-created account API namespace. */
	private _account?: AccountApi;

	/** Lazily-created billing API namespace. */
	private _billing?: BillingApi;

	/** Lazily-created credentials API namespace. */
	private _credentials?: CredentialsApi;

	/** Lazily-created consent API namespace. */
	private _consent?: ConsentApi;

	/** Lazily-created database API namespace. */
	private _database?: DatabaseApi;

	/** Lazily-created deploy API namespace. */
	private _deploy?: DeployApi;

	/** Lazily-created run-log API namespace. */
	private _log?: LogApi;

	/** Optional trace callback for observing all call() traffic. */
	private _onTrace?: (traceType: TraceType, message: DAPMessage) => void;

	/**
	 * Creates a new RocketRideClient instance.
	 *
	 * `config.env` is copied as the configured environment map when provided;
	 * otherwise Node.js values are copied from `process.env`. The two maps are not merged.
	 * The map is read only for the client's own connection (`ROCKETRIDE_URI`,
	 * `ROCKETRIDE_APIKEY`); nothing from it is sent to a run. `config.uri` overrides
	 * `ROCKETRIDE_URI`; `config.auth` is the credential used when `login()` receives
	 * none, and wins over `ROCKETRIDE_APIKEY` in the configured environment (an empty
	 * `auth` falls through to it), as in the Python client.
	 *
	 * The client does not load `.env` files; load them into `process.env` before construction
	 * (for example, start Node with `--env-file=.env`).
	 *
	 * @param config - Configuration options for the client
	 * @param config.auth - Optional initial API key; `login()` can also use
	 *   `ROCKETRIDE_APIKEY` from the configured environment
	 * @param config.uri - Server URI (default: CONST_DEFAULT_WEB_CLOUD)
	 * @param config.env - Environment variables dictionary for the client's own connection
	 * @param config.onEvent - Callback for server events
	 * @param config.onConnected - Callback when connection is established
	 * @param config.onDisconnected - Callback when connection is lost
	 * @param config.persist - Enable automatic reconnection
	 * @param config.requestTimeout - Default timeout in ms for individual requests
	 * @param config.maxRetryTime - Accepted for backward compatibility but currently ignored
	 * @param config.module - Optional module name for client identification
	 *
	 * @example
	 * ```typescript
	 * // Using explicit auth and URI
	 * const client = new RocketRideClient({
	 *   auth: 'your-api-key',
	 *   uri: 'wss://your-server.com',
	 *   persist: true,
	 *   onEvent: async (event) => console.log('Event:', event)
	 * });
	 *
	 * // Using custom env dictionary
	 * const client = new RocketRideClient({
	 *   env: {
	 *     ROCKETRIDE_APIKEY: 'your-api-key',
	 *     ROCKETRIDE_URI: 'wss://your-server.com'
	 *   }
	 * });
	 * ```
	 */
	constructor(config: RocketRideClientConfig = {}) {
		// Check if we're in Node.js or browser environment
		const isBrowser = typeof window !== 'undefined';

		// Use config.env exclusively when supplied; otherwise copy process.env in Node.js.
		let clientEnv: Record<string, string> = {};

		if (config.env) {
			// Use provided env dictionary
			clientEnv = { ...config.env };
		} else if (!isBrowser && typeof process !== 'undefined' && process.env) {
			// In Node.js, copy process.env values that are strings
			for (const [key, value] of Object.entries(process.env)) {
				if (typeof value === 'string') {
					clientEnv[key] = value;
				}
			}
		}

		const { auth = config.auth, uri = config.uri || clientEnv.ROCKETRIDE_URI || CONST_DEFAULT_WEB_CLOUD, onEvent, onConnected, onDisconnected, onConnectError, persist, module } = config;

		// Create unique client identifier
		const clientName = module || `CLIENT-${clientId++}`;

		// Initialize the DAPClient without a transport; transport is created in _internalAttach
		super(clientName, undefined, config);

		// The timeout this client's cancels go with, for its pipes to read (CANCEL_TIMEOUTS)
		CANCEL_TIMEOUTS.set(this, () => this._cancelTimeout());

		// Store connection details and environment
		this._wsPath = config.wsPath;
		this._setUri(uri);
		this._setAuth(auth ?? '');
		this._env = clientEnv;

		// Set up callbacks if provided
		if (onEvent) this._callerOnEvent = onEvent;
		if (onConnected) this._callerOnConnected = onConnected;
		if (onDisconnected) this._callerOnDisconnected = onDisconnected;
		if (onConnectError) this._callerOnConnectError = onConnectError;
		// The trace hook is called without being awaited: an async one's rejection is
		// observed and reported on the debug channel, never left unhandled
		const onTrace = config.onTrace;
		if (onTrace) this._onTrace = (traceType, message) => observeRejection(onTrace(traceType, message), (reason) => this.debugMessage(`Error in user onTrace handler: ${reason}`));

		// Set up persistence options
		this._persist = persist ?? false;
		// maxRetryTime is accepted for backward compatibility but ignored.
		// Persistent reconnects use capped linear backoff and never give up.
	}

	/**
	 * Normalize a user-provided URI into a fully-formed HTTP/HTTPS URL.
	 *
	 * - Bare hostnames (e.g. "localhost", "my-server:5565") get `http://` prepended.
	 * - Non-cloud URIs without a port default to 5565.
	 *
	 * Use this when you need a parseable URL from free-form user input before
	 * passing it to the client or doing your own validation.
	 */
	public static normalizeUri(uri: string): string {
		let normalized = uri.trim();
		if (normalized && !/^[a-zA-Z]+:\/\//.test(normalized)) {
			normalized = `${CONST_DEFAULT_WEB_PROTOCOL}${normalized}`;
		}

		try {
			const url = new URL(normalized);

			// The URL API silently strips ports that are default-for-scheme
			// (e.g. :443 on https, :80 on http), so url.port alone cannot
			// distinguish "no port given" from "scheme-default port given".
			// Check the raw input for an explicit `:digits` after the scheme.
			const withoutScheme = normalized.replace(/^[a-zA-Z][a-zA-Z\d+\-.]*:\/\//, '');
			const authority = withoutScheme.split(/[/?#]/, 1)[0] ?? '';
			const hasExplicitPort = authority.startsWith('[')
				? /\]:\d+$/.test(authority) // IPv6 literal with explicit port
				: /:\d+$/.test(authority); // hostname/IPv4 with explicit port

			if (!url.port && !hasExplicitPort && !url.hostname.includes('rocketride.ai')) {
				url.port = CONST_DEFAULT_WEB_PORT;
			}

			return `${url.protocol}//${url.host}`;
		} catch {
			return normalized;
		}
	}

	/**
	 * Probe a server for its capabilities without authenticating.
	 *
	 * Creates a temporary public connection and sends an
	 * ``rrext_public_probe`` command. The server responds with version,
	 * capabilities, platform, and public apps without requiring credentials.
	 *
	 * @param uri - Server URI (e.g. ``"localhost:5565"``, ``"https://api.rocketride.ai"``)
	 * @param timeout - Optional timeout in ms for the entire operation
	 * @returns Server info including version and capability tags
	 * @throws Error if the server is unreachable or does not support probes
	 *
	 * @example
	 * ```typescript
	 * const info = await RocketRideClient.getServerInfo('localhost:5565');
	 * if (info.capabilities.includes('saas')) {
	 *   // Show cloud sign-in options
	 * }
	 * ```
	 */
	public static async getServerInfo(uri: string, timeout?: number): Promise<ServerInfoResult> {
		const client = new RocketRideClient({ uri, persist: false });
		try {
			// Open a public connection (no auth handshake)
			await client.attach(uri, { timeout });

			// Send rrext_public_probe — allowed on unauthenticated connections
			const message = client.buildRequest('rrext_public_probe', {});
			const response = await client.request(message, timeout);

			if (response.success === false) {
				throw new Error(response.message || 'Server info request failed');
			}

			const body = (response.body ?? {}) as unknown as ServerInfoResult;
			// `version` is a string in every released type, and the server sends an OBJECT there:
			// rocketlib.getVersion() returns { version, hash, stamp }. So the string is taken out
			// of it and the object is kept whole under `build`. A server that sends a plain string
			// is left alone and gets no `build`, which is what an older one does. Nothing invents a
			// version: a probe without one stays without one, rather than reporting an empty string
			// as though the server had answered.
			const reported: unknown = body.version;
			if (reported !== null && typeof reported === 'object') {
				body.build = reported as ServerInfoResult['build'];
				const inner = (reported as { version?: unknown }).version;
				if (typeof inner === 'string') {
					body.version = inner;
				} else {
					delete (body as { version?: unknown }).version;
				}
			}
			// Resolve the endpoints HERE, where the probed URI is known, so
			// consumers always receive absolute URLs and never branch on
			// presence — a pre-endpoints server or an 'origin' sentinel both
			// resolve to the address this probe was made to.
			body.endpoints = RocketRideClient.resolveEndpoints(body.endpoints, uri);
			return body;
		} finally {
			await client.disconnect();
		}
	}

	/**
	 * Resolve a probe's `endpoints` block against the URI that was probed.
	 *
	 * The wire value for each key is an absolute URL or the literal
	 * `'origin'` — the server's way of saying "wherever you reached me"
	 * (a server behind a proxy cannot know its public name). Absent keys
	 * and a missing block (pre-endpoints servers) mean `'origin'` too, so
	 * the ONE conditional in the whole scheme lives here and callers get a
	 * complete `{ api, ui }` of absolute URLs unconditionally.
	 *
	 * @param endpoints - The raw `endpoints` value from the probe body, if any.
	 * @param probedUri - The URI `getServerInfo` attached to.
	 * @returns Both keys resolved to absolute URLs.
	 */
	public static resolveEndpoints(
		endpoints: Partial<ServerInfoResult['endpoints']> | undefined,
		probedUri: string
	): ServerInfoResult['endpoints'] {
		const origin = RocketRideClient.normalizeUri(probedUri);
		const resolve = (value?: string) => (!value || value === 'origin' ? origin : value);
		return { api: resolve(endpoints?.api), ui: resolve(endpoints?.ui) };
	}

	/**
	 * Normalize a user-provided URI into a fully-formed WebSocket address.
	 * Builds on normalizeUri, then converts to ws/wss and appends /task/service.
	 */
	private _getWebsocketUri(uri: string): string {
		const httpUrl = RocketRideClient.normalizeUri(uri);
		const path = this._wsPath ?? '/task/service';

		try {
			const url = new URL(httpUrl);
			const wsScheme = url.protocol === 'https:' || url.protocol === 'wss:' ? 'wss:' : 'ws:';
			return `${wsScheme}//${url.host}${path}`;
		} catch {
			return `${httpUrl}${path}`;
		}
	}

	/**
	 * Update the server URI (internal).
	 */
	private _setUri(uri: string): void {
		this._uri = this._getWebsocketUri(uri);
	}

	/**
	 * Update the authentication credential (internal).
	 */
	private _setAuth(auth: string): void {
		this._apikey = auth;
	}

	// ============================================================================
	// INTERNAL CONNECTION HELPERS
	// ============================================================================

	private _resolveCredential(credential?: string | PkceCredential): string {
		if (credential && typeof credential === 'object') {
			// No context retains the established deterministic PKCE wire encoding.
			let signupValue: unknown;
			try {
				const value = credential.signupProperties;
				signupValue = typeof value === 'function' ? value() : value;
			} catch {
				// Optional getters and resolvers cannot prevent authentication.
			}
			const signup = normalizeSignupProperties(signupValue);
			return (
				'cd_' +
				btoa(
					JSON.stringify({
						code: credential.code,
						verifier: credential.verifier,
						redirectUri: credential.redirectUri,
						// The Zitadel client that MINTED the code — Zitadel
						// binds codes to their client, so non-web clients
						// (VS Code native app, CLI) must name themselves or
						// the server-side exchange fails with invalid_client.
						// Omitted = the server's default (web) client.
						...(credential.clientId ? { clientId: credential.clientId } : {}),
						...(signup ? { signup_properties: signup } : {}),
					})
				)
			);
		}
		const envKey = this._env['ROCKETRIDE_APIKEY'];
		const envCredential = typeof envKey === 'string' && envKey.trim() !== '' ? envKey : undefined;
		// A key passed in code wins over ROCKETRIDE_APIKEY, as in Python: the login arg, then the key the last
		// setEnv() gave, then the constructor auth (or the last login's credential), then the configured env.
		// Whitespace around a key is never part of it: a .env saved on Windows or a key mounted from a secret
		// file ends it with a line break, which the server never matches. Whitespace inside it is kept.
		return (credential || this._setEnvKey || this._apikey || envCredential || '').trim();
	}

	private _createLifecycleOperation(endpoint: string, credentialKey: string, priority: LifecyclePriority): LoginLifecycleOperation {
		let resolve!: (result: ConnectResult) => void;
		let reject!: (error: unknown) => void;
		const promise = new Promise<ConnectResult>((resolvePromise, rejectPromise) => {
			resolve = resolvePromise;
			reject = rejectPromise;
		});
		return {
			generation: ++this._lifecycleGeneration,
			endpoint,
			credentialKey,
			priority,
			promise,
			resolve,
			reject,
			authRequestSent: false,
			settled: false,
			accepted: false,
			onConnectedPublished: false,
			callerConnected: false,
			onDisconnectedPublished: false,
		};
	}

	private _isCurrentOperation(operation: LoginLifecycleOperation): boolean {
		return this._lifecycleOperation === operation && this._lifecycleGeneration === operation.generation;
	}

	private _operationTerminalError(operation: LoginLifecycleOperation, fallback?: unknown): unknown {
		if (operation.cancellationReason) {
			return new LoginAttemptCancelledError(operation.cancellationReason);
		}
		if (operation.unexpectedDisconnectError) return operation.unexpectedDisconnectError;
		return fallback instanceof Error ? fallback : new Error(String(fallback ?? 'Connection failed'));
	}

	private _assertCurrentOperation(operation: LoginLifecycleOperation): void {
		if (operation.cancellationReason || operation.unexpectedDisconnectError || !this._isCurrentOperation(operation)) {
			if (!operation.cancellationReason && !operation.unexpectedDisconnectError) {
				operation.cancellationReason = 'superseded';
			}
			throw this._operationTerminalError(operation);
		}
	}

	private _resolveLifecycleOperation(operation: LoginLifecycleOperation, result: ConnectResult): void {
		if (operation.settled) return;
		operation.settled = true;
		operation.outcome = { result };
		operation.resolve(result);
	}

	private _rejectLifecycleOperation(operation: LoginLifecycleOperation, error: unknown): void {
		if (operation.settled) return;
		operation.settled = true;
		operation.outcome = { error };
		operation.reject(error);
	}

	private _recordCancellation(operation: LoginLifecycleOperation, reason: LoginAttemptCancellationReason): boolean {
		if (operation.cancellationReason || operation.unexpectedDisconnectError || operation.settled) return false;
		operation.cancellationReason = reason;
		this._rejectLifecycleOperation(operation, new LoginAttemptCancelledError(reason));
		return true;
	}

	private _recordUnexpectedDisconnect(operation: LoginLifecycleOperation, reason?: string): ConnectionException | undefined {
		if (operation.settled || operation.cancellationReason || operation.unexpectedDisconnectError) {
			return operation.unexpectedDisconnectError;
		}
		const error = new ConnectionException({ message: reason || 'Connection lost' });
		operation.unexpectedDisconnectError = error;
		this._rejectLifecycleOperation(operation, error);
		return error;
	}

	private _clearReconnectTimer(): void {
		if (this._reconnectTimer) {
			clearTimeout(this._reconnectTimer);
			this._reconnectTimer = undefined;
		}
	}

	/**
	 * A bound transport was replaced or discarded (attach to another endpoint,
	 * a login's new endpoint, a discarded login, a disconnect): its monitor
	 * restore retries go with it, so none asks on the transport that follows
	 * (R403); the next login restores every monitor. Then the pending
	 * requests on the old transport are failed, as before.
	 *
	 * @param epoch - The invalidated transport epoch.
	 * @param reason - Why it was invalidated.
	 */
	protected _onTransportEpochInvalidated(epoch: number, reason: Error): void {
		this._endMonitorSession();
		this._clearSsePipeCallbacks();
		super._onTransportEpochInvalidated(epoch, reason);
	}

	private async _discardTransport(transport?: TransportWebSocket, reason = 'Transport discarded'): Promise<void> {
		if (!transport) return;
		if (this._transport === transport) {
			this._invalidateBoundTransport(transport, new ConnectionException({ message: reason }));
		}
		await transport.disconnect();
	}

	private async _prepareOperationTransport(operation: LoginLifecycleOperation, timeout?: number): Promise<TransportWebSocket> {
		this._assertCurrentOperation(operation);
		const existing = this._transport;
		if (existing?.getConnectionInfo() === operation.endpoint) {
			const transport = existing as TransportWebSocket;
			operation.transport = transport;
			await transport.connect(timeout);
			this._assertCurrentOperation(operation);
			return transport;
		}

		if (existing) {
			this._invalidateBoundTransport(existing, new Error('Transport endpoint replaced'));
			await existing.disconnect();
			this._assertCurrentOperation(operation);
		}

		const transport = new TransportWebSocket(operation.endpoint);
		operation.transport = transport;
		this._bindTransport(transport);
		await transport.connect(timeout);
		this._assertCurrentOperation(operation);
		return transport;
	}

	private async _publishConnected(operation: LoginLifecycleOperation): Promise<void> {
		this._assertCurrentOperation(operation);
		if (operation.onConnectedPublished) return;
		operation.onConnectedPublished = true;
		const connectionInfo = operation.endpoint;
		// The SDK's own sessions first (the monitors have been asked for
		// again by now; one the server refused is reported and asked for
		// again in the background, R403): a DVR session reads the disk
		// for what was recorded while the connection was down. A listener's
		// failure never reaches the login or the next listener, and neither
		// does a failure to report it (the debug channel ends in the
		// caller's own onDebugMessage).
		for (const listener of [...this._connectSubscribers]) {
			try {
				listener();
			} catch (error) {
				try {
					this.debugMessage(`Error in a connection subscriber: ${error}`);
				} catch {
					// Nothing to tell it with
				}
			}
			// A listener that ended this login (it disconnected, or a newer
			// login took over) ends the publication: nothing more is told of
			// a connection that is no longer the client's
			this._assertCurrentOperation(operation);
		}
		operation.callerConnected = true;
		if (this._callerOnConnected) {
			try {
				await this._callerOnConnected(connectionInfo);
			} catch (error) {
				this.debugMessage(`Error in user onConnected handler: ${error}`);
			}
			this._assertCurrentOperation(operation);
		}
		await super.onConnected(connectionInfo);
		this._assertCurrentOperation(operation);
	}

	private async _publishDisconnected(operation: LoginLifecycleOperation, reason: string, hasError: boolean): Promise<void> {
		if (!this._claimDisconnectedPublication(operation)) return;
		await this._invokeDisconnected(reason, hasError);
	}

	private _claimDisconnectedPublication(operation: LoginLifecycleOperation): boolean {
		if (!this._isCurrentOperation(operation) || !operation.callerConnected || operation.onDisconnectedPublished) return false;
		operation.onDisconnectedPublished = true;
		return true;
	}

	private async _invokeDisconnected(reason: string, hasError: boolean): Promise<void> {
		if (this._callerOnDisconnected) {
			try {
				await this._callerOnDisconnected(reason, hasError);
			} catch (error) {
				this.debugMessage(`Error in user onDisconnected handler for ${reason}: ${error}`);
			}
		}
	}

	private async _runLoginOperation(operation: LoginLifecycleOperation, priorCleanup: Promise<void>, timeout?: number): Promise<void> {
		// A login is a new monitor session: the old one's retries and reconciles end, and its replay restores every monitor (R403)
		this._endMonitorSession();
		try {
			await priorCleanup;
			this._assertCurrentOperation(operation);
			await this._prepareOperationTransport(operation, timeout);
			this._assertCurrentOperation(operation);

			// Consent/expiry may change while transport is opening. No await between resolution and send.
			// `protocol` names the wire protocol this SDK speaks: the server refuses a login whose protocol it does not speak.
			const authArguments: Record<string, unknown> = { auth: operation.pkce ? this._resolveCredential(operation.pkce) : operation.credentialKey, protocol: WIRE_PROTOCOL };
			if (this._clientDisplayName) authArguments.clientName = this._clientDisplayName;
			if (this._clientDisplayVersion) authArguments.clientVersion = this._clientDisplayVersion;

			this._loginPush = undefined;
			operation.authRequestSent = true;
			const response = await this.request({ type: 'request', command: 'auth', seq: 0, arguments: authArguments }, timeout);
			this._assertCurrentOperation(operation);
			if (response.success !== true) {
				if (response.message === NO_AUTH_MESSAGE && !String(authArguments.auth ?? '').trim()) {
					throw new AuthenticationException({ ...(response as unknown as Record<string, unknown>), hint: NO_AUTH_HINT });
				}
				throw new AuthenticationException(response as unknown as Record<string, unknown>);
			}

			const result = response.body as unknown as ConnectResult;
			// The server accepted the login: monitor requests may go out again, the replay's first
			this._monitorSessionLive = true;
			await this._resubscribeAllMonitors(operation);
			this._assertCurrentOperation(operation);

			this._uri = operation.endpoint;
			this._connectResult = result;
			this._authenticated = true;
			this._desiredState = 'authenticated';
			this._apikey = result.userToken || operation.credentialKey;
			// A push that arrived while the answer was on its way, by the rules of any push; only this user's
			// Set by onEvent while the answer was awaited: the cast stops the narrowing to the undefined set above
			const pushed = this._loginPush as ConnectResult | undefined;
			this._loginPush = undefined;
			if (pushed && pushed.userId === result.userId) this._accountPushed(pushed);
			operation.accepted = true;
			if (operation.priority === 'foreground') this._currentReconnectDelay = 250;

			await this._publishConnected(operation);
			this._assertCurrentOperation(operation);
			this._resolveLifecycleOperation(operation, result);
		} catch (caught) {
			const error = this._operationTerminalError(operation, caught);
			// A refusal of the login that is still the client's: the server ends that connection
			const refused = error instanceof AuthenticationException && this._isCurrentOperation(operation) && !operation.cancellationReason;
			if (this._isCurrentOperation(operation)) this._loginPush = undefined;
			if (this._isCurrentOperation(operation) && !operation.cancellationReason) {
				this._authenticated = false;
				this._connectResult = undefined;
				if (error instanceof AuthenticationException) {
					this._desiredState = 'attached';
				} else if (operation.transport && this._transport === operation.transport) {
					await this._discardTransport(operation.transport, 'Login failed');
				}
			}
			this._rejectLifecycleOperation(operation, error);
			// The server ends a connection once it has refused its login (a bad credential, a protocol it does not
			// speak, too many attempts) and discards whatever arrives on it meanwhile, so the client closes it too:
			// the next login opens a new connection instead of sending its credential into this one, where nothing
			// answers it. Closed after the rejection, so the close is not taken for a drop that failed the login,
			// and with the binding kept, so onDisconnected runs as it does for the server's own close
			if (refused && operation.transport && this._transport === operation.transport) {
				await operation.transport.disconnect();
			}
			if (error instanceof AuthenticationException && operation.priority === 'background' && this._isCurrentOperation(operation)) {
				await this.onConnectError(error);
			}
		}
	}

	private _startLoginOperation(endpoint: string, credentialKey: string, priority: LifecyclePriority, timeout?: number, pkce?: PkceCredential): LoginLifecycleOperation | undefined {
		const current = this._lifecycleOperation;
		if (priority === 'foreground') this._clearReconnectTimer();
		if (priority === 'background' && current?.priority === 'foreground' && !current.settled) {
			return undefined;
		}
		if (priority === 'foreground' && current?.priority === 'foreground' && !current.settled && !current.cancellationReason && current.endpoint === endpoint && current.credentialKey === credentialKey) {
			return current;
		}

		let priorCleanup = Promise.resolve();
		const operation = this._createLifecycleOperation(endpoint, credentialKey, priority);
		operation.pkce = pkce;
		this._lifecycleOperation = operation;
		this._uri = endpoint;
		this._desiredState = 'authenticated';

		if (current && !current.settled) {
			this._recordCancellation(current, 'superseded');
			priorCleanup = this._discardTransport(current.transport, 'Login superseded');
			if (current.accepted) {
				this._authenticated = false;
				this._connectResult = undefined;
			}
		} else if (current?.accepted && (current.endpoint !== endpoint || (current.credentialKey !== credentialKey && this._apikey !== credentialKey))) {
			// A foreground replacement is controlled ownership transfer. The
			// previous generation must not publish a stale disconnect after the
			// replacement has become current.
			priorCleanup = this._discardTransport(current.transport, 'Authenticated connection superseded');
			this._authenticated = false;
			this._connectResult = undefined;
		}

		void this._runLoginOperation(operation, priorCleanup, timeout);
		return operation;
	}

	private _startForegroundLogin(credential?: string | PkceCredential, options?: { uri?: string; timeout?: number }): Promise<ConnectResult> {
		const endpoint = options?.uri ? this._getWebsocketUri(options.uri) : this._uri;
		let pkce: PkceCredential | undefined;
		if (credential && typeof credential === 'object') {
			pkce = {
				code: credential.code,
				verifier: credential.verifier,
				redirectUri: credential.redirectUri,
				// Credential IDENTITY: the minting Zitadel client. Stays in the
				// reconnect key (unlike signupProperties) — a key that dropped it
				// would alias a VS Code login onto a web login.
				clientId: credential.clientId,
				// Defer even property access to the guarded send boundary.
				signupProperties: () => {
					const value = credential.signupProperties;
					return typeof value === 'function' ? value() : value ?? null;
				},
			};
		}
		// Optional attribution is not credential identity and must not survive in the reconnect key.
		const credentialKey = this._resolveCredential(pkce ? { ...pkce, signupProperties: undefined } : credential);
		const current = this._lifecycleOperation;
		if (current?.priority === 'foreground' && !current.settled && !current.cancellationReason && current.endpoint === endpoint && (current.credentialKey === credentialKey || (current.accepted && this._apikey === credentialKey))) {
			return current.promise;
		}
		if (current?.accepted && current.settled && this._authenticated && current.endpoint === endpoint && (current.credentialKey === credentialKey || this._apikey === credentialKey)) {
			return Promise.resolve(this._connectResult ?? ({} as ConnectResult));
		}
		const operation = this._startLoginOperation(endpoint, credentialKey, 'foreground', options?.timeout, pkce);
		if (!operation) throw new Error('Unable to start foreground login');
		return operation.promise;
	}

	private async _attachAnonymous(endpoint: string, generation: number, timeout?: number): Promise<void> {
		const existing = this._transport;
		if (existing) {
			this._invalidateBoundTransport(existing, new Error('Anonymous attachment replaced'));
			await existing.disconnect();
			if (this._lifecycleGeneration !== generation || this._isDetached()) return;
		}

		const transport = new TransportWebSocket(endpoint);
		this._bindTransport(transport);
		await transport.connect(timeout);
		if (this._lifecycleGeneration !== generation || this._desiredState === 'detached') {
			if (this._transport === transport && this._lifecycleOperation?.transport !== transport) {
				this._invalidateBoundTransport(transport, new Error('Anonymous attachment became stale'));
				await transport.disconnect();
			}
			return;
		}
		this._uri = endpoint;
	}

	private _scheduleReconnect(ownerGeneration = this._lifecycleGeneration): void {
		if (this._reconnectTimer || this._desiredState === 'detached') return;
		const delay = this._currentReconnectDelay;
		this.debugMessage(`Scheduling reconnect in ${delay}ms`);
		this._reconnectTimer = setTimeout(() => {
			this._reconnectTimer = undefined;
			if (ownerGeneration !== this._lifecycleGeneration || this._desiredState === 'detached') return;
			if (this._lifecycleOperation?.priority === 'foreground' && !this._lifecycleOperation.settled) return;

			if (this._desiredState === 'authenticated') {
				const lifecycleOperation = this._lifecycleOperation;
				const credentialKey = lifecycleOperation && !lifecycleOperation.accepted ? lifecycleOperation.credentialKey : (this._apikey ?? lifecycleOperation?.credentialKey ?? '');
				const operation = this._startLoginOperation(this._uri, credentialKey, 'background', undefined, !lifecycleOperation?.accepted ? lifecycleOperation?.pkce : undefined);
				if (!operation) return;
				void operation.promise.then(
					() => {
						if (this._isCurrentOperation(operation)) this._currentReconnectDelay = 250;
					},
					async (error: unknown) => {
						if (!this._isCurrentOperation(operation) || operation.cancellationReason) return;
						if (error instanceof AuthenticationException) {
							this._desiredState = 'attached';
							return;
						}
						await this.onConnectError(error instanceof Error ? error : new Error(String(error)));
						if (!this._isCurrentOperation(operation) || operation.cancellationReason) return;
						this._currentReconnectDelay = Math.min(this._currentReconnectDelay + 250, 15_000);
						this._scheduleReconnect(operation.generation);
					}
				);
				return;
			}

			const generation = ++this._lifecycleGeneration;
			void this._attachAnonymous(this._uri, generation).then(
				() => {
					if (this._lifecycleGeneration === generation) this._currentReconnectDelay = 250;
				},
				async (error: unknown) => {
					if (this._lifecycleGeneration !== generation || this._isDetached()) return;
					await this.onConnectError(error instanceof Error ? error : new Error(String(error)));
					if (this._lifecycleGeneration !== generation || this._isDetached()) return;
					this._currentReconnectDelay = Math.min(this._currentReconnectDelay + 250, 15_000);
					this._scheduleReconnect(generation);
				}
			);
		}, delay);
	}

	// ============================================================================
	// PUBLIC API — TRANSPORT
	// ============================================================================

	/**
	 * Attach to a RocketRide server (open WebSocket, no auth).
	 *
	 * If ``uri`` is provided and differs from the current URI, detaches
	 * first. If already attached to the same URI, this is a no-op.
	 *
	 * After attach, public APIs (``rrext_public_*``) are available.
	 *
	 * @param uri - Server URI override. Updates the stored URI if provided.
	 * @param options - Optional timeout for the WebSocket handshake.
	 */
	async attach(uri?: string, options?: { timeout?: number }): Promise<void> {
		const endpoint = uri ? this._getWebsocketUri(uri) : this._uri;
		this._clearReconnectTimer();
		const current = this._lifecycleOperation;
		if ((!current || current.settled) && this._desiredState !== 'detached' && this._transport?.getConnectionInfo() === endpoint && this._transport.isConnected()) {
			this._uri = endpoint;
			return;
		}
		if (current && !current.settled) this._recordCancellation(current, 'superseded');
		const shouldNotify = Boolean(current && this._claimDisconnectedPublication(current));
		const generation = ++this._lifecycleGeneration;
		this._lifecycleOperation = undefined;
		this._desiredState = 'attached';
		this._authenticated = false;
		this._connectResult = undefined;

		const discard = current?.transport ? this._discardTransport(current.transport, 'Attach superseded login') : Promise.resolve();
		const notification = shouldNotify ? this._invokeDisconnected('Connection replaced by attach', false) : Promise.resolve();
		await Promise.all([discard, notification]);
		if (this._lifecycleGeneration !== generation) return;
		if (this._transport?.getConnectionInfo() === endpoint && this._transport.isConnected()) {
			this._uri = endpoint;
			return;
		}
		await this._attachAnonymous(endpoint, generation, options?.timeout);
	}

	/**
	 * Detach from the server (close WebSocket, cancel reconnection).
	 *
	 * Sets ``_desiredState`` to ``'detached'`` so the reconnect engine
	 * stops and ``onDisconnected`` does not restart it.
	 */
	private async _detach(deauthenticate: boolean): Promise<void> {
		this._clearReconnectTimer();
		this._endMonitorSession();
		this._clearSsePipeCallbacks();
		const operation = this._lifecycleOperation;
		const ownerGeneration = this._lifecycleGeneration;
		const inFlight = Boolean(operation && !operation.settled);
		const wasAuthenticated = this._authenticated;
		if (operation && inFlight) this._recordCancellation(operation, 'detached');
		this._desiredState = 'detached';
		this._authenticated = false;
		this._connectResult = undefined;

		// The socket the client holds now. It is not always the last login's: once the server refused a login the
		// client closed that login's socket, and a persistent client has since attached again on a socket of its
		// own (_scheduleReconnect), which no login operation names. Closing only the operation's socket left that
		// one open, so both are closed here.
		const bound = this._transport as TransportWebSocket | undefined;
		if (deauthenticate && wasAuthenticated && !inFlight && bound && (!operation?.transport || operation.transport === bound) && bound.isConnected()) {
			await this._bestEffortDeauth();
			if (this._lifecycleGeneration !== ownerGeneration || this._lifecycleOperation !== operation || this._desiredState !== 'detached') return;
		}

		const shouldNotify = Boolean(operation && this._claimDisconnectedPublication(operation));
		++this._lifecycleGeneration;
		this._lifecycleOperation = undefined;
		const notification = shouldNotify ? this._invokeDisconnected('Disconnected by request', false) : Promise.resolve();
		// Both discards begin before anything is awaited. A discard takes the socket out of the client's hands at
		// once and only then waits for its close, so a connect() made while this disconnect is still closing finds
		// no socket to reuse and opens its own; waiting for the login's socket first left the bound one in place
		// for that connect to log in on, and it was then closed under it.
		const loginTransport = operation?.transport;
		const discards = [bound ? this._discardTransport(bound, 'Detached') : Promise.resolve(), loginTransport && loginTransport !== bound ? this._discardTransport(loginTransport, 'Detached') : Promise.resolve()];
		await Promise.all(discards);
		await notification;
	}

	async detach(): Promise<void> {
		await this._detach(false);
	}

	/**
	 * True when the WebSocket transport is connected (regardless of auth).
	 */
	isAttached(): boolean {
		return this._transport?.isConnected() || false;
	}

	// ============================================================================
	// PUBLIC API — AUTH
	// ============================================================================

	/**
	 * Authenticate over an attached transport.
	 *
	 * If ``uri`` is provided and differs, detaches and re-attaches first.
	 * If ``auth`` is provided and differs from the current credential,
	 * logs out (best-effort) before logging in with the new credential.
	 * If already authenticated with the same credential, this is a no-op.
	 *
	 * @param credential - API key, rr_ token, or PKCE code object.
	 * @param options - Optional URI override and/or timeout.
	 * @returns ConnectResult with user identity on success.
	 * @throws AuthenticationException when the server rejects authentication. Credential
	 * resolution checks the argument, then stored client state (initialized by `config.auth` and
	 * updated after authentication), then the configured environment. The server ends a connection
	 * whose login it refused, so the client closes it too and the next login opens a new one. The
	 * server allows a connection five logins (`CONST_AUTH_MAX_ATTEMPTS_PER_CONN`); the sixth is refused.
	 */
	async login(credential?: string | PkceCredential, options?: { uri?: string; timeout?: number }): Promise<ConnectResult> {
		return this._startForegroundLogin(credential, options);
	}

	/**
	 * Deauthenticate: sends ``deauth`` to the server, clears client auth state.
	 * The transport stays attached — public APIs continue to work.
	 */
	async logout(): Promise<void> {
		this._clearReconnectTimer();
		// No restore retry or reconcile may ask after the deauth (the server ends an unauthenticated socket that does) (R403)
		this._endMonitorSession();
		this._clearSsePipeCallbacks();
		const operation = this._lifecycleOperation;
		const endpoint = operation?.endpoint ?? this._uri;
		const wasAuthenticated = this._authenticated;
		const hadSession = Boolean(operation) || wasAuthenticated || this._transport !== undefined;
		const inFlight = Boolean(operation && !operation.settled);
		if (operation && !operation.settled) this._recordCancellation(operation, 'logout');
		// Claim while the operation is still current: an accepted generation that
		// published onConnected must publish its balancing onDisconnected.
		const shouldNotify = Boolean(operation && this._claimDisconnectedPublication(operation));
		const generation = ++this._lifecycleGeneration;
		this._lifecycleOperation = undefined;
		this._desiredState = 'attached';
		this._authenticated = false;
		this._connectResult = undefined;

		if (inFlight && operation) {
			await this._discardTransport(operation.transport, 'Logout cancelled login');
		} else if (wasAuthenticated && this._transport?.isConnected()) {
			await this._bestEffortDeauth();
		}
		if (operation) operation.accepted = false;
		if (shouldNotify) await this._invokeDisconnected('Logged out', false);
		if (this._lifecycleGeneration !== generation || this._isDetached()) return;

		// The public contract keeps the transport attached after logout. When the
		// connection is already gone (logout cancelled an in-flight login, or ran
		// during a reconnect gap), leaving here would strand the client: the
		// reconnect timer was cleared above and nothing else reschedules it.
		if (hadSession && !this._transport?.isConnected()) {
			try {
				await this._attachAnonymous(endpoint, generation);
			} catch (error) {
				this.debugMessage(`Re-attach after logout failed: ${error}`);
				if (this._lifecycleGeneration === generation && !this._isDetached() && this._persist) {
					this._scheduleReconnect(generation);
				}
			}
		}
	}

	private async _bestEffortDeauth(): Promise<void> {
		try {
			// Bounded even when no requestTimeout is configured: a server that
			// never answers deauth must not block logout()/disconnect() — logout
			// still has to reach its reattach-after-logout step.
			await this.request({ type: 'request', command: 'deauth', seq: 0, arguments: {} }, 5_000);
		} catch {
			// Best-effort: a lost transport is already handled by onDisconnected.
		}
	}

	/**
	 * True when the auth handshake has succeeded on the current connection.
	 */
	isAuthenticated(): boolean {
		return this._authenticated;
	}

	// ============================================================================
	// COMPAT API — connect() / disconnect()
	// ============================================================================

	/**
	 * Check if the client is currently connected to the RocketRide server.
	 * Equivalent to ``isAttached()`` — kept for backward compatibility.
	 */
	isConnected(): boolean {
		return this.isAttached();
	}

	/**
	 * Connect to the RocketRide server and authenticate in a single call.
	 *
	 * Backward-compatible wrapper around ``attach()`` + ``login()``.
	 * Sends the credential as the first DAP message and returns the full
	 * ConnectResult (user identity + organizations + teams) on success.
	 *
	 * @param credential - API key / Zitadel access_token / rr_ user token / PKCE code object.
	 * @param options - Optional overrides: uri and/or timeout.
	 * @throws AuthenticationException when the server rejects authentication. Credential
	 * resolution checks the argument, then stored client state (initialized by `config.auth` and
	 * updated after authentication), then the configured environment.
	 */
	async connect(credential?: string | PkceCredential, options?: { uri?: string; timeout?: number }): Promise<ConnectResult> {
		return this._startForegroundLogin(credential, options);
	}

	/**
	 * Get the ConnectResult from the last successful connect().
	 * Returns undefined if not connected or not yet authenticated.
	 */
	getAccountInfo(): ConnectResult | undefined {
		return this._connectResult;
	}

	/**
	 * Returns the ID of the user's organization.
	 */
	getOrgId(): string | undefined {
		return this._connectResult?.organization?.id;
	}

	/**
	 * Disconnect from the RocketRide server and stop automatic reconnection.
	 * Backward-compatible wrapper around ``logout()`` + ``detach()``.
	 */
	async disconnect(): Promise<void> {
		await this._detach(true);
	}

	/**
	 * Update the environment variables the client reads for its own connection.
	 *
	 * Replaces the client's env dictionary (seeded from `config.env` or, in
	 * Node, from `process.env`) with a copy of the given map. From this call
	 * on, the map's `ROCKETRIDE_APIKEY` (when set and not blank) is the
	 * credential the next `login()` sends when it is given none, ahead of the
	 * constructor `auth`. Nothing from it is sent to a run. Mirrors the Python
	 * SDK's `set_env`.
	 *
	 * @param env - The new environment map; copied, so later caller-side
	 *   mutations have no effect.
	 */
	setEnv(env: Record<string, string>): void {
		this._env = { ...env };
		const key = this._env['ROCKETRIDE_APIKEY'];
		this._setEnvKey = typeof key === 'string' && key.trim() !== '' ? key : undefined;
	}

	// ============================================================================
	// PING METHODS
	// ============================================================================

	/**
	 * Test connectivity to the RocketRide server.
	 *
	 * Sends a lightweight ping request to the server to verify it's responding
	 * and reachable. This is useful for connectivity testing, health checks,
	 * and measuring response times.
	 */
	async ping(token?: string): Promise<void> {
		try {
			await this.call('rrext_ping', undefined, { token });
		} catch (err) {
			if (err instanceof ConnectionException) throw err;
			throw new Error(`Ping failed: ${err instanceof Error ? err.message : err}`);
		}
	}

	// ============================================================================
	// EXECUTION METHODS
	// ============================================================================

	/** A pipeline wrapped as `{ pipeline: { ... } }` (a `.pipe` file's shape) is unwrapped, as in the Python client. A null is passed through. */
	private static _unwrapPipeline(spec: PipelineConfig): PipelineConfig {
		return (spec as { pipeline?: PipelineConfig } | null)?.pipeline ?? spec;
	}

	/**
	 * Read a `.pipe` / JSON pipeline file (Node.js only) and unwrap it.
	 *
	 * A file that does not exist rejects with Node's own error (`code: 'ENOENT'`, `path`), its message
	 * replaced by the Python client's. Any other read error is thrown unchanged.
	 *
	 * The file's numbers take the policy every other `.pipe` reader applies (`refuseUnsafeIntegers`,
	 * and the Python client's `_json_numbers`): a literal that overflows to `Infinity` (sent on as
	 * `null`), a nonzero one that underflows to `0`, or an integer past 2^53 - 1 is refused rather
	 * than run as a pipeline other than the file's.
	 *
	 * @param filepath - Path of the pipeline file.
	 * @returns The parsed pipeline, unwrapped from `{ pipeline: { ... } }` when wrapped.
	 * @throws Node's read error (with the Python message for ENOENT), a `SyntaxError` for text that is
	 *   not JSON, or an `Error` naming the file and the first number it cannot read as written.
	 */
	private async _readPipelineFile(filepath: string): Promise<PipelineConfig> {
		// Load the file without static fs imports (browser-safe bundle)
		const fsPromises = await this._loadNodeFsPromises();
		const raw = await fsPromises.readFile(filepath).catch((err: { code?: string; message: string }) => {
			if (err?.code === 'ENOENT') err.message = `Pipeline file not found: '${filepath}'. Please provide a valid file path or use inline pipeline configuration.`;
			throw err;
		});
		const fileContent = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(raw);

		// Parse first, so a file that is not JSON keeps the parser's own error
		const parsed = JSON.parse(fileContent);

		// The digits are gone once parsed, so the numbers are judged from the text; the refusal names
		// the file the way the Python client's reader does
		try {
			refuseUnsafeIntegers(fileContent, 'the file');
		} catch (err) {
			throw new Error(`Invalid pipeline file '${filepath}': ${err instanceof Error ? err.message : err}`);
		}
		return RocketRideClient._unwrapPipeline(parsed);
	}

	/**
	 * Load Node.js fs/promises at runtime without static imports.
	 * This keeps browser bundles free of Node built-ins while preserving Node features.
	 */
	private async _loadNodeFsPromises(): Promise<NodeFsPromises> {
		if (typeof window !== 'undefined') {
			throw new Error('Node.js filesystem APIs are not available in browser environment.');
		}

		try {
			const req = (0, eval)('require') as undefined | ((moduleName: string) => any);
			if (typeof req === 'function') {
				const fsPromises = req('fs/promises');
				if (fsPromises) {
					return fsPromises as NodeFsPromises;
				}
			}
		} catch {
			// Fall through to runtime dynamic import
		}

		// Use Function to avoid bundlers statically resolving Node built-ins.
		const dynamicImport = new Function('specifier', 'return import(specifier);') as (specifier: string) => Promise<any>;
		const fsPromises = await dynamicImport('fs/promises');
		return fsPromises as NodeFsPromises;
	}

	// ============================================================================
	// VALIDATION METHODS
	// ============================================================================

	/**
	 * Validate a pipeline configuration.
	 *
	 * Sends the pipeline to the server, which checks required fields and
	 * component references, then checks the pipeline against the services
	 * it names: each provider is a service on the engine, each control
	 * entry sits on the node being called, and each input's lane is one
	 * its upstream node produces and its node takes. A node with no lanes,
	 * such as a tool, is not checked for the lanes it takes, and a `"*"`
	 * in a node's lanes matches any lane.
	 *
	 * Source resolution follows the same logic as {@link use}:
	 * 1. Explicit `source` option (if provided)
	 * 2. `source` field inside the pipeline config
	 * 3. Implied source: the single component whose config.mode is 'Source'
	 *
	 * An app's own pipe validates by reference too (`app` in place of
	 * `pipeline`, as on {@link use}): the server loads it from the app's
	 * version exactly as a run does, and checks its connections.
	 * A by-reference validate answers its diagnostics only (no `pipeline` or
	 * `component`): the pipe is the publisher's, not the caller's;
	 * its text is the app's own file (`pipe`), read from the app's source.
	 *
	 * Each node that needs a connection now is looked up as a start would:
	 * the name its config gives (`"connection": "<name>"`), found as the
	 * caller's own, else their home team's, else the organization's. The
	 * answer's `credentials` says, per node, whether it can run on that
	 * connection and, if not, why. Validation writes nothing.
	 *
	 * @param options.pipeline - Pipeline configuration to validate (XOR with app)
	 * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` (on the shell, in an app loaded from a deployed version, `{ pipe }`; a dev preview passes `version` itself)
	 * @param options.source - Optional override for the source component ID
	 * @param options.appId - The app a `pipeline` is labelled for, `developerId.slug`, exactly as on {@link use}; never beside `app`
	 * @returns Promise resolving to validation result with errors, warnings,
	 *          and resolved component; `credentials` (when any node needs one) says, per node,
	 *          whether the connection it names serves it for the caller, and if not why (`CredentialBinding`)
	 * @throws Error when not exactly one of pipeline or app is given, `app` lacks `appId` or `version`, or `app` comes with `appId`
	 * @throws Error naming the path of a `NaN` or `Infinity` in `pipeline`, before anything is sent
	 *         (JSON would carry it as `null`)
	 * @throws CommandException if the server refuses the command (`code` says why, when it sends one);
	 *         a pipeline that fails validation resolves, with its problems in `errors`
	 *
	 * @example
	 * ```typescript
	 * const result = await client.validate({
	 *   pipeline: { components: [...], project_id: '123' },
	 *   source: 'webhook_1'
	 * });
	 * if (result.errors.length) {
	 *   console.log('Validation errors:', result.errors);
	 * }
	 * ```
	 *
	 * `errors` and `warnings` are ALWAYS arrays — a clean pipeline returns
	 * them empty, never absent.
	 */
	async validate(options: { pipeline?: PipelineConfig | Record<string, unknown>; app?: AppPipeRef; source?: string; appId?: string }): Promise<ValidationResult> {
		const { pipeline, app, source, appId } = options;
		if ((pipeline === undefined) === (app === undefined)) {
			throw new Error('Pass exactly one of pipeline or app');
		}
		if (app !== undefined) refuseBesideApp({ appId });
		// A non-finite setting would be validated as null: refused, by where it is, before the call
		if (pipeline !== undefined) refuseNonFinite(pipeline, 'the pipeline');
		const args: Record<string, unknown> = app !== undefined ? { app: appArgument(app) } : { pipeline };
		if (source !== undefined) {
			args.source = source;
		}
		if (appId !== undefined) {
			args.appId = appId;
		}
		try {
			const result = await this.call<ValidationResult>('rrext_validate', args);
			// The server omits the keys entirely when a pipeline is clean —
			// normalize so `.errors`/`.warnings` are ALWAYS arrays and callers
			// never need null guards on a passing validation.
			return { ...result, errors: result?.errors ?? [], warnings: result?.warnings ?? [] };
		} catch (err) {
			if (err instanceof ConnectionException) throw err;
			const message = `Pipeline validation failed: ${err instanceof Error ? err.message : err}`;
			// Keep the server's code with the message
			if (err instanceof CommandException) throw new CommandException({ ...err.dapResult, message });
			throw new Error(message);
		}
	}

	// ============================================================================
	// PIPELINE EXECUTION METHODS
	// ============================================================================

	/**
	 * Start an RocketRide pipeline for processing data.
	 *
	 * This method loads a pipeline configuration and sends it to the server. No
	 * environment values go with it: nothing fills a `${...}` in a pipeline,
	 * which is text like any other in its setting.
	 *
	 * When loading from a file via `filepath`, the client automatically unwraps `.pipe` files
	 * that use the `{ "pipeline": { ... } }` wrapper format. If the file contains a top-level
	 * `pipeline` key, the inner object is extracted; otherwise the file content is used as-is.
	 *
	 * When passing a `pipeline` object directly, provide a flat `PipelineConfig` with
	 * `components`, `source`, and `project_id` at the top level — do NOT wrap it in
	 * `{ pipeline: { ... } }`. `project_id` is REQUIRED: a spec without one is
	 * refused with `invalid_argument` naming the field.
	 *
	 * A pipeline you send runs as your own run, on `@me`. The server answers the
	 * call with what already serves that pipe for you:
	 * - Nothing serves it: a new run of yours starts (`converged: 'started'`,
	 *   `reused: false`).
	 * - Your run of the pipe runs the same pipeline: it answers as it is, and
	 *   the same `token` comes back.
	 * - Your run of the pipe runs another pipeline: it is restarted in place with
	 *   the one you sent, with this call's `ttl` and `pipelineTraceLevel`. It
	 *   keeps its `token` and your monitors; requests already open finish on
	 *   what they opened on. A run you reached by name from a published pipe
	 *   becomes your own run of the pipeline you sent.
	 * In the last two cases the reply has `converged: 'none'` and `reused: true`.
	 * Only your own run is ever changed by what you send: other people's runs of
	 * the same pipe are never touched.
	 *
	 * "The same pipeline" compares the resolved configuration, the roots, the
	 * parameters, the pipeline's shape and the version of every node. The name,
	 * description, layout, notes, `ttl` and `pipelineTraceLevel` are not
	 * compared.
	 *
	 * Runs of the same pipeline shape and node versions share one engine,
	 * whoever started them. A shared engine runs on standard settings: the
	 * `threads` and `args` you pass are not applied, and the reply lists them in
	 * `ignored`. The builder's Play runs on an engine of its own, where they
	 * apply. While your Play run of a pipe is live, it answers your other calls
	 * for that pipe as it is, except a call by name that names a version, with
	 * `pipeline` in `ignored` when the pipeline differs. A pipeline whose source drives itself (a scan or a listener)
	 * keeps an engine of its own, paid by its owner.
	 *
	 * Every start and restart checks your organization's credit, and is refused
	 * with `OUT_OF_CREDITS` when it has none left. A call that would start a
	 * new run is refused with `TASK_ENGINE_UNAVAILABLE` when your organization
	 * already has as many active runs as its plan allows; the message names
	 * the limit. An idle run counts until its ttl ends. Open source sets no
	 * such limit.
	 *
	 * An app that runs its own pipeline passes its `appId` (its registry name,
	 * `developerId.slug`). It is attribution only: the server checks its
	 * grammar, runs the spec in the APP's developer namespace (so `address`
	 * reads `<app developerId>.pipelineId.source`, and an organization that
	 * has claimed no developer id can still run a store app's pipeline) and
	 * stamps the usage with the app. You pay for the run exactly as without
	 * it. A control started for an app is that app's alone: the same spec
	 * without `appId`, or with another one, is another control.
	 *
	 * In an app on the shell the id is added for you: the client an app gets
	 * from `useShellConnection()` or `useClient()` stamps the app's registry
	 * name on a spec `use()` or `submit()` that sets no `appId` (a call's own
	 * `appId` wins). A client from `getClient()`, and any client outside the
	 * shell, adds nothing, so pass it yourself there.
	 *
	 * An app runs its OWN pipe by reference with `app` in place of
	 * `pipeline`/`filepath`: `use({ app: { appId, pipe: 'pipelines/summarize.pipe', version } })`.
	 * The server loads the pipe from that version of the app, which must be
	 * one it serves you, and runs it only when it is one of the `.pipe` files
	 * the version shipped, unchanged (see {@link AppPipeRef}). A body-sent run
	 * of the same app never shares its control.
	 *
	 * Each node that takes a connection uses the one its config names
	 * (`"connection": "<name>"`), found as your own, else your home team's,
	 * else the organization's. A node that names none, a name that finds no
	 * connection, and a connection that is disabled or does not allow what the
	 * node asks for refuse the start with `TASK_AUTH_REQUIRED`, every such
	 * node listed in the exception's `missing`. In an app on the shell
	 * loaded from a deployed version, pass only `pipe`: the app's client fills
	 * `appId` and the version the shell loaded. A dev preview has no version
	 * (the server serves only deployed versions and holds no dev state), so
	 * there the app passes `version` itself, a deployed one; a `local.<slug>`
	 * preview has no registry name, so it runs its pipes by body only. No
	 * `token` or `appId` option goes with `app`.
	 *
	 * @param options - Pipeline execution options
	 * @param options.token - Overrides the pipeline-id segment of the task address (the `project_id` of the spec): the run is addressed `developerId.<token>.source`. One segment of letters, digits, `_` and `-`. Not a credential, and NOT the value the result's `token` carries: the developer id and the owner come from the account
	 * @param options.filepath - Path to a `.pipe` or JSON file containing pipeline configuration (Node.js only)
	 * @param options.pipeline - Flat PipelineConfig object (alternative to filepath)
	 * @param options.source - Override pipeline source
	 * @param options.threads - Number of threads for execution. Not applied on a shared engine, where it is listed in `ignored`; the builder's Play runs on an engine of its own, where it applies
	 * @param options.useExisting - Validate and resolve the submitted pipeline, then attach to your run already live for this `(project_id, source)` as it runs, whatever its pipeline (the result's `reused` flag says it happened; `ignored` lists `pipeline` when it runs another one)
	 * @param options.args - Command line arguments to pass to the pipeline. Not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply
	 * @param options.ttl - Time-to-live in seconds for idle pipelines (optional, server default if not provided; use 0 for no timeout)
	 * @param options.pipelineTraceLevel - Trace level: 'none' | 'metadata' | 'summary' | 'full'. When set to anything but 'none', the run emits flow events and records per-object traces ('none' produces neither); read them with a 'flow' monitor subscription or the run-log trace calls. The result has no '_trace' field.
	 * @param options.env - Deprecated and ignored, never sent: a pipeline reads no environment, so a value is typed into the node or comes from an Agent Connection
	 * @param options.appId - The app this pipeline is run for: its registry name `developerId.slug` (in an app on the shell, the client from `useShellConnection()`/`useClient()` adds it when the call sets none; through `getClient()` pass `useWorkspace().activeAppId` when it is a registry name, and nothing for a `local.<slug>` preview or a first-party app's bare id). Omit it outside an app
	 * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` in place of `pipeline`/`filepath` (on the shell, in an app loaded from a deployed version, `{ pipe }`: the app's client fills the rest; a dev preview passes `version` itself)
	 * @param options.sentFrom - The app whose code sent this run, `developerId.slug`. The shell sets it on every run an app's client sends, whatever the call passes; the server keeps it on the run, and a run sent from an app published outside your organization asks for consent before it uses your connections. The mark is a convention, not a boundary: an app's code runs in the shell's own page and can send a run without it, which is then yours, so it labels the runs of honest apps and cannot stop a hostile one. Leave it unset outside the shell
	 *
	 * @returns Promise resolving to an object whose `token` is the CONTROL ID: an opaque transient handle, valid for the life of the control, that `send()`, `pipe()`, `terminate()`, `getTaskStatus()` and the monitor verbs take. Never persist it: it dies with the control (a terminate, its idle ttl); a restart keeps the control and its id. The task address `developerId.pipelineId[.source]` rides beside it as `address`, and `appId` when the run was started for an app. `reused` and `converged` say whether a run of yours answered (`true`, `'none'`) or this call started one (`false`, `'started'`); `ignored` lists what of the call was not applied; `credentials` names the connection each node uses (`{ id, name, level }` by node id)
	 * @throws Error if not exactly one of pipeline, filepath or app is provided, if `app` lacks `appId` or `version`, or if `token` or `appId` rides beside `app`
	 * @throws CommandException with code `TASK_AUTH_REQUIRED` when a node cannot run on the connection it names, each such node in `missing`
	 * @throws Error naming the path of a `NaN` or `Infinity` in the pipeline, before anything is sent (JSON would carry it as `null`)
	 * @throws CommandException with code `TASK_INVALID_ARGUMENT` when `appId` or `sentFrom` is not `developerId.slug`
	 *
	 * @example
	 * ```typescript
	 * // Using a .pipe file (wrapper is automatically unwrapped)
	 * const result = await client.use({ filepath: './chat.pipe' });
	 *
	 * // Using a flat pipeline config object
	 * const result = await client.use({
	 *   pipeline: { components: [...], source: 'chat_1', project_id: '...' }
	 * });
	 *
	 * // Reuse an existing pipeline
	 * const result = await client.use({ filepath: './chat.pipe', useExisting: true });
	 * ```
	 */
	async use(
		options: {
			token?: string;
			filepath?: string;
			pipeline?: PipelineConfig;
			source?: string;
			threads?: number;
			useExisting?: boolean;
			args?: string[];
			ttl?: number;
			/** Pipeline trace level. When set to anything but 'none', the run emits flow events and records per-object traces ('none' produces neither); read them with a 'flow' monitor subscription or the run-log trace calls. The result has no '_trace' field. */
			pipelineTraceLevel?: PipelineTraceLevel;
			/** Optional display name for the task (e.g. shown in dashboard). */
			name?: string;
			/** @deprecated Ignored and never sent: a pipeline reads no environment, so a value is typed into the node or comes from an Agent Connection. Passing one warns on the console and is named in the result's `ignored`. */
			env?: Record<string, string>;
			/** The app this pipeline is run for (`developerId.slug`), attribution only: the server runs the spec in the app's namespace and stamps the usage with it; you pay as without it. */
			appId?: string;
			/** An app's own pipe, by reference, in place of `pipeline`/`filepath`: the server loads it from a version of the app it serves you. */
			app?: AppPipeRef;
			/** The app whose code sent this run (`developerId.slug`): set by the shell for an app's client; leave it unset outside the shell. */
			sentFrom?: string;
		} = {}
	): Promise<Record<string, unknown> & { token: string; credentials?: Record<string, NodeConnection> }> {
		const { token, filepath, pipeline, source, threads, useExisting, args, ttl, pipelineTraceLevel, name, env, appId, app, sentFrom } = options;
		const envIgnored = Object.keys(env ?? {}).length > 0;

		// An untyped caller's team would be dropped and the run started on their own rung
		refuseTeamOption((options as Record<string, unknown>).team, TEAM_OPTION_RETIRED_START);

		// Validate required parameters
		if (app !== undefined) {
			if (pipeline !== undefined || filepath !== undefined) {
				throw new Error('Pass exactly one of pipeline, filepath or app');
			}
			refuseBesideApp({ token, appId });
		} else if (pipeline !== undefined && filepath !== undefined) {
			// Both given: one of them would be run and the other ignored without a word
			throw new Error('Pass exactly one of pipeline, filepath or app');
		} else if (!pipeline && !filepath) {
			throw new Error('Pipeline configuration or file path is required and must be specified');
		}

		// On stderr, so it never mixes with what a program prints; no name or value of env is shown
		if (envIgnored) {
			console.warn('use({ env }) is ignored: a pipeline reads no environment. Type the value into the node, or use an Agent Connection.');
		}

		let pipelineConfig: PipelineConfig | undefined;

		// Load pipeline configuration from file if needed
		if (app !== undefined) {
			pipelineConfig = undefined;
		} else if (!pipeline && filepath) {
			// Check if we're in Node.js environment
			if (typeof window !== 'undefined') {
				throw new Error('File loading not available in browser environment. Please provide pipeline object directly.');
			}

			pipelineConfig = await this._readPipelineFile(filepath);
		} else {
			pipelineConfig = RocketRideClient._unwrapPipeline(pipeline!);
		}

		// Build execution request with all parameters: the pipeline (a deep
		// copy, its source overridden when one is passed), or the app pipe the
		// server loads, whose source override rides as an argument
		const arguments_: Record<string, unknown> = { args: args || [] };
		if (pipelineConfig !== undefined) {
			// Before the copy, which writes a non-finite setting as null: refused, by where it is
			refuseNonFinite(pipelineConfig, 'the pipeline');
			const processedConfig = JSON.parse(JSON.stringify(pipelineConfig));
			if (source !== undefined) {
				processedConfig.source = source;
			}
			arguments_.pipeline = processedConfig;
		} else {
			arguments_.app = appArgument(app!);
			if (source !== undefined) {
				arguments_.source = source;
			}
		}

		// Add TTL if provided (server uses its default if not specified)
		if (ttl !== undefined) {
			arguments_.ttl = ttl;
		}

		// Add optional parameters if specified
		if (token !== undefined) {
			arguments_.token = token;
		}
		if (threads !== undefined) {
			arguments_.threads = threads;
		}
		if (useExisting !== undefined) {
			arguments_.useExisting = useExisting;
		}
		if (pipelineTraceLevel !== undefined) {
			arguments_.pipelineTraceLevel = pipelineTraceLevel;
		}
		// The app the spec is run for: the server stamps the run with it
		if (appId !== undefined) {
			arguments_.appId = appId;
		}
		// The app whose code sent the run: the server keeps it on the run
		if (sentFrom !== undefined) {
			arguments_.sentFrom = sentFrom;
		}
		// Derive display name from filepath if not explicitly provided
		const nameSource = filepath ?? app?.pipe;
		const effectiveName = name ?? (nameSource ? nameSource.replace(/^.*[\\/]/, '').replace(/\.pipe(?:\.json)?$/, '') : undefined);
		if (effectiveName !== undefined) {
			arguments_.name = effectiveName;
		}

		// Send execution request to server
		try {
			const body = await this.call('execute', arguments_);

			// Extract and validate response: the token slot carries the control id
			let responseBody = body || {};
			const controlId = responseBody.token as string;

			if (!controlId) {
				throw new Error('Server did not return a control id in successful response');
			}

			this.debugMessage(`Pipeline execution started successfully, control id: ${controlId}`);
			// It is never sent, so the server cannot name it
			if (envIgnored) responseBody = { ...responseBody, ignored: [...((responseBody.ignored as string[] | undefined) ?? []), 'env'] };

			// Type assertion to ensure token is present
			return responseBody as Record<string, unknown> & { token: string; credentials?: Record<string, NodeConnection> };
		} catch (err) {
			const errorMsg = err instanceof Error ? err.message : String(err);
			this.debugMessage(`Pipeline execution failed: ${errorMsg}`);
			throw err;
		}
	}

	/**
	 * Run ONE request through a named or inline pipeline: `use()` plus one `send()`.
	 *
	 * Exactly one of `name`, `pipeline` or `filepath`. A `name` is the address
	 * `[<root>/]developerId.pipelineId[.source]`. A name call is resolved rung
	 * by rung: `@me`, the teams in your team order, `@org`, then `@public`. On
	 * each rung your run there (on `@me`, one you sent included) answers as it
	 * is, else that rung's publication starts one, before any later rung is
	 * looked at. A name with a `:<version>` (`acme.docBrain:2`) is always
	 * answered by a run of that published version, never by a run you sent or
	 * your Play run, which are left as they are and keep answering your calls
	 * that name no version. Different versions can be live at once, each on a
	 * run of its own. A rooted name walks only the rung its root
	 * names and never falls through: `@me/`, `@public/`, `@<team>/` or
	 * `=team/<tid>/` (one of your teams).
	 *
	 * A `pipeline`/`filepath` runs as your own run, on `@me`, by the same rules
	 * as `use()`: nothing serves the pipe for you, and a new run starts
	 * (`converged: 'started'`); your run of it runs the same pipeline, and it
	 * answers as it is; it runs another pipeline, and it is restarted in place
	 * with the one you sent, keeping its `token`, except your Play run, which
	 * answers as it runs (both `converged: 'none'`). A
	 * run you reached by name from a published pipe becomes your own run of the
	 * pipeline you sent. Only your own run is ever changed by what you send.
	 * `project_id` is REQUIRED on a spec call (`invalid_argument` naming the
	 * field).
	 *
	 * The pipeline stays up after the call and expires on its idle ttl.
	 * `ttl` and `appId` apply to spec calls only; a name call ignores them and
	 * lists them in `ignored`. Runs of the same pipeline shape and node versions
	 * share one engine on standard settings: on a shared engine `threads` and
	 * `args` are not applied and are listed in `ignored`. The builder's Play
	 * runs on an engine of its own, where they apply.
	 * Credit and your organization's limit on active runs are checked as on
	 * `use()`. `appId` names the app a spec is
	 * run for, exactly as on `use()`: attribution only, the server runs the
	 * spec in the app's namespace and stamps the usage with it; a named
	 * pipeline's usage is attributed to its own publication, whoever calls it.
	 * In an app on the shell, the app's client adds the app's `appId` to a
	 * spec call that sets none, as on `use()`. An `app` (an app's own pipe,
	 * by reference, as on `use()`) is a spec call the server loads from the
	 * app's version: on the shell, in an app loaded from a deployed version,
	 * pass `{ pipe }` and the app's client fills `appId` and `version`; a dev
	 * preview has no version, so there the app passes `version` itself (as on
	 * `use()`).
	 * Data up to `SUBMIT_INLINE_MAX` bytes
	 * travels inline in the one request; larger data streams through a pipe on
	 * the control the server answered with. A call with `onSSE` goes inline
	 * to a server that names one-frame requests among its login answer's
	 * `serverFeatures` (it stamps the request's events with the request's
	 * number); to any other it streams.
	 *
	 * A `token` (the control id of a pipeline already running, or an address the open resolves,
	 * as `send()` and `chat()` take it) sends the data to that pipeline exactly as `send()` does:
	 * in one request to a server that names one-frame requests among its features and when it fits
	 * in `SUBMIT_INLINE_MAX`, else through a pipe. Nothing is resolved or started, so the result is
	 * the close body alone, with no stamps, and `data` is required; `source`, `threads`, `args`,
	 * `ttl`, `appId` and `sentFrom` do not apply and are refused.
	 *
	 * A `signal` cancels the request when it aborts, on every form (token, name, pipeline,
	 * filepath, app) and whichever way the data went: the one request (`rrext_submit`, or a
	 * token's `process`) is cancelled by its number (one cancel frame, never resent), whether the
	 * server is still resolving or starting the pipeline or already running it; a pipe by its own
	 * `cancel()`. The call then waits for that cancel's answer, not the request's: landed, or not
	 * answered within the client's `requestTimeout` (30 s without one; the error then says the
	 * server did not confirm the cancel), it rejects with PipeException code
	 * `TASK_CANCELLED` at once and the request's own answer is dropped; refused, because the
	 * request had gone too far to stop, the request's answer is what it returns. A pipeline the
	 * call started stays, as it does when a call fails: it
	 * expires on its own idle ttl. A signal that has already aborted sends nothing and the call
	 * rejects with the same PipeException.
	 *
	 * @param options.token - The control id of a running pipeline, or its address (XOR with name/pipeline/filepath/app)
	 * @param options.name - The pipeline's address (XOR with pipeline/filepath)
	 * @param options.pipeline - An inline flat PipelineConfig (XOR; `project_id` required)
	 * @param options.filepath - A `.pipe`/JSON file, loaded here (Node only, XOR)
	 * @param options.source - The entry component; overrides the address's third segment
	 * @param options.params - Per-call parameter values by public name
	 * @param options.data - The payload (a string is sent as UTF-8)
	 * @param options.objinfo - Object metadata for the payload
	 * @param options.mimetype - The payload's MIME type. Omitted, a string payload is sent as
	 *                 `text/plain` and binary as `application/octet-stream`, whether the payload
	 *                 travels inline or through a pipe
	 * @param options.onSSE - Callback for the request's SSE events
	 * @param options.threads - Engine threads (not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply)
	 * @param options.args - Engine arguments (not applied on a shared engine, where they are listed in `ignored`; the builder's Play runs on an engine of its own, where they apply)
	 * @param options.ttl - Idle ttl in seconds (spec calls only)
	 * @param options.pipelineTraceLevel - Trace level for this pipeline's requests
	 * @param options.appId - The app the spec is run for, `developerId.slug` (spec calls only)
	 * @param options.app - An app's own pipe, by reference: `{ appId, pipe, version }` (XOR; on the shell, in an app loaded from a deployed version, `{ pipe }`; a dev preview passes `version` itself)
	 * @param options.sentFrom - The app whose code sent this run, `developerId.slug` (spec and `app` calls only), exactly as on {@link use}: set by the shell for an app's client; leave it unset outside the shell
	 * @param options.signal - Cancels the request when it aborts
	 * @returns The pipe close body plus `token` (the control id: opaque, transient, valid for the life of the control; never persist it), `address`, `resolved`, `team`, `version`, `engineKey`, `converged`, `ignored` and, for a spec run started for an app, `appId`. By `token`: the close body alone, as `send()` returns it
	 * @throws PipeException code `TASK_CANCELLED` when `signal` aborted before the call or cancelled the request
	 * @throws Error when not exactly one of name/pipeline/filepath/app/token is given, when `app` lacks `appId` or `version` or comes with `appId`, when a `token` comes without `data` or with an option that does not apply to it, when the retired `team` option is passed, when the pipeline holds a `NaN` or `Infinity` (named by its path, before anything is sent), when the server refuses, or when the server does not support `submit`
	 * @example
	 * ```typescript
	 * const result = await client.submit({ name: 'acme.docBrain', data: 'What is in this file?' });
	 * console.log(result.resolved, result.answers);
	 *
	 * // The same request to the run that answered, by its token
	 * const again = await client.submit({ token: result.token, data: 'And this one?' });
	 * ```
	 */
	submit(options: SubmitOptions & { token: string }): Promise<PIPELINE_RESULT | undefined>;
	submit(options?: SubmitOptions & { token?: undefined }): Promise<SUBMIT_RESULT>;
	// A value typed as SubmitOptions, whose token may or may not be set: either result
	submit(options?: SubmitOptions): Promise<SUBMIT_RESULT | PIPELINE_RESULT | undefined>;
	async submit(options: SubmitOptions = {}): Promise<SUBMIT_RESULT | PIPELINE_RESULT | undefined> {
		// Step 0: the retired team option, from an untyped caller, is refused before any request
		refuseTeamOption((options as Record<string, unknown>).team);
		const { token, name, pipeline, filepath, source, params, objinfo, mimetype, onSSE, threads, args, ttl, pipelineTraceLevel, appId, app, sentFrom, signal } = options;

		// Step 1: exactly one of name / pipeline / filepath / app / token
		if ([name, pipeline, filepath, app, token].filter((value) => value !== undefined).length !== 1) {
			throw new Error('Pass exactly one of name, pipeline, filepath or app (or the token of a running pipeline)');
		}
		if (app !== undefined) {
			refuseBesideApp({ appId });
		}
		if (token !== undefined) {
			refuseBesideToken({ source, threads, args, ttl, appId, sentFrom });
		}
		// A signal that has already aborted: nothing is read, resolved or sent
		if (signal?.aborted) {
			throw cancelledException();
		}
		// Whether the payload is text is read HERE, beside the payload itself, because everything
		// below may be reached through an await: a `filepath` call reads the file, and a caller that
		// reuses its options object can replace `options.data` while that read is in flight. Reading
		// it again later would send the payload captured on this line and label it from whatever
		// replaced it -- bytes sent as `text/plain`. The Python client reads its own flag in the same
		// place, and is safe twice over, since its payload is a parameter rather than a caller's object
		const payload = options.data;
		const sentText = typeof payload === 'string';
		const data = typeof payload === 'string' ? new TextEncoder().encode(payload) : payload;

		// Step 1b: a token names a pipeline already running, so nothing is resolved: the data goes
		// to it as send() sends it, in one request to a server that names the one-frame request
		// among its features and when it fits, else through a pipe of its own. The type follows the
		// rule below: a string with none is text
		if (token !== undefined) {
			if (data === undefined) {
				throw new Error('submit() with a token needs data: the pipeline is already running, so there is nothing to start');
			}
			const tokenType = mimetype ?? (sentText ? 'text/plain' : undefined);
			if (data.length <= SUBMIT_INLINE_MAX && this._oneFrame) {
				return await this._process(token, this._objinfoWithSize(objinfo ?? {}, data.length), tokenType, data, params, onSSE, pipelineTraceLevel, signal);
			}
			return await this._sendThroughPipe(token, data, objinfo ?? {}, tokenType, onSSE, undefined, params, pipelineTraceLevel, signal);
		}

		// Step 2: the request arguments
		const arguments_: Record<string, unknown> = {};
		if (name !== undefined) {
			arguments_.name = name;
		} else if (app !== undefined) {
			arguments_.app = appArgument(app);
		} else {
			let spec: PipelineConfig;
			if (filepath !== undefined) {
				if (typeof window !== 'undefined') {
					throw new Error('File loading not available in browser environment. Please provide pipeline object directly.');
				}
				spec = await this._readPipelineFile(filepath);
			} else {
				spec = RocketRideClient._unwrapPipeline(pipeline!);
			}
			// Before the copy, which writes a non-finite setting as null: refused, by where it is
			refuseNonFinite(spec, 'the pipeline');
			arguments_.pipeline = JSON.parse(JSON.stringify(spec));
		}
		// A string payload with no type is text on EVERY path. `send()` applies that rule in the
		// branch that encodes a string, which covers the streaming path below; the inline path never
		// reached it -- an undefined `mimetype` is dropped from the arguments and the server fills
		// `application/octet-stream`, so the same call meant text or binary depending on whether the
		// payload happened to fit inline. Binary keeps the server's default, because there nothing
		// can be detected without reading the payload, and an explicit `mimetype` still wins.
		// From the flag captured with the payload, never from `options.data` again (see above) and
		// never from `data`, which is already encoded and so never a string
		const sentType = mimetype ?? (sentText ? 'text/plain' : undefined);
		const optional: Record<string, unknown> = { source, params, objinfo, mimetype: sentType, threads, args, ttl, pipelineTraceLevel, appId, sentFrom };
		for (const [key, value] of Object.entries(optional)) {
			if (value !== undefined) arguments_[key] = value;
		}

		// Step 3: inline in one request, unless the SDK must stream. A call
		// with an SSE callback goes inline only to a server that stamps a
		// one-frame request's events with the request's number (it names the
		// feature in its login answer); to any other it streams, as it always did
		const sseInline = onSSE === undefined || this._oneFrame;
		const inline = data !== undefined && sseInline && data.length <= SUBMIT_INLINE_MAX;
		if (inline) {
			arguments_.data = data;
		}
		// submit() adds no deadline of its own and neither does the server:
		// the request runs until the pipeline answers or fails (a client-level
		// requestTimeout still applies, as the caller's own bound). A `signal`
		// is how a caller stops it: one cancel frame naming this request's
		// number, whatever the server is doing with it (resolving, starting the
		// pipeline, running it); that cancel's answer decides the result.
		// A refusal keeps the server's code (SUBSCRIPTION_REQUIRED,
		// OUT_OF_CREDITS, TASK_*) on a PipeException
		// Aborted while a filepath was read: nothing is sent
		if (signal?.aborted) {
			throw cancelledException();
		}
		const submitRequest = this.buildRequest('rrext_submit', { arguments: arguments_ });
		this._onTrace?.(TraceType.Request, redactProtocolMessage(submitRequest));
		// The inline request's SSE events reach onSSE by the request's own number
		const submitResponse = await this._requestCancellable(submitRequest, undefined, inline ? onSSE : undefined, signal);
		if (submitResponse.success === false) {
			this._onTrace?.(TraceType.Error, redactProtocolMessage(submitResponse));
			const message = String(submitResponse.message ?? '');
			if (message.startsWith('Unsupported command: rrext_submit')) {
				throw new Error('This server does not support submit(); upgrade the server');
			}
			throw new PipeException({ ...submitResponse, message: message || 'rrext_submit failed' });
		}
		this._onTrace?.(TraceType.Success, redactProtocolMessage(submitResponse));
		const stamps = (submitResponse.body ?? submitResponse) as SUBMIT_RESULT;
		if (inline || data === undefined) {
			return stamps;
		}

		// Step 4: stream on the control the server answered with: its id rides
		// the token slot, so the data path lands on that control without a
		// second resolution. The call's trace level rides the pipe's open, as
		// it rode the inline request: a named control's own level is the
		// publication's, so the open is where the caller's level binds
		// The signal cancels the pipe from here, as on a token call (aborted since the answer: nothing is opened)
		const result = await this._sendThroughPipe(stamps.token, data, objinfo ?? {}, sentType, onSSE, undefined, params, pipelineTraceLevel, signal);
		return { ...(result ?? {}), ...stamps };
	}

	/**
	 * Terminate a running pipeline.
	 *
	 * @param token - The control id a `use()`/`submit()` result returned. The
	 *                control is removed at once; its id is dead afterwards.
	 * @throws CommandException if the server refuses (`code` says why, such as `TASK_NOT_REGISTERED`)
	 * @throws Error for any other failure (the connection lost, a timeout)
	 */
	async terminate(token: string): Promise<void> {
		try {
			await this.call('terminate', undefined, { token });
		} catch (err) {
			const errorMsg = err instanceof Error ? err.message : String(err);
			this.debugMessage(`Pipeline termination failed: ${errorMsg}`);
			// The server's refusal keeps its class and code, as the Python client raises it
			if (err instanceof DAPException) throw err;
			throw new Error(errorMsg);
		}
	}

	/**
	 * List the caller's active tasks.
	 *
	 * Returns the tasks visible to the authenticated user (running and
	 * recently completed pipeline executions), as reported by the server.
	 * Each row carries the control id (`controlId`) beside its `address`,
	 * plus display fields such as name, state, and timing; the exact field
	 * set is server-defined.
	 *
	 * Mirrors the Python SDK's `get_tasks`.
	 */
	async getTasks(): Promise<Array<Record<string, unknown>>> {
		const body = await this.call<{ tasks?: Array<Record<string, unknown>> }>('rrext_get_tasks');
		return body?.tasks || [];
	}

	/**
	 * Restart a running pipeline with a new configuration.
	 *
	 * The new pipeline goes on the control `token` names IN PLACE, in one
	 * server round-trip: the control and its id stay, so keep sending to the
	 * id you hold and keep your monitors. Nothing is started by the restart:
	 * when the new pipeline needs another engine, the control's next request
	 * starts it (the control reads stopped until then). Requests already
	 * open finish on what they opened on. The IDEs' Restart action is this
	 * call (Play is `use()`).
	 *
	 * No environment values go with a restart: the pipeline carries its own
	 * settings, and the client's environment is read only for its own connection.
	 *
	 * @param options.token - The existing control id. Optional in the type, as it was in SDK 1.x, where the server looked the run up; a restart now needs it, so a call without one throws before anything is sent. Resolve it with `getTaskToken()` first when you hold only project/source.
	 * @param options.projectId - The project identifier.
	 * @param options.source - The source component identifier.
	 * @param options.pipeline - The pipeline configuration to restart with.
	 * @param options.teamId - Address the team's DEPLOY run; omit for your own run of a pipeline you sent.
	 * @param options.sentFrom - The app whose code sends the new pipeline, `developerId.slug`, as on {@link use}: set by the shell for an app's client; leave it unset outside the shell. A run is restarted only from where it was sent from.
	 * @throws Error when `options.token` is missing or empty, or when the pipeline holds a `NaN` or
	 *   `Infinity` (named by its path, before anything is sent: JSON would carry it as `null`).
	 * @throws CommandException with code `TASK_INVALID_ARGUMENT` (`field: 'sentFrom'`) when the run was sent from another app, or from none
	 */
	async restart(options: { token?: string; projectId: string; source: string; pipeline: Record<string, unknown>; teamId?: string; sentFrom?: string }): Promise<void> {
		// Step 1: the type keeps `token` optional so code written for SDK 1.x
		// compiles; the server no longer resolves the run from project/source,
		// so a missing id is refused here with the way to get one
		if (!options.token) {
			throw new Error('restart() needs the control id in options.token: read it with getTaskToken({ projectId, source }) first');
		}

		// A non-finite setting would be restarted with as null: refused, by where it is, before the call
		refuseNonFinite(options.pipeline, 'the pipeline');

		// Step 2: one round-trip; the server puts the pipeline on the same
		// control, so there is nothing to return
		try {
			await this.call('restart', {
				token: options.token,
				projectId: options.projectId,
				source: options.source,
				pipeline: options.pipeline,
				...(options.teamId ? { teamId: options.teamId } : {}),
				...(options.sentFrom !== undefined ? { sentFrom: options.sentFrom } : {}),
			});
		} catch (err) {
			const errorMsg = err instanceof Error ? err.message : String(err);
			this.debugMessage(`Pipeline restart failed: ${errorMsg}`);
			if (err instanceof DAPException) throw err;
			throw new Error(errorMsg);
		}
	}

	/**
	 * Get the current status of a running pipeline.
	 *
	 * By default this call is bounded to 15s so callers/tests don't hang forever if the engine
	 * stops responding mid-request (especially important in CI). Pass `{ timeout: false }` to
	 * restore the previous behavior of using only the client-level request timeout (if any).
	 *
	 * @param token - The control id a `use()`/`submit()` result returned; the body carries `controlId` beside the status fields.
	 * @throws CommandException if the server refuses (`code` says why, such as `TASK_NOT_REGISTERED`)
	 * @throws Error for any other failure (the connection lost, the timeout)
	 */
	async getTaskStatus(token: string, options?: { timeout?: number | false }): Promise<TASK_STATUS> {
		try {
			const callOptions: { token: string; timeout?: number } = { token };
			if (options?.timeout === false) {
				// Intentionally omit per-call timeout override.
			} else {
				callOptions.timeout = options?.timeout ?? 15000;
			}
			return await this.call<TASK_STATUS>('rrext_get_task_status', undefined, callOptions);
		} catch (err) {
			const errorMsg = err instanceof Error ? err.message : String(err);
			this.debugMessage(`Pipeline status retrieval failed: ${errorMsg}`);
			// The server's refusal keeps its class and code, as the Python client raises it
			if (err instanceof DAPException) throw err;
			throw new Error(errorMsg);
		}
	}

	/**
	 * Resolve a running task's control id from its project ID and source component.
	 *
	 * The control id is what terminate, restart, send and the status verbs
	 * take. Use it to find a control another session started (the id a
	 * `use()` or `submit()` returned stays valid across a restart).
	 *
	 * The scope IS the kind: pass teamId to resolve the team's DEPLOYED run.
	 * Omit it and the first run that answers is resolved: your own run of a
	 * pipeline you sent, your own deployment's, your teams' in team order,
	 * your organization's, then yours on the store, so it may be a deployment's.
	 *
	 * THROWS when there is no such run, and when there is one the caller may
	 * not see: the server resolves the run and checks `task.monitor` through
	 * one path, so a missing run and a refused one both come back as an error
	 * rather than as a value. There is no "not found" return to read -- a
	 * successful answer always carries the control id.
	 *
	 * @param options.projectId - The pipeline's own id, or its full name (`developerId.pipelineId`, as a deployment
	 *   row has it); your run of another publisher's store pipeline is found by the full name only.
	 * @param options.source - The source component identifier.
	 * @param options.teamId - Address the team's DEPLOY run: a deployment row's `teamId` passed back unchanged
	 *   (a row of your organization's place or of the store (`@public`) finds the run there; on the store's, only your own run, and a
	 *   schedule's or a run-now's run there only on a local install, where you and the organization have one id), or a team id; omit for
	 *   the first run that answers (above).
	 * @returns The control id.
	 * @throws CommandException - No such run, or one this caller may not monitor.
	 * @throws Error when an untyped caller passes the retired `team`, before anything is sent
	 */
	async getTaskToken(options: { projectId: string; source: string; teamId?: string }): Promise<string> {
		// An untyped caller's team would be dropped and the id of their own run returned
		refuseTeamOption((options as Record<string, unknown>).team, TEAM_OPTION_RETIRED_TOKEN);
		const body = await this.call('rrext_get_token', {
			projectId: options.projectId,
			source: options.source,
			...(options.teamId ? { teamId: options.teamId } : {}),
		});
		// A successful answer always carries it: the server's handler returns the control id in the
		// token slot, and a run it cannot resolve raises instead of answering without one.
		return body.token as string;
	}

	/**
	 * Returns the unresolved pipeline for a running task.
	 *
	 * The pipeline is returned exactly as stored.
	 *
	 * @param token - The control id returned by {@link getTaskToken} or a `use()` result.
	 * A run of another organization's published pipeline is refused: only the
	 * publisher's organization reads a published pipeline's source.
	 *
	 * THROWS when there is no such task, and when there is one the caller may not
	 * see: the server resolves the control and checks `task.monitor` through one
	 * path, so a missing task and a refused one both come back as an error.
	 *
	 * @returns The unresolved pipeline dict, or undefined when the control carries
	 * no pipeline -- which is a control's state, not a lookup failure.
	 */
	async getTaskPipeline(token: string): Promise<Record<string, unknown> | undefined> {
		const body = await this.call('rrext_get_pipeline', undefined, { token });
		return body?.pipeline as Record<string, unknown> | undefined;
	}

	/**
	 * What the publication that answers an address offers a front end: its
	 * callable nodes by address and catalog classType.
	 *
	 * One pure read — no engine is started, no hold is taken, nothing is
	 * billed. The address resolves the way `submit()` resolves a name (your
	 * `@me` publication, your teams in team order, the publisher's `@public`
	 * one; a rooted address such as `@Production/acme.docBrain` reads only that
	 * rung) and the pinned version's spec is projected server-side, so the spec
	 * never leaves the server. Sources sit under their own address
	 * (`acme.docBrain.chat`), every other node under the pipe address
	 * (`acme.docBrain`, the default source). A front end filters with plain
	 * equality on the classType word: `chat`, `dropper`, `database`.
	 * `sources` says what each source is (its kind, entry, title and lanes),
	 * from its service's declaration, by the same address. `permission` is the
	 * most the pipeline can do (`read`, `write` or `destructive`), the most
	 * permissive of its nodes'.
	 *
	 * @param address - `[<root>/]developerId.pipelineId[.source]`; a source segment resolves as it does for
	 *                  `submit()`, and the map covers the whole pipe whichever source is named.
	 * @param retired - The retired options slot (`{ team }`): any value throws; root the address instead
	 *                  (`@<team>/...`, `=team/<tid>/...`).
	 * @returns The answering rung and version, and the interface map.
	 * @throws Error when no published rung serves you (`TASK_NOT_REGISTERED`) or the
	 *         address is outside a scoped key's endpoints, or when `retired` is passed.
	 */
	async interfaces(address: string, retired?: unknown): Promise<PipeInterfaces> {
		if (retired !== undefined) {
			throw new Error(TEAM_OPTION_RETIRED);
		}
		return this.call<PipeInterfaces>('rrext_deploy_pipe', {
			subcommand: 'interfaces',
			address,
		});
	}

	// ============================================================================
	// DATA METHODS
	// ============================================================================

	/** Return objinfo with size set; never 0 (parse filter skips "empty"). */
	private _objinfoWithSize(objinfo: Record<string, unknown>, size: number): Record<string, unknown> {
		return { ...objinfo, size: size || 1 };
	}

	/**
	 * Create a data pipe for streaming operations.
	 *
	 * `token` is the control id, or an address (bare or rooted, `@<team>/...`) the open
	 * resolves the way `submit()` resolves a name, starting a published rung when
	 * nothing is live. `team` is retired: pass `undefined` (any value throws); a
	 * rooted address names the rung. `pipelineTraceLevel` is the trace level of
	 * the pipe's transaction ('none' | 'metadata' | 'summary' | 'full'): it rides
	 * the open and the engine binds the pipe at it; omitted, the control's own
	 * level applies.
	 */
	async pipe(token: string, objinfo: Record<string, unknown> = {}, mimeType?: string, provider?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, pipelineTraceLevel?: PipelineTraceLevel): Promise<DataPipe> {
		return new DataPipe(this, token, objinfo, mimeType, provider, onSSE, team, params, pipelineTraceLevel);
	}

	/**
	 * Send data to a running pipeline.
	 *
	 * `token` is the control id, or an address (bare or rooted) resolved by the open.
	 * `team` is retired: pass `undefined` (any value throws); a rooted address names the rung.
	 * `signal` cancels the request when it aborts, as on `submit()` by token: one cancel frame for
	 * the one request, `cancel()` for a pipe, and the call waits for that cancel's answer, not the
	 * request's (PipeException code `TASK_CANCELLED` when it landed or went unanswered; the
	 * request's own answer when it was refused as too late). A signal that has already aborted
	 * sends nothing and rejects with that PipeException.
	 */
	async send(token: string, data: string | Uint8Array, objinfo: Record<string, unknown> = {}, mimetype?: string, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, team?: string, params?: Record<string, unknown>, signal?: AbortSignal): Promise<PIPELINE_RESULT | undefined> {
		refuseTeamOption(team);
		// Convert string to bytes if needed
		let buffer: Uint8Array;
		if (typeof data === 'string') {
			buffer = new TextEncoder().encode(data);
			// The documented detection, finally done: a string with no mimetype opened the pipe
			// as application/octet-stream -- the pipe's own default, for data nothing has looked
			// at -- so a node that branches on text took the branch for bytes. A string IS text,
			// and this method has just encoded it as UTF-8. Binary keeps octet-stream, because
			// there nothing can be detected without reading the payload.
			mimetype = mimetype ?? 'text/plain';
		} else if (data instanceof Uint8Array) {
			buffer = data;
		} else {
			throw new Error('data must be either a string or Uint8Array');
		}

		// A small payload goes in ONE request: the server opens, writes and
		// closes for it (a streamed pipe is three round trips for the same
		// result). A larger payload, and a server that does not name the
		// request among its features, keep the pipe below
		if (buffer.length <= SUBMIT_INLINE_MAX && this._oneFrame) {
			// The retired option is refused here as the pipe's constructor refuses it
			refuseTeamOption(team);
			return await this._process(token, this._objinfoWithSize(objinfo, buffer.length), mimetype, buffer, params, onSSE, undefined, signal);
		}

		// Any other payload goes through a pipe of its own
		return await this._sendThroughPipe(token, buffer, objinfo, mimetype, onSSE, team, params, undefined, signal);
	}

	/**
	 * Send a whole payload through a temporary pipe: open, write (streamed to a
	 * server that takes it), close.
	 *
	 * @param token - The control id, or an address the open resolves
	 * @param buffer - The payload
	 * @param objinfo - The object info; its size is set from the payload
	 * @param mimetype - The MIME type; undefined is the pipe's own default
	 * @param onSSE - Callback for the pipe's SSE events
	 * @param team - The retired option (any value throws)
	 * @param params - Per-call parameter values by public name
	 * @param pipelineTraceLevel - The trace level the open binds the pipe at; undefined is the control's own
	 * @param signal - Cancels the pipe's request when it aborts: `cancel()` once, while the pipe is open, and that cancel's answer decides. Landed, or not answered within the client's `requestTimeout`, the call rejects at once: the write's or the close's own answer is dropped, and the close that releases the pipe goes on its own. Refused (too late: the close pass has begun), it is logged and the pipe's own answers decide. A signal that aborts during the open (no pipe to name before it answers) writes no data: the cancel goes once the open has answered, and the call rejects once the cancel has answered
	 * @returns The close body
	 * @throws PipeException when the server refuses the open, a write or the close; code `TASK_CANCELLED` when `signal` had already aborted (nothing is sent), aborted during the open (nothing is written) or its cancel landed or went unanswered
	 */
	private async _sendThroughPipe(token: string, buffer: Uint8Array, objinfo: Record<string, unknown>, mimetype: string | undefined, onSSE: ((type: string, data: Record<string, unknown>) => Promise<void>) | undefined, team: string | undefined, params: Record<string, unknown> | undefined, pipelineTraceLevel?: PipelineTraceLevel, signal?: AbortSignal): Promise<PIPELINE_RESULT | undefined> {
		// A signal that has already aborted: nothing is sent
		if (signal?.aborted) {
			throw cancelledException();
		}

		// Create and use a temporary pipe for the data, bound at the caller's trace level
		const pipe = await this.pipe(token, this._objinfoWithSize(objinfo, buffer.length), mimetype, undefined, onSSE, team, params, pipelineTraceLevel);

		// The signal cancels the pipe's request once, and only while the pipe is open: before the open
		// has answered there is no pipe to name, so an abort during the open is acted on once it has.
		// The cancel resolves to how the server answered it
		let cancelling: Promise<CancelOutcome> | undefined;
		const cancelPipe = (): Promise<CancelOutcome> => {
			if (cancelling === undefined) {
				cancelling = pipe.cancel().then(
					(): CancelOutcome => 'landed',
					(error: unknown): CancelOutcome => {
						const message = error instanceof Error ? error.message : String(error);
						if (error instanceof PipeException || !pipe.isOpened) {
							// Refused (too late: the close pass has begun), or the pipe has ended: its own answers decide
							console.log(`Cancel of a data pipe refused: ${message}`);
							return 'refused';
						}
						// No answer (its time ran out, the connection went): the call ends cancelled, unconfirmed
						console.log(`Cancel of a data pipe not answered: ${message}`);
						return 'unanswered';
					}
				);
			}
			return cancelling;
		};

		// The abort, as a promise the write is raced against; the listener ends with the call
		let onAbort = (): void => undefined;
		const aborted = new Promise<'aborted'>((resolve) => {
			onAbort = () => resolve('aborted');
		});
		signal?.addEventListener('abort', onAbort);

		// The payload, then the close that answers for it
		const writeAndClose = async (): Promise<PIPELINE_RESULT | undefined> => {
			// A server that says it takes streamed writes (FEATURE_STREAM in its login answer)
			// gets the payload as a stream of frames; any other, one write of the whole payload
			if (this._streams && buffer.length > STREAM_CHUNK) {
				await pipe.writeStreamed(buffer);
			} else {
				await pipe.write(buffer);
			}
			return pipe.close();
		};

		// Ended cancelled: the call's SSE callbacks go now, not when the close that releases the pipe answers
		const releaseSse = (): void => {
			if (onSSE === undefined) return;
			const { pipeId, traceId } = pipe;
			if (pipeId !== undefined && this._ssePipeCallbacks.get(pipeId) === onSSE) this._ssePipeCallbacks.delete(pipeId);
			if (traceId !== undefined) this._sseTraceCallbacks.delete(traceId);
		};

		let work: Promise<PIPELINE_RESULT | undefined> | undefined;
		// How the cancel was answered, once one has gone
		let outcome: CancelOutcome | undefined;
		try {
			await pipe.open();
			if (signal?.aborted) {
				// Aborted while the open was out: no data goes, and the call ends once the cancel has answered
				outcome = await cancelPipe();
			} else {
				work = writeAndClose();
				// Dropped when the call ends cancelled: its rejection then is not an unhandled one
				work.catch(() => undefined);
				const first = signal === undefined ? 'answered' : await Promise.race([work.then(() => 'answered' as const, () => 'answered' as const), aborted]);
				// Aborted while the write or the close is out: one cancel, and its answer decides. Landed (or
				// not answered), the call ends cancelled; refused, the pipe's own answers do
				if (first === 'aborted') {
					outcome = await cancelPipe();
				}
				if (outcome === undefined || outcome === 'refused') {
					return await work;
				}
			}
		} catch (error) {
			// The open, the write or the close failed. The close that releases the pipe stays under the signal,
			// through the same one cancel: landed or unanswered, the call ends cancelled without that close's
			// answer; refused, the close is waited for and the failure thrown
			if (pipe.isOpened) {
				const cleanup = pipe.close();
				// Its own failure is a cleanup error, ignored: the failure above is the call's
				cleanup.catch(() => undefined);
				const first = signal === undefined ? 'closed' : await Promise.race([cleanup.then(() => 'closed' as const, () => 'closed' as const), aborted]);
				if (first === 'aborted') {
					outcome = await cancelPipe();
					if (outcome !== 'refused') {
						releaseSse();
						throw cancelledException(outcome === 'unanswered');
					}
				}
				await cleanup.catch(() => undefined);
			}
			throw error;
		} finally {
			// On every path: a signal reused by the caller's next call holds nothing of this one
			signal?.removeEventListener('abort', onAbort);
		}

		// Cancelled: the call ends now. Its SSE callback goes now; the write or close still out is no longer
		// waited for (its answer, should it come, is ignored), so the dropped work settles and the close that
		// releases the pipe goes on its own (a close the work had sent already released the pipe, and then
		// this one sends nothing). A cancelled pipe's close finishes nothing
		releaseSse();
		for (const seq of [...(PIPE_REQUESTS.get(pipe) ?? [])]) {
			this._dropRequest(seq, cancelledException(outcome === 'unanswered'));
		}
		void (work ?? Promise.resolve(undefined))
			.catch(() => undefined)
			.then(() => pipe.close())
			.catch(() => {
				// Ignore cleanup errors: the call has already ended TASK_CANCELLED
			});
		throw cancelledException(outcome === 'unanswered');
	}

	/**
	 * Send a whole small payload in one `process` request: what a pipe's open,
	 * write and close do together.
	 *
	 * The request's SSE events reach `onSSE` by the request's own number: the
	 * callback is registered under it before the request is sent, and the
	 * server stamps the number on this connection's copy of each event
	 * (`requestSeq`), so none is missed while the request runs.
	 *
	 * @param token - The control id, or an address the server resolves as an open does
	 * @param objinfo - The object info as the pipe's open would send it
	 * @param mimetype - The MIME type; undefined is application/octet-stream, the pipe's own default
	 * @param buffer - The payload
	 * @param params - Per-call parameter values by public name
	 * @param onSSE - Callback for the request's SSE events
	 * @param pipelineTraceLevel - The trace level the request's pipe is bound at, as a pipe's open carries it; undefined is the control's own
	 * @param signal - Cancels the request when it aborts while the request is out: one cancel frame naming the request's number ({@link _cancelProcess}), never resent, whose answer decides ({@link _requestCancellable})
	 * @returns The close body
	 * @throws PipeException when the server refused the request or the pipeline failed it; code `TASK_CANCELLED` when `signal` had already aborted (nothing is sent) or its cancel landed or went unanswered
	 */
	private async _process(token: string, objinfo: Record<string, unknown>, mimetype: string | undefined, buffer: Uint8Array, params?: Record<string, unknown>, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, pipelineTraceLevel?: PipelineTraceLevel, signal?: AbortSignal): Promise<PIPELINE_RESULT> {
		// A signal that has already aborted: nothing is sent
		if (signal?.aborted) {
			throw cancelledException();
		}

		const request = this.buildRequest('rrext_process', {
			arguments: {
				subcommand: 'process',
				object: objinfo,
				mimeType: mimetype ?? 'application/octet-stream',
				...(params ? { params } : {}),
				...(pipelineTraceLevel !== undefined ? { pipelineTraceLevel } : {}),
				data: buffer,
			},
			token,
		});
		const response = await this._requestCancellable(request, token, onSSE, signal);
		if (!this.didFail(response)) {
			return (response.body ?? {}) as PIPELINE_RESULT;
		}
		throw new PipeException({ ...response, message: String(response.message ?? '') || 'Failed to process the data.' });
	}

	/**
	 * Send a one-frame request (`process`, or `submit` with inline data) that `signal` cancels while it is out.
	 *
	 * The request's number is the one `buildRequest()` gave it, the number the server holds it
	 * under, so the cancel names it. When the signal aborts while the request is out, ONE cancel
	 * frame goes ({@link _cancelProcess}), never resent, and its answer is awaited, not the
	 * request's: landed, or not answered within the client's `requestTimeout`, the call rejects
	 * with `TASK_CANCELLED` and the request's own answer, whenever it comes, is dropped; refused
	 * (the request had ended or its close pass had begun), the request's answer is awaited and
	 * returned. The listener is removed when the call ends, on every path, so a signal reused by
	 * the caller's next call holds nothing of this one.
	 *
	 * @param request - The request, built and not yet sent
	 * @param token - The token the request carries, if any (the cancel repeats it; the server finds the request by its number)
	 * @param onSSE - Callback for the request's SSE events, by the request's number
	 * @param signal - Cancels the request when it aborts while the request is out
	 * @returns The server's response to the request
	 * @throws PipeException code `TASK_CANCELLED` when `signal` has already aborted (nothing is sent), or its cancel landed or went unanswered
	 */
	private async _requestCancellable(request: DAPMessage, token: string | undefined, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>, signal?: AbortSignal): Promise<DAPMessage> {
		// Aborted since the caller's own check (an onTrace callback can abort it): nothing is sent,
		// since a listener added now would never hear an abort that has already happened
		if (signal?.aborted) {
			throw cancelledException();
		}
		const pending = this._requestListening(request, onSSE);
		if (signal === undefined) {
			return pending;
		}
		// Dropped when the call ends cancelled: its rejection then is not an unhandled one
		pending.catch(() => undefined);

		// The abort, as a promise the request is raced against
		const seq = request.seq;
		let onAbort = (): void => undefined;
		const aborted = new Promise<'aborted'>((resolve) => {
			onAbort = () => resolve('aborted');
		});
		signal.addEventListener('abort', onAbort);
		// Aborted while the request was being sent (an onProtocolMessage callback runs before the
		// socket send, and the listener was not in place yet): the cancel goes now, after the request
		if (signal.aborted) onAbort();
		try {
			const first = await Promise.race([pending.then(() => 'answered' as const, () => 'answered' as const), aborted]);
			// Aborted while the request is out: one cancel, naming the request's number, and its answer decides
			if (first === 'aborted' && typeof seq === 'number') {
				const outcome = await this._cancelProcess(token, seq);
				if (outcome !== 'refused') {
					// Ended cancelled: the request is no longer waited for (its answer, should it come, is
					// ignored), and its SSE callback goes now
					this._sseRequestCallbacks.delete(seq);
					this._dropRequest(seq, cancelledException(outcome === 'unanswered'));
					throw cancelledException(outcome === 'unanswered');
				}
			}
			return await pending;
		} finally {
			// On every path: a signal reused by the caller's next call holds nothing of this one
			signal.removeEventListener('abort', onAbort);
		}
	}

	/**
	 * Ask the server to cancel a one-frame request that is still out, by its number, and say how it answered.
	 *
	 * A `process` request or a `submit` with inline data: the cancel names no pipe, and the
	 * server finds the request by `requestSeq` among this connection's pending requests of this
	 * caller, whichever command it came as. It is sent once and never resent, and its answer
	 * waited for within the client's `requestTimeout`, or `CANCEL_ANSWER_MS` without one. A refusal
	 * means the request had already ended or its close pass had begun, so the request answers with
	 * its result; it is logged.
	 *
	 * @param token - The token the request was sent with, if any (the server does not use it for this cancel)
	 * @param seq - The `seq` the request was sent under
	 * @returns `landed`; `refused`; or `unanswered` (its time ran out, the connection went)
	 */
	private async _cancelProcess(token: string | undefined, seq: number): Promise<CancelOutcome> {
		let response: DAPMessage;
		try {
			const request = this.buildRequest('rrext_process', {
				arguments: { subcommand: 'cancel', requestSeq: seq },
				token,
			});
			response = await this.request(request, this._cancelTimeout());
		} catch (error) {
			console.log(`Cancel of request ${seq} not answered: ${error instanceof Error ? error.message : String(error)}`);
			return 'unanswered';
		}
		if (this.didFail(response)) {
			console.log(`Cancel of request ${seq} refused: ${String(response.message ?? '')}`);
			return 'refused';
		}
		return 'landed';
	}

	/**
	 * Send a request whose SSE events reach `onSSE` by the request's own number.
	 *
	 * `request()` numbers the frame as it sends it, before it first yields, so
	 * the number is read off the frame once the call has started: nothing can
	 * arrive between the two, and the callback is in place before any event of
	 * the request is.
	 *
	 * @param request - The request to send
	 * @param onSSE - Callback for the request's SSE events; none sends the request as request() does
	 * @returns The server's response
	 */
	private async _requestListening(request: DAPMessage, onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>): Promise<DAPMessage> {
		const pending = this.request(request);
		const seq = request.seq;
		if (onSSE === undefined || typeof seq !== 'number') {
			return pending;
		}
		this._sseRequestCallbacks.set(seq, onSSE);
		try {
			return await pending;
		} finally {
			this._sseRequestCallbacks.delete(seq);
		}
	}

	/**
	 * Upload multiple files to a pipeline with progress tracking and parallel execution.
	 *
	 * This method efficiently uploads files in parallel with configurable concurrency control.
	 * Each file is streamed through a data pipe, and progress events are emitted through the
	 * event system for all subscribers. The order of results matches the input file order.
	 *
	 * Progress events are sent through the event system as 'apaevt_status_upload' events
	 * (matching Python client behavior) rather than through a callback parameter.
	 *
	 * @param files - Array of file objects with optional metadata and MIME types
	 * @param token - The control id of the control receiving the uploads, or its address (resolved by each open)
	 * @param maxConcurrent - Maximum number of concurrent uploads (default: 5)
	 *
	 * @returns Promise resolving to array of UPLOAD_RESULT objects in the same order as input
	 *
	 * @example
	 * ```typescript
	 * // Progress arrives on the client's onEvent callback
	 * const client = new RocketRideClient({
	 *   auth: 'your-api-key',
	 *   uri: 'wss://your-server.com',
	 *   onEvent: async (event) => {
	 *     if (event.event !== 'apaevt_status_upload') return;
	 *     const upload = event.body as unknown as UPLOAD_RESULT;
	 *     console.log(`${upload.filepath}: ${upload.bytes_sent}/${upload.file_size}`);
	 *   },
	 * });
	 * await client.connect();
	 *
	 * // Upload files
	 * const results = await client.sendFiles(
	 *   [
	 *     { file: fileObject1 },
	 *     { file: fileObject2, mimetype: 'application/json' },
	 *     { file: fileObject3, objinfo: { custom: 'metadata' } }
	 *   ],
	 *   'task-token',
	 *   10  // Upload max 10 files concurrently
	 * );
	 * ```
	 */
	async sendFiles(
		files: Array<{
			file: File;
			objinfo?: Record<string, unknown>;
			mimetype?: string;
		}>,
		token: string,
		maxConcurrent = 5
	): Promise<UPLOAD_RESULT[]> {
		const results: UPLOAD_RESULT[] = new Array(files.length);
		if (!Number.isFinite(maxConcurrent) || !Number.isInteger(maxConcurrent) || maxConcurrent < 1) {
			throw new RangeError('maxConcurrent must be a positive integer');
		}
		const concurrency = Math.max(1, Math.floor(maxConcurrent));

		/**
		 * Helper function to send upload events through the event system.
		 */
		const sendUploadEvent = (body: UPLOAD_RESULT): void => {
			const eventMessage: DAPMessage = {
				event: 'apaevt_status_upload',
				body: body as unknown as Record<string, unknown>,
				seq: 0,
				type: 'event',
			};
			this.onEvent(eventMessage);
		};

		/**
		 * Upload a single file - straightforward linear process:
		 * 1. Wait for pipe to become available (server handles queuing)
		 * 2. Transfer data
		 * 3. Close pipe
		 * 4. Send status update
		 */
		const uploadFile = async (fileData: { file: File; objinfo?: Record<string, unknown>; mimetype?: string }, index: number): Promise<void> => {
			const { file, objinfo = {}, mimetype } = fileData;
			const startTime = Date.now();
			let bytesUploaded = 0;
			let pipe: DataPipe | null = null;
			let error: string | undefined;
			let result: PIPELINE_RESULT | undefined;

			// Get file size: from filesystem when filepath in objinfo (Node.js), else file.size (same as Python os.path.getsize)
			let fileSize = file.size;
			if (typeof window === 'undefined' && objinfo?.filepath && typeof objinfo.filepath === 'string') {
				try {
					const fsPromises = await this._loadNodeFsPromises();
					fileSize = (await fsPromises.stat(objinfo.filepath as string)).size;
				} catch {
					// fallback to file.size
				}
			}

			const finalMimetype = mimetype || file.type || guessMimeType(file.name);
			const mimeBase = finalMimetype.split(';', 1)[0].trim().toLowerCase();
			const isJsonUpload = mimeBase === 'application/json';
			// The header of the one write DataPipe.write sends, at its widest: the
			// token rides in arguments (buildRequest), the open may answer with
			// another token and adds the request tree (traceId), and seq and pipeId
			// may take any width. One newline separates it from the data
			const minWriteHeaderBytes =
				new TextEncoder().encode(
					JSON.stringify({
						type: 'request',
						seq: Number.MAX_SAFE_INTEGER,
						command: 'rrext_process',
						arguments: {
							subcommand: 'write',
							pipeId: Number.MAX_SAFE_INTEGER,
							traceId: 'x'.repeat(WRITE_HEADER_TRACE_ID_BYTES),
							token: token.padEnd(WRITE_HEADER_TOKEN_BYTES, 'x'),
						},
					})
				).length + 1;
			const maxJsonBytes = this._streams ? WS_MAX_MESSAGE_BYTES : WS_MAX_MESSAGE_BYTES - minWriteHeaderBytes;

			try {
				if (isJsonUpload && fileSize > maxJsonBytes) {
					throw new RangeError(`JSON upload "${file.name}" is ${fileSize} bytes; maximum supported JSON upload size is ${maxJsonBytes} bytes`);
				}
				const jsonPayload = isJsonUpload ? new Uint8Array(await file.arrayBuffer()) : undefined;
				if (jsonPayload && jsonPayload.length > maxJsonBytes) {
					throw new RangeError(`JSON upload "${file.name}" is ${jsonPayload.length} bytes; maximum supported JSON upload size is ${maxJsonBytes} bytes`);
				}

				// Step 1: Create and open pipe (waits for server to allocate)
				const effectiveSize = jsonPayload ? jsonPayload.length : fileSize;
				pipe = await this.pipe(token, this._objinfoWithSize({ name: file.name, ...objinfo }, effectiveSize), finalMimetype);
				await pipe.open();

				// Step 2: Send status update AFTER we have the pipe
				sendUploadEvent({
					action: 'open',
					filepath: file.name,
					bytes_sent: 0,
					file_size: effectiveSize,
					upload_time: 0,
				});

				// Step 3: Transfer data. Keep application/json as one logical value (writeStreamed
				// over STREAM_CHUNK when supported, or one pipe.write when it fits the transport
				// limit; oversized JSON was refused above). Everything else goes in ~1 MiB chunks
				// (matching Python send_files()): slice oversized chunks (e.g. Node File.stream()
				// yielding the whole buffer at once) and coalesce tiny ones (e.g. 64 KiB stream
				// reads) so every pipe.write() is <= 1 MiB.
				const emitWriteProgress = (): void => {
					sendUploadEvent({
						action: 'write',
						filepath: file.name,
						bytes_sent: bytesUploaded,
						file_size: effectiveSize,
						upload_time: (Date.now() - startTime) / 1000,
					});
				};
				const writeChunk = async (chunk: Uint8Array): Promise<void> => {
					await pipe!.write(chunk);
					bytesUploaded += chunk.length;
					emitWriteProgress();
				};
				if (jsonPayload) {
					if (jsonPayload.length > 0) {
						if (this._streams && jsonPayload.length > STREAM_CHUNK) {
							await pipe.writeStreamed(jsonPayload);
						} else {
							await pipe.write(jsonPayload);
						}
						bytesUploaded += jsonPayload.length;
						emitWriteProgress();
					}
				} else {
					const flushPending = async (parts: Uint8Array[], totalBytes: number): Promise<void> => {
						if (totalBytes === 0) return;
						if (parts.length === 1) {
							await writeChunk(parts[0]!);
							return;
						}
						const merged = new Uint8Array(totalBytes);
						let pos = 0;
						for (const part of parts) {
							merged.set(part, pos);
							pos += part.length;
						}
						await writeChunk(merged);
					};

					const reader = file.stream().getReader();
					let streamDone = false;
					let pendingParts: Uint8Array[] = [];
					let pendingBytes = 0;
					try {
						while (true) {
							const { done, value } = await reader.read();
							if (done) {
								streamDone = true;
								break;
							}
							if (!value || value.length === 0) continue;

							let offset = 0;

							// Top off any partial chunk buffered from earlier small reads.
							if (pendingBytes > 0) {
								const take = Math.min(UPLOAD_CHUNK_SIZE - pendingBytes, value.length);
								pendingParts.push(take === value.length ? value : value.subarray(0, take));
								pendingBytes += take;
								offset += take;
								if (pendingBytes === UPLOAD_CHUNK_SIZE) {
									const partsToFlush = pendingParts;
									const bytesToFlush = pendingBytes;
									pendingParts = [];
									pendingBytes = 0;
									await flushPending(partsToFlush, bytesToFlush);
								}
							}

							// Emit full 1 MiB slices directly without copying.
							while (value.length - offset >= UPLOAD_CHUNK_SIZE) {
								const slice = offset === 0 && value.length === UPLOAD_CHUNK_SIZE ? value : value.subarray(offset, offset + UPLOAD_CHUNK_SIZE);
								await writeChunk(slice);
								offset += UPLOAD_CHUNK_SIZE;
							}

							// Keep any trailing < 1 MiB remainder for coalescing with the next read or EOF.
							if (offset < value.length) {
								const rem = offset === 0 ? value : value.subarray(offset);
								pendingParts.push(rem);
								pendingBytes += rem.length;
							}
						}

						if (pendingBytes > 0) {
							const partsToFlush = pendingParts;
							const bytesToFlush = pendingBytes;
							pendingParts = [];
							pendingBytes = 0;
							await flushPending(partsToFlush, bytesToFlush);
						}
					} finally {
						if (!streamDone) {
							await reader.cancel().catch(() => {});
						}
						reader.releaseLock();
					}
				}

				// Step 4: Close pipe and get result
				sendUploadEvent({
					action: 'close',
					filepath: file.name,
					bytes_sent: bytesUploaded,
					file_size: effectiveSize,
					upload_time: (Date.now() - startTime) / 1000,
				});

				result = await pipe.close();
			} catch (err) {
				error = err instanceof Error ? err.message : String(err);
				// A write the server or the transport refused leaves the pipe open: close it
				if (pipe?.isOpened) {
					try {
						await pipe.close();
					} catch {
						// Ignore cleanup errors
					}
				}
			}

			// Send final status
			const uploadTime = (Date.now() - startTime) / 1000;
			const finalResult: UPLOAD_RESULT = {
				action: error ? 'error' : 'complete',
				filepath: file.name,
				bytes_sent: bytesUploaded,
				file_size: fileSize,
				upload_time: uploadTime,
				result,
				error,
			};

			sendUploadEvent(finalResult);
			results[index] = finalResult;
		};

		let nextIndex = 0;
		const workers = Array.from({ length: Math.min(concurrency, files.length) }, async () => {
			while (nextIndex < files.length) {
				const index = nextIndex;
				nextIndex += 1;
				const fileData = files[index]!;
				await uploadFile(fileData, index).catch((err) => {
					// Ensure errors don't kill the whole batch
					console.error(`Upload failed for ${fileData.file.name}:`, err);
				});
			}
		});

		await Promise.all(workers);

		return results;
	}

	// ============================================================================
	// CHAT METHODS
	// ============================================================================

	/**
	 * Ask a question and get the answer: the one call for a question.
	 *
	 * The question is checked (a broken turn rule fails here, before anything is
	 * sent); its attachments are uploaded to the caller's `.tmp/` and put in it
	 * by path ({@link resolveAttachments}: a question never carries inline
	 * media); it is written out as JSON; and it is sent with {@link submit},
	 * marked `application/rocketride-question`, which routes it down the
	 * `questions` lane. `submit()` decides between one request and a pipe, so
	 * the two calls send a question alike.
	 *
	 * By `token` (a pipeline already running, or an address the open resolves)
	 * the result is the close body, as it always was. By `name` the pipeline is
	 * resolved, or started, as `submit()` resolves a name, and the close body
	 * carries `submit()`'s stamps beside it (`token`, `resolved`, ...). No
	 * provider is named, so a chat, webhook or dropper source takes it.
	 *
	 * The attachments are replaced on the question itself, so a question sent
	 * again (the next round of a conversation) uploads none of them twice.
	 *
	 * @param options.token - The control id of a running pipeline, or its address (XOR with `name`)
	 * @param options.name - The pipeline's address, resolved as `submit()` resolves a name (XOR with `token`)
	 * @param options.question - The question
	 * @param options.onSSE - Callback for the request's SSE events
	 * @param options.source - The entry component; overrides the address's third segment (`name` calls only)
	 * @param options.params - Per-call parameter values by public name, such as the model: `{ model: 'gpt-5' }`
	 * @param options.pipelineTraceLevel - Trace level for this request
	 * @param options.threads - Engine threads (`name` calls only), as on `submit()`
	 * @param options.args - Engine arguments (`name` calls only), as on `submit()`
	 * @param options.signal - Cancels the request when it aborts, by `token` or by `name`, as on `submit()`. Aborted before the call, nothing is uploaded or sent; aborted while the attachments upload, the upload under way finishes, no further one starts and the question is not sent
	 * @returns The close body (the answers); by `name`, with `submit()`'s stamps beside it
	 * @throws PipeException code `TASK_CANCELLED` when `signal` aborted before the question was sent or cancelled the request
	 * @throws Error when the question is missing or breaks a turn rule, when not exactly one of `token` and `name` is given, or when an option `submit()` refuses beside a token is passed with one; an upload's or the request's own failure as it was raised (a typed SDK exception keeps its class, `code` and `hint`)
	 *
	 * @example
	 * ```typescript
	 * const question = new Question();
	 * question.addQuestion('What is in this picture?');
	 * const result = await client.chat({ name: 'acme.vision', question, params: { model: 'gpt-5' } });
	 * ```
	 */
	chat(options: ChatOptions & { token: string; name?: undefined }): Promise<PIPELINE_RESULT>;
	chat(options: ChatOptions & { name: string; token?: undefined }): Promise<PIPELINE_RESULT & SUBMIT_RESULT>;
	// A value typed as ChatOptions, whose token or name is not narrowed: either result
	chat(options: ChatOptions): Promise<PIPELINE_RESULT | (PIPELINE_RESULT & SUBMIT_RESULT)>;
	async chat(options: ChatOptions): Promise<PIPELINE_RESULT | SUBMIT_RESULT> {
		const { token, name, question, onSSE, source, params, pipelineTraceLevel, threads, args, signal } = options;

		try {
			// Validate that we have a question to ask
			if (!question) {
				throw new Error('Question cannot be empty');
			}

			// A broken turn rule fails here, before anything is uploaded or sent, not when the engine reads it
			question.checkTurn();

			// Exactly one place to send it: a pipeline already running, or one resolved by name
			if ((token === undefined) === (name === undefined)) {
				throw new Error('Pass exactly one of token or name');
			}
			// A signal that has already aborted: nothing is uploaded or sent
			if (signal?.aborted) {
				throw cancelledException();
			}

			// Every attachment uploaded and put in by path: a question never goes out with inline media.
			// A signal that aborts meanwhile stops the walk before the next upload starts, and nothing is sent
			await this._resolveAttachmentsUntil(question, signal);

			// Create unique identifier for this chat operation
			const objinfo = { name: `Question ${this._nextChatId}` };
			this._nextChatId += 1;

			// The question as JSON data, sent by submit(), which decides between one request and a pipe
			const data = JSON.stringify(question.toDict());
			const common = { data, objinfo, mimetype: QUESTION_MIMETYPE, onSSE, params, pipelineTraceLevel, source, threads, args };
			// The signal rides either form; submit() checks it again before it sends. Exactly one of
			// token and name is set (checked above), so the second form always carries the name
			const result = token !== undefined ? await this.submit({ token, ...common, signal }) : await this.submit({ name, ...common, signal });

			// A pipe that closed without a body has no answer in it
			if (!result) {
				throw new Error('No response received from AI');
			}
			return result;
		} catch (error) {
			// A typed SDK exception carries `code` and `hint` a caller can act on;
			// rewrapping it as a plain Error would throw that away. Anything else
			// is normalised to an Error as before.
			if (error instanceof DAPException) throw error;
			throw new Error(error instanceof Error ? error.message : String(error));
		}
	}

	/**
	 * Upload a question's attachments and put them in it by path.
	 *
	 * Every media item (`image`, `audio`, `video`) of the question's `items`,
	 * and of each `history` entry whose `content` is a list of items, that
	 * holds a local file (`value.file`: a `Blob` or `File`, bytes or a stream
	 * of bytes; a string is refused, never read as a local path) or inline
	 * bytes (`value.data`, base64 text or a `data:` URL, or a `Uint8Array`) is
	 * uploaded with {@link fsUpload} to `.tmp/<unique id><extension>` (`tmpFileName`) in the
	 * caller's file space, and its value replaced with `{ mimeType, path }`.
	 * An item that already holds a `path`, or only a `url`, is left as it is.
	 * The extension follows the MIME type, else the file's own name, else
	 * `.bin`; an item with no `mimeType` takes a `Blob`'s type, a `data:` URL's
	 * type, or the one a `File`'s name's extension names.
	 *
	 * `chat()` runs this itself; call it to build the wire data by hand (and
	 * send it with `submit()`). The question is changed in place, so running it
	 * again uploads nothing twice; the items are uploaded one after another, in
	 * order, and one that fails stops the rest, leaving those already uploaded
	 * replaced.
	 *
	 * @param question - A Question, or the wire form of one (an object with `items` and `history`)
	 * @returns The same question, its attachments replaced
	 * @throws Error when an attachment's `file` is a string, it has no MIME type to be found, its inline data is not base64, or its upload fails
	 *
	 * @example
	 * ```typescript
	 * await client.resolveAttachments(question);
	 * await client.submit({ name: 'acme.vision', data: JSON.stringify(question.toDict()), mimetype: 'application/rocketride-question' });
	 * ```
	 */
	async resolveAttachments<T extends object>(question: T): Promise<T> {
		return this._resolveAttachmentsUntil(question);
	}

	/**
	 * {@link resolveAttachments}, stopped by `signal`: once it has aborted, no further upload starts.
	 *
	 * @param question - A Question, or the wire form of one
	 * @param signal - Checked before each item: aborted, the walk stops (the upload under way has finished)
	 * @returns The same question, its attachments replaced
	 * @throws PipeException code `TASK_CANCELLED` when `signal` aborted before an item; as {@link resolveAttachments} otherwise
	 */
	private async _resolveAttachmentsUntil<T extends object>(question: T, signal?: AbortSignal): Promise<T> {
		// Read narrowly: only the item lists, whatever else the question holds
		const shaped = question as { items?: unknown; history?: unknown };
		const lists: unknown[][] = [];
		if (Array.isArray(shaped.items)) {
			lists.push(shaped.items);
		}
		if (Array.isArray(shaped.history)) {
			for (const entry of shaped.history) {
				const content = entry !== null && typeof entry === 'object' ? (entry as { content?: unknown }).content : undefined;
				if (Array.isArray(content)) {
					lists.push(content);
				}
			}
		}

		// One after another, in order, so the uploads are named and made in the order the question holds them
		for (const list of lists) {
			for (const item of list) {
				// Cancelled meanwhile: no further upload starts, and the caller sends nothing
				if (signal?.aborted) {
					throw cancelledException();
				}
				await this._resolveAttachment(item);
			}
		}
		return question;
	}

	/**
	 * Upload one item's local file or inline bytes and replace its value with `{ mimeType, path }`.
	 *
	 * @param item - One item of a question or of a history entry; anything but a media item is left alone
	 * @throws Error when the attachment's `file` is a string, it has no MIME type to be found, its data is not base64, or the upload fails
	 */
	private async _resolveAttachment(item: unknown): Promise<void> {
		// Step 1: a media item, holding something to upload
		if (item === null || typeof item !== 'object') return;
		const media = item as { type?: unknown; value?: unknown };
		// An object with a string type is an item (an UnknownItem at the least): the schema's check names the media types
		if (typeof media.type !== 'string' || !isMediaItem({ type: media.type, value: media.value })) return;
		if (media.value === null || typeof media.value !== 'object') return;
		const value = media.value as { mimeType?: unknown; file?: unknown; data?: unknown };
		let source: Exclude<UploadSource, string> | undefined;
		let dataType: string | undefined;
		if (value.file !== undefined && value.file !== null) {
			// A string is refused before anything is read: it may name a file of this machine in someone else's object
			source = checkLocalFile(value.file);
		} else if (typeof value.data === 'string') {
			// A data: URL names its own type: data:image/png;base64,...
			dataType = /^data:([^;,]+)/.exec(value.data)?.[1];
			source = decodeBase64(value.data);
		} else if (value.data instanceof Uint8Array) {
			source = value.data;
		}
		if (source === undefined) return;

		// Step 2: its type, and the name it is stored under
		// The file's own name: a File's name
		const fileName = typeof File !== 'undefined' && source instanceof File ? source.name : '';
		let mimeType = typeof value.mimeType === 'string' && value.mimeType !== '' ? value.mimeType : undefined;
		if (mimeType === undefined && typeof Blob !== 'undefined' && source instanceof Blob && source.type !== '') mimeType = source.type;
		if (mimeType === undefined) mimeType = dataType;
		if (mimeType === undefined && fileName !== '') {
			// The type of the item's own kind that the extension names (.webm is audio or video)
			const extension = fileExtension(fileName);
			mimeType = Array.from(MEDIA_EXTENSIONS).find(([type, ext]) => type.startsWith(`${media.type}/`) && ext === extension)?.[0];
		}
		if (mimeType === undefined) {
			throw new Error(`An ${media.type} attachment needs a mimeType: none is given and none can be read from the file`);
		}

		// Step 3: uploaded under .tmp's one layout, and the item now carries the path alone
		const stored = await this.fsUpload(`${ATTACHMENT_FOLDER}/${tmpFileName(mimeType, fileName)}`, source);
		media.value = { mimeType, path: stored.path };
	}

	// ============================================================================
	// EVENT METHODS
	// ============================================================================

	/**
	 * Send events to debugging interface if available (for development).
	 */
	private _sendVSCodeEvent(eventType: string, body: Record<string, unknown>): void {
		// Set up debugging integration on first use
		if (!this._dapAttempted) {
			this._dapAttempted = true;

			try {
				// In browser environment, check for debugging tools
				if (typeof window !== 'undefined') {
					const win = window as unknown as Record<string, Record<string, unknown>>;
					if (win.__ROCKETRIDE_DEBUG__) {
						this._dapSend = win.__ROCKETRIDE_DEBUG__.sendEvent as (event: unknown) => void;
					}
				}
			} catch {
				// Not in debugging environment - no problem
			}
		}

		// Send event to debugger if available
		if (this._dapSend) {
			const customEvent = {
				type: 'event',
				event: eventType,
				body: body,
			};
			this._dapSend(customEvent);
		}
	}

	/**
	 * Hear every server event this client receives, beside the caller's own
	 * `onEvent`. For the SDK's own sessions: a `LogEventStream` takes its
	 * stream's live events from here, so a host never has to route them in.
	 *
	 * @param listener - Called synchronously with each event message, in arrival order.
	 * @returns A function that removes the listener.
	 * @internal
	 */
	subscribeEvents(listener: (message: DAPMessage) => void): () => void {
		// Each registration is its own entry, so a disposer removes its own
		// registration and nothing else: called twice, or after the same
		// function was registered again, it leaves that one alone
		const entry = (message: DAPMessage): void => listener(message);
		this._eventSubscribers.add(entry);
		return () => {
			this._eventSubscribers.delete(entry);
		};
	}

	/**
	 * Hear every completed login of this client (the first, and each one
	 * after a dropped connection), beside the caller's own `onConnected`.
	 * For the SDK's own sessions: a `LogEventStream` reads the disk again
	 * for whatever was recorded while the connection was down. It is on
	 * the client's public type (and so in the contract floors) only because
	 * the session is a separate class and has to call it; an application
	 * uses `onConnected`.
	 *
	 * @param listener - Called synchronously once the login is accepted and the monitors are subscribed again.
	 * @returns A function that removes the listener.
	 * @internal
	 */
	subscribeConnected(listener: () => void): () => void {
		// Each registration is its own entry (see subscribeEvents)
		const entry = (): void => listener();
		this._connectSubscribers.add(entry);
		return () => {
			this._connectSubscribers.delete(entry);
		};
	}

	/**
	 * Keep a pushed account (`apaext_account`) as the signed-in one. What the
	 * server does is said once, at login: a refresh of the account keeps it.
	 * The pushed userToken is blank by design, and a blank one never replaces
	 * the signed-in one.
	 */
	private _accountPushed(pushed: ConnectResult): void {
		const signedIn = this._connectResult;
		this._connectResult = { ...pushed, serverFeatures: signedIn?.serverFeatures };
		if (!pushed.userToken && signedIn?.userToken !== undefined) this._connectResult.userToken = signedIn.userToken;
		// The key comes from the push itself, never from the account a caller was given
		if (pushed.userToken) {
			this._apikey = pushed.userToken;
		}
	}

	/**
	 * Handle incoming events from the RocketRide server.
	 */
	async onEvent(message: DAPMessage): Promise<void> {
		const eventEpoch = this._eventTransportEpoch(message);
		if (!this._isCurrentEventTransportEpoch(eventEpoch)) return;
		// Extract event information
		const eventType = message.event || 'unknown';
		const eventBody = message.body || {};
		const seqNum = message.seq || 0;

		// Forward to debugging interface if available
		this._sendVSCodeEvent(eventType, eventBody);

		// Update cached ConnectResult when the server pushes a full account refresh
		if (eventType === 'apaext_account') {
			const pushed = eventBody as unknown as ConnectResult;
			// A login waiting for its answer applies the newest push once it has stored the answer:
			// applied now, the answer would replace it
			const login = this._lifecycleOperation;
			if (login && login.authRequestSent && !login.accepted && !login.settled) this._loginPush = pushed;
			else this._accountPushed(pushed);
		}

		// Dispatch pipe-scoped SSE events to the registered DataPipe callback,
		// by the request tree (never by the slot, which the next pipe reuses)
		if (eventType === 'apaevt_sse') {
			const traceId = (eventBody as Record<string, unknown>)?.traceId;
			let cb = typeof traceId === 'string' ? this._sseTraceCallbacks.get(traceId) : undefined;
			// ... or to the callback of the one-frame request the server names by its number
			if (!cb) {
				const requestSeq = (eventBody as Record<string, unknown>)?.requestSeq;
				if (typeof requestSeq === 'number') {
					cb = this._sseRequestCallbacks.get(requestSeq);
				}
			}
			if (cb) {
				try {
					const body = eventBody as Record<string, unknown>;
					const type = (body.type as string) ?? '';
					const data = (body.data as Record<string, unknown>) ?? {};
					await cb(type, data);
				} catch (error) {
					this.debugMessage(`Error in SSE callback for trace ${traceId}: ${error}`);
				}
			}
		}

		if (!this._isCurrentEventTransportEpoch(eventEpoch)) return;

		// The SDK's own sessions hear the event first (a LogEventStream
		// delivers its stream's live events itself). A listener's failure
		// never reaches the connection or the other listeners.
		for (const listener of [...this._eventSubscribers]) {
			try {
				listener(message);
			} catch (error) {
				this.debugMessage(`Error in an event subscriber for ${eventType} (seq ${seqNum}): ${error}`);
			}
		}

		// Call user-provided event handler if available
		if (this._callerOnEvent) {
			try {
				await this._callerOnEvent(message);
			} catch (error) {
				// Log errors but don't let user code break the connection
				this.debugMessage(`Error in user onEvent handler for ${eventType} (seq ${seqNum}): ${error}`);
			}
		}
	}

	/**
	 * Handle connection attempt failure.
	 * Calls the user callback and chains to parent.
	 */
	async onConnectError(error: Error): Promise<void> {
		if (this._callerOnConnectError) {
			try {
				const connectionError = error instanceof ConnectionException ? error : new ConnectionException({ message: String(error) });
				await this._callerOnConnectError(connectionError);
			} catch (e) {
				this.debugMessage(`Error in user onConnectError handler: ${e}`);
			}
		}
		await super.onConnectError(error);
	}

	/**
	 * Handle transport-level connected event.
	 *
	 * With the attach/login split, this fires when the WebSocket opens
	 * (before auth). The ``_internalLogin`` method handles the auth
	 * notification separately, so this is intentionally minimal.
	 */
	async onConnected(connectionInfo: string): Promise<void> {
		await super.onConnected(connectionInfo);
	}

	/**
	 * Handle transport disconnection.
	 *
	 * Clears transport and auth state, notifies the user callback,
	 * then consults ``_desiredState`` to decide whether to reconnect.
	 */
	async onDisconnected(reason: string, hasError: boolean): Promise<void> {
		// The next login restores every monitor, so no restore retry or reconcile outlives the connection (R403)
		this._endMonitorSession();
		this._clearSsePipeCallbacks();
		const ownerGeneration = this._lifecycleGeneration;
		const operation = this._lifecycleOperation;
		if (operation && this._isCurrentOperation(operation) && !operation.cancellationReason) {
			this._recordUnexpectedDisconnect(operation, reason);
			this._connectResult = undefined;
			this._authenticated = false;
			await this._publishDisconnected(operation, reason, hasError);
		}

		await super.onDisconnected(reason, hasError);
		if (this._lifecycleGeneration !== ownerGeneration || (operation !== undefined && this._lifecycleOperation !== operation)) return;

		if (this._desiredState === 'detached') return;
		if (!this._persist) {
			this._desiredState = 'detached';
			return;
		}
		// A failed background login is retried by its promise handler only after
		// onConnectError completes and the backoff advances. Scheduling here as
		// well would race that callback and duplicate the current delay.
		if (operation?.priority === 'background' && !operation.accepted && operation.unexpectedDisconnectError) return;
		this._scheduleReconnect();
	}

	/** Validate that monitor/event types were passed as a dense array of strings, returning a shallow copy. */
	private _validateMonitorTypes(types: unknown, name: string): string[] {
		if (!Array.isArray(types)) {
			const got = types === null ? 'null' : typeof types;
			throw new TypeError(`${name} must be an array of event type names (got ${got}); e.g. ['task']`);
		}
		const out: string[] = new Array(types.length);
		for (let i = 0; i < types.length; i++) {
			const t = types[i];
			if (typeof t !== 'string') {
				throw new TypeError(`${name} must contain only string event type names`);
			}
			out[i] = t;
		}
		return out;
	}

	/**
	 * Subscribe to specific types of events from the server.
	 * @throws TypeError if `eventTypes` is not an array of strings (for example, a bare string).
	 * @deprecated Use {@link addMonitor} / {@link removeMonitor} instead.
	 */
	async setEvents(token: string, eventTypes: string[], pipeId?: number): Promise<void> {
		// Refuse a bare string or non-string types before anything is sent or recorded
		const validated = this._validateMonitorTypes(eventTypes, 'eventTypes');
		if (pipeId !== undefined) {
			try {
				await this.call('rrext_monitor', { types: validated, pipeId }, { token });
			} catch (err) {
				if (err instanceof ConnectionException) throw err;
				throw new Error(`Event subscription failed: ${err instanceof Error ? err.message : err}`);
			}
			return;
		}

		const key: MonitorKey = { token };
		const keyStr = this._monitorKeyToString(key);
		const types = Array.from(new Set(validated.map((t) => t.toLowerCase())));
		// One replacement at a time per key: this one starts once the one before it has settled
		const before = this._setEventsTails.get(keyStr);
		const replace = () => this._replaceEvents(key, keyStr, types);
		const run = before ? before.then(replace) : replace();
		const tail = run.then(
			() => undefined,
			() => undefined
		);
		this._setEventsTails.set(keyStr, tail);
		void tail.then(() => {
			if (this._setEventsTails.get(keyStr) === tail) this._setEventsTails.delete(keyStr);
		});
		return run;
	}

	/** One setEvents replacement of a key's whole set, run in its turn (`_setEventsTails`). */
	private async _replaceEvents(key: MonitorKey, keyStr: string, types: string[]): Promise<void> {
		// The key's entry as this replacement found it, put back if the server refuses the replacement
		const prevKeys = this._monitorKeys.get(keyStr);
		const prevAdds = this._monitorAdds.get(keyStr);
		const prevLanded = new Set<number>();
		for (const held of prevAdds?.values() ?? []) {
			for (const c of held) if (this._monitorAddsLanded.has(c)) prevLanded.add(c);
		}
		this._dropMonitorAdds(keyStr);
		let id: number | undefined;
		let oursKeys: Map<string, number> | undefined;
		let oursAdds: Map<string, number[]> | undefined;
		if (types.length > 0) {
			id = ++this._monitorAddId;
			const call = id;
			oursKeys = new Map(types.map((t) => [t, 1]));
			oursAdds = new Map(types.map((t) => [t, [call]]));
			this._monitorKeys.set(keyStr, oursKeys);
			this._monitorAdds.set(keyStr, oursAdds);
		} else {
			this._monitorKeys.delete(keyStr);
		}
		const session = this._monitorSession;
		const journal: SetEventsJournal = { removals: [], refused: new Set(), landed: new Set(), cleared: false };
		this._setEventsJournals.set(keyStr, journal);
		try {
			const landed = await this._sendMonitor(keyStr, key, types);
			if (id !== undefined) this._markMonitorAddLanded(keyStr, id);
			if (landed || types.length === 0) this._cancelMonitorRetry(keyStr);
		} catch (err) {
			if (this._setEventsEntryUntouched(keyStr, types, id, oursKeys, oursAdds)) {
				// Nothing changed the key since: the subscription accepted before this one stands again
				this._dropMonitorAdds(keyStr);
				if (prevKeys && prevKeys.size > 0) {
					this._monitorKeys.set(keyStr, prevKeys);
					if (prevAdds) {
						this._monitorAdds.set(keyStr, prevAdds);
						for (const c of prevLanded) this._monitorAddsLanded.add(c);
					}
				} else {
					this._monitorKeys.delete(keyStr);
				}
			} else if (journal.cleared) {
				// A clear dropped the found subscription: only this call's references go
				if (id !== undefined) this._takeBackMonitorAdd(keyStr, types, id);
			} else {
				// An add or a remove changed the key since: the found subscription stands again with them
				this._replaySetEventsRefusal(keyStr, types, id, prevKeys, prevAdds, prevLanded, journal);
			}
			if (err instanceof ConnectionException) throw err;
			throw new Error(`Event subscription failed: ${err instanceof Error ? err.message : err}`);
		} finally {
			if (this._setEventsJournals.get(keyStr) === journal) this._setEventsJournals.delete(keyStr);
			this._monitorDrained(keyStr, key, session);
		}
	}

	/**
	 * Puts back the subscription a refused setEvents replacement found, with the adds and removes made since.
	 * The replacement's own references go. Each remove made while it was in flight is replayed as if the found
	 * subscription had stood: a remove gives up the oldest landed reference, so where the found subscription
	 * held a landed one of that type, the remove takes it, and the reference the remove gave up comes back
	 * (unless its add was refused). A remove that gave up the replacement's own reference, or a refused add's,
	 * takes the found subscription's oldest one of that type instead. An add that was in flight when the
	 * replacement began settled since: a refused one's references are not put back (its caller was told it
	 * failed), and an accepted one's come back marked landed.
	 */
	private _replaySetEventsRefusal(keyStr: string, types: string[], id: number | undefined, prevKeys: Map<string, number> | undefined, prevAdds: Map<string, number[]> | undefined, prevLanded: Set<number>, journal: SetEventsJournal): void {
		if (id !== undefined) this._takeBackMonitorAdd(keyStr, types, id);
		const foundKeys = new Map(prevKeys ?? []);
		const foundAdds = new Map<string, number[]>();
		for (const [t, held] of prevAdds ?? []) {
			const kept = held.filter((c) => !journal.refused.has(c));
			const dropped = held.length - kept.length;
			if (dropped > 0 && foundKeys.has(t)) {
				const left = (foundKeys.get(t) ?? 0) - dropped;
				if (left > 0) foundKeys.set(t, left);
				else foundKeys.delete(t);
			}
			if (kept.length > 0) foundAdds.set(t, kept);
		}
		const landedNow = new Set([...prevLanded, ...journal.landed]);
		const putBack: Array<{ type: string; given: number; landed: boolean }> = [];
		for (const removal of journal.removals) {
			const t = removal.type;
			let given = removal.given;
			if (given !== undefined && (given === id || journal.refused.has(given))) given = undefined;
			if ((foundKeys.get(t) ?? 0) <= 0) continue;
			const held = foundAdds.get(t) ?? [];
			const at = held.findIndex((c) => landedNow.has(c));
			// A count with no owner list is an older reference, taken as landed
			const foundLanded = at >= 0 || held.length === 0;
			// The found subscription has only unanswered ones, and the remove's choice stands
			if (!foundLanded && given !== undefined) continue;
			if (at >= 0) held.splice(at, 1);
			else if (held.length > 0) held.shift();
			const left = (foundKeys.get(t) ?? 0) - 1;
			if (left > 0) foundKeys.set(t, left);
			else foundKeys.delete(t);
			if (given !== undefined) putBack.push({ type: t, given, landed: removal.landed || journal.landed.has(given) });
		}

		if (foundKeys.size === 0 && putBack.length === 0) return;
		let refCounts = this._monitorKeys.get(keyStr);
		if (!refCounts) {
			refCounts = new Map();
			this._monitorKeys.set(keyStr, refCounts);
		}
		let owners = this._monitorAdds.get(keyStr);
		if (!owners) {
			owners = new Map();
			this._monitorAdds.set(keyStr, owners);
		}
		for (const { type: t, given, landed } of putBack) {
			refCounts.set(t, (refCounts.get(t) ?? 0) + 1);
			owners.set(t, [...(owners.get(t) ?? []), given].sort((a, b) => a - b));
			if (landed) this._monitorAddsLanded.add(given);
		}
		for (const [t, n] of foundKeys) {
			refCounts.set(t, (refCounts.get(t) ?? 0) + n);
			const held = foundAdds.get(t);
			if (held && held.length > 0) {
				owners.set(t, [...(owners.get(t) ?? []), ...held].sort((a, b) => a - b));
				for (const c of held) if (landedNow.has(c)) this._monitorAddsLanded.add(c);
			}
		}
		if (owners.size === 0) this._monitorAdds.delete(keyStr);
	}

	/**
	 * Whether nothing changed a key since a setEvents replacement wrote its entry. Every addMonitor,
	 * removeMonitor and clear of a key sends a request for it, so one made while the replacement's own was
	 * in flight marks the key overlapped (`_monitorOverlapped`) until the replacement's answer drains it. A
	 * clear also removes the entry, and an add or remove changes it in place.
	 */
	private _setEventsEntryUntouched(
		keyStr: string,
		types: string[],
		id: number | undefined,
		oursKeys: Map<string, number> | undefined,
		oursAdds: Map<string, number[]> | undefined
	): boolean {
		if (this._monitorOverlapped.has(keyStr)) return false;
		if (!oursKeys || !oursAdds) return !this._monitorKeys.has(keyStr) && !this._monitorAdds.has(keyStr);
		return (
			this._monitorKeys.get(keyStr) === oursKeys &&
			this._monitorAdds.get(keyStr) === oursAdds &&
			oursKeys.size === types.length &&
			types.every((t) => oursKeys.get(t) === 1) &&
			oursAdds.size === types.length &&
			types.every((t) => {
				const held = oursAdds.get(t);
				return held !== undefined && held.length === 1 && held[0] === id;
			})
		);
	}

	// ============================================================================
	// MONITOR SUBSCRIPTION MANAGEMENT
	// ============================================================================

	/**
	 * Add a monitor subscription. If the key already exists, the new types are
	 * merged via reference counting and the merged set is sent to the server.
	 *
	 * @param key - Monitor key: `{ token }` (the control id) for one control, or `{ projectId, source }` for a project.
	 * @param types - Event types to subscribe to (e.g. `['summary', 'flow']`).
	 * @throws TypeError if `types` is not an array of strings (for example, a bare string).
	 */
	async addMonitor(key: MonitorKey, types: string[]): Promise<void> {
		const validated = this._validateMonitorTypes(types, 'types');
		const keyStr = this._monitorKeyToString(key);
		if (types.length === 0) return;
		let refCounts = this._monitorKeys.get(keyStr);
		if (!refCounts) {
			refCounts = new Map();
			this._monitorKeys.set(keyStr, refCounts);
		}

		// Increment reference counts, each one this call's own (F77)
		const id = ++this._monitorAddId;
		let owners = this._monitorAdds.get(keyStr);
		if (!owners) {
			owners = new Map();
			this._monitorAdds.set(keyStr, owners);
		}
		const normalized = validated.map((t) => t.toLowerCase());
		for (const t of normalized) {
			refCounts.set(t, (refCounts.get(t) ?? 0) + 1);
			const held = owners.get(t);
			if (held) held.push(id);
			else owners.set(t, [id]);
		}

		// Send merged types to server at once — on failure, take back only this call's references. The types
		// are this call's, taken now: a later call's change is its own request's
		const sending = Array.from(refCounts.keys());
		const session = this._monitorSession;
		try {
			const landed = await this._sendMonitor(keyStr, key, sending);
			this._markMonitorAddLanded(keyStr, id);
			this._setEventsJournals.get(keyStr)?.landed.add(id);
			// Landed in this session: the server holds this key's subscription now, so a pending restore retry has nothing left to do
			if (landed) this._cancelMonitorRetry(keyStr);
			this._monitorDrained(keyStr, key, session);
		} catch (error) {
			// Refused: the registry gives back only this call's references, and once the key's requests drain the
			// server is brought to the registry's set if it holds another (a request that carried these types may land)
			this._takeBackMonitorAdd(keyStr, normalized, id);
			this._setEventsJournals.get(keyStr)?.refused.add(id);
			this._monitorDrained(keyStr, key, session);
			throw error;
		}
	}

	/**
	 * Records that an addMonitor call's request was answered with success (F77), while the key still holds
	 * one of its references: a removeMonitor then gives up such a reference before one still unanswered.
	 *
	 * @param keyStr - The key's registry string.
	 * @param id - The call's id.
	 */
	private _markMonitorAddLanded(keyStr: string, id: number): void {
		const owners = this._monitorAdds.get(keyStr);
		if (owners && Array.from(owners.values()).some((held) => held.includes(id))) this._monitorAddsLanded.add(id);
	}

	/**
	 * Remove a monitor subscription. Decrements reference counts for the given
	 * types. Only unsubscribes a type from the server when its count reaches 0.
	 *
	 * @param key - Monitor key (must match the key used in addMonitor).
	 * @param types - Event types to unsubscribe from.
	 * @throws TypeError if `types` is not an array of strings (for example, a bare string).
	 */
	async removeMonitor(key: MonitorKey, types: string[]): Promise<void> {
		const validated = this._validateMonitorTypes(types, 'types');
		const keyStr = this._monitorKeyToString(key);
		if (types.length === 0) return;
		const refCounts = this._monitorKeys.get(keyStr);
		// A setEvents replacement of the key in flight replays this remove if it is refused
		const journal = this._setEventsJournals.get(keyStr);
		if (!refCounts) {
			for (const raw of validated) journal?.removals.push({ type: raw.toLowerCase(), given: undefined, landed: false });
			return;
		}

		// Decrement reference counts; each gives up the oldest reference whose add landed, or the oldest when none has (F77, N2)
		const owners = this._monitorAdds.get(keyStr);
		for (const raw of validated) {
			const t = raw.toLowerCase();
			const current = refCounts.get(t) ?? 0;
			if (current <= 1) {
				refCounts.delete(t);
			} else {
				refCounts.set(t, current - 1);
			}
			const held = owners?.get(t);
			let given: number | undefined;
			let givenLanded = false;
			if (held && held.length > 0) {
				const at = Math.max(0, held.findIndex((id) => this._monitorAddsLanded.has(id)));
				[given] = held.splice(at, 1);
				givenLanded = this._monitorAddsLanded.has(given);
				this._forgetMonitorAddIfUnheld(owners!, given);
				if (held.length === 0) owners!.delete(t);
			}
			journal?.removals.push({ type: t, given, landed: givenLanded });
		}

		const session = this._monitorSession;
		try {
			// Send merged types (or unsubscribe if empty) at once, as this call leaves them
			const landed = await this._sendMonitor(keyStr, key, Array.from(refCounts.keys()));
			// The sync landed in this session, or nothing is left to restore: a pending restore retry has nothing left to do
			if (landed || refCounts.size === 0) this._cancelMonitorRetry(keyStr);
		} finally {
			// Clean up empty keys, refused or not (N3): the map this call changed, not one a clear and a later
			// add put in its place. A refused remove keeps its local change; once the key's requests drain, the
			// server is brought to it
			if (refCounts.size === 0 && this._monitorKeys.get(keyStr) === refCounts) {
				this._monitorKeys.delete(keyStr);
				this._dropMonitorAdds(keyStr);
			}
			this._monitorDrained(keyStr, key, session);
		}
	}

	/**
	 * Forgets that an add call landed once the key holds none of its references (F77).
	 *
	 * @param owners - The key's owners, by type.
	 * @param id - The call's id.
	 */
	private _forgetMonitorAddIfUnheld(owners: Map<string, number[]>, id: number | undefined): void {
		if (id === undefined) return;
		if (!Array.from(owners.values()).some((held) => held.includes(id))) this._monitorAddsLanded.delete(id);
	}

	/**
	 * Drops a key's owner lists, and the landed marks of the calls in them (F77).
	 *
	 * @param keyStr - The key's registry string.
	 */
	private _dropMonitorAdds(keyStr: string): void {
		const owners = this._monitorAdds.get(keyStr);
		if (!owners) return;
		for (const held of owners.values()) for (const id of held) this._monitorAddsLanded.delete(id);
		this._monitorAdds.delete(keyStr);
	}

	/**
	 * Takes back a refused addMonitor call's references (F77): for each type,
	 * only if the key still holds that call's reference. A removeMonitor since
	 * may have given it up, and then a later add's reference stays. A key left
	 * with no type is dropped.
	 *
	 * @param keyStr - The key's registry string.
	 * @param types - The types the call added.
	 * @param id - The call's id.
	 * @returns True when it took back a reference.
	 */
	private _takeBackMonitorAdd(keyStr: string, types: string[], id: number): boolean {
		const refCounts = this._monitorKeys.get(keyStr);
		const owners = this._monitorAdds.get(keyStr);
		if (!refCounts || !owners) return false;
		let tookBack = false;
		for (const raw of types) {
			const t = typeof raw === 'string' ? raw.toLowerCase() : raw;
			const held = owners.get(t);
			const at = held ? held.indexOf(id) : -1;
			if (!held || at < 0) continue;
			tookBack = true;
			held.splice(at, 1);
			if (held.length === 0) owners.delete(t);
			const current = refCounts.get(t) ?? 0;
			if (current <= 1) {
				refCounts.delete(t);
			} else {
				refCounts.set(t, current - 1);
			}
		}
		this._monitorAddsLanded.delete(id);
		if (refCounts.size === 0) {
			this._monitorKeys.delete(keyStr);
			this._dropMonitorAdds(keyStr);
		}
		return tookBack;
	}

	/**
	 * Remove all monitor subscriptions from this client.
	 *
	 * Sends an empty types list for each active monitor key to unsubscribe
	 * on the server, then clears the local ref-count map.  Called by the
	 * shell when an app unmounts so the next app starts with a clean slate.
	 */
	async clearAllMonitors(): Promise<void> {
		this._cancelMonitorRetries();
		// The map is emptied before the first request (R403). A key added while the clear is under way is not
		// cleared by it, whether or not the clear held it before: when the loop reaches a key that is back in
		// the registry, the add (or a remove after it) sent its own request with the key's set, so the clear
		// skips it, and that request's answer drains the key. A key re-added and removed again before the loop
		// reaches it is gone, and gets []
		// A setEvents replacement in flight no longer puts back what it found
		for (const journal of this._setEventsJournals.values()) journal.cleared = true;
		const keys = Array.from(this._monitorKeys.keys());
		this._monitorKeys.clear();
		this._monitorAdds.clear();
		this._monitorAddsLanded.clear();
		// The clear stops once its session ends (logout, a new login, a detach, a lost transport): a
		// monitor request after a deauth would have the server close the socket, and a deauth already
		// drops every monitor on the server
		const session = this._monitorSession;
		for (const keyStr of keys) {
			if (session !== this._monitorSession) break;
			if (this._monitorKeys.has(keyStr)) continue;
			const key = this._monitorStringToKey(keyStr);
			if (key) {
				try {
					await this._sendMonitor(keyStr, key, []);
				} catch {
					// Best-effort — server may have already cleared; the drain below follows a refusal up
				}
				this._monitorDrained(keyStr, key, session);
			}
		}
	}

	/**
	 * Update this connection's display name on the server.
	 *
	 * Useful when an app plugin loads and wants the server monitor to show
	 * a more descriptive name (e.g. "Cloud Shell-UI — rocketride.pipeBuilder")
	 * instead of the generic client name sent at auth time.
	 *
	 * @param clientName - The new display name for this connection.
	 */
	async identify(clientName: string): Promise<void> {
		await this.call('rrext_identify', { clientName });
	}

	/**
	 * Sends one monitor request for a key, of any kind (an explicit call's, a restore, a retry or a resync),
	 * and counts it in flight until it is answered (_monitorInFlight). Answered with success in the
	 * session it was sent in, its set becomes the key's last answered set (_monitorAcked). The caller makes
	 * its own registry change for the answer, then calls _monitorDrained.
	 *
	 * @param keyStr - The key's registry string.
	 * @param key - The key.
	 * @param types - The types to send, as the caller took them.
	 * @returns True when it was sent and answered with success in the session it was sent in; its refusal is thrown.
	 */
	private async _sendMonitor(keyStr: string, key: MonitorKey, types: string[]): Promise<boolean> {
		if (!this._monitorRequestsGo()) return false;
		const session = this._monitorSession;
		const inFlight = (this._monitorInFlight.get(keyStr) ?? 0) + 1;
		this._monitorInFlight.set(keyStr, inFlight);
		if (inFlight > 1) this._monitorOverlapped.add(keyStr);
		try {
			await this._syncMonitor(key, types);
		} finally {
			if (session === this._monitorSession) {
				const left = (this._monitorInFlight.get(keyStr) ?? 0) - 1;
				if (left > 0) this._monitorInFlight.set(keyStr, left);
				else this._monitorInFlight.delete(keyStr);
			}
		}
		if (session !== this._monitorSession) return false;
		if (types.length > 0) this._monitorAcked.set(keyStr, types);
		else this._monitorAcked.delete(keyStr);
		return true;
	}

	/**
	 * The one rule that keeps the server in step with the registry. Once the last request in flight for a
	 * key is answered, with success or refused (an explicit call's, a restore, a retry or a resync alike),
	 * and the set the server last answered for the key (_monitorAcked) is not the registry's set, the
	 * registry's set goes once more (_resyncMonitor). That send is a request for the key too, so its own
	 * answer drains the key and is checked the same way.
	 *
	 * When two or more requests for the key were in flight together since it was last drained, the
	 * registry's set goes once even if the last answered set matches it: the server may answer overlapping
	 * requests in another order than it commits them (_monitorOverlapped). The resync alone overlaps
	 * nothing, so its own answer gets the plain check, and the rule ends.
	 *
	 * Otherwise nothing goes out while the session has moved on or no login is accepted (the next login
	 * replays the registry), while another request for the key is unanswered (its answer drains the key),
	 * or when the answer being handled is the server refusing this very set to a restore, a retry or a
	 * resync: asking again at once cannot help, and a retry, if one is due, asks later. A request the server
	 * never answers holds its key's drain until the session ends; a requestTimeout bounds that wait.
	 *
	 * @param keyStr - The key's registry string.
	 * @param key - The key.
	 * @param session - The monitor session the answered request was sent in.
	 * @param refused - The set a refused restore, retry or resync carried, when that refusal is the answer handled.
	 */
	private _monitorDrained(keyStr: string, key: MonitorKey, session: number, refused?: string[]): void {
		if (session !== this._monitorSession || !this._monitorRequestsGo()) return;
		if ((this._monitorInFlight.get(keyStr) ?? 0) > 0) return;
		const current = this._monitorKeys.get(keyStr);
		const want = current ? Array.from(current.keys()) : [];
		// Requests that overlapped may have been answered in another order than the server committed them, so
		// the last answer need not be what the server holds: the registry's set goes once, whatever it says
		if (!this._monitorOverlapped.delete(keyStr)) {
			if (sameMonitorTypes(want, this._monitorAcked.get(keyStr) ?? [])) return;
			if (refused && sameMonitorTypes(want, refused)) return;
		}
		// The target is the one the registry entry names, not the caller's key object, which it may have changed since
		void this._resyncMonitor(keyStr, this._monitorStringToKey(keyStr) ?? key, want);
	}

	/**
	 * Sends the registry's set for a key whose requests drained while the server held another
	 * (_monitorDrained). It is sent at once, so it is in flight before anything else can drain the key,
	 * and its answer drains the key again. A refusal is reported once; the same set is not asked for again
	 * (a later change of the key's set is). It never rejects.
	 *
	 * @param keyStr - The key's registry string.
	 * @param key - The key.
	 * @param types - The registry's set, as _monitorDrained read it.
	 */
	private async _resyncMonitor(keyStr: string, key: MonitorKey, types: string[]): Promise<void> {
		const session = this._monitorSession;
		try {
			await this._sendMonitor(keyStr, key, types);
		} catch (error) {
			if (session !== this._monitorSession) return;
			this._reportMonitorRestore(`Monitor ${keyStr} was not reconciled: ${error}; it is not asked for again`);
			this._monitorDrained(keyStr, key, session, types);
			return;
		}
		// Landed alone with the set the registry still holds: the server holds it, so a restore retry pending for the
		// key has nothing left to do. Not when the registry moved on meanwhile, or another request overlapped it
		// (the server may hold another set, and the drain below follows up; the retry stays as the fallback)
		if (session === this._monitorSession && (this._monitorInFlight.get(keyStr) ?? 0) === 0 && !this._monitorOverlapped.has(keyStr)) {
			const current = this._monitorKeys.get(keyStr);
			if (sameMonitorTypes(types, current ? Array.from(current.keys()) : [])) this._cancelMonitorRetry(keyStr);
		}
		this._monitorDrained(keyStr, key, session);
	}

	/**
	 * Whether a refused restore or retry for a key is moot, because a newer update for the key owns it: a
	 * clear or remove dropped the key from the registry meanwhile, or another request landed the
	 * registry's set (the key's last answered set is the registry's).
	 *
	 * @param keyStr - The key's registry string.
	 * @returns True when the refusal is moot.
	 */
	private _monitorRefusalMoot(keyStr: string): boolean {
		const current = this._monitorKeys.get(keyStr);
		return !current || current.size === 0 || sameMonitorTypes(Array.from(current.keys()), this._monitorAcked.get(keyStr) ?? []);
	}

	/**
	 * Ends the monitor session (R403): its restore retries end, and what it counted in flight and last
	 * answered starts again (a deauth drops every monitor on the server, and the next login replays the
	 * registry). A request of the ended session that is answered later neither counts nor drains its key.
	 * For logout, the start of a login, a detach and a replaced or lost transport; not for clearAllMonitors.
	 */
	private _endMonitorSession(): void {
		this._monitorSession++;
		this._monitorSessionLive = false;
		this._monitorInFlight.clear();
		this._monitorOverlapped.clear();
		this._monitorAcked.clear();
		this._cancelMonitorRetries();
	}

	/**
	 * Clears all open DataPipe SSE callbacks when a session or transport ends
	 * (the server tears down open pipes on disconnect, detach, and logout).
	 */
	private _clearSsePipeCallbacks(): void {
		ssePipeSessions.set(this, (ssePipeSessions.get(this) ?? 0) + 1);
		this._ssePipeCallbacks.clear();
		this._sseTraceCallbacks.clear();
	}

	/**
	 * Whether a monitor request may go out now: connected, and the server accepted this session's login.
	 *
	 * @returns True when it may.
	 */
	private _monitorRequestsGo(): boolean {
		return this.isConnected() && this._monitorSessionLive;
	}

	/**
	 * Send a type list for a monitor key to the server.
	 *
	 * @param key - The key.
	 * @param mergedTypes - The types, as the caller took them.
	 */
	private async _syncMonitor(key: MonitorKey, mergedTypes: string[]): Promise<void> {
		// Nothing goes out unless connected and the server accepted this session's login
		if (!this._monitorRequestsGo()) return;

		if ('token' in key) {
			await this._callMonitor({ types: mergedTypes }, key.token);
		} else {
			const args: Record<string, unknown> = {
				projectId: key.projectId,
				source: key.source,
				types: mergedTypes,
			};
			if (key.pipeId !== undefined) {
				args.pipeId = key.pipeId;
			}
			// teamId addresses the team's deploy run. Absent, runKind selects
			// the caller's own continuum: dev (default) or the personal @me
			// deploy run.
			if (key.teamId) {
				args.teamId = key.teamId;
			} else if (key.runKind === 'deploy') {
				args.runKind = key.runKind;
			}
			// A pinned run publishes under its own key
			if (key.version !== undefined) {
				args.version = key.version;
			}
			await this._callMonitor(args);
		}
	}

	/**
	 * Sends one rrext_monitor request the way call() does, but checks the monitor session once more after the
	 * trace callback has run, right before the write. A trace callback that ends the session (a logout) must
	 * not have the request go out after it: the server ends an unauthenticated socket that sends one. A
	 * request that does not go out resolves without an answer; its session has ended, so nothing counts it.
	 *
	 * @param args - The request's arguments.
	 * @param token - The task token, for a key that names one.
	 * @throws CommandException if the server refuses it; `code` says why, when the server sends one.
	 */
	private async _callMonitor(args: Record<string, unknown>, token?: string): Promise<void> {
		const session = this._monitorSession;
		const message = this.buildRequest('rrext_monitor', { arguments: args, token });
		this._onTrace?.(TraceType.Request, redactProtocolMessage(message));
		if (session !== this._monitorSession || !this._monitorRequestsGo()) return;
		const response = await this.request(message);
		if (response.success === false) {
			this._onTrace?.(TraceType.Error, redactProtocolMessage(response));
			throw new CommandException({ ...response, message: response.message || 'rrext_monitor failed' });
		}
		this._onTrace?.(TraceType.Success, redactProtocolMessage(response));
	}

	/**
	 * Replay all active monitor subscriptions to the server.
	 * Called automatically after reconnection.
	 *
	 * A restore the server refuses is reported on the debug channel as a
	 * failure and asked for again in the background (R403), so the key does
	 * not stay without live events until the next login: at most
	 * MONITOR_RESTORE_RETRY_ATTEMPTS times, and not at all when the refusal
	 * says asking again cannot help (MONITOR_RESTORE_FINAL_CODES). This
	 * restore replaces every retry an earlier connection left, and stops
	 * before its next key once it is superseded (clearAllMonitors, logout, a
	 * disconnect, a replaced transport or a newer restore), so it never
	 * subscribes a key again after the registry was cleared. Each answer
	 * drains its key (_monitorDrained); a refusal is moot when another request
	 * for the key landed the registry's set meanwhile (_monitorRefusalMoot).
	 */
	private async _resubscribeAllMonitors(operation: LoginLifecycleOperation): Promise<void> {
		this._cancelMonitorRetries();
		const generation = this._monitorRestoreGeneration;
		for (const keyStr of Array.from(this._monitorKeys.keys())) {
			this._assertCurrentOperation(operation);
			if (generation !== this._monitorRestoreGeneration) return;
			const key = this._monitorStringToKey(keyStr);
			const current = this._monitorKeys.get(keyStr);
			if (!key || !current || current.size === 0) continue;
			const session = this._monitorSession;
			const types = Array.from(current.keys());
			try {
				await this._sendMonitor(keyStr, key, types);
				this._monitorDrained(keyStr, key, session);
			} catch (error) {
				this._assertCurrentOperation(operation);
				if (session === this._monitorSession) {
					if (this._monitorRefusalMoot(keyStr)) this._reportMonitorOwned(keyStr, error);
					else if (generation === this._monitorRestoreGeneration && this._monitorRestoreRefused(keyStr, error, 0)) {
						this._scheduleMonitorRetry(keyStr, MONITOR_RESTORE_RETRY_FIRST_MS, 1, generation);
					}
					this._monitorDrained(keyStr, key, session, types);
				}
			}
			this._assertCurrentOperation(operation);
		}
	}

	/**
	 * Reports a refused monitor restore on the debug channel and says whether
	 * to ask again (R403). Not when the refusal's code says asking again
	 * cannot help (MONITOR_RESTORE_FINAL_CODES), and not after the last of
	 * MONITOR_RESTORE_RETRY_ATTEMPTS retries; either is reported once, as
	 * giving up until the next login.
	 *
	 * @param keyStr - The key's registry string.
	 * @param error - The refusal.
	 * @param attempt - Which retry was refused: 0 for the restore itself.
	 * @returns True when the key is to be asked for again.
	 */
	private _monitorRestoreRefused(keyStr: string, error: unknown, attempt: number): boolean {
		const code = (error as { code?: unknown } | null)?.code;
		if (typeof code === 'string' && MONITOR_RESTORE_FINAL_CODES.has(code) && (code !== 'TASK_PERMISSION_DENIED' || keyStr.startsWith(MONITOR_CONTROL_KEY_PREFIX))) {
			this._reportMonitorRestore(`Monitor ${keyStr} was not restored: ${error}; asking again cannot help (${code}), so it waits for the next login`);
			return false;
		}
		if (attempt >= MONITOR_RESTORE_RETRY_ATTEMPTS) {
			this._reportMonitorRestore(`Monitor ${keyStr} was not restored after ${attempt} attempts: ${error}; giving up until the next login`);
			return false;
		}
		this._reportMonitorRestore(`Monitor ${keyStr} was not restored: ${error}; asking again in ${this._monitorRetryDelay(attempt + 1) / 1000} s`);
		return true;
	}

	/**
	 * The wait before a retry of a refused monitor restore: 1 s, doubling, at most MONITOR_RESTORE_RETRY_MAX_MS.
	 *
	 * @param attempt - Which retry (1 for the first).
	 * @returns The wait, in ms.
	 */
	private _monitorRetryDelay(attempt: number): number {
		return Math.min(MONITOR_RESTORE_RETRY_FIRST_MS * 2 ** (attempt - 1), MONITOR_RESTORE_RETRY_MAX_MS);
	}

	/**
	 * Reports a refused restore or retry that another request for the key overtook: it landed the registry's
	 * set meanwhile and owns the key, so the refusal is not asked for again.
	 *
	 * @param keyStr - The key's registry string.
	 * @param error - The refusal.
	 */
	private _reportMonitorOwned(keyStr: string, error: unknown): void {
		this._reportMonitorRestore(`Monitor ${keyStr} was not restored: ${error}; a newer update for it went out meanwhile and owns it, so it is not asked for again`);
	}

	/**
	 * Says one line about a monitor restore on the debug channel. A caller's
	 * debug callback that throws must not end a retry (R403), so its failure
	 * is caught here and goes no further.
	 *
	 * @param message - The line.
	 */
	private _reportMonitorRestore(message: string): void {
		try {
			this.debugMessage(message);
		} catch {
			// The caller's own debug callback failed; the restore goes on without its report
		}
	}

	/**
	 * Asks for a refused monitor restore again after a wait (R403). Replaces
	 * any retry the key already has, so one key never has two; a retry from
	 * an older restore generation neither replaces nor cancels anything.
	 *
	 * @param keyStr - The key's registry string.
	 * @param delay - The wait, in ms.
	 * @param attempt - Which retry this is (1 for the first).
	 * @param generation - The restore generation the retry belongs to.
	 */
	private _scheduleMonitorRetry(keyStr: string, delay: number, attempt: number, generation: number): void {
		if (generation !== this._monitorRestoreGeneration) return;
		this._cancelMonitorRetry(keyStr);
		const retry: MonitorRetry = { attempt, generation };
		retry.timer = setTimeout(() => {
			retry.timer = undefined;
			void this._retryMonitorRestore(keyStr, retry);
		}, delay);
		this._monitorRetries.set(keyStr, retry);
	}

	/**
	 * One retry of a refused monitor restore. It stops when its entry was
	 * cancelled or replaced, when a newer restore, clearAllMonitors or the
	 * end of the session (logout, a new login, a detach, a lost or replaced
	 * transport) moved the generation on, when the key was dropped, or when
	 * the connection is gone. Its answer drains the key (_monitorDrained); a
	 * refusal is moot when another request for the key landed the registry's
	 * set meanwhile (_monitorRefusalMoot). A refusal of its own is reported and, unless _monitorRestoreRefused
	 * gives up, asked for again after the next wait. It never rejects.
	 *
	 * @param keyStr - The key's registry string.
	 * @param retry - The retry's entry, as `_monitorRetries` held it when it was scheduled.
	 */
	private async _retryMonitorRestore(keyStr: string, retry: MonitorRetry): Promise<void> {
		const live = (): boolean => this._monitorRetries.get(keyStr) === retry && retry.generation === this._monitorRestoreGeneration;
		const key = this._monitorStringToKey(keyStr);
		const current = this._monitorKeys.get(keyStr);
		if (!live() || !key || !current || current.size === 0 || !this.isConnected()) {
			if (this._monitorRetries.get(keyStr) === retry) this._monitorRetries.delete(keyStr);
			return;
		}
		const session = this._monitorSession;
		const types = Array.from(current.keys());
		try {
			await this._sendMonitor(keyStr, key, types);
			if (live()) {
				this._monitorRetries.delete(keyStr);
				this._reportMonitorRestore(`Monitor ${keyStr} restored on a retry`);
			}
			this._monitorDrained(keyStr, key, session);
		} catch (error) {
			// Still this key's current retry: not replaced, cancelled, or ended with its restore generation
			const current = live();
			if (this._monitorRetries.get(keyStr) === retry) this._monitorRetries.delete(keyStr);
			if (session !== this._monitorSession) return;
			if (this._monitorRefusalMoot(keyStr)) this._reportMonitorOwned(keyStr, error);
			else if (current && this._monitorRestoreRefused(keyStr, error, retry.attempt)) {
				this._scheduleMonitorRetry(keyStr, this._monitorRetryDelay(retry.attempt + 1), retry.attempt + 1, retry.generation);
			}
			this._monitorDrained(keyStr, key, session, types);
		}
	}

	/**
	 * Ends one key's restore retry, if it has one.
	 *
	 * @param keyStr - The key's registry string.
	 */
	private _cancelMonitorRetry(keyStr: string): void {
		const retry = this._monitorRetries.get(keyStr);
		if (!retry) return;
		if (retry.timer !== undefined) clearTimeout(retry.timer);
		this._monitorRetries.delete(keyStr);
	}

	/** Ends every restore retry and moves the generation on, so a retry already asking stops when its answer comes. */
	private _cancelMonitorRetries(): void {
		this._monitorRestoreGeneration++;
		for (const keyStr of Array.from(this._monitorRetries.keys())) this._cancelMonitorRetry(keyStr);
	}

	/**
	 * Convert a MonitorKey to a stable string for map lookup.
	 *
	 * Project keys use a JSON-array encoding because the ids are free text:
	 * a delimiter-joined string cannot round-trip a source containing the
	 * delimiter (a source like 'chat@legacy' would decode as a team scope)
	 * — and reconnect round-trips EVERY key through this pair, so a
	 * misparse silently rewrites the subscription. MUST stay symmetric
	 * with _monitorStringToKey. The string is private registry state; it
	 * never travels on the wire.
	 */
	private _monitorKeyToString(key: MonitorKey): string {
		if ('token' in key) {
			for (const k of Object.keys(key)) {
				if (!MONITOR_TOKEN_KEYS.has(k)) {
					throw new Error(`Unknown monitor key ${JSON.stringify(k)} on token subscription`);
				}
			}
			return `t:${key.token}`;
		}
		for (const k of Object.keys(key)) {
			if (!MONITOR_PROJECT_KEYS.has(k)) {
				const expected = MONITOR_KEY_HINTS[k];
				const hint = expected ? `: use ${JSON.stringify(expected)}` : '';
				throw new Error(`Unknown monitor key ${JSON.stringify(k)}${hint}`);
			}
		}
		// Canonicalize runKind to its WIRE semantics before it enters the
		// registry string, so keys that produce an identical server
		// subscription collapse to one entry (otherwise they ref-count
		// separately and the second sync clobbers the first caller's merged
		// type set).
		// A team has two spellings on the wire, its bare id and its audience
		// `=team/<id>`, and the server keeps ONE subscription for both. Kept
		// apart here they would count separately, and the first holder to
		// let go would send an empty type list that removes the
		// subscription the other still counts on.
		let teamId = key.teamId ?? '';
		if (teamId.startsWith('=team/') && teamId.indexOf('/', 6) === -1) teamId = teamId.slice(6);
		let runKind: string;
		if (teamId) {
			// A team scope is ALWAYS the deploy continuum server-side (teamId
			// wins); runKind is ignored there, so a team key WITH
			// runKind='deploy' and one WITHOUT must collapse. Clear it.
			runKind = '';
		} else {
			// Teamless: 'dev' is the default continuum and the subscribe path
			// sends runKind only for 'deploy', so a 'dev' key and a default
			// (missing) key produce an IDENTICAL subscription and MUST collapse.
			// Only 'deploy' stays distinct in slot 5; anything else would key a
			// dead slot no run ever matches — reject rather than silently fork.
			runKind = key.runKind ?? '';
			if (runKind === 'dev') runKind = '';
			if (runKind !== '' && runKind !== 'deploy') {
				throw new Error(`invalid runKind ${JSON.stringify(runKind)} — expected 'dev' or 'deploy'`);
			}
		}
		// runKind and then version ride LAST so a registry string written
		// before either existed still parses (missing element -> '' -> dev,
		// and no pinned version).
		return `p:${JSON.stringify([key.projectId, key.source, key.pipeId ?? null, teamId, runKind, key.version ?? null])}`;
	}

	/**
	 * Reverse a key-string back to a MonitorKey (for resubscribeAll).
	 */
	private _monitorStringToKey(keyStr: string): MonitorKey | null {
		if (keyStr.startsWith('t:')) {
			return { token: keyStr.slice(2) };
		}
		if (keyStr.startsWith('p:')) {
			try {
				const [projectId, source, pipeId, teamId, runKind, version] = JSON.parse(keyStr.slice(2)) as [string, string, number | null, string, string | undefined, number | null | undefined];
				return {
					projectId,
					source,
					...(pipeId !== null ? { pipeId } : {}),
					...(teamId ? { teamId } : {}),
					...(runKind === 'deploy' ? { runKind } : {}),
					...(typeof version === 'number' ? { version } : {}),
				};
			} catch {
				// A malformed registry string has no valid key — skip it.
				return null;
			}
		}
		return null;
	}

	// ============================================================================
	// TEMPLATE STORAGE MANAGEMENT (convenience wrappers using fsReadJson/fsWriteJson)
	// ============================================================================

	/**
	 * Persist a pipeline configuration as a named template in the account store.
	 *
	 * Templates are stored as JSON files under `.templates/<templateId>.json`.
	 * Saving a template with an existing ID overwrites the previous version.
	 *
	 * @param options.templateId - Unique identifier for the template (no path separators)
	 * @param options.pipeline - Pipeline configuration object to save
	 * @throws Error if templateId is invalid or pipeline is not a non-empty object
	 */
	async saveTemplate(options: { templateId: string; pipeline: Record<string, any> }): Promise<void> {
		// Validate the template ID to prevent path traversal or invalid filenames
		this.validateId(options.templateId, 'templateId');
		// Ensure the pipeline payload is a non-null object before writing
		if (!options.pipeline || typeof options.pipeline !== 'object') throw new Error('pipeline must be a non-empty object');

		// Serialise and write the pipeline under the .templates virtual directory
		await this.fsWriteJson(`.templates/${options.templateId}.json`, options.pipeline);
	}

	/**
	 * Retrieve a previously saved pipeline template from the account store.
	 *
	 * @param options.templateId - Unique identifier of the template to retrieve
	 * @returns The pipeline configuration object that was saved
	 * @throws Error if the template does not exist or templateId is invalid
	 */
	async getTemplate(options: { templateId: string }): Promise<Record<string, any>> {
		// Validate the ID before constructing the storage path
		this.validateId(options.templateId, 'templateId');

		// Read and parse the JSON file from the .templates virtual directory
		return this.fsReadJson(`.templates/${options.templateId}.json`);
	}

	/**
	 * Delete a pipeline template from the account store.
	 *
	 * @param options.templateId - Unique identifier of the template to delete
	 * @throws Error if the template does not exist or templateId is invalid
	 */
	async deleteTemplate(options: { templateId: string }): Promise<void> {
		// Validate the ID before constructing the storage path
		this.validateId(options.templateId, 'templateId');

		// Delete the JSON file from the .templates virtual directory
		await this.fsDelete(`.templates/${options.templateId}.json`);
	}

	/**
	 * List all pipeline templates stored in the account store.
	 *
	 * Reads the `.templates` directory, parses each `.json` file, and extracts
	 * a summary for each template. Files that cannot be parsed are silently
	 * skipped so a single corrupt template does not break the entire listing.
	 *
	 * @returns Array of template summaries sorted in directory-listing order.
	 *          Each entry contains the template ID, display name, source components,
	 *          and total component count.
	 */
	async getAllTemplates(): Promise<Array<{ id: string; name: string; sources: any[]; totalComponents: number }>> {
		// Fetch the list of entries under the .templates virtual directory
		const dir = await this.fsListDir('.templates');
		const templates: Array<{ id: string; name: string; sources: any[]; totalComponents: number }> = [];

		for (const entry of dir.entries) {
			// Skip directories and any non-JSON files (e.g. temp files)
			if (entry.type !== 'file' || !entry.name.endsWith('.json')) continue;
			try {
				// Derive the template ID by stripping the .json extension
				const id = entry.name.slice(0, -5);
				// Load and parse the template JSON
				const pipeline = await this.fsReadJson(`.templates/${entry.name}`);
				// Extract Source-mode components to populate the sources summary list
				const sources = (pipeline.components || []).filter((c: any) => c.config?.mode === 'Source').map((c: any) => ({ id: c.id, provider: c.provider, name: c.config?.name || c.id }));
				// Push the summary (use template ID as display name)
				templates.push({ id, name: id, sources, totalComponents: (pipeline.components || []).length });
			} catch (err) {
				// Log the failure but continue so one bad file doesn't block others
				console.debug(`[RocketRideClient] Failed to read .templates/${entry.name}:`, err);
				continue;
			}
		}

		return templates;
	}

	// ============================================================================
	// LOG STORAGE MANAGEMENT (convenience wrappers using fsReadJson/fsWriteJson)
	// ============================================================================

	/**
	 * Persist a pipeline execution log to the account store.
	 *
	 * Logs are stored under `.logs/<projectId>/<source>-<startTime>.log`.
	 * The filename is derived from `contents.body.startTime` so logs are
	 * naturally sortable by execution start time.
	 *
	 * @param options.projectId - Project identifier that owns this log
	 * @param options.source - Source component identifier the log is associated with
	 * @param options.contents - Log payload; must contain `body.startTime`
	 * @returns The generated filename (e.g. `"ingest-1714000000000.log"`)
	 * @throws Error if any ID is invalid, contents is not an object, or startTime is missing
	 */
	async saveLog(options: { projectId: string; source: string; contents: Record<string, any> }): Promise<string> {
		// Validate identifiers to prevent path traversal
		this.validateId(options.projectId, 'projectId');
		this.validateId(options.source, 'source');
		// Ensure the contents payload is a non-null object
		if (!options.contents || typeof options.contents !== 'object') throw new Error('contents must be a non-empty object');

		// startTime is required; it forms part of the filename for chronological ordering.
		// Reject anything other than a non-empty number or numeric-looking string to
		// prevent path-separator chars from slipping into the generated filename.
		const startTime = options.contents?.body?.startTime;
		if (startTime === undefined || startTime === null) throw new Error('contents must contain body.startTime');
		if (typeof startTime !== 'number' && typeof startTime !== 'string') {
			throw new Error('contents.body.startTime must be a number or string');
		}
		const startTimeStr = String(startTime);
		if (!startTimeStr || /[\\/]/.test(startTimeStr)) {
			throw new Error('contents.body.startTime must not be empty or contain path separators');
		}

		// Construct a deterministic filename from source and start time
		const filename = `${options.source}-${startTimeStr}.log`;
		// Write the log JSON to the per-project logs directory
		await this.fsWriteJson(`.logs/${options.projectId}/${filename}`, options.contents);
		return filename;
	}

	/**
	 * Retrieve a previously saved pipeline execution log from the account store.
	 *
	 * @param options.projectId - Project identifier that owns the log
	 * @param options.name - Filename of the log (as returned by saveLog)
	 * @returns The log payload that was saved
	 * @throws Error if the log does not exist or projectId is invalid
	 */
	async getLog(options: { projectId: string; name: string }): Promise<Record<string, any>> {
		// Validate the project ID before constructing the storage path
		this.validateId(options.projectId, 'projectId');
		if (!options.name) throw new Error('name is required');

		// Read and parse the log JSON from the per-project logs directory
		return this.fsReadJson(`.logs/${options.projectId}/${options.name}`);
	}

	/**
	 * Delete a pipeline execution log from the account store.
	 *
	 * @param options.projectId - Project identifier that owns the log
	 * @param options.name - Filename of the log to delete
	 * @throws Error if the log does not exist or projectId is invalid
	 */
	async deleteLog(options: { projectId: string; name: string }): Promise<void> {
		// Validate the project ID before constructing the storage path
		this.validateId(options.projectId, 'projectId');
		if (!options.name) throw new Error('name is required');

		// Delete the log file from the per-project logs directory
		await this.fsDelete(`.logs/${options.projectId}/${options.name}`);
	}

	/**
	 * List pipeline execution logs stored for a project, optionally filtered by source.
	 *
	 * Results are sorted ascending by `modified` timestamp so the oldest log
	 * appears first. The caller can page through or slice the array as needed.
	 *
	 * @param options.projectId - Project identifier whose logs to list
	 * @param options.source - Optional source component filter; when set, only logs
	 *                         whose filename starts with `<source>-` are returned
	 * @returns Array of log name and optional modified timestamp, sorted oldest-first
	 * @throws Error if projectId (or source when provided) is invalid
	 */
	async listLogs(options: { projectId: string; source?: string }): Promise<Array<{ name: string; modified?: number }>> {
		// Validate identifiers before constructing the storage path
		this.validateId(options.projectId, 'projectId');
		if (options.source) this.validateId(options.source, 'source');

		// List all entries in the per-project logs directory
		const dir = await this.fsListDir(`.logs/${options.projectId}`);
		// Keep only .log files and map to the public shape (name + modified)
		let logs = dir.entries.filter((e) => e.type === 'file' && e.name.endsWith('.log')).map((e) => ({ name: e.name, modified: e.modified }));

		// Apply optional source prefix filter when a source was specified
		if (options.source) {
			logs = logs.filter((l) => l.name.startsWith(`${options.source}-`));
		}

		// Sort ascending by modified timestamp; treat missing timestamps as epoch 0
		logs.sort((a, b) => (a.modified || 0) - (b.modified || 0));
		return logs;
	}

	// ============================================================================
	// HANDLE-BASED FILE STORE OPERATIONS
	// ============================================================================

	/**
	 * Open a file handle for reading or writing.
	 *
	 * @param path - Relative path within the account store
	 * @param mode - 'r' for read, 'w' for write (default: 'r')
	 * @param offset - Initial byte offset (read mode only)
	 * @returns Object with 'handle' (string). Read mode also includes 'size' (number).
	 */
	async fsOpen(path: string, mode: 'r' | 'w' = 'r'): Promise<{ handle: string; size?: number }> {
		this.validateStorePath(path);
		return this.call('rrext_store', { subcommand: 'fs_open', path, mode });
	}

	/**
	 * Read data from an open read handle.
	 *
	 * @param handle - Handle ID returned by fsOpen
	 * @param offset - Byte offset to read from
	 * @param length - Max bytes to read (default 4 MB). Empty Uint8Array indicates EOF.
	 * @returns The bytes read
	 */
	async fsRead(handle: string, offset: number = 0, length: number = 4_194_304): Promise<Uint8Array> {
		// Bypass call() which unwraps response.body, losing response.arguments
		// where the server places the binary data payload.
		const message = this.buildRequest('rrext_store', {
			arguments: { subcommand: 'fs_read', handle, offset, length },
		});
		this._onTrace?.(TraceType.Request, redactProtocolMessage(message));
		const response = await this.request(message);
		if (response.success === false) {
			this._onTrace?.(TraceType.Error, redactProtocolMessage(response));
			throw new Error(response.message ?? 'fs_read failed');
		}
		const traceResponse = response.arguments?.data instanceof Uint8Array ? { ...response, arguments: { ...response.arguments, data: `<${response.arguments.data.length} bytes>` } } : response;
		this._onTrace?.(TraceType.Success, redactProtocolMessage(traceResponse));
		return ((response as any).arguments?.data as Uint8Array) || new Uint8Array(0);
	}

	/**
	 * Write data to an open write handle.
	 *
	 * @param handle - Handle ID returned by fsOpen
	 * @param data - Raw bytes to write
	 * @returns Number of bytes written
	 */
	async fsWrite(handle: string, data: Uint8Array): Promise<number> {
		const body = await this.call('rrext_store', { subcommand: 'fs_write', handle, data });
		return (body as any)?.bytesWritten ?? 0;
	}

	/**
	 * Close a file handle.
	 *
	 * @param handle - Handle ID returned by fsOpen
	 * @param mode - 'r' or 'w' (must match the mode used in fsOpen)
	 * @param options - `discard`: for a write handle, end the write without committing it, so the
	 *   file keeps the content it had before the open (as the Python client's `discard`)
	 */
	async fsClose(handle: string, mode: 'r' | 'w', options?: { discard?: boolean }): Promise<void> {
		await this.call('rrext_store', { subcommand: 'fs_close', handle, mode, ...(options?.discard ? { discard: true } : {}) });
	}

	/**
	 * Upload a file to the caller's file space, written in chunks through one write handle.
	 *
	 * The file is read in chunks of `STREAM_CHUNK` bytes, as `fsWriteString`
	 * writes, and each is sent with `fsWrite` on the handle `fsOpen(path, 'w')`
	 * opened; the close commits it. The first chunk is read before the handle
	 * is opened, so a source that cannot be read (a missing path) fails with
	 * the store untouched. A failure after the open discards the handle
	 * (`fsClose(handle, 'w', { discard: true })`), so the file keeps what it had
	 * and a new one is not created.
	 *
	 * What it takes, by platform:
	 * - In a browser and in Node: a `File` or `Blob`, bytes (`Uint8Array`, a
	 *   Node `Buffer`, an `ArrayBuffer`) or a `ReadableStream` of bytes.
	 * - In Node only: a local file's path, or an async iterable of bytes (a
	 *   Node `Readable` stream).
	 *
	 * @param path - The destination: a relative path in the caller's file space, such as `.tmp/photo.png`
	 * @param file - The file (see {@link UploadSource})
	 * @returns The stored path and its size in bytes
	 * @throws Error when the path is refused, a local path is given in a browser, the file cannot be read, or a store call fails
	 *
	 * @example
	 * ```typescript
	 * const { path, size } = await client.fsUpload('.tmp/photo.png', fileInput.files[0]);
	 * ```
	 */
	async fsUpload(path: string, file: UploadSource): Promise<{ path: string; size: number }> {
		this.validateStorePath(path);
		const chunks = this._uploadChunks(file);

		// Step 1: the first chunk, read before any handle exists: a source that cannot be read leaves the store untouched
		let next = await chunks.next();
		let handle: string;
		try {
			({ handle } = await this.fsOpen(path, 'w'));
		} catch (err) {
			// The source is released (a local file is closed) before the refusal goes on; a failure
			// to release it is dropped, so the refusal is the error the caller sees
			await chunks.return(undefined).catch(() => undefined);
			throw err;
		}

		// Step 2: every chunk written on the one handle, then committed by the close
		let size = 0;
		try {
			while (!next.done) {
				await this.fsWrite(handle, next.value);
				size += next.value.length;
				next = await chunks.next();
			}
			await this.fsClose(handle, 'w');
		} catch (err) {
			// A failed upload is discarded, never committed: the file keeps what it had. The
			// source is released, and the handle is closed so it holds no write lock. A failure of
			// either is dropped, so the upload's own error is the one the caller sees
			await chunks.return(undefined).catch(() => undefined);
			try {
				await this.fsClose(handle, 'w', { discard: true });
			} catch {
				/* best-effort: the server discards a handle still open when the connection ends */
			}
			throw err;
		}
		return { path, size };
	}

	/**
	 * The bytes of an upload's source, in chunks of at most `STREAM_CHUNK` bytes.
	 *
	 * @param file - The source (see {@link UploadSource})
	 * @returns Its chunks, in order
	 * @throws Error when the source is a local path in a browser, cannot be read, or is none of the kinds taken
	 */
	private async *_uploadChunks(file: UploadSource): AsyncGenerator<Uint8Array> {
		const size = STREAM_CHUNK;
		if (typeof file === 'string') {
			// A local path: Node only, read through fs/promises loaded at run time (no Node import reaches a browser bundle)
			if (typeof window !== 'undefined') {
				throw new Error('A local path can be uploaded only in Node: in a browser, pass the File or Blob');
			}
			const fsPromises = await this._loadNodeFsPromises();
			const handle = await fsPromises.open(file, 'r');
			try {
				while (true) {
					// Each chunk gets its own buffer: the write before may still hold the last one
					const buffer = new Uint8Array(size);
					const { bytesRead } = await handle.read(buffer, 0, size, null);
					if (bytesRead === 0) break;
					yield buffer.subarray(0, bytesRead);
				}
			} finally {
				await handle.close();
			}
		} else if (file instanceof Uint8Array) {
			for (let offset = 0; offset < file.length; offset += size) {
				yield file.subarray(offset, offset + size);
			}
		} else if (file instanceof ArrayBuffer) {
			const bytes = new Uint8Array(file);
			for (let offset = 0; offset < bytes.length; offset += size) {
				yield bytes.subarray(offset, offset + size);
			}
		} else if (typeof Blob !== 'undefined' && file instanceof Blob) {
			// A File or Blob, read slice by slice: never the whole file in memory at once
			for (let offset = 0; offset < file.size; offset += size) {
				yield new Uint8Array(await file.slice(offset, offset + size).arrayBuffer());
			}
		} else if (typeof ReadableStream !== 'undefined' && file instanceof ReadableStream) {
			yield* rechunk(readableStreamPieces(file), size);
		} else if (isAsyncIterable(file)) {
			yield* rechunk(file, size);
		} else {
			throw new Error('Cannot upload this: pass a File, Blob, bytes or a stream of bytes (or, in Node, a local path)');
		}
	}

	/**
	 * Delete a file; with `options.ifVersion`, only while it is at that version.
	 *
	 * @param path - Relative path within the account store
	 * @param options - `ifVersion`: a version {@link fsReadJsonVersioned}
	 *   returned. The server then deletes the file only while it is still at
	 *   that version (a file that is gone is a mismatch too). On S3 the version
	 *   is checked and then the file deleted, not in one atomic step: a writer
	 *   that replaces the file between the two can have its file deleted. The
	 *   version is an OPAQUE string: compare it for equality only, never parse
	 *   it. A server that predates versions ignores it and deletes
	 *   unconditionally. An empty string or `null` is refused before anything
	 *   is sent: `null` means "only while no file is there" for a write, which
	 *   a delete cannot mean.
	 * @throws Error if `ifVersion` is given but is not a non-empty string
	 *   (nothing is sent)
	 * @throws CommandException if the file does not exist or the delete fails;
	 *   `code` is `STORE_VERSION_MISMATCH` when the file is at another version
	 *   or gone (the refused attempt deleted nothing)
	 */
	async fsDelete(path: string, options?: { ifVersion?: string }): Promise<void> {
		this.validateStorePath(path);
		const ifVersion: unknown = options?.ifVersion;
		// Refused here, as the Python SDK does: a server that predates versions ignores ifVersion and would delete unconditionally
		if (ifVersion !== undefined && (typeof ifVersion !== 'string' || !ifVersion)) {
			throw new Error('fsDelete: ifVersion is a version string; leave it out for an unconditional delete');
		}
		await this.call('rrext_store', ifVersion === undefined ? { subcommand: 'fs_delete', path } : { subcommand: 'fs_delete', path, ifVersion });
	}

	/**
	 * List immediate children of a directory.
	 *
	 * @param path - Relative directory path (default: account root)
	 * @returns Directory entries with name and type (file or dir)
	 */
	async fsListDir(path: string = ''): Promise<{ entries: Array<{ name: string; type: 'file' | 'dir'; size?: number; modified?: number }>; count: number }> {
		if (path) this.validateStorePath(path);
		return this.call('rrext_store', { subcommand: 'fs_list_dir', path });
	}

	/**
	 * Create a directory.
	 *
	 * @param path - Relative directory path
	 */
	async fsMkdir(path: string): Promise<void> {
		this.validateStorePath(path);
		await this.call('rrext_store', { subcommand: 'fs_mkdir', path });
	}

	/**
	 * Remove a directory.
	 *
	 * @param path - Relative directory path (a leading `/` or `\` is refused before anything is sent)
	 * @param recursive - If true, delete contents recursively (default: false)
	 * @throws Error if directory is not empty (when recursive is false) or delete fails
	 */
	async fsRmdir(path: string, recursive: boolean = false): Promise<void> {
		this.validateRelativeStorePath(path);
		await this.call('rrext_store', { subcommand: 'fs_rmdir', path, recursive });
	}

	/**
	 * Get file or directory metadata.
	 *
	 * @param path - Relative path within the account store
	 * @returns Metadata including existence, type, size (bytes), and modified epoch timestamp (for files)
	 */
	async fsStat(path: string): Promise<{ exists: boolean; type?: 'file' | 'dir'; size?: number; modified?: number }> {
		this.validateStorePath(path);
		return this.call('rrext_store', { subcommand: 'fs_stat', path });
	}

	/**
	 * Rename a file or directory.
	 *
	 * On object stores this is implemented as copy + delete. For directories,
	 * all contents are moved recursively.
	 *
	 * @param oldPath - Current relative path within the account store (a leading `/` or `\` is refused)
	 * @param newPath - New relative path within the account store (a leading `/` or `\` is refused)
	 * @throws Error if oldPath does not exist or rename fails
	 */
	async fsRename(oldPath: string, newPath: string): Promise<void> {
		this.validateRelativeStorePath(oldPath);
		this.validateRelativeStorePath(newPath);
		await this.call('rrext_store', { subcommand: 'fs_rename', old_path: oldPath, new_path: newPath });
	}

	/**
	 * Get a direct HTTP URL for accessing a file in the store.
	 *
	 * For cloud backends (S3, Azure) this returns a presigned/SAS URL.
	 * For local filesystem backends this returns a JWT-signed URL pointing
	 * at the server's `/task/fetch` endpoint.
	 *
	 * The returned URL can be used directly as `src` on `<img>`, `<video>`,
	 * `<audio>`, and `<iframe>` elements for native browser streaming.
	 *
	 * @param path - Relative path within the account store (a leading `/` or `\` is refused before anything is sent)
	 * @param expiresIn - URL validity in seconds (1 to 3600, default 3600)
	 * @param downloadName - If set, the URL forces a browser download with this
	 *   filename (`Content-Disposition: attachment`). This is the only reliable
	 *   way to control the download filename for cross-origin cloud URLs, where
	 *   the `<a download>` attribute is ignored. Omit for inline streaming.
	 * @returns A direct HTTP(S) URL to the file
	 */
	async fsGetUrl(path: string, expiresIn: number = 3600, downloadName?: string): Promise<string> {
		this.validateRelativeStorePath(path);
		const body = await this.call('rrext_store', {
			subcommand: 'fs_geturl',
			path,
			expires_in: expiresIn,
			download_name: downloadName,
		});
		return (body as any).url;
	}

	/**
	 * Batch-read many small files in one round trip.
	 *
	 * Designed for many-small-file access patterns (the App Builder's
	 * lockfile-resolved node_modules view, type manifests) where per-file
	 * open/read/close is too chatty. Missing/unreadable files are per-entry
	 * results (`ok: false`), never a call failure.
	 *
	 * @param paths - Store paths to read (max 256 per call; 32 MiB total), each relative (a leading `/` or `\` is refused before anything is sent).
	 * @returns One entry per requested path IN ORDER: `{path, ok, data?, error?}`.
	 */
	async fsReadMany(paths: string[]): Promise<Array<{ path: string; ok: boolean; data?: Uint8Array; error?: string }>> {
		// Client-side cap with a clear error before any wire traffic
		if (paths.length === 0) return [];
		if (paths.length > 256) {
			throw new Error(`fsReadMany caps at 256 paths per call (got ${paths.length})`);
		}
		for (const p of paths) this.validateRelativeStorePath(p);

		// Bypass call(): the blobs ride response.arguments.data as one binary
		// frame (4-byte big-endian length prefix per blob, in request order);
		// response.body.entries carries the per-path metadata.
		const message = this.buildRequest('rrext_store', {
			arguments: { subcommand: 'fs_read_many', paths },
		});
		this._onTrace?.(TraceType.Request, message);
		const response = await this.request(message);
		if (response.success === false) {
			this._onTrace?.(TraceType.Error, response);
			throw new Error(response.message ?? 'fs_read_many failed');
		}
		this._onTrace?.(TraceType.Success, response);

		const entries = ((response as any).body?.entries ?? []) as Array<{ path: string; size: number; ok: boolean; error?: string }>;
		const frame = ((response as any).arguments?.data as Uint8Array) || new Uint8Array(0);

		// Decode the length-prefixed frame in entry order. Every entry (failed
		// ones included) contributes one blob, so a short frame is corruption —
		// fail loudly, never return wrong bytes.
		const results: Array<{ path: string; ok: boolean; data?: Uint8Array; error?: string }> = [];
		let offset = 0;
		for (const entry of entries) {
			if (offset + 4 > frame.length) {
				throw new Error('fs_read_many frame truncated (missing length prefix)');
			}
			const len = ((frame[offset] << 24) | (frame[offset + 1] << 16) | (frame[offset + 2] << 8) | frame[offset + 3]) >>> 0;
			offset += 4;
			if (offset + len > frame.length) {
				throw new Error('fs_read_many frame truncated (payload shorter than its length prefix)');
			}
			const data = frame.slice(offset, offset + len);
			offset += len;
			results.push(entry.ok ? { path: entry.path, ok: true, data } : { path: entry.path, ok: false, error: entry.error });
		}
		if (offset !== frame.length) {
			throw new Error(`fs_read_many frame has ${frame.length - offset} trailing bytes`);
		}
		return results;
	}

	// ============================================================================
	// APP PUBLISH LADDER (rrext_deploy_app)
	// ============================================================================

	/**
	 * List an app's deployed versions, newest first (the version rail).
	 *
	 * Answered by role: the developer org sees its FULL rail (published or
	 * not); other callers see only the versions serving on rows visible to
	 * them. Each entry carries its deployment `state`, its build lifecycle
	 * (`buildStatus` — 'ok' = servable bytes exist — plus the `buildPhase`
	 * it reached and `buildEndedAt`), and the `rungs` naming the audiences
	 * serving it. No error text rides the rail: build detail is served on
	 * demand by the build-log verb. `uses` is what the version uses, absent
	 * for a version that records nothing.
	 *
	 * @param appId - App id
	 * @returns Rail entries, newest first
	 */
	async listDeployments(appId: string): Promise<Array<{ registryVersion: number; appVersion: string; sha256: string; publishedAt: number; author: string; message: string; state: string; buildStatus: string; buildPhase: string; buildEndedAt?: number | null; rungs: string[]; deletable?: boolean; uses?: ConnectionUse[] }>> {
		const body = await this.call('rrext_deploy_app', { subcommand: 'versions', appId });
		return (body as any)?.versions ?? [];
	}

	/**
	 * Submit a deployed version for store review — flips the DEPLOYMENT's own
	 * state 'private' -> 'submit' (it enters the sys.admin review queue). The
	 * review state lives on the deployment, not a binding. Developer-org and
	 * developer-namespace gated.
	 *
	 * @param appId - App id
	 * @param registryVersion - Registry version number from the rail
	 * @returns The refreshed rail entry ({registryVersion, state, ...})
	 */
	async submitApp(appId: string, registryVersion: number): Promise<{ artifact: Record<string, unknown> }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'submit', appId, version: registryVersion })) as any;
	}

	/**
	 * Withdraw a pending review — the developer's own cancel: flips the
	 * DEPLOYMENT 'submit' -> 'private' (leaves the admin queue, back to
	 * draft; history records 'withdrawn'). Only a version in 'submit'
	 * withdraws. Developer-org and developer-namespace gated, like submit.
	 *
	 * @param appId - App id
	 * @param registryVersion - Registry version number from the rail
	 * @returns The refreshed rail entry ({registryVersion, state, ...})
	 */
	async withdrawApp(appId: string, registryVersion: number): Promise<{ artifact: Record<string, unknown> }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'withdraw', appId, version: registryVersion })) as any;
	}

	/**
	 * Append a developer message to the app's review thread — the developer
	 * half of the reviewer conversation. The message rides the app's
	 * deployment history as a 'reply' row (side 'developer'), the same
	 * stream `deploy.history()` reads and the store reviewer writes to.
	 * Developer-org and developer-namespace gated, like submit.
	 *
	 * @param appId - App id
	 * @param message - The message text (server caps the length)
	 * @param registryVersion - Optional registry version the message refers to
	 * @returns `{replied: true, appId}`
	 */
	async replyApp(appId: string, message: string, registryVersion?: number): Promise<{ replied: boolean; appId: string }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'reply', appId, message, ...(registryVersion !== undefined && { version: registryVersion }) })) as any;
	}

	/**
	 * Read one version's durable server build log — the full phase-by-phase
	 * output the build worker writes beside the version's artifacts (no
	 * error text rides the rail rows or the DB). Long logs serve their tail;
	 * '' means no log exists for the version. Developer-org gated.
	 *
	 * @param appId - App id
	 * @param registryVersion - Registry version number from the rail
	 * @returns `{appId, version, log}`
	 */
	async buildLog(appId: string, registryVersion: number): Promise<{ appId: string; version: number; log: string }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'build_log', appId, version: registryVersion })) as any;
	}

	/**
	 * Bind a deployment to an audience — first publish, update, promote, and
	 * rollback are all this one verb ("repoint, never rebuild"). The binding
	 * is a pure pointer; '@public' requires the deployment be 'ready'
	 * (approved), '@me' and a team accept any non-'failed' deployment.
	 *
	 * @param appId - App id
	 * @param registryVersion - Registry version number from the rail
	 * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
	 *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
	 *                 and '@user' are refused; '@org' (org admins) is the org rung
	 * @returns The binding row ({audience, version, state, artifactState, ...}); `uses`, what the version
	 *          uses, and `unavailable`, the entries of `uses` no connection at the audience's levels provides,
	 *          each with its `reason` (a warning: the publish went ahead; `deploy.uses()` asks the same before
	 *          the publish). Both absent for a version that records nothing;
	 *          `unavailable` also when the server could not check
	 */
	async publishApp(appId: string, registryVersion: number, target: string): Promise<{ publish: Record<string, unknown>; uses?: ConnectionUse[]; unavailable?: UnavailableUse[] }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'publish', appId, version: registryVersion, target })) as any;
	}

	/**
	 * Remove an audience binding — the app stops serving to that audience.
	 * SOFT: the registry versions and the audit history survive; publishing
	 * to the audience again revives it.
	 *
	 * @param appId - App id
	 * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
	 *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
	 *                 and '@user' are refused; '@org' (org admins) is the org rung
	 * @returns The final binding row (state 'removed')
	 */
	async removeAppPublish(appId: string, target: string): Promise<{ publish: Record<string, unknown> }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'remove', appId, target })) as any;
	}

	/**
	 * Disable an audience binding — serving stops, but the row STAYS in the
	 * where-live listing marked disabled (a visible off switch), unlike
	 * remove which hides it. Publishing any version to the rung re-enables
	 * the binding.
	 *
	 * @param appId - App id
	 * @param target - '@me', '@<team>' (a team of yours by name), '@public', or an audience a row or the
	 *                 ConnectResult carried ('=team/<tid>'), passed back unchanged. The retired '@team/...'
	 *                 and '@user' are refused; '@org' (org admins) is the org rung
	 * @returns The binding row (state 'disabled')
	 */
	async disableAppPublish(appId: string, target: string): Promise<{ publish: Record<string, unknown> }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'disable', appId, target })) as any;
	}

	/**
	 * The reverse index: which audiences serve which version of an app.
	 *
	 * @param appId - App id
	 * @returns Pin rows ({rung, handle, audience, version, appVersion, state, deployedAt}): show `handle`,
	 *          pass `audience` back unchanged as the publish/remove target. A server that reports
	 *          serving adds `enabled` (the binding is not disabled), `serving` plus `reason` ('' when
	 *          serving, else why not) and `servesYou` (the one pin the caller's own resolution picks)
	 */
	async whereApp(appId: string): Promise<Array<{ rung: string; handle: string; audience: string; version: number; appVersion: string; state: string; deployedAt?: number; enabled?: boolean; serving?: boolean; reason?: string; servesYou?: boolean }>> {
		const body = await this.call('rrext_deploy_app', { subcommand: 'where', appId });
		return (body as any)?.pins ?? [];
	}

	/**
	 * Wait for one app version's server build to finish — deploying returns
	 * at once with `buildStatus: 'queued'`, and publish/submit/serve all
	 * gate on a finished ('ok') build. Polls the version rail. A version with
	 * no build at all (a pipeline) has nothing to wait for.
	 *
	 * @param appId - App id
	 * @param registryVersion - Registry version number from the rail
	 * @param options.timeoutMs - Give up after this long (default 10 minutes)
	 * @param options.intervalMs - Poll interval (default 3 seconds)
	 * @param options.onStatus - Called whenever the build status changes, without being awaited
	 *   (an async one's rejection is reported on the debug channel)
	 * @returns The version's rail entry once its build is 'ok', or at once when it has no build
	 * @throws Error when the build or the deploy failed, the version is unknown, or the wait timed out
	 */
	async waitForAppBuild(appId: string, registryVersion: number, options: { timeoutMs?: number; intervalMs?: number; onStatus?: (status: string) => void } = {}): Promise<Awaited<ReturnType<RocketRideClient['listDeployments']>>[number]> {
		const deadline = Date.now() + (options.timeoutMs ?? 10 * 60 * 1000);
		let lastStatus = '';
		for (;;) {
			const row = (await this.listDeployments(appId)).find((r) => r.registryVersion === registryVersion);
			if (!row) throw new Error(`Version ${registryVersion} of ${appId} not found`);
			if (row.buildStatus !== lastStatus) {
				lastStatus = row.buildStatus;
				// Not awaited: an async hook's rejection is observed and reported, never left unhandled
				if (options.onStatus) observeRejection(options.onStatus(lastStatus), (reason) => this.debugMessage(`Error in user onStatus handler: ${reason}`));
			}
			if (row.buildStatus === 'failed') {
				throw new Error(`Version ${registryVersion} of ${appId} failed its server build — read it with buildLog(appId, ${registryVersion})`);
			}
			// It never reached a build, so there is no log to read
			if (row.state === 'failed') throw new Error(`Version ${registryVersion} of ${appId} failed to deploy — deploy it again`);
			if (row.buildStatus === 'ok' || !row.buildStatus) return row;
			if (Date.now() >= deadline) {
				throw new Error(`Timed out waiting for version ${registryVersion} of ${appId} to build (status '${row.buildStatus}')`);
			}
			await new Promise((resolve) => setTimeout(resolve, options.intervalMs ?? 3000));
		}
	}

	/**
	 * The caller org's developer namespace — the `<developerId>` half of
	 * every app id it owns. Readable on both editions (OSS answers the
	 * fixed namespace its sessions carry; there is no Stripe Connect there).
	 *
	 * @param options - Optional request settings.
	 * @param options.timeout - Per-request timeout in ms; on expiry the request
	 *   rejects and is dropped from the pending table, so a late reply is ignored.
	 * @returns `{developerId, stripeAccountId, stripeAccountStatus}`;
	 *   `developerId` is null until an org admin registers one
	 */
	async developerStatus(options?: { timeout?: number }): Promise<{ developerId: string | null; stripeAccountId: string | null; stripeAccountStatus: string }> {
		return (await this.call('rrext_deploy_app', { subcommand: 'developer_status' }, options)) as any;
	}

	/**
	 * Claim the caller org's developer id slug (org.admin, self-service,
	 * SaaS only). Apps are then created as `<developerId>.<name>` and can
	 * publish beyond the workspace.
	 *
	 * @param developerId - The slug to claim (lowercase letters/underscores)
	 * @param options - Optional request settings.
	 * @param options.timeout - Per-request timeout in ms; on expiry the request
	 *   rejects and is dropped from the pending table (the claim may still land
	 *   on the server, so callers should re-check developerStatus()).
	 * @returns The server's registration record
	 */
	async registerDeveloper(developerId: string, options?: { timeout?: number }): Promise<Record<string, unknown>> {
		return (await this.call('rrext_deploy_app', { subcommand: 'developer_register', developerId }, options)) as any;
	}

	// (appEntry is RETIRED: versions serve from stable constructed URLs —
	// /apps/<appId>/v<N>/remoteEntry.js — with entitlement enforced per
	// request by the serve route, so there is nothing to mint.)

	// ============================================================================
	// CONVENIENCE WRAPPERS (text/JSON over binary, handle open/close internally)
	// ============================================================================

	/** Read a file as a UTF-8 string. */
	async fsReadString(path: string): Promise<string> {
		const { handle } = await this.fsOpen(path, 'r');
		try {
			const chunks: Uint8Array[] = [];
			let offset = 0;
			while (true) {
				const chunk = await this.fsRead(handle, offset);
				if (chunk.length === 0) break;
				chunks.push(chunk);
				offset += chunk.length;
			}
			const total = new Uint8Array(offset);
			let pos = 0;
			for (const chunk of chunks) {
				total.set(chunk, pos);
				pos += chunk.length;
			}
			return new TextDecoder().decode(total);
		} finally {
			await this.fsClose(handle, 'r');
		}
	}

	/**
	 * Write a UTF-8 string to a file.
	 *
	 * The write is saved by its close: a write handle still open when the
	 * connection ends is discarded by the server, and the file keeps its
	 * previous content.
	 *
	 * The text goes out in writes of at most `STREAM_CHUNK` bytes on the one
	 * handle. A single write of the whole text could be over the transport's
	 * message limit, which refuses it before anything is sent; the handle,
	 * already open, was then closed with nothing written, and that close
	 * replaced the file with an empty one.
	 *
	 * @param path - Relative path within the account store
	 * @param text - The file's new content
	 * @throws Error when a store call fails
	 */
	async fsWriteString(path: string, text: string): Promise<void> {
		// Encoded before the handle is opened: a failure here leaves no handle to commit
		const data = new TextEncoder().encode(text);
		const { handle } = await this.fsOpen(path, 'w');
		try {
			// At least one write, so an empty text is sent as it always was
			let offset = 0;
			do {
				await this.fsWrite(handle, data.subarray(offset, offset + STREAM_CHUNK));
				offset += STREAM_CHUNK;
			} while (offset < data.length);
			await this.fsClose(handle, 'w');
		} catch (err) {
			// A failed write is still closed, which commits what reached the server.
			// The client API has no verb that drops a write handle; one left open
			// would hold the path's write lock for the rest of this connection (the
			// server discards it, unsaved, only when the connection ends)
			try {
				await this.fsClose(handle, 'w');
			} catch {
				/* best-effort */
			}
			throw err;
		}
	}

	/**
	 * Read a JSON file.
	 *
	 * ONE round trip (`fs_get_json`), not open/read/close — see
	 * {@link fsWriteJson} for why that matters.
	 *
	 * @param path - Relative path within the account store
	 * @returns The parsed value
	 */
	async fsReadJson<T = any>(path: string): Promise<T> {
		this.validateStorePath(path);
		const body = await this.call('rrext_store', { subcommand: 'fs_get_json', path });
		return body.value as T;
	}

	/**
	 * Read a JSON file with the version of exactly what was read.
	 *
	 * ONE round trip, like {@link fsReadJson}. Pass the version back as
	 * `ifVersion` to {@link fsWriteJson} / {@link fsWriteJsonVersioned} (or
	 * {@link fsDelete}) to have the server refuse the write when another
	 * writer changed the file in between.
	 *
	 * The version is an OPAQUE string: whatever the server's storage backend
	 * uses (an object store's ETag, a filesystem modification time). Compare
	 * it for equality only and never parse it.
	 *
	 * @param path - Relative path within the account store
	 * @returns The parsed value, and its version. The `version` KEY says
	 *   whether the server has versions: a server that does always answers
	 *   it (a string, or `null` when it has none to tell for this file), and
	 *   a server that predates versions never does, so `version` is then
	 *   absent (`'version' in result` is false). Absent means writes to that
	 *   server are never conditional.
	 */
	async fsReadJsonVersioned<T = any>(path: string): Promise<{ value: T; version?: string | null }> {
		this.validateStorePath(path);
		const body = await this.call('rrext_store', { subcommand: 'fs_get_json', path, withVersion: true });
		if (!body || !('version' in body)) return { value: body?.value as T };
		const version = body.version;
		return { value: body.value as T, version: typeof version === 'string' && version ? version : null };
	}

	/**
	 * Write an object as JSON.
	 *
	 * ONE round trip (`fs_put_json`). The handle sequence — fs_open,
	 * fs_write, fs_close — takes three round trips, and its write is saved
	 * only by its fs_close: one still open when the connection ends is
	 * discarded. A single request writes the whole document or nothing; one
	 * that never arrives leaves the file exactly as it was.
	 *
	 * The whole value travels in that one message, so this is for complete
	 * documents (it always was — the object is serialised in full either
	 * way). Large payloads still belong on the streaming handle API.
	 *
	 * `options.ifVersion` makes the write conditional, as for
	 * {@link fsWriteJsonVersioned}, which also returns the file's new version.
	 *
	 * @param path - Relative path within the account store
	 * @param obj - Any JSON-serialisable value
	 * @param options - `ifVersion`: see {@link fsWriteJsonVersioned}
	 * @throws CommandException when the write fails; `code` is
	 *   `STORE_VERSION_MISMATCH` when the `ifVersion` condition did not hold
	 *   (the refused attempt wrote nothing; an earlier request whose answer
	 *   was lost, or on S3 an earlier attempt of the same call, may already
	 *   have stored the bytes, and another writer may since have replaced them)
	 */
	async fsWriteJson(path: string, obj: any, options?: { ifVersion?: string | null }): Promise<void> {
		await this.fsWriteJsonVersioned(path, obj, options);
	}

	/**
	 * Write an object as JSON in ONE round trip and return the file's new version.
	 *
	 * @param path - Relative path within the account store
	 * @param obj - Any JSON-serialisable value
	 * @param options - `ifVersion`: left out (or undefined), the write
	 *   replaces whatever is there, as {@link fsWriteJson} always has. A version
	 *   string (as {@link fsReadJsonVersioned} returned it): only while the file
	 *   is still at that version. `null`: only while no file is there. The
	 *   server decides atomically (on a filesystem store, among the writers
	 *   that take the store's lock, which the versioned calls do). The version
	 *   is an OPAQUE string: compare it for equality only, never parse it.
	 * @returns Three different answers:
	 *   - a string: the file's new version;
	 *   - `null`: the server has versions but none to tell for this write (an
	 *     unconditional write, or a create whose bytes another writer replaced
	 *     already or that could not be read back). A caller that conditions
	 *     its next write reads the version first;
	 *   - `undefined`: the server predates versions. It also ignored
	 *     `ifVersion` and wrote unconditionally, so nothing written to it is
	 *     conditional; a caller that must not overwrite reads before writing.
	 * @throws CommandException when the write fails; `code` is
	 *   `STORE_VERSION_MISMATCH` when the `ifVersion` condition did not hold
	 *   (the refused attempt wrote nothing; an earlier request whose answer
	 *   was lost, or on S3 an earlier attempt of the same call, may already
	 *   have stored the bytes, and another writer may since have replaced them)
	 */
	async fsWriteJsonVersioned(path: string, obj: any, options?: { ifVersion?: string | null }): Promise<string | null | undefined> {
		this.validateStorePath(path);
		const ifVersion = options?.ifVersion;
		const body = await this.call('rrext_store', ifVersion === undefined ? { subcommand: 'fs_put_json', path, value: obj } : { subcommand: 'fs_put_json', path, value: obj, ifVersion });
		if (!body || !('version' in body)) return undefined;
		const version = body.version;
		return typeof version === 'string' && version ? version : null;
	}

	// ============================================================================
	// PATH AND ID VALIDATION
	// ============================================================================

	/**
	 * Characters that are illegal in store paths and IDs on all supported
	 * platforms (Windows, Linux, macOS, and object-storage back-ends).
	 *
	 * `\x00` is the null byte; the rest are shell/filesystem metacharacters
	 * that would cause ambiguous or dangerous behaviour in path construction.
	 */
	private static readonly INVALID_PATH_CHARS = new Set(['*', '?', '<', '>', '|', '"', '\x00']);

	/**
	 * Validate a path intended for the account file store.
	 *
	 * Splits the path on `/` (after normalising backslashes) and checks every
	 * segment for path-traversal attempts (`..`) and forbidden characters.
	 * Empty segments (from leading/trailing/double slashes) are skipped: the
	 * server drops leading slashes, so `/docs/a.txt` names `docs/a.txt` under
	 * the store root, as it does from the Python client.
	 *
	 * @param path - Path to validate (e.g. `.templates/my-pipe.pipe`)
	 * @throws Error if any segment is `..` or contains illegal characters
	 */
	private validateStorePath(path: string): void {
		// Normalise Windows-style backslashes to forward slashes before splitting
		for (const segment of path.replace(/\\/g, '/').split('/')) {
			// Reject parent-directory traversal attempts in any position of the path
			if (segment === '..') throw new Error(`Path traversal not allowed: ${path}`);
			// Only validate non-empty segments (empty ones arise from leading/trailing slashes)
			if (segment) {
				for (const ch of segment) {
					// Reject forbidden metacharacters and ASCII control characters (< 0x20)
					if (RocketRideClient.INVALID_PATH_CHARS.has(ch) || ch.charCodeAt(0) < 0x20) {
						throw new Error(`Path contains invalid characters: ${path}`);
					}
				}
			}
		}
	}

	/**
	 * Validate a store path for the verbs that refuse a leading slash.
	 *
	 * `fsRmdir`, `fsRename`, `fsGetUrl` and `fsReadMany` take only a path
	 * written relative to the store root, as the Python client's
	 * `_validate_relative_path` does for the same verbs: a path that starts at
	 * a slash is refused before anything is sent. Every other check is
	 * {@link validateStorePath}'s.
	 *
	 * @param path - Path to validate (e.g. `reports/2026`)
	 * @throws Error if the path starts with `/` or `\`, or fails {@link validateStorePath}
	 */
	private validateRelativeStorePath(path: string): void {
		// A leading slash is refused here, before the per-segment checks
		if (path.startsWith('/') || path.startsWith('\\')) {
			throw new Error(`Path must be relative (got ${path})`);
		}
		this.validateStorePath(path);
	}

	/**
	 * Validate a single identifier (projectId, source, templateId, etc.) used
	 * to construct store paths.
	 *
	 * IDs must be non-empty strings that contain no path separators and no
	 * characters from the forbidden set. This prevents an ID from escaping its
	 * intended directory when interpolated into a path.
	 *
	 * @param value - The identifier string to validate
	 * @param name - Human-readable field name used in error messages (e.g. `"projectId"`)
	 * @throws Error if value is empty, contains path separators, or contains illegal characters
	 */
	private validateId(value: string, name: string): void {
		// Require a non-empty value
		if (!value) throw new Error(`${name} is required`);
		// Reject forward and backward slashes to prevent path injection
		if (value.includes('/') || value.includes('\\')) throw new Error(`${name} must not contain path separators`);
		// Reject any forbidden metacharacter or ASCII control character
		for (const ch of value) {
			if (RocketRideClient.INVALID_PATH_CHARS.has(ch) || ch.charCodeAt(0) < 0x20) {
				throw new Error(`${name} contains invalid characters: ${value}`);
			}
		}
	}

	// ============================================================================
	// DASHBOARD METHODS
	// ============================================================================

	/**
	 * Retrieve a server dashboard snapshot.
	 *
	 * Returns the current state of all connections, tasks, and aggregate
	 * metrics from the server. Requires 'task.monitor' permission.
	 *
	 * @returns DashboardResponse containing overview, connections, and tasks
	 */
	async getDashboard(): Promise<DashboardResponse> {
		return this.call<DashboardResponse>('rrext_dashboard', {});
	}

	/**
	 * Build the wire arguments for a rrext_list_* command from a page request.
	 *
	 * Only supplied fields are forwarded, so server defaults (page 1, size 50,
	 * default sort) apply when the caller omits them.
	 *
	 * @param req - The list page request (already in wire naming, e.g. page_size)
	 * @returns The wire argument record for RocketRideClient.call
	 */
	private buildListArgs(req: ListPageRequest): Record<string, unknown> {
		const args: Record<string, unknown> = {};
		// Forward each convention argument only when the caller provided it
		if (req.page !== undefined) args.page = req.page;
		if (req.page_size !== undefined) args.page_size = req.page_size;
		if (req.search !== undefined) args.search = req.search;
		if (req.sort !== undefined) args.sort = req.sort;
		if (req.filters !== undefined) args.filters = req.filters;
		return args;
	}

	/**
	 * Retrieve one page of the caller's active connections (platform list-API
	 * convention). Rows carry the same shape as the dashboard's connections
	 * list; the default sort is connectedAt ascending (registration order,
	 * matching the dashboard) with the monotonic id as tiebreak.
	 * Requires 'task.monitor' permission.
	 *
	 * @param req - Paging, search, sort, and filter arguments (all optional)
	 * @returns The standard { rows, total, page, pageSize } envelope
	 */
	async listConnections(req: ListPageRequest = {}): Promise<ListConnectionsResponse> {
		return this.call<ListConnectionsResponse>('rrext_list_connections', this.buildListArgs(req));
	}

	/**
	 * Retrieve one page of the caller's tasks (platform list-API convention).
	 * Rows carry the same shape as the dashboard's tasks list; the default
	 * sort is startTime ascending (creation order, matching the dashboard)
	 * with the task id as tiebreak. Requires 'task.monitor' permission.
	 *
	 * @param req - Paging, search, sort, and filter arguments (all optional)
	 * @returns The standard { rows, total, page, pageSize } envelope
	 */
	async listTasks(req: ListPageRequest = {}): Promise<ListTasksResponse> {
		return this.call<ListTasksResponse>('rrext_list_tasks', this.buildListArgs(req));
	}

	// ============================================================================
	// CPROFILE PROFILING
	// ============================================================================

	/**
	 * Start a cProfile profiling session on the server process or a pipeline.
	 *
	 * @param target  - Control id to profile that control's engine subprocess, or
	 *                  undefined/null to profile the server process itself.
	 * @param session - Optional human-readable session name.
	 * @returns Status object with session info and start time. If a session is
	 *          already active, status is 'error' with a message instead.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileStart(target?: string | null, session?: string): Promise<CProfileStatusResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		if (session) args.session = session;
		return this.call<CProfileStatusResponse>('rrext_cprofile_start', args);
	}

	/**
	 * Stop the active cProfile profiling session.
	 *
	 * @param target - Control id if profiling a pipeline, or undefined for server.
	 * @param session - Optional expected session name; when provided, the server
	 *          refuses to stop a different active session.
	 * @returns Result with session name and runtime. With no active session, or a
	 *          server-process session another connection started, status is
	 *          'error' with a message instead.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileStop(target?: string | null, session?: string | null): Promise<CProfileStopResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		if (session) args.session = session;
		return this.call<CProfileStopResponse>('rrext_cprofile_stop', args);
	}

	/**
	 * Get the current cProfile profiling status.
	 *
	 * @param target - Control id if querying a pipeline, or undefined for server.
	 * @returns Status indicating active/inactive, owner, runtime.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileStatus(target?: string | null): Promise<CProfileStatusResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		return this.call<CProfileStatusResponse>('rrext_cprofile_status', args);
	}

	/**
	 * Get the full cProfile report from the last completed session.
	 *
	 * @param target - Control id if querying a pipeline, or undefined for server.
	 * @returns Object containing the full pstats text report, or a placeholder
	 *          message when no session has completed.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileReport(target?: string | null): Promise<CProfileReportResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		return this.call<CProfileReportResponse>('rrext_cprofile_report', args);
	}

	/**
	 * Get a structured call tree from the last completed profiling session.
	 *
	 * Returns a hierarchical JSON tree suitable for flame graph, sunburst,
	 * and icicle visualisations.  Supports optional depth and minimum
	 * percentage pruning parameters.
	 *
	 * @param target   - Control id if querying a pipeline, or undefined for server.
	 * @param maxDepth - Maximum tree depth (default 50).
	 * @param minPct   - Minimum cumtime percentage threshold (default 0.1).
	 * @param includeSystem - Keep stdlib/system functions in the tree (server default true).
	 * @param thread   - Thread id from cprofileThreads() for that thread alone;
	 *                   all threads merged when omitted.
	 * @returns Object containing the tree root, functions (exact per-function
	 *          totals; absent from older servers), total_time, and total_calls.
	 *          With no completed session, tree is null and error holds the message.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileReportTree(target?: string | null, maxDepth?: number, minPct?: number, includeSystem?: boolean, thread?: number | null): Promise<CProfileReportTreeResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		if (maxDepth !== undefined) args.max_depth = maxDepth;
		if (minPct !== undefined) args.min_pct = minPct;
		if (includeSystem !== undefined) args.include_system = includeSystem;
		// 0 is a real thread id, so test for absence rather than truthiness
		if (thread !== undefined && thread !== null) args.thread = thread;
		return this.call<CProfileReportTreeResponse>('rrext_cprofile_report_tree', args);
	}

	/**
	 * List the threads profiled in the last completed session.
	 *
	 * @param target - Control id if querying a pipeline, or undefined for server.
	 * @returns Object containing the threads, busiest first. With no completed
	 *          session, threads is empty and error holds the message.
	 * @throws Error if the caller lacks task.control, or the target is not a
	 *         task the caller may control.
	 */
	async cprofileThreads(target?: string | null): Promise<CProfileThreadsResponse> {
		const args: Record<string, unknown> = {};
		if (target) args.target = target;
		return this.call<CProfileThreadsResponse>('rrext_cprofile_threads', args);
	}

	// ============================================================================
	// CONTEXT MANAGER SUPPORT - Python-style async context manager
	// ============================================================================

	/**
	 * Async disposal support for 'await using' pattern.
	 * Equivalent to Python's __aexit__
	 */
	async [Symbol.asyncDispose](): Promise<void> {
		await this.disconnect();
	}

	/**
	 * Static factory method for automatic connection management.
	 * Equivalent to Python's async with pattern
	 */
	static async withConnection<T>(config: RocketRideClientConfig, callback: (client: RocketRideClient) => Promise<T>): Promise<T> {
		const client = new RocketRideClient(config);
		try {
			await client.connect(config.auth);
			return await callback(client);
		} finally {
			await client.disconnect();
		}
	}

	// ============================================================================
	// SERVICES METHODS
	// ============================================================================

	/**
	 * Retrieve all service summaries from the server.
	 *
	 * Returns the server's cached service catalog: one SUMMARY per service
	 * with the display fields (title, classType, lanes, ...) plus a
	 * deduplicated icon table (`icons`) that each summary's `icon` id
	 * points into. A summary also carries `credentials` (the credential
	 * type the node runs on) or `secrets` (the settings of its own config
	 * that hold a secret) when they apply. Configuration schema is not
	 * included — call {@link getService} for one node's full definition.
	 *
	 * @returns Promise resolving to `{ services, icons, version }` where
	 *          services maps service names to their summaries
	 * @throws Error if the request fails or server returns an error
	 *
	 * @example
	 * ```typescript
	 * // Get all available services
	 * const { services, icons } = await client.getServices();
	 *
	 * // List available service names
	 * for (const name of Object.keys(services)) {
	 *   console.log(`Available service: ${name}`);
	 * }
	 *
	 * // Render a node's icon
	 * const iconId = services['rocketride.ocr']?.icon;
	 * if (iconId && icons?.[iconId]) {
	 *   renderSvg(icons[iconId]);
	 * }
	 * ```
	 */
	async getServices(): Promise<ServicesResponse> {
		return this.call<ServicesResponse>('rrext_services', {});
	}

	/**
	 * Retrieve a specific service's FULL definition from the server.
	 *
	 * Returns the complete definition for one service (connector) by name:
	 * the summary fields plus the dynamic configuration sections (schema +
	 * UI schema per section) the configure panel needs.
	 *
	 * @param service - Full name of the service to retrieve (e.g., 'rocketride.ocr', 'rocketride.embedding_openai', 'rocketride.chat')
	 * @returns Promise resolving to the service definition
	 * @throws Error if the request fails or server returns an error — an
	 *         unknown service name is an error, not an undefined result
	 *
	 * @example
	 * ```typescript
	 * // Get OCR service definition (config sections included)
	 * const ocr = await client.getService('rocketride.ocr');
	 * console.log('OCR sections:', Object.keys(ocr));
	 * ```
	 */
	async getService(service: string): Promise<ServiceDefinition> {
		if (!service) {
			throw new Error('Service name is required');
		}

		return this.call<ServiceDefinition>('rrext_services', { service });
	}

	// ============================================================================
	// ADDITIONAL CONVENIENCE METHODS
	// ============================================================================

	/**
	 * Get connection information (TypeScript-specific convenience)
	 */
	getConnectionInfo(): {
		connected: boolean;
		transport: string;
		uri: string;
	} {
		return {
			connected: this.isConnected(),
			transport: 'WebSocket',
			uri: this._uri,
		};
	}

	/**
	 * Get API key (for debugging/validation)
	 */
	getApiKey(): string | undefined {
		return this._apikey;
	}

	// ============================================================================
	// ACCOUNT, BILLING & DEPLOY NAMESPACES
	// ============================================================================

	/**
	 * Lazily-initialised account API namespace.
	 *
	 * Provides typed methods for managing the authenticated user's profile,
	 * API keys, organization, members, and teams.
	 *
	 * @example
	 * ```typescript
	 * const profile = await client.account.getProfile();
	 * ```
	 */
	get account(): AccountApi {
		if (!this._account) {
			this._account = new AccountApi(this);
		}
		return this._account;
	}

	/**
	 * Lazily-initialised billing API namespace.
	 *
	 * Provides typed methods for managing subscriptions, Stripe checkout
	 * sessions, billing portal access, and compute credit wallets.
	 *
	 * @example
	 * ```typescript
	 * const details = await client.billing.getDetails(orgId);
	 * ```
	 */
	get billing(): BillingApi {
		if (!this._billing) {
			this._billing = new BillingApi(this);
		}
		return this._billing;
	}

	/**
	 * Lazily-initialised credentials API namespace: the signed-in person's
	 * connections. A node names its connection in its config
	 * (`"connection": "<name>"`); a run finds that name as the caller's own,
	 * else their home team's, else the organization's.
	 *
	 * @example
	 * ```typescript
	 * // Add a connection a node can name, then see which one each name finds for you.
	 * await client.credentials.create({ type: 'anthropic', scope: 'user', name: 'Anthropic', secretFields: { apikey } });
	 * const used = (await client.credentials.list({ type: 'anthropic' })).filter((c) => c.used);
	 * ```
	 */
	get credentials(): CredentialsApi {
		if (!this._credentials) {
			this._credentials = new CredentialsApi(this);
		}
		return this._credentials;
	}

	/**
	 * Lazily-initialised consent API namespace: a connection owner's answers.
	 * A start that would hand a connection to an agent from another
	 * organization, or to a node that is not a platform node, before its owner
	 * allowed it is refused with the question (`DAPException.consent`).
	 *
	 * @example
	 * ```typescript
	 * // Allow what a refused start asked, then start again.
	 * await client.consent.answer(ConsentApi.answerFor(err.consent));
	 * const { grants, requests } = await client.consent.list();
	 * ```
	 */
	get consent(): ConsentApi {
		if (!this._consent) {
			this._consent = new ConsentApi(this);
		}
		return this._consent;
	}

	/**
	 * Lazily-initialised database API namespace.
	 *
	 * Provides direct SQL/Cypher execution against database pipelines, bypassing
	 * the LLM translation layer that {@link RocketRideClient.chat} uses.
	 *
	 * @example
	 * ```typescript
	 * const result = await client.database.query({ token, sql: 'SELECT 1' });
	 * ```
	 */
	get database(): DatabaseApi {
		if (!this._database) {
			this._database = new DatabaseApi(this);
		}
		return this._database;
	}

	/**
	 * Lazily-initialised deploy API namespace (teams-as-environments).
	 *
	 * Deploy immutable versions of any kind onto the org registry (the one
	 * rail door), point teams at them (promotion and rollback alike),
	 * schedule sources, and read the audit history.
	 *
	 * @example
	 * ```typescript
	 * const { artifact } = await client.deploy.add({ pipeline, comment: 'v2' });
	 * // A team by name, or a row's `audience` (=team/<tid>) as the server returned it
	 * await client.deploy.deploy('proj-1', artifact.version!, '@Staging');
	 * ```
	 */
	get deploy(): DeployApi {
		if (!this._deploy) {
			this._deploy = new DeployApi(this);
		}
		return this._deploy;
	}

	/**
	 * Run-log API namespace — chapters, ranged reads, and deletion over the
	 * per-task event continuum.
	 *
	 * @example
	 * ```typescript
	 * // Own dev stream; add teamId to address a team's deploy continuum.
	 * const stream = { projectId: 'proj', source: 'chat_1' };
	 * const { chapters } = await client.log.chapters(stream);
	 * const { events } = await client.log.read(stream, { fromSeq: chapters[0].beginSeq });
	 * ```
	 */
	get log(): LogApi {
		if (!this._log) {
			this._log = new LogApi(this);
		}
		return this._log;
	}

	// ============================================================================
	// CALL — PUBLIC DAP COMMAND INTERFACE
	// ============================================================================

	/**
	 * Send a DAP request and close a transport the server is already terminating
	 * after refusing an unauthenticated command.
	 */
	async request(message: DAPMessage, timeout?: number): Promise<DAPMessage> {
		const transport = this._transport;
		const response = await super.request(message, timeout);
		// The server ends an unauthenticated connection immediately after answering
		// 'Not authenticated' to any command other than auth or rrext_public_*.
		// Close it locally so an immediate recovery login()/connect() opens a fresh
		// socket instead of writing its credential into the closing one.
		if (
			response.success === false &&
			response.message === 'Not authenticated' &&
			message.command !== 'auth' &&
			!message.command?.startsWith('rrext_public_') &&
			!this._authenticated &&
			transport &&
			this._transport === transport
		) {
			await transport.disconnect();
		}
		return response;
	}

	/**
	 * Sends a DAP command, unwraps the response body, and throws on failure.
	 *
	 * This is the single public entry point for all typed DAP operations.
	 * The {@link AccountApi} and {@link BillingApi} namespaces delegate here.
	 *
	 * If an `onTrace` callback was provided in the constructor config, it is
	 * invoked before the request (TraceType.Request) and after completion
	 * (TraceType.Success or TraceType.Error).
	 *
	 * @param command - DAP command name (e.g. "rrext_account_me").
	 * @param args    - Key/value arguments forwarded in the request.
	 * @param options - Optional token (for task-scoped calls) and timeout in ms.
	 * @returns The `body` field of a successful DAP response.
	 * @throws CommandException if the server signals failure; `code` says why, when the server sends one.
	 */
	async call<T = any>(command: string, args?: Record<string, unknown>, options?: { token?: string; timeout?: number }): Promise<T> {
		// Build the raw DAP request
		const message = this.buildRequest(command, {
			arguments: args,
			token: options?.token,
		});

		// Trace: outbound request
		this._onTrace?.(TraceType.Request, redactProtocolMessage(message));

		const response = await this.request(message, options?.timeout);

		// Throw on server-reported failure
		if (response.success === false) {
			this._onTrace?.(TraceType.Error, redactProtocolMessage(response));
			throw new CommandException({ ...response, message: response.message || `${command} failed` });
		}

		// Trace: success response
		this._onTrace?.(TraceType.Success, redactProtocolMessage(response));

		// Unwrap the body envelope
		return (response.body ?? response) as T;
	}

	/**
	 * Invoke a @tool_function on a pipeline node.
	 *
	 * Sends a `tool` subcommand through the DAP data connection.  The server
	 * borrows a pipeline instance from the pool, dispatches the tool call
	 * through the control plane, and returns the result directly — no
	 * Question, Answer, or SSE overhead.
	 *
	 * A standalone tool call is a binding of its own: it resolves the address
	 * the way `submit()` does and STARTS the publication's engine when it is
	 * dormant, so a front end may call a node of a pipe nobody has used
	 * recently. A node the entry source did not load fails at the engine.
	 *
	 * @param options.address - The pipe's address (`[<root>/]developerId.pipelineId[.source]`),
	 *                          or the `address` a `use()`/`submit()` result returned beside
	 *                          its control id. Pass the same address an `interfaces()` call
	 *                          was made with (a rooted `@<team>/...` one included), so
	 *                          discovery and execution land on the same publication
	 * @param options.token - Deprecated spelling of `address`; one of the two is required
	 * @param options.tool - Name of the @tool_function to invoke (e.g. 'search', 'list', 'execute')
	 * @param options.nodeId - Target node ID.  When empty the call broadcasts to all
	 *                         tool-lane nodes; the first node that owns the tool handles it.
	 * @param options.input - Arguments forwarded to the tool function
	 * @param options.timeout - Optional per-request timeout in ms
	 * @returns The tool's return value (typically a record/object)
	 * @throws Error if the retired `team` option is passed, the server signals failure or no node handles the requested tool
	 */
	async tool<T = any>(options: { address?: string; token?: string; tool: string; nodeId?: string; input?: Record<string, unknown>; timeout?: number }): Promise<T> {
		// The retired team option, from an untyped caller, is refused before any request
		refuseTeamOption((options as Record<string, unknown>).team);
		const address = options.address ?? options.token;
		if (!address) {
			throw new Error('tool() needs the pipe address (options.address)');
		}
		const result = await this.call<{ result: T }>(
			'rrext_process',
			{
				subcommand: 'tool',
				tool: options.tool,
				nodeId: options.nodeId ?? '',
				input: options.input ?? {},
			},
			{
				token: address,
				timeout: options.timeout,
			}
		);
		return result.result;
	}
}

export { RocketRideClient as default };
