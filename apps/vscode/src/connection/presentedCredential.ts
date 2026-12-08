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
 * PRESENTED CREDENTIAL — the credential a live connection presented at
 * connect, held with the connection attempt that presented it (R495).
 *
 * The host answers its credential beside its identity (the App Builder
 * preview's window session, the dev-tool README fetch, the shared-mode
 * deploy mirror). The identity is the live connection's account; the
 * credential used to be read from the stored sign-in on every ask. During an
 * account switch the store already holds B's token while the connection is
 * still A's, so one answer could pair A's identity with B's token.
 *
 * The connection manager now records the credential an attempt presents,
 * immediately before it presents it, and answers only while that attempt is
 * the live connection. A reconnect is a new attempt: it presents (and so
 * replaces) the credential together with the identity the server gives it.
 * With no live connection the answer is none, never the stored token.
 *
 * Pure of VS Code, so src/test proves it (presentedCredential.test.ts).
 */

/** The live connection the answer is asked for. */
export interface ILiveConnection {
	/** The connection attempt that owns the connection now (undefined when none does). */
	attempt: number | undefined;
	/** True while that attempt's connection is up and signed in. */
	connected: boolean;
}

/** The credential the live connection presented, held with its attempt. */
export class PresentedCredential {
	/** The last credential presented, and the attempt that presented it. */
	private held?: { attempt: number; credential: string };

	/**
	 * Records the credential an attempt is about to present. Replaces the
	 * credential of any earlier attempt.
	 *
	 * @param attempt - The connection attempt presenting it.
	 * @param credential - The credential it presents.
	 */
	public present(attempt: number, credential: string): void {
		this.held = { attempt, credential };
	}

	/** Drops the held credential (every attempt was retired: disconnect, config change, dispose). */
	public clear(): void {
		this.held = undefined;
	}

	/**
	 * The live connection's credential.
	 *
	 * @param live - The attempt owning the connection now, and whether it is up.
	 * @returns The credential that attempt presented, or '' when there is no
	 *          live connection or it was presented by another attempt.
	 */
	public of(live: ILiveConnection): string {
		if (!this.held || !live.connected || live.attempt === undefined) return '';
		return this.held.attempt === live.attempt ? this.held.credential : '';
	}
}
