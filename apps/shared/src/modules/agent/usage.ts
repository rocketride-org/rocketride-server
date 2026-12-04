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
// USAGE — what a turn's model requests cost
// =============================================================================

/**
 * Every answer carries the provider's real token counts (a native turn in its answer, a text answer
 * in the response node's `tokens` key), and the meter prices those, input, output, cache reads and
 * cache writes apart. Prices come from one dated table; a model the table does not list shows its
 * tokens and no dollars. Each request is reserved before it is sent and counts as uncounted until
 * real counts settle it, even counts that arrive after the session stopped waiting. A request that
 * ends with no counts (an older engine, an uncounted stream, a thrown chat, a timeout or stop whose
 * answer never comes) stays uncounted. A request that cannot have been billed is released.
 */

// =============================================================================
// PRICES
// =============================================================================

/** One model's prices, in USD per million tokens. */
export interface PriceRow {
	/** The model, as its model node's `model` field names it. */
	model: string;
	input: number;
	/** Input tokens written to the prompt cache (5-minute entries). */
	cacheWrite: number;
	cacheRead: number;
	output: number;
}

/**
 * The prices the meter knows: every model the picker offers (modelEngine.ts). OpenAI's are its standard
 * short-context rates, and Haiku 5.5's are for prompts up to 100,000 tokens. Anthropic's model node marks
 * the cached start (nodes/src/nodes/llm_anthropic/anthropic.py, SUPPORTS_PROMPT_CACHE_PREFIX). OpenAI's
 * does not, so its cache rates are never read and repeat the input rate.
 *
 * Read on 2026-11-04 from https://platform.claude.com/docs/en/about-claude/pricing and
 * https://developers.openai.com/api/docs/pricing.
 */
export const PRICES: readonly PriceRow[] = [
	{ model: 'claude-fable-5-1', input: 10, cacheWrite: 12.5, cacheRead: 0.25, output: 50 },
	{ model: 'claude-opus-5-5', input: 4, cacheWrite: 5, cacheRead: 0.2, output: 20 },
	{ model: 'claude-opus-5', input: 5, cacheWrite: 6.25, cacheRead: 0.5, output: 25 },
	{ model: 'claude-sonnet-5-5', input: 2, cacheWrite: 2.5, cacheRead: 0.1, output: 10 },
	{ model: 'claude-haiku-5-5', input: 0.1, cacheWrite: 0.125, cacheRead: 0.01, output: 0.5 },
	{ model: 'gpt-6-astra', input: 10, cacheWrite: 10, cacheRead: 10, output: 50 },
	{ model: 'gpt-6.1-sol', input: 2, cacheWrite: 2, cacheRead: 2, output: 10 },
	{ model: 'gpt-6-sol', input: 2, cacheWrite: 2, cacheRead: 2, output: 10 },
	{ model: 'gpt-6-luna', input: 0.1, cacheWrite: 0.1, cacheRead: 0.1, output: 0.5 },
	{ model: 'gpt-5.4', input: 2.5, cacheWrite: 2.5, cacheRead: 2.5, output: 15 },
	{ model: 'gpt-5.4-mini', input: 0.75, cacheWrite: 0.75, cacheRead: 0.75, output: 4.5 },
];

// =============================================================================
// TEXT
// =============================================================================

/**
 * A cost as the chat shows it.
 *
 * @returns "$0.42" or "<$0.01".
 */
export function costText(usd: number): string {
	return usd < 0.005 ? '<$0.01' : `$${usd.toFixed(2)}`;
}

/**
 * Tokens as the chat shows them.
 *
 * @returns "12,345 tokens".
 */
export function tokensText(tokens: number): string {
	return `${tokens.toLocaleString('en-US')} tokens`;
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

/** The USD of real tokens at a row's rates. */
export function priceOf(rates: Pick<PriceRow, 'input' | 'output' | 'cacheRead' | 'cacheWrite'>, t: Tokens): number {
	return (t.input * rates.input + t.output * rates.output + t.cacheRead * rates.cacheRead + t.cacheWrite * rates.cacheWrite) / 1e6;
}

// =============================================================================
// THE METER
// =============================================================================

/** A request's place in the turn's count, from just before it is sent. Until it settles, it counts as uncounted. */
export interface Reservation {
	/**
	 * The provider's counts came, with an answer, with a failure it billed, or after the session stopped waiting.
	 *
	 * @returns What the request cost at the model's price; undefined for a model the table does not list.
	 */
	settle(tokens: Tokens): number | undefined;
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
	/** Their cost at the model's price; unset for a model the table does not list. */
	usd?: number;
	/** Requests with no counts: none came, or they are still on their way. */
	uncounted: number;
}

/** What a meter is built with. */
export interface MeterOptions {
	/** The model the requests go to; unset or missing from the price table, the meter shows tokens and no dollars. */
	model?: string;
}

/** One turn's model requests: what they used. */
export class UsageMeter implements Meter {
	/** The model's prices, when the table has them. Only these ever show as dollars. */
	readonly row: PriceRow | undefined;
	/** Each request that counts; its tokens once the provider's counts came. */
	private readonly requests = new Set<{ tokens?: Tokens }>();

	constructor(o: MeterOptions = {}) {
		this.row = PRICES.find((row) => row.model === o.model);
	}

	/** Reserves a request before it is sent. */
	reserve(): Reservation {
		const request: { tokens?: Tokens } = {};
		this.requests.add(request);
		return {
			settle: (tokens) => {
				request.tokens = tokens;
				return this.row ? priceOf(this.row, tokens) : undefined;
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
		const { row } = this;
		return { requests: this.requests.size, tokens, ...(row ? { usd: counted.reduce((n, t) => n + priceOf(row, t), 0) } : {}), uncounted: this.requests.size - counted.length };
	}
}
