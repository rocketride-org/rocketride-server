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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * FIRST CONNECT — whether the host's first connection attempt is still to come (R526).
 *
 * At window start the host publishes its connection status to the webviews
 * (busHost's `shell:status`) before the connection manager has begun its first
 * connect: initialize() and the engine reconcile run after the mirrors start,
 * and only an engine's `ready` starts the connect. Published as is, that first
 * status is a plain "disconnected", which a webview reads as settled and
 * offline, so its developer-id gate passes until the root connects and then
 * shuts. While the first connect is still to come, the host publishes that
 * initial status as `connecting` instead: a webview reads it as not settled
 * yet (the shell's ConnectionManager.isStatusKnown) and its gate waits.
 *
 * The window ends for good at the first status that is not the initial plain
 * "disconnected" (the connect began, or failed with an error), or when the
 * host's startup decides no first connect will begin (settle): the welcome
 * page, no credentials, the reconcile finished, or the backstop timer. After
 * it ends, a "disconnected" is published as it is, so a person who
 * disconnects on purpose is never held behind the gate.
 *
 * Pure of VS Code and of the shell, so src/test proves it
 * (firstConnect.test.ts) without a host.
 */

// =============================================================================
// CONSTANTS
// =============================================================================

/** The state published for a root whose first connect is still to come: a transitional state a webview does not read as settled. */
export const FIRST_CONNECT_PENDING_STATE = 'connecting';

/** The root's initial state, the one the window covers. */
const INITIAL_STATE = 'disconnected';

/** The longest the window may stay open, in ms: whatever the startup does, a webview never waits longer for it. */
export const FIRST_CONNECT_BACKSTOP_MS = 60_000;

// =============================================================================
// TYPES
// =============================================================================

/** The part of a connection status the rule reads (the host's ConnectionStatus satisfies it). */
export interface IFirstConnectStatus {
	/** The connection state. */
	state: string;
	/** The last error, set when an attempt failed. */
	lastError?: string;
}

// =============================================================================
// THE WATCH
// =============================================================================

/** Whether the host's first connect is still to come, and what status to publish meanwhile. */
export class FirstConnectWatch {
	/** True until the window ends; never true again after. */
	private pending = true;

	/**
	 * Whether the first connect is still to come.
	 *
	 * @returns True while the window is open.
	 */
	public isPending(): boolean {
		return this.pending;
	}

	/**
	 * The status to publish. While the window is open and the root still
	 * shows the initial plain "disconnected", a copy with the state
	 * FIRST_CONNECT_PENDING_STATE; any other status ends the window for good
	 * and is returned as it is.
	 *
	 * @param status - The root's connection status.
	 * @returns The status to publish (the given object, or a copy; the given one is never changed).
	 */
	public publishable<S extends IFirstConnectStatus>(status: S): S {
		if (this.pending && (status.state !== INITIAL_STATE || status.lastError)) this.pending = false;
		return this.pending ? { ...status, state: FIRST_CONNECT_PENDING_STATE } : status;
	}

	/**
	 * Ends the window: the startup decided no first connect will begin, or the backstop fired.
	 *
	 * @returns True when this call ended it (the published status must be sent again), false when it had ended already.
	 */
	public settle(): boolean {
		const ended = this.pending;
		this.pending = false;
		return ended;
	}
}
