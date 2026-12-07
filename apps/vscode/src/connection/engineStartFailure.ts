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
 * ENGINE START FAILURE — the connection status an engine's start that ends
 * without a connection leaves (R567).
 *
 * An engine's start reports progress ('working'), which the connection
 * manager shows as `connecting`, and then ends in 'ready', 'error' or 'idle'.
 * The manager handled 'error' and 'idle' only for the engine it was connected
 * to; a FIRST start that failed arrived with nothing connected and left the
 * status at `connecting` for good. Since #3787 a webview reads `connecting` as
 * not settled, so its developer-id gate showed "Loading your account…" until
 * something else changed the status.
 *
 * Pure of VS Code, so src/test proves it (engineStartFailure.test.ts).
 */

/** The part of an engine status event the rule reads. */
export interface IEngineEndEvent {
	/** How the start ended: 'error' (it failed) or 'idle' (it stopped, was cancelled, or has nothing to start). */
	phase: 'idle' | 'error';
	/** The engine's mode. */
	mode?: string;
	/** The failure, on 'error'. */
	error?: string;
	/** The engine's own words. */
	message?: string;
}

/** What the connection manager holds when the event arrives. */
export interface IEngineEndContext {
	/** The mode this manager connects to (its group's configured mode). */
	targetMode: string;
	/** The mode it is connected to, if any. */
	connectedMode?: string;
	/** Its connection state now. */
	state: string;
}

/** The status the manager publishes for an engine start that ended without a connection. */
export interface IEngineEndStatus {
	/** Always "disconnected": settled, so a webview's gate decides. */
	state: 'disconnected';
	/** The failure, on 'error' (the engine's error, else its message). */
	lastError?: string;
}

/**
 * The status to publish when an engine start for this manager's mode ends
 * while nothing is connected, or null to leave the status as it is (the
 * manager's connected-engine handling then applies, or the event is for
 * another mode).
 *
 * - 'error' for the target mode: "disconnected" with the error, so the
 *   failure is shown and the status settles.
 * - 'idle' changes nothing. It does not mark the end of a start: the local
 *   engine's start installs first, and its install emits 'idle' ("Engine
 *   installed", engine-local.ts) before the server starts, so settling on it
 *   would publish "disconnected" in the middle of a start that is about to
 *   connect. An engine with nothing to start (docker or service not
 *   installed) emits its 'idle' before any progress, so the status is still
 *   the settled one; a cancelled start is followed by the next start's events.
 *
 * @param event - The engine's 'error' or 'idle' event.
 * @param context - What the manager holds.
 * @returns The status to publish, or null.
 */
export function engineStartEndStatus(event: IEngineEndEvent, context: IEngineEndContext): IEngineEndStatus | null {
	if (context.connectedMode) return null;
	if (event.mode !== context.targetMode) return null;
	if (event.phase === 'error') return { state: 'disconnected', lastError: event.error ?? event.message ?? 'The engine failed to start' };
	return null;
}

/**
 * Whether an engine's 'ready' that carries no address must settle the status:
 * it is for this manager's mode, nothing is connected, and the start's
 * progress left the status at `connecting`. The manager cannot connect to an
 * engine with no address, so it publishes "disconnected" with this error.
 *
 * @param event - The 'ready' event's mode and address.
 * @param context - What the manager holds.
 * @returns The status to publish, or null.
 */
export function engineReadyWithoutAddressStatus(event: { mode?: string; uri?: string }, context: IEngineEndContext): IEngineEndStatus | null {
	if (event.uri || context.connectedMode || event.mode !== context.targetMode) return null;
	return context.state === 'connecting' ? { state: 'disconnected', lastError: 'The engine reported ready without an address' } : null;
}
