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
// RUN TRACE — what each step of a test run received, as the model reads it
// =============================================================================

/**
 * The trace of a test run, as the model reads it.
 *
 * A run the agent starts records its flow (`pipelineTraceLevel: 'summary'`), and each `send` or
 * `chat` answer carries a short account of that request: what every step received, how much, what
 * failed, and which wired inputs carried nothing. A run that answers without an error but with the
 * wrong or an empty result is the case this is for: the account shows where the data stopped.
 *
 * Reading the trace never fails a call: with no log, no events or any error the answer goes out
 * without an account.
 */

import type { RocketRideClient } from 'rocketride';

import { parseTraceEvent } from '../../../components/trace/parseTraceEvent';
import type { TraceEvent } from '../../../components/trace/types';
import type { RunRecord, Wire } from '../turn';
import { isJsonObject, redactSecrets, redactText, sleep } from './common';

/** The lanes that open and close a request and carry no data. */
const CONTROL_LANES = new Set(['open', 'closing', 'close']);

/** The trace level a run of the agent's is started with when the call names none. */
export const AGENT_TRACE_LEVEL = 'summary';

/** What sets an account off from the result before it. A result is JSON, which holds no blank line, so this never sits inside one. */
export const TRACE_MARK = '\n\nTrace of this request';

/** The longest an answer waits for its account, reads included, and the pause between reads. */
const TRACE_WAIT_MS = 3000;
const PAUSE_MS = 400;
/** The most lines of one account. */
const MAX_LINES = 14;

/**
 * The wired inputs of the pipeline a `use` call sends, when the call records a trace that carries them.
 *
 * @param options - The call's first argument, as the client gets it.
 * @returns The wires, or undefined when the call sends no pipeline or its trace level records no data.
 */
export function tracedWires(options: unknown): Wire[] | undefined {
	if (!isJsonObject(options) || (options.pipelineTraceLevel !== 'summary' && options.pipelineTraceLevel !== 'full')) return undefined;
	const { pipeline } = options;
	if (!isJsonObject(pipeline) || !Array.isArray(pipeline.components)) return undefined;
	const wires: Wire[] = [];
	for (const c of pipeline.components.filter(isJsonObject)) {
		if (typeof c.id !== 'string' || !Array.isArray(c.input)) continue;
		for (const i of c.input) if (isJsonObject(i) && typeof i.lane === 'string' && typeof i.from === 'string') wires.push({ to: c.id, lane: i.lane, from: i.from });
	}
	return wires;
}

/** How much a lane carried, in the words the trace gives: characters, items, or the value itself, secrets stripped and then cut. */
function amountOf(data: unknown, hide: (text: string) => string): { chars?: number; items?: number; other?: string } {
	if (data === null || data === undefined) return {};
	if (isJsonObject(data)) {
		if (typeof data.length === 'number') return { chars: data.length };
		if (typeof data.count === 'number') return { items: data.count };
	}
	// redact before the cut, as clip does: a cut inside a credential leaves a part no pattern matches
	const text = redactText(hide(typeof data === 'string' ? data : JSON.stringify(redactSecrets(data, hide))));
	return { other: text.length > 90 ? `${text.slice(0, 90)}…` : text };
}

/**
 * The account of one request, from its flow events.
 *
 * @param events - The request's flow events, in order.
 * @param wires - The pipeline's wired inputs, to name the ones that carried nothing.
 * @param hide - Hides the values the run's file tools hid, before an error or a value is cut.
 * @returns The account, led by TRACE_MARK, or '' when there are no events. Without the request's end it is partial and names no empty input.
 */
function traceSummary(events: readonly TraceEvent[], wires: readonly Wire[], hide: (text: string) => string): string {
	if (events.length === 0) return '';
	const ended = events.some((e) => e.op === 'end');
	const got = new Map<string, { to: string; lane: string; from?: string; times: number; chars?: number; items?: number; other?: string }>();
	const errors: string[] = [];
	const odd: string[] = [];
	for (const e of events) {
		const lane = e.trace.lane;
		const to = e.component;
		if (e.trace.error) errors.push(`${to ?? 'a step'} failed: ${redactText(hide(String(e.trace.error))).slice(0, 220)}`);
		if (!to || !lane || CONTROL_LANES.has(lane)) continue;
		if (e.op === 'leave' && e.trace.result !== undefined && e.trace.result !== 'continue') odd.push(`${to} answered "${redactText(hide(String(e.trace.result))).slice(0, 60)}" on ${lane}`);
		if (e.op !== 'enter') continue;
		const from = e.pipes.length > 2 ? e.pipes[e.pipes.length - 2] : undefined;
		const key = `${to}\n${lane}\n${from ?? ''}`;
		const row = got.get(key) ?? { to, lane, from, times: 0 };
		const amount = amountOf(e.trace.data, hide);
		row.times += 1;
		if (amount.chars !== undefined) row.chars = (row.chars ?? 0) + amount.chars;
		if (amount.items !== undefined) row.items = (row.items ?? 0) + amount.items;
		row.other = amount.other ?? row.other;
		got.set(key, row);
	}
	const lines = [...got.values()].map((r) => {
		const size = r.chars !== undefined ? `${r.chars} characters` : r.items !== undefined ? `${r.items} ${r.items === 1 ? 'item' : 'items'}` : (r.other ?? 'no size given');
		return `- ${r.to} received ${r.lane}${r.times > 1 ? ` ${r.times} times` : ''}: ${size}${r.from ? ` (from ${r.from})` : ''}`;
	});
	const reached = new Set([...got.values()].map((r) => `${r.to}\n${r.lane}`));
	const silent = !ended ? [] : wires.filter((w) => !CONTROL_LANES.has(w.lane) && !reached.has(`${w.to}\n${w.lane}`)).map((w) => `${w.to} on ${w.lane} (wired from ${w.from})`);
	const mark = `${TRACE_MARK}${ended ? '' : ' (partial: its end is not in the log yet, so later steps may be missing)'}`;
	if (!lines.length && !errors.length) return `${mark}: no step ${ended ? 'received any data' : 'is recorded as receiving data'}.${silent.length ? ` Wired but empty: ${silent.join('; ')}.` : ''}`;
	const times = events.map((e) => e.eventTime);
	const took = times.length > 1 ? ` (${(Math.max(...times) - Math.min(...times)).toFixed(1)} s)` : '';
	const out = [`${mark}${took}, in the order steps received data:`, ...lines.slice(0, MAX_LINES)];
	if (lines.length > MAX_LINES) out.push(`- and ${lines.length - MAX_LINES} more`);
	for (const line of [...new Set(errors)].slice(0, 3)) out.push(`- ${line}`);
	for (const line of [...new Set(odd)].slice(0, 3)) out.push(`- ${line}`);
	if (silent.length) out.push(`Received nothing in this request: ${silent.slice(0, 6).join('; ')}. An empty or wrong answer usually starts at the first of these.`);
	return out.join('\n');
}

/**
 * Reads one request's flow events from the run log and gives its account.
 *
 * The log is read from where it stood before the request, flow events only, until the request's end is in it
 * or the time is up. A later read goes on from the last page, which it takes again because it may have grown,
 * and the run record keeps that position, so a long run's account does not page through its earlier requests.
 *
 * @param client - The connected client.
 * @param run - The run the request went to: its stream, when it started (the server's clock), its wires and its log position, which moves on.
 * @param traceId - The request's trace id, from its answer.
 * @param from - The run's log position before the request; without one the log is read from the run's start.
 * @param waitMs - The longest the account may hold the answer up, reads included (tests pass their own).
 * @param hide - Hides the values the run's file tools hid.
 * @returns The account, partial when the request's end was not read, or '' when the log holds nothing for the request or cannot be read.
 */
export async function requestTrace(client: Pick<RocketRideClient, 'log'>, run: Pick<RunRecord, 'projectId' | 'source' | 'startTime' | 'wires' | 'logSeq'>, traceId: string, from?: number, waitMs = TRACE_WAIT_MS, hide = (text: string): string => text): Promise<string> {
	const over = new AbortController();
	const timeUp = sleep(waitMs, over.signal).then(() => over.abort());
	const passed: TraceEvent[] = [];
	let last: TraceEvent[] = [];
	let cursor = from;
	try {
		while (!over.signal.aborted) {
			const page = await Promise.race([client.log.read({ projectId: run.projectId, source: run.source }, { fromTime: run.startTime, cursor, maxEvents: 500, types: ['apaevt_flow'] }), timeUp]);
			if (!page) break;
			last = page.events.flatMap(({ body }) => (body.traceId === traceId ? (parseTraceEvent(body) ?? []) : []));
			if (last.some((e) => e.op === 'end')) break;
			if (page.nextSeq !== undefined && page.nextSeq !== cursor) {
				passed.push(...last);
				last = [];
				cursor = run.logSeq = page.nextSeq;
			} else await sleep(PAUSE_MS, over.signal);
		}
		return traceSummary([...passed, ...last], run.wires ?? [], hide);
	} catch {
		return '';
	} finally {
		over.abort();
	}
}
