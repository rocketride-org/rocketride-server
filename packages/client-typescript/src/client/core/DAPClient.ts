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

import { DAPBase } from './DAPBase.js';
import { DAPMessage, RocketRideClientConfig, ConnectResult } from '../types/index.js';
import { ConnectionException } from '../exceptions/index.js';
import { TransportBase } from './TransportBase.js';
import { SDK_VERSION } from '../constants.js';

/**
 * DAP (Debug Adapter Protocol) client for communicating with RocketRide servers.
 *
 * This class implements the client side of the DAP communication protocol,
 * managing request/response correlation, pending request tracking, and message
 * sequencing. It extends DAPBase to inherit common protocol functionality.
 *
 * Key responsibilities:
 * - Request/response correlation via sequence numbers
 * - Pending request management with promises
 * - Connection lifecycle management
 * - Message routing and handling
 *
 * @extends DAPBase
 */
export class DAPClient extends DAPBase {
	private static readonly _MAX_ABANDONED_OPENS = 1024;
	private _eventTransportEpochs = new WeakMap<DAPMessage, number>();

	/**
	 * Timed-out `rrext_process` open requests whose late grant still needs cancel+close cleanup.
	 */
	private _abandonedOpens = new Map<
		number,
		{
			token: string;
			transport: TransportBase;
			epoch: number;
		}
	>();

	/**
	 * Map of outstanding requests awaiting a server response.
	 * Keyed by the message sequence number assigned at send time.
	 * Each entry holds the Promise resolve/reject callbacks and an optional
	 * timeout handle so the request can be cancelled if the server is silent.
	 */
	private _pendingRequests = new Map<
		number,
		{
			resolve: (value: DAPMessage) => void;
			reject: (reason: unknown) => void;
			transport: TransportBase;
			epoch: number;
			openToken?: string;
			timer?: ReturnType<typeof setTimeout>;
		}
	>();

	/**
	 * Monotonically increasing counter used to assign unique sequence numbers
	 * to every outgoing request. Responses echo this number in `request_seq`
	 * so they can be matched back to the originating request.
	 */
	private _sequenceNumber = 0;

	/**
	 * Default timeout in milliseconds applied to every request unless overridden
	 * by the per-call `timeout` parameter. `undefined` means no timeout.
	 */
	protected _requestTimeout?: number;

	/**
	 * Human-readable name of this client (e.g. "VS Code", "TypeScript SDK").
	 * Sent to the server during authentication so operators can identify callers.
	 */
	protected _clientDisplayName?: string;

	/**
	 * Version string of this client (e.g. "0.9.4").
	 * Sent alongside `_clientDisplayName` during authentication.
	 */
	protected _clientDisplayVersion?: string;

	/** Auth response body from the last successful _dapConnect. Set before onConnected fires. */
	protected _connectResult?: ConnectResult;

	/**
	 * Creates a DAPClient instance and configures request-timeout and client
	 * identity fields from the provided config object.
	 *
	 * @param module - Logical name for this client instance (used in debug messages)
	 * @param transport - Optional pre-built transport; may be provided later via _bindTransport
	 * @param config - Client configuration options (timeout, display name/version)
	 */
	constructor(module: string, transport: TransportBase | undefined, config: RocketRideClientConfig = {}) {
		// Delegate module name, transport, and shared config to DAPBase
		super(module, transport, config);

		// Capture the default per-request timeout (undefined = no timeout)
		this._requestTimeout = config.requestTimeout;

		// Resolve the display name the client will advertise to the server during auth
		this._clientDisplayName = config.clientName || 'TypeScript SDK';

		// Resolve the version string the client will advertise to the server during auth
		this._clientDisplayVersion = config.clientVersion || SDK_VERSION;
	}

	/**
	 * Generate the next sequence number for outgoing requests.
	 *
	 * Increments the internal counter and returns the new value.
	 * The counter never resets within a client lifetime, ensuring
	 * uniqueness across all requests on a single connection.
	 */
	private getNextSeq(): number {
		// Pre-increment so seq numbers start at 1, not 0 (0 is the unset sentinel)
		return ++this._sequenceNumber;
	}

	/**
	 * Send a message to the DAP server through the transport layer.
	 *
	 * Delegates directly to the active transport's `send` method.
	 * Throws if no transport is currently bound.
	 *
	 * @param message - The fully assembled DAP message to transmit
	 * @throws Error if no transport is available (client not connected)
	 */
	protected async _send(message: DAPMessage): Promise<void> {
		// Guard: a transport must be present before any message can be sent
		if (!this._transport) {
			throw new ConnectionException({ message: 'Transport not available' });
		}

		// Delegate serialisation and transmission to the transport implementation
		return this._transport.send(message);
	}

	/**
	 * Stop waiting for one request: its promise is rejected with `reason`, and its answer, should it
	 * still come, is ignored. For a call that has ended without that request's own answer (a cancelled
	 * call), so nothing of it stays pending.
	 *
	 * @param seq - The request's sequence number
	 * @param reason - What the request's promise is rejected with
	 */
	protected _dropRequest(seq: number, reason: Error): void {
		const request = this._pendingRequests.get(seq);
		if (request === undefined) return;
		if (request.timer) clearTimeout(request.timer);
		this._pendingRequests.delete(seq);
		request.reject(reason);
	}

	/**
	 * Reject exactly the requests registered against an invalidated transport
	 * epoch. Requests on a replacement transport remain untouched.
	 */
	protected _onTransportEpochInvalidated(epoch: number, reason: Error): void {
		for (const [seq, request] of this._pendingRequests) {
			if (request.epoch !== epoch) continue;
			if (request.timer) clearTimeout(request.timer);
			this._pendingRequests.delete(seq);
			request.reject(reason);
		}
		for (const [seq, abandoned] of this._abandonedOpens) {
			if (abandoned.epoch === epoch) {
				this._abandonedOpens.delete(seq);
			}
		}
	}

	/**
	 * Return the transport epoch that owns an event currently being dispatched.
	 */
	protected _eventTransportEpoch(message: DAPMessage): number | undefined {
		return this._eventTransportEpochs.get(message);
	}

	/**
	 * Revalidate an event owner after an asynchronous handler boundary.
	 */
	protected _isCurrentEventTransportEpoch(epoch: number | undefined): boolean {
		return epoch === undefined || epoch === this._transportEpoch;
	}

	/**
	 * Handle connection established event.
	 *
	 * Chains to the parent DAPBase implementation which clears any
	 * internal error state and invokes registered connection callbacks.
	 *
	 * @param connectionInfo - Optional human-readable description of the connection
	 */
	async onConnected(connectionInfo?: string): Promise<void> {
		// Propagate to DAPBase so shared housekeeping runs
		await super.onConnected(connectionInfo);
	}

	/**
	 * Handle connection attempt failure.
	 *
	 * Chains to the parent DAPBase implementation for shared error handling.
	 *
	 * @param error - The error that caused the connection attempt to fail
	 */
	async onConnectError(error: Error): Promise<void> {
		// Propagate to DAPBase for centralised error handling
		await super.onConnectError(error);
	}

	/**
	 * Handle disconnection event and clean up pending requests.
	 *
	 * When the connection is lost all outstanding requests are immediately
	 * rejected with a "connection lost" error so callers don't wait forever.
	 * After cleanup the event is propagated to parent classes.
	 *
	 * @param reason - Human-readable reason for the disconnection
	 * @param hasError - Whether the disconnection was caused by an error condition
	 */
	async onDisconnected(reason?: string, hasError = false): Promise<void> {
		await super.onDisconnected(reason, hasError);
	}

	/**
	 * Handle received messages from the transport layer.
	 *
	 * Routes incoming messages to the appropriate handler based on their type:
	 * - `response`: matched to a pending request via `request_seq` and resolved
	 * - `event`: forwarded to `onEvent` for user-defined processing
	 * - anything else: logged as an unhandled message type
	 *
	 * @param message - The DAP message received from the server
	 */
	async onReceive(message: DAPMessage): Promise<void> {
		await this._receiveForEpoch(message, this._transportEpoch);
	}

	protected async _onTransportReceive(message: DAPMessage, epoch: number): Promise<void> {
		await this._receiveForEpoch(message, epoch);
	}

	private async _receiveForEpoch(message: DAPMessage, epoch: number): Promise<void> {
		const messageType = message.type;

		if (messageType === 'response') {
			// --- Response path: correlate with the originating request ---

			// The server echoes back the client's sequence number in request_seq
			const requestSeq = message.request_seq;

			const pendingRequest = requestSeq === undefined ? undefined : this._pendingRequests.get(requestSeq);
			if (requestSeq !== undefined && pendingRequest?.epoch === epoch) {
				// Retrieve and remove the pending entry atomically to avoid double-resolve
				this._pendingRequests.delete(requestSeq);

				// Cancel the per-request timeout now that the response has arrived
				if (pendingRequest.timer) clearTimeout(pendingRequest.timer);

				// Settle the promise with the server's response message
				pendingRequest.resolve(message);
			} else if (requestSeq !== undefined && this._abandonedOpens.get(requestSeq)?.epoch === epoch) {
				const abandoned = this._abandonedOpens.get(requestSeq)!;
				this._abandonedOpens.delete(requestSeq);
				if (this._isCurrentTransport(abandoned.transport, abandoned.epoch)) {
					this._scheduleAbandonedPipeRelease(message, abandoned.token, abandoned.transport, abandoned.epoch);
				}
			} else {
				// Response arrived for a request we no longer track (timed out, or spurious)
				this.debugMessage(`Response received for unknown request: ${requestSeq ?? 'missing request_seq'}`);
			}
		} else if (messageType === 'event') {
			// --- Event path: server-pushed notifications (status updates, pipeline events) ---
			// Delegate to the virtual onEvent handler (overridden by RocketRideClient)
			if (epoch === this._transportEpoch) {
				this._eventTransportEpochs.set(message, epoch);
				try {
					await this.onEvent(message);
				} finally {
					this._eventTransportEpochs.delete(message);
				}
			}
		} else {
			// --- Unknown message type: log for diagnostics ---
			this.debugMessage(`Unhandled message type: ${String(messageType)}`);
		}
	}

	/**
	 * Send a request and wait for the corresponding response.
	 *
	 * Assigns a unique sequence number to the message, registers a pending
	 * promise, starts an optional timeout, transmits the message via the
	 * transport, and returns the server's response when it arrives.
	 *
	 * @param message - The DAP message to send (must have `command` and `type` set)
	 * @param timeout - Optional per-request timeout in ms. Overrides the default requestTimeout.
	 * @returns Promise that resolves with the server's response DAPMessage
	 * @throws Error if the message is malformed, the client is not connected, or the request times out
	 */
	async request(message: DAPMessage, timeout?: number): Promise<DAPMessage> {
		// Validate required fields before touching the network
		if (!message.command) {
			this.raiseException(new Error("Request message must include a 'command' field"));
		}

		if (!message.type) {
			this.raiseException(new Error("Request message must include a 'type' field"));
		}

		const transport = this._transport;
		const epoch = this._transportEpoch;

		// Guard: refuse to queue a request when the captured transport is not connected
		if (!transport?.isConnected()) {
			this.raiseException(new ConnectionException({ message: 'Server is not connected' }));
		}

		// Assign the next monotonically increasing sequence number to this request
		// so the matching response can be correlated back
		const seq = this.getNextSeq();
		message.seq = seq;

		// Return a promise whose resolve/reject are stored in _pendingRequests
		// and will be called when a matching response arrives (or on timeout/error)
		return new Promise((resolve, reject) => {
			const openToken =
				message.command === 'rrext_process' && message.arguments?.subcommand === 'open'
					? (typeof message.token === 'string' && message.token
							? message.token
							: typeof message.arguments.token === 'string'
								? message.arguments.token
								: '')
					: undefined;

			const entry: {
				resolve: typeof resolve;
				reject: typeof reject;
				transport: TransportBase;
				epoch: number;
				openToken?: string;
				timer?: ReturnType<typeof setTimeout>;
			} = { resolve, reject, transport, epoch, openToken };

			// Determine the effective timeout: per-call override takes priority over
			// the instance-level default; undefined means no timeout.
			// Compare against undefined explicitly (rather than truthiness) so that
			// an explicit 0 — e.g. when _dapConnect's budget is already exhausted —
			// produces an immediate timeout rejection instead of hanging forever.
			const effectiveTimeout = timeout ?? this._requestTimeout;
			if (effectiveTimeout !== undefined) {
				// Schedule automatic rejection after the timeout expires
				entry.timer = setTimeout(() => {
					if (this._pendingRequests.get(seq) === entry) {
						// Remove the entry; if this was a pipe open, remember it so a late grant releases its slot
						this._pendingRequests.delete(seq);
						if (entry.openToken !== undefined) {
							this._trackAbandonedOpen(seq, entry.openToken, entry.transport, entry.epoch);
						}
						reject(new Error(`Request timed out after ${effectiveTimeout}ms`));
					}
				}, effectiveTimeout);
			}

			// Register the pending entry indexed by sequence number
			this._pendingRequests.set(seq, entry);

			// Asynchronously transmit the message; on send failure, clean up immediately
			transport.send(message).catch((error) => {
				this.debugMessage(`Clearing request due to error: ${seq}`);

				// If the entry is still present (hasn't already timed out or been resolved),
				// cancel its timer and reject the promise with a send-failure error. A
				// RangeError is the transport refusing this message (over the server's
				// size limit) before sending it: the caller gets that reason as it is
				if (this._pendingRequests.get(seq) === entry) {
					if (entry.timer) clearTimeout(entry.timer);
					this._pendingRequests.delete(seq);
					reject(error instanceof RangeError || error instanceof ConnectionException ? error : new ConnectionException({ message: 'Could not send request' }));
				}
			});
		});
	}

	private _trackAbandonedOpen(seq: number, token: string, transport: TransportBase, epoch: number): void {
		if (this._abandonedOpens.size >= DAPClient._MAX_ABANDONED_OPENS) {
			const oldest = this._abandonedOpens.keys().next().value;
			if (oldest !== undefined) {
				this._abandonedOpens.delete(oldest);
			}
		}
		this._abandonedOpens.set(seq, { token, transport, epoch });
	}

	private _scheduleAbandonedPipeRelease(
		message: DAPMessage,
		fallbackToken: string,
		transport: TransportBase,
		epoch: number
	): void {
		if (message.success !== true) {
			return;
		}
		const body = message.body;
		if (!body || typeof body !== 'object' || body.pipeId === undefined || body.pipeId === null) {
			return;
		}
		const controlToken = typeof body.controlId === 'string' && body.controlId ? body.controlId : fallbackToken;
		if (!controlToken) {
			return;
		}
		void this._releaseAbandonedPipe(controlToken, body.pipeId, body.traceId, transport, epoch);
	}

	private async _releaseAbandonedPipe(
		token: string,
		pipeId: unknown,
		traceId: unknown,
		transport: TransportBase,
		epoch: number
	): Promise<void> {
		const binding: Record<string, unknown> = { pipeId };
		if (traceId !== undefined && traceId !== null) {
			binding.traceId = traceId;
		}
		for (const subcommand of ['cancel', 'close'] as const) {
			if (!this._isCurrentTransport(transport, epoch) || !transport.isConnected()) {
				return;
			}
			try {
				const req = this.buildRequest('rrext_process', {
					arguments: { subcommand, ...binding },
					token,
				});
				await this.request(req, 5_000);
			} catch (error) {
				this.debugMessage(
					`Abandoned pipe ${String(pipeId)} ${subcommand} failed: ${error instanceof Error ? error.message : String(error)}`
				);
			}
		}
	}

	/**
	 * Open the transport (WebSocket) without sending any authentication.
	 * Authentication is handled at the RocketRideClient level via login().
	 *
	 * @param timeout - Optional timeout in ms for the WebSocket handshake.
	 * @throws Error if the transport is not configured or the connection times out.
	 */
	async _dapConnect(timeout?: number): Promise<void> {
		const transport = this._transport;
		const epoch = this._transportEpoch;
		if (!transport) {
			throw new Error('Transport not configured');
		}
		await transport.connect(timeout);
		if (!this._isCurrentTransport(transport, epoch)) {
			throw new Error('Transport replaced during connect');
		}
	}

	/**
	 * Close connection to the DAP server and clean up resources.
	 *
	 * Delegates to the transport's `disconnect` method which closes the
	 * underlying socket and triggers `onDisconnected` via the transport callback.
	 */
	async disconnect(): Promise<void> {
		// Request the transport to close the connection gracefully
		const transport = this._transport;
		if (transport) {
			this._invalidateBoundTransport(transport, new ConnectionException({ message: 'Disconnected' }));
			await transport.disconnect();
		}
	}

	/**
	 * Check if connected to server.
	 *
	 * Delegates to the transport's connection state; returns false when no
	 * transport is present or the socket is not in the OPEN state.
	 */
	isConnected(): boolean {
		return this._transport?.isConnected() || false;
	}
}
