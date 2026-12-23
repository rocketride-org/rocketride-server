// MIT License
//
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
// USAGE — the tokens a turn's model requests used
// =============================================================================

/**
 * Every answer carries the provider's real token counts (a native turn in its answer, a text answer
 * in the response node's `tokens` key), and the meter sums those, input, output, cache reads and
 * cache writes apart. Each request is reserved before it is sent and counts as uncounted until real
 * counts settle it, even counts that arrive after the session stopped waiting. A request that ends
 * with no counts (an older engine, an uncounted stream, a thrown chat, a timeout or stop whose answer
 * never comes) stays uncounted. A request that cannot have been billed is released.
 */

// =============================================================================
// TEXT
// =============================================================================

/**
 * Tokens as the chat shows them, grouped the reader's way.
 *
 * @returns "12,345 tokens" (en-US).
 */
export function tokensText(tokens: number): string {
	return `${tokens.toLocaleString('en-US')} tokens`;
}

/**
 * A duration as the usage line shows it, in whole seconds and never under one, worded as the shell's
 * thinking header words its own ("Thought for 38s").
 *
 * @returns "38s", or "2m 40s" from a minute up.
 */
export function durationText(ms: number): string {
	const total = Math.max(1, Math.round(ms / 1000));
	return total < 60 ? `${total}s` : `${Math.floor(total / 60)}m ${total % 60}s`;
}

/**
 * Requests that came back without the provider's counts, as the chat shows them.
 *
 * @returns "1 request not counted" or "2 requests not counted".
 */
export function uncountedText(requests: number): string {
	return `${requests} ${requests === 1 ? 'request' : 'requests'} not counted`;
}

// =============================================================================
// TOKENS — what the provider reports for a native turn
// =============================================================================

/**
 * A request's real token counts. The four are disjoint: `input` is fresh input only, since the
 * engine subtracts what the cache read or wrote (llm_adapter.py `_split_input_cache`).
 */
export interface Tokens {
	readonly input: number;
	readonly output: number;
	readonly cacheRead: number;
	readonly cacheWrite: number;
}

/**
 * Reads the engine's `tokens` dict (`input`, `output`, `cache_read`, `cache_creation`).
 *
 * @returns The counts, or undefined when the dict is missing or counts nothing, so the request counts as uncounted.
 */
export function readTokens(raw: unknown): Tokens | undefined {
	if (typeof raw !== 'object' || raw === null) return undefined;
	const dict = raw as Record<string, unknown>;
	const count = (key: string): number => {
		const value = dict[key];
		return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : 0;
	};
	const tokens: Tokens = { input: count('input'), output: count('output'), cacheRead: count('cache_read'), cacheWrite: count('cache_creation') };
	return tokens.input + tokens.output + tokens.cacheRead + tokens.cacheWrite > 0 ? tokens : undefined;
}

// =============================================================================
// THE METER
// =============================================================================

/** A request's place in the turn's count, from just before it is sent. Until it settles, it counts as uncounted. */
export interface Reservation {
	/** The provider's counts came, with an answer, with a failure it billed, or after the session stopped waiting. */
	settle(tokens: Tokens): void;
	/** It cannot have been billed (no key, a refused key, a task that never started, a refusal of tools): it counts for nothing. */
	release(): void;
}

/** The meter as a model session sees it: one reservation before each send. */
export interface Meter {
	reserve(): Reservation;
}

/** What a turn's model requests used so far. */
export interface UsageSnapshot {
	/** Requests that count: every one reserved but those released. */
	requests: number;
	/** The provider's counts, summed over the requests that had them; all zero when none had. */
	tokens: Tokens;
	/** Requests with no counts: none came, or they are still on their way. */
	uncounted: number;
}

/** One turn's model requests: what they used. */
export class UsageMeter implements Meter {
	/** Each request that counts; its tokens once the provider's counts came. */
	private readonly requests = new Set<{ tokens?: Tokens }>();

	/** Reserves a request before it is sent. */
	reserve(): Reservation {
		const request: { tokens?: Tokens } = {};
		this.requests.add(request);
		return {
			settle: (tokens) => {
				request.tokens = tokens;
			},
			release: () => {
				this.requests.delete(request);
			},
		};
	}

	/** What the requests used so far: real counts only, and how many had none. */
	snapshot(): UsageSnapshot {
		const counted = [...this.requests].flatMap((r) => (r.tokens ? [r.tokens] : []));
		const sum = (pick: (t: Tokens) => number): number => counted.reduce((n, t) => n + pick(t), 0);
		const tokens: Tokens = { input: sum((t) => t.input), output: sum((t) => t.output), cacheRead: sum((t) => t.cacheRead), cacheWrite: sum((t) => t.cacheWrite) };
		return { requests: this.requests.size, tokens, uncounted: this.requests.size - counted.length };
	}
}
