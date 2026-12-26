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

import { TransportBase } from './TransportBase.js';
import { DAPMessage } from '../types/index.js';
import { CONST_DEFAULT_SERVICE, CONST_SOCKET_TIMEOUT, CONST_WS_PING_INTERVAL, CONST_WS_PING_TIMEOUT, STREAM_EVENT } from '../constants.js';

let NodeWebSocket: typeof import('ws') | undefined;
let NodeWebSocketPromise: Promise<typeof import('ws') | undefined> | null = null;

async function ensureNodeWebSocket(): Promise<typeof import('ws') | undefined> {
	if (NodeWebSocket !== undefined) return NodeWebSocket;
	if (typeof window !== 'undefined') return undefined;
	if (NodeWebSocketPromise) return NodeWebSocketPromise;
	NodeWebSocketPromise = (async () => {
		try {
			const wsModule = await import('ws');
			const WsConstructor = (wsModule as { default?: typeof import('ws') }).default ?? wsModule;
			NodeWebSocket = WsConstructor as typeof import('ws');
			return NodeWebSocket;
		} catch {
			return undefined;
		}
	})();
	return NodeWebSocketPromise;
}

type NodeWsInstance = import('ws').WebSocket;
type UniversalWebSocket = WebSocket | NodeWsInstance;

/**
 * The largest WebSocket message the server takes and may send: its
 * `CONST_WEB_WS_MAX_SIZE`, the Python SDK's `CONST_WS_MAX_SIZE` (250 MiB). A
 * message over it makes the server close the connection (code 1009).
 */
const WS_MAX_MESSAGE_BYTES = 250 * 1024 * 1024;

/** One JSON token: a string, a bracket, a colon or comma, or a bare scalar. A string cut short ends with the text, so no attempt rescans it. */
const JSON_TOKEN = /"[^"\\]*(?:\\[\s\S][^"\\]*)*(?:"|\\?$)|[[\]{}:,]|[^\s[\]{}:,"]+/g;

/** The most characters of an unreadable message that are scanned, so the work one costs is bounded. */
const HEADER_SCAN_CHARS = 1024 * 1024;

/** The most tokens of it that are read, as the Python client's `_HEADER_SCAN_TOKENS`. */
const HEADER_SCAN_TOKENS = 100_000;

/** What the caller awaiting an answer that is not JSON is failed with. */
const UNREADABLE_ANSWER = 'The answer is not valid JSON and could not be read';

/**
 * The failed response that stands in for a response `JSON.parse` refused, so its caller is told.
 *
 * The message is read at its top level only, as the Python client reads one nested too deeply
 * (`_top_level_fields`): nested values are stepped over, so a `request_seq` inside the body names nobody.
 *
 * @param text - The message's text, which is not valid JSON
 * @returns The failed response, or undefined for a message no caller is known to wait on (an event, or one naming no request)
 */
function failedResponseFor(text: string): DAPMessage | undefined {
	const header: Record<string, unknown> = {};
	let depth = 0;
	let key: string | undefined;
	let awaitingValue = false;
	let tokens = 0;
	const head = text.slice(0, HEADER_SCAN_CHARS);
	for (const { 0: token, index } of head.matchAll(JSON_TOKEN)) {
		// A token at the very end may be cut short: 4 of a 42 would name another request
		if (++tokens > HEADER_SCAN_TOKENS || index + token.length === head.length) break;
		if (token === '{' || token === '[') {
			depth += 1;
			key = undefined;
			awaitingValue = false;
		} else if (token === '}' || token === ']') {
			depth -= 1;
			// The outermost object closed: what follows is not this message
			if (depth <= 0) break;
		} else if (depth !== 1) {
			continue;
		} else if (token === ':') {
			awaitingValue = key !== undefined;
		} else if (token === ',') {
			key = undefined;
			awaitingValue = false;
		} else {
			let scalar: unknown;
			try {
				scalar = JSON.parse(token);
			} catch {
				// The token that is not JSON names nothing and is no value
			}
			if (awaitingValue && key !== undefined) {
				// One value per name: whatever follows it without a comma is not this member's
				header[key] = scalar;
				key = undefined;
				awaitingValue = false;
			} else {
				key = typeof scalar === 'string' ? scalar : undefined;
			}
		}
	}

	const { type, request_seq, command } = header;
	if (type !== 'response' || typeof request_seq !== 'number') return undefined;
	return { type, seq: 0, request_seq, command: typeof command === 'string' ? command : '', success: false, message: UNREADABLE_ANSWER };
}

interface ConnectionEpoch {
	readonly generation: number;
	readonly uri: string;
	readonly isBrowser: boolean;
	readonly promise: Promise<void>;
	resolve: () => void;
	reject: (error: Error) => void;
	socket?: UniversalWebSocket;
	timeout?: ReturnType<typeof setTimeout>;
	pingInterval?: ReturnType<typeof setInterval>;
	lastPong: number;
	messageTasks: Set<Promise<void>>;
	settled: boolean;
	established: boolean;
	invalidated: boolean;
	draining: boolean;
	disconnectedNotified: boolean;
	cleanupPromise?: Promise<void>;
}

/**
 * WebSocket transport for DAP messages.
 *
 * Every connection attempt owns an epoch. Socket handlers close over that epoch
 * and socket, so a late event can never affect a replacement connection.
 */
export class TransportWebSocket extends TransportBase {
	private _uri: string;
	private _generation = 0;
	private _epoch?: ConnectionEpoch;

	// Current-epoch mirrors retained for send() and lightweight diagnostics.
	private _websocket?: UniversalWebSocket;
	private _connectionTimeout?: ReturnType<typeof setTimeout>;
	private _pingInterval?: ReturnType<typeof setInterval>;
	private _messageTasks = new Set<Promise<void>>();
	private _cleanupOperations = new Set<Promise<void>>();

	// The largest message sent or (in Node) received: the server's own limit
	private _maxMessageBytes = WS_MAX_MESSAGE_BYTES;

	constructor(uri = CONST_DEFAULT_SERVICE) {
		super();
		this._uri = uri;
	}

	getConnectionInfo(): string | undefined {
		return this._epoch?.uri ?? this._uri;
	}

	setUri(uri: string): void {
		if (uri === this._uri) return;

		const epoch = this._epoch;
		if (epoch) {
			this._invalidateEpoch(epoch, new Error('Connection attempt superseded by URI change'));
			this._trackCleanup(this._cleanupEpoch(epoch));
		}
		this._uri = uri;
	}

	/**
	 * Join a current same-URI attempt, or replace it with a new connection epoch.
	 */
	connect(timeout?: number): Promise<void> {
		const current = this._epoch;
		if (current && !current.invalidated && current.uri === this._uri) {
			return current.promise;
		}

		if (current) {
			this._invalidateEpoch(current, new Error('Connection attempt superseded'));
			this._trackCleanup(this._cleanupEpoch(current));
		}

		const epoch = this._createEpoch(this._uri, typeof window !== 'undefined');
		this._epoch = epoch;
		this._messageTasks = epoch.messageTasks;
		void this._openEpoch(epoch, timeout);
		return epoch.promise;
	}

	private _createEpoch(uri: string, isBrowser: boolean): ConnectionEpoch {
		let resolvePromise!: () => void;
		let rejectPromise!: (error: Error) => void;
		const promise = new Promise<void>((resolve, reject) => {
			resolvePromise = resolve;
			rejectPromise = reject;
		});

		return {
			generation: ++this._generation,
			uri,
			isBrowser,
			promise,
			resolve: resolvePromise,
			reject: rejectPromise,
			lastPong: Date.now(),
			messageTasks: new Set<Promise<void>>(),
			settled: false,
			established: false,
			invalidated: false,
			draining: false,
			disconnectedNotified: false,
		};
	}

	private async _openEpoch(epoch: ConnectionEpoch, timeout?: number): Promise<void> {
		const effectiveTimeout = timeout ?? CONST_SOCKET_TIMEOUT * 1000;
		epoch.timeout = setTimeout(() => {
			void this._handlePreOpenFailure(epoch, new Error(`Connection timeout after ${effectiveTimeout}ms`));
		}, effectiveTimeout);
		this._connectionTimeout = epoch.timeout;

		try {
			let socket: UniversalWebSocket;
			if (epoch.isBrowser) {
				// The browser's WebSocket takes no receive limit: it accepts what the browser does
				socket = new WebSocket(epoch.uri);
				(socket as WebSocket).binaryType = 'arraybuffer';
			} else {
				const nodeWs = await ensureNodeWebSocket();
				if (!this._owns(epoch)) return;
				if (!nodeWs) {
					throw new Error('WebSocket library (ws) not available in Node.js environment. Install it with: npm install ws');
				}
				// ws closes on a message over its maxPayload (100 MiB by default): it takes the
				// server's limit, so an answer the server may send is never refused here.
				// Disable perMessageDeflate (matching Python compression=None) so already-compressed
				// bundles and binary frames are not double-deflated.
				socket = new (nodeWs as unknown as new (url: string, options: { maxPayload: number; perMessageDeflate: boolean }) => NodeWsInstance)(epoch.uri, {
					maxPayload: this._maxMessageBytes,
					perMessageDeflate: false,
				});
			}

			if (!this._owns(epoch)) {
				epoch.socket = socket;
				await this._cleanupEpoch(epoch);
				return;
			}

			epoch.socket = socket;
			this._websocket = socket;
			this._debugMessage(`Connecting to WebSocket server at ${epoch.uri}`);
			this._wireSocket(epoch, socket);
		} catch (error) {
			const setupError = error instanceof Error ? error : new Error(String(error));
			await this._handlePreOpenFailure(epoch, new Error(`Connection setup failed: ${setupError.message}`));
		}
	}

	private _wireSocket(epoch: ConnectionEpoch, socket: UniversalWebSocket): void {
		if (epoch.isBrowser) {
			const browserSocket = socket as WebSocket;
			browserSocket.onopen = () => this._handleOpen(epoch, socket);
			browserSocket.onmessage = (event: MessageEvent) => this._handleMessage(epoch, socket, event.data);
			browserSocket.onerror = () => {
				void this._handleSocketFailure(epoch, socket, new Error(`Failed to connect to ${epoch.uri}`));
			};
			browserSocket.onclose = (event: CloseEvent) => {
				const wasClean = event.code === 1000;
				const reason = event.reason || (wasClean ? 'Connection closed normally' : 'Connection closed unexpectedly');
				void this._handleClose(epoch, socket, event.code, reason);
			};
			return;
		}

		const nodeSocket = socket as NodeWsInstance;
		nodeSocket.on('open', () => this._handleOpen(epoch, socket));
		nodeSocket.on('pong', () => {
			if (!this._ownsSocket(epoch, socket)) return;
			epoch.lastPong = Date.now();
			this._debugMessage('Received pong from server');
		});
		nodeSocket.on('message', (data: import('ws').RawData, isBinary: boolean) => {
			this._handleMessage(epoch, socket, this._normaliseNodeData(data, isBinary));
		});
		nodeSocket.on('error', (error: Error) => {
			void this._handleSocketFailure(epoch, socket, error);
		});
		nodeSocket.on('close', (code: number, reason: Buffer) => {
			const wasClean = code === 1000;
			const reasonText = reason.toString() || (wasClean ? 'Connection closed normally' : 'Connection closed unexpectedly');
			void this._handleClose(epoch, socket, code, reasonText);
		});
	}

	private _normaliseNodeData(data: import('ws').RawData, isBinary: boolean): string | ArrayBuffer {
		if (!isBinary && typeof data === 'string') return data;
		if (Buffer.isBuffer(data)) {
			const arrayBuffer = new ArrayBuffer(data.length);
			new Uint8Array(arrayBuffer).set(data);
			return arrayBuffer;
		}
		if (data instanceof ArrayBuffer) return data;
		if (Array.isArray(data)) {
			const totalLength = data.reduce((sum, item) => sum + item.length, 0);
			const arrayBuffer = new ArrayBuffer(totalLength);
			const view = new Uint8Array(arrayBuffer);
			let offset = 0;
			for (const item of data) {
				view.set(item, offset);
				offset += item.length;
			}
			return arrayBuffer;
		}
		return String(data);
	}

	private _handleOpen(epoch: ConnectionEpoch, socket: UniversalWebSocket): void {
		if (!this._ownsSocket(epoch, socket)) return;
		this._clearTimeout(epoch);
		epoch.established = true;
		this._connected = true;
		this._debugMessage(`Successfully connected to ${epoch.uri}`);
		if (!epoch.isBrowser) this._startPingInterval(epoch);
		this._resolveEpoch(epoch);
	}

	private _handleMessage(epoch: ConnectionEpoch, socket: UniversalWebSocket, data: unknown): void {
		if (!this._ownsSocket(epoch, socket) || epoch.draining) return;
		if (typeof data !== 'string' && !(data instanceof ArrayBuffer)) return;

		let settleTask!: () => void;
		const task = new Promise<void>((resolve) => {
			settleTask = resolve;
		});
		epoch.messageTasks.add(task);
		const receive = this._receiveData(epoch, data);
		void receive.then(settleTask, settleTask);
		void task.finally(() => epoch.messageTasks.delete(task));
	}

	private async _receiveData(epoch: ConnectionEpoch, data: string | ArrayBuffer): Promise<void> {
		try {
			if (!this._owns(epoch) || !epoch.established) return;
			if (typeof data === 'string') {
				await this._receiveText(data);
				return;
			}

			const dataArray = new Uint8Array(data);
			const newlinePos = dataArray.indexOf(10);
			if (newlinePos === -1) {
				const textData = new TextDecoder().decode(dataArray);
				await this._receiveText(textData);
				return;
			}

			const headerText = new TextDecoder().decode(dataArray.slice(0, newlinePos));
			await this._receiveText(headerText, dataArray.subarray(newlinePos + 1));
		} catch (error) {
			if (this._owns(epoch)) this._debugMessage(`Error processing WebSocket message: ${error}`);
		}
	}

	/**
	 * Deliver one message from its JSON text. A response that is not valid JSON fails the request it answers.
	 *
	 * @param text - The message's JSON (a binary frame's header)
	 * @param data - A binary frame's payload, a view of the frame: copied only for a message that is delivered
	 * @throws The parse error of a message no caller is known to wait on, for the receive path to log
	 */
	private async _receiveText(text: string, data?: Uint8Array): Promise<void> {
		let message: DAPMessage;
		try {
			message = JSON.parse(text) as DAPMessage;
		} catch (error) {
			const failed = failedResponseFor(text);
			if (!failed) throw error;
			this._debugMessage(`Failed request ${failed.request_seq}, its response is not valid JSON: ${error}`);
			await this._transportReceive(failed);
			return;
		}
		if (data) {
			message.arguments ??= {};
			message.arguments.data = data.slice();
		}
		await this._transportReceive(message);
	}

	private async _handleSocketFailure(epoch: ConnectionEpoch, socket: UniversalWebSocket, error: Error): Promise<void> {
		if (!this._ownsSocket(epoch, socket)) return;

		if (!epoch.established) {
			// Node reports a host with several addresses (localhost) as an AggregateError with an empty message
			const detail = error.message || ((error as { errors?: Error[] }).errors ?? []).map((e) => e.message).join(', ');
			await this._handlePreOpenFailure(epoch, new Error(epoch.isBrowser ? `Failed to connect to ${epoch.uri}` : `Failed to connect to ${epoch.uri}: ${detail}`));
			return;
		}

		this._debugMessage(epoch.isBrowser ? 'WebSocket error occurred' : `WebSocket error: ${error.message}`);
		this._invalidateEpoch(epoch);
		await this._notifyAndCleanup(
			epoch,
			epoch.isBrowser ? 'WebSocket error' : `WebSocket error: ${error.message}`,
			true,
		);
	}

	private async _handleClose(epoch: ConnectionEpoch, socket: UniversalWebSocket, code: number, reason: string): Promise<void> {
		if (!this._ownsSocket(epoch, socket)) return;

		if (!epoch.established) {
			await this._handlePreOpenFailure(epoch, new Error(`Connection failed: ${reason} (code: ${code})`));
			return;
		}

		this._invalidateEpoch(epoch);
		await this._notifyAndCleanup(epoch, reason, code !== 1000);
	}

	private async _handlePreOpenFailure(epoch: ConnectionEpoch, error: Error): Promise<void> {
		if (!this._owns(epoch)) return;
		this._invalidateEpoch(epoch, error);
		await this._cleanupEpoch(epoch);
	}

	private _startPingInterval(epoch: ConnectionEpoch): void {
		epoch.lastPong = Date.now();
		epoch.pingInterval = setInterval(() => {
			if (!this._owns(epoch) || !epoch.socket || !epoch.established) {
				this._stopPingInterval(epoch);
				return;
			}

			const nodeSocket = epoch.socket as NodeWsInstance;
			const elapsed = Date.now() - epoch.lastPong;
			if (elapsed > CONST_WS_PING_TIMEOUT * 1000) {
				this._debugMessage(`No pong received for ${elapsed}ms - connection dead`);
				this._stopPingInterval(epoch);
				nodeSocket.terminate();
				return;
			}

			try {
				if (nodeSocket.readyState === 1) {
					nodeSocket.ping();
					this._debugMessage('Sent ping to server');
				}
			} catch (error) {
				this._debugMessage(`Error sending ping: ${error}`);
			}
		}, CONST_WS_PING_INTERVAL * 1000);
		this._pingInterval = epoch.pingInterval;
	}

	private _stopPingInterval(epoch: ConnectionEpoch): void {
		if (!epoch.pingInterval) return;
		clearInterval(epoch.pingInterval);
		if (this._pingInterval === epoch.pingInterval) this._pingInterval = undefined;
		epoch.pingInterval = undefined;
	}

	private _clearTimeout(epoch: ConnectionEpoch): void {
		if (!epoch.timeout) return;
		clearTimeout(epoch.timeout);
		if (this._connectionTimeout === epoch.timeout) this._connectionTimeout = undefined;
		epoch.timeout = undefined;
	}

	private _resolveEpoch(epoch: ConnectionEpoch): void {
		if (epoch.settled) return;
		epoch.settled = true;
		epoch.resolve();
	}

	private _rejectEpoch(epoch: ConnectionEpoch, error: Error): void {
		if (epoch.settled) return;
		epoch.settled = true;
		epoch.reject(error);
	}

	private _invalidateEpoch(epoch: ConnectionEpoch, error?: Error): void {
		if (epoch.invalidated) return;
		epoch.invalidated = true;
		epoch.draining = true;
		this._clearTimeout(epoch);
		this._stopPingInterval(epoch);
		if (!epoch.established) this._rejectEpoch(epoch, error ?? new Error('Connection attempt cancelled'));

		if (this._epoch === epoch) {
			this._epoch = undefined;
			this._websocket = undefined;
			this._connected = false;
		}
	}

	private async _notifyDisconnected(epoch: ConnectionEpoch, reason: string, hasError: boolean): Promise<void> {
		if (!epoch.established || epoch.disconnectedNotified) return;
		epoch.disconnectedNotified = true;
		await this._transportDisconnected(reason, hasError);
	}

	private async _notifyAndCleanup(
		epoch: ConnectionEpoch,
		reason: string,
		hasError: boolean,
		excludedMessageTasks?: ReadonlySet<Promise<void>>,
	): Promise<void> {
		const [notification, cleanup] = await Promise.allSettled([
			this._notifyDisconnected(epoch, reason, hasError),
			this._cleanupEpoch(epoch, excludedMessageTasks),
		]);
		if (notification.status === 'rejected') {
			this._debugMessage(`Error notifying disconnected callback: ${notification.reason}`);
		}
		if (cleanup.status === 'rejected') {
			this._debugMessage(`Error cleaning up disconnected socket: ${cleanup.reason}`);
		}
	}

	private _removeSocketListeners(epoch: ConnectionEpoch): void {
		const socket = epoch.socket;
		if (!socket) return;
		if (epoch.isBrowser) {
			const browserSocket = socket as WebSocket;
			browserSocket.onopen = null;
			browserSocket.onmessage = null;
			browserSocket.onerror = null;
			browserSocket.onclose = null;
		} else {
			(socket as NodeWsInstance).removeAllListeners();
		}
	}

	private _cleanupEpoch(
		epoch: ConnectionEpoch,
		excludedMessageTasks?: ReadonlySet<Promise<void>>,
	): Promise<void> {
		if (epoch.cleanupPromise) return epoch.cleanupPromise;

		const cleanup = (async () => {
			epoch.draining = true;
			this._clearTimeout(epoch);
			this._stopPingInterval(epoch);
			this._removeSocketListeners(epoch);

			const tasksToDrain = Array.from(epoch.messageTasks).filter(
				(task) => !excludedMessageTasks?.has(task),
			);
			if (tasksToDrain.length > 0) {
				await Promise.allSettled(tasksToDrain);
			}
			epoch.messageTasks.clear();
			if (this._messageTasks === epoch.messageTasks) this._messageTasks.clear();
			await this._closeSocket(epoch);
			this._removeSocketListeners(epoch);
			epoch.socket = undefined;
		})();
		epoch.cleanupPromise = cleanup;
		this._trackCleanup(cleanup);
		return cleanup;
	}

	private async _closeSocket(epoch: ConnectionEpoch): Promise<void> {
		const socket = epoch.socket;
		if (!socket) return;

		if (epoch.isBrowser) {
			const browserSocket = socket as WebSocket;
			if (browserSocket.readyState === WebSocket.CLOSED) return;
			await new Promise<void>((resolve) => {
				let timer: ReturnType<typeof setTimeout> | undefined;
				const finish = () => {
					if (timer) clearTimeout(timer);
					browserSocket.onclose = null;
					browserSocket.onerror = null;
					resolve();
				};
				browserSocket.onclose = finish;
				browserSocket.onerror = () => {};
				timer = setTimeout(finish, 500);
				try {
					browserSocket.close(1000, 'Disconnected by request');
				} catch {
					finish();
					return;
				}
			});
			return;
		}

		const nodeSocket = socket as NodeWsInstance;
		if (nodeSocket.readyState === 3) return;
		await new Promise<void>((resolve) => {
			let timer: ReturnType<typeof setTimeout> | undefined;
			const finish = () => {
				if (timer) clearTimeout(timer);
				nodeSocket.removeAllListeners();
				resolve();
			};
			nodeSocket.removeAllListeners();
			nodeSocket.once('error', () => {});
			nodeSocket.once('close', finish);
			timer = setTimeout(() => {
				try {
					nodeSocket.terminate();
				} catch {
					// Best-effort final close.
				}
				finish();
			}, 500);
			try {
				nodeSocket.close(1000, 'Disconnected by request');
			} catch {
				finish();
				return;
			}
		});
	}

	private _trackCleanup(cleanup: Promise<void>): void {
		this._cleanupOperations.add(cleanup);
		void cleanup.then(
			() => this._cleanupOperations.delete(cleanup),
			() => this._cleanupOperations.delete(cleanup),
		);
	}

	private _waitForCleanups(): Promise<void> {
		if (this._cleanupOperations.size === 0) return Promise.resolve();
		return Promise.allSettled(Array.from(this._cleanupOperations)).then(() => undefined);
	}

	private _owns(epoch: ConnectionEpoch): boolean {
		return this._epoch === epoch && !epoch.invalidated;
	}

	private _ownsSocket(epoch: ConnectionEpoch, socket: UniversalWebSocket): boolean {
		return this._owns(epoch) && epoch.socket === socket;
	}

	/**
	 * Invalidates the epoch before closing it. A pre-open attempt is rejected
	 * without a disconnected callback; an established epoch publishes once.
	 */
	disconnect(): Promise<void> {
		const epoch = this._epoch;
		if (!epoch) return this._waitForCleanups();
		// A receive callback may call disconnect after one or more awaits. Do not
		// make explicit teardown wait on any current-epoch receive task: the epoch
		// is invalidated first, and DAP ownership checks suppress late publication.
		const activeMessageTasks = new Set(epoch.messageTasks);

		this._invalidateEpoch(epoch, new Error('Connection attempt cancelled by disconnect'));
		const operation = this._notifyAndCleanup(
			epoch,
			'Disconnected by request',
			false,
			activeMessageTasks,
		);
		this._trackCleanup(operation);
		return this._waitForCleanups();
	}

	async send(message: DAPMessage): Promise<void> {
		const epoch = this._epoch;
		const socket = this._websocket;
		if (!epoch || !socket || !this._owns(epoch) || !epoch.established || !this._connected) {
			throw new Error('WebSocket not connected. Call connect() first.');
		}

		let binaryData: Uint8Array | undefined;
		// A write_stream event carries its data in `body`, as a DAP event carries its fields.
		// Only that event: another event's body may hold a `data` member that is plain JSON
		const holder: 'arguments' | 'body' = message.event === STREAM_EVENT && message.body !== undefined && 'data' in message.body ? 'body' : 'arguments';
		const args = message[holder] || {};

		try {
			if ('data' in args) {
				if (typeof args.data === 'string') {
					binaryData = new TextEncoder().encode(args.data);
				} else if (args.data instanceof Uint8Array) {
					binaryData = args.data;
				} else {
					binaryData = new TextEncoder().encode(JSON.stringify(args.data));
				}

				// Build and redact only when a protocol-debug callback is bound, mirroring
				// the receive path — otherwise every send pays for a walk it throws away.
				if (this._onCallerDebugProtocol) {
					const debugMessage = { ...message };
					if (debugMessage[holder]) {
						debugMessage[holder] = { ...debugMessage[holder], data: `<${binaryData.length} bytes>` };
					}
					this._debugProtocol(`SEND: ${JSON.stringify(this._redactProtocolMessage(debugMessage))}`);
				}

				const headerMessage = { ...message };
				if (headerMessage[holder]) {
					const fields = { ...headerMessage[holder] };
					delete fields.data;
					headerMessage[holder] = fields;
				}

				const jsonHeader = new TextEncoder().encode(JSON.stringify(headerMessage));
				// Refused before the frame is built: one over the server's limit would close the connection
				this._refuseOverLimit(jsonHeader.length + 1 + binaryData.length);
				const combinedMessage = new Uint8Array(jsonHeader.length + 1 + binaryData.length);
				combinedMessage.set(jsonHeader);
				combinedMessage.set([10], jsonHeader.length);
				combinedMessage.set(binaryData, jsonHeader.length + 1);
				socket.send(combinedMessage);
			} else {
				// UTF-8 takes at most 3 bytes per UTF-16 unit: only a text that may be over the
				// server's limit is encoded to be measured, and one that is over is refused
				const text = JSON.stringify(message);
				if (text.length * 3 > this._maxMessageBytes) this._refuseOverLimit(new TextEncoder().encode(text).length);
				if (this._onCallerDebugProtocol) {
					this._debugProtocol(`SEND: ${JSON.stringify(this._redactProtocolMessage(message))}`);
				}
				socket.send(text);
			}
		} catch (error) {
			if (error instanceof Error && error.name === 'NetworkError') {
				this._debugMessage(`Connection lost during send: ${error.message}`);
				throw new Error(`Connection lost during send: ${error.message}`);
			}
			this._debugMessage(`Failed to send message: ${error}`);
			throw error;
		}
	}

	/**
	 * Refuse a message the server would not take, before it is sent.
	 *
	 * The server closes the connection on a message over its limit (code 1009),
	 * which fails every request on it with no word of why; refused here, only
	 * this message fails and the connection stays up.
	 *
	 * @param size - The message's size in bytes, as it would go on the wire
	 * @throws RangeError naming the size and the limit when the message is over it
	 */
	private _refuseOverLimit(size: number): void {
		if (size <= this._maxMessageBytes) return;
		throw new RangeError(`The message is ${size} bytes; the server takes at most ${this._maxMessageBytes} bytes in one WebSocket message: send it in parts under the limit (several pipe writes, or several fsWrite calls)`);
	}
}
