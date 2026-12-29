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
// SCRIPTED MODEL — a ChatModel that plays a script, for the loop and toolkit tests
// =============================================================================

/**
 * Test support, never imported by product code. It fakes the outermost seam, ChatModel.send, so
 * a test drives the real session, the real adapter and the real loop. One script plays under
 * either adapter: each step is written as a native turn (the Answer's items) or as JSON text,
 * whichever the request asks for. The fake sits before any Question is built, so the client's own
 * checks never run; it checks the turn rules a provider enforces on every send instead.
 */

import { isToolCallItem, isToolResultItem } from 'rocketride';
import type { Item, QuestionHistory, Tool, ToolCallItem } from 'rocketride';

import type { ChatModel, ModelRequest, ModelResponse } from '../model';
import type { Tokens } from '../usage';

/** One reply of a script, adapter-neutral. */
export type Reply =
	/** Call these tools, with a thought beside them. */
	| { readonly calls: ReadonlyArray<readonly [tool: string, args?: Record<string, unknown>]>; readonly thought: string }
	/** End the turn with this answer. */
	| { readonly answer: string }
	/** This reply, cut at the output limit: a native turn stops at max_tokens, a text reply is cut mid-JSON. */
	| { readonly cut: Reply }
	/** Exactly this text: a text reply as written, or a native answer. */
	| { readonly text: string }
	/** Exactly these items as a native turn (a reasoning item, a type this version does not know); as text, their text items joined. */
	| { readonly items: readonly Item[] };

/** One step of a script: a reply, an error the send throws, or either made from the request it answers. */
export type Step = Reply | Error | ((request: ModelRequest) => Reply | Error);

/** A reply asking for tool calls. */
export const plan = (...calls: Array<readonly [string, Record<string, unknown>?]>): Reply => ({ calls, thought: 'working' });

/** A reply that finishes with `answer`. */
export const done = (answer: string): Reply => ({ answer });

/** `step`, cut at the output limit. */
export const cut = (reply: Reply): Reply => ({ cut: reply });

/** Exactly this text. */
export const raw = (text: string): Reply => ({ text });

/** Exactly these items. */
export const said = (...items: Item[]): Reply => ({ items });

/** What every scripted native answer reports, so a test can see real tokens reach the meter. */
export const SCRIPTED_TOKENS: Tokens = { input: 1000, output: 100, cacheRead: 0, cacheWrite: 0 };

/** A scripted model, and what it was asked. */
export interface ScriptedModel extends ChatModel {
	/** Every request sent, in order. */
	readonly requests: ModelRequest[];
	/** The request each script step answered, in order; the same under either adapter. */
	readonly asked: ModelRequest[];
	/** Every turn rule a request broke, as the send that broke it was refused. */
	readonly broken: string[];
}

/**
 * A ChatModel that answers each send with the next step of `script`.
 *
 * @param o.native - False: answer every turn request `unsupported` without using a step, as a node
 *   with no tool calling does, so the session falls back and the script plays as text.
 * @param o.onSend - Runs before a step answers (a user message arriving mid-run, a slow model).
 */
export function scriptedModel(script: Step[], o: { native?: boolean; onSend?: (step: number) => void | Promise<void> } = {}): ScriptedModel {
	const requests: ModelRequest[] = [];
	const asked: ModelRequest[] = [];
	const broken: string[] = [];
	let calls = 0;
	const send = async (request: ModelRequest): Promise<ModelResponse> => {
		requests.push(request);
		const problems = request.kind === 'turn' ? turnProblems(request) : [];
		if (problems.length) {
			broken.push(...problems);
			throw new Error(`scriptedModel: the request broke a turn rule: ${problems.join('; ')}`);
		}
		if (request.kind === 'turn' && o.native === false) return { kind: 'unsupported' };
		const next = script.shift();
		if (next === undefined) throw new Error('scriptedModel: no reply left');
		await o.onSend?.(asked.length);
		asked.push(request);
		const step = typeof next === 'function' ? next(request) : next;
		if (step instanceof Error) throw step;
		if (request.kind === 'text') return { kind: 'text', text: textOf(step) };
		const { items, stop } = turnOf(step, () => `c${++calls}`);
		return { kind: 'turn', items, stop, tokens: SCRIPTED_TOKENS };
	};
	return { name: 'scripted-model', send, requests, asked, broken };
}

/** A reply as a native turn: the Answer's items, and why it stopped. */
function turnOf(step: Reply, id: () => string): { items: Item[]; stop: 'end_turn' | 'tool_use' | 'max_tokens' } {
	if ('cut' in step) return { ...turnOf(step.cut, id), stop: 'max_tokens' };
	if ('answer' in step) return { items: [{ type: 'text', value: step.answer }], stop: 'end_turn' };
	if ('text' in step) return { items: [{ type: 'text', value: step.text }], stop: 'end_turn' };
	if ('items' in step) return { items: [...step.items], stop: step.items.some((item) => item.type === 'toolCall') ? 'tool_use' : 'end_turn' };
	const calls: ToolCallItem[] = step.calls.map(([tool, args]) => ({ type: 'toolCall', value: { id: id(), name: tool, args: args ?? {} } }));
	return { items: [...(step.thought ? [{ type: 'text' as const, value: step.thought }] : []), ...calls], stop: 'tool_use' };
}

/** A reply as the JSON a text model writes. */
function textOf(step: Reply): string {
	if ('cut' in step) {
		const whole = textOf(step.cut);
		return whole.slice(0, Math.ceil(whole.length / 2));
	}
	if ('answer' in step) return JSON.stringify({ thought: 'finishing', done: true, answer: step.answer });
	if ('text' in step) return step.text;
	if ('items' in step) return step.items.flatMap((item) => (item.type === 'text' ? [String(item.value)] : [])).join('');
	return JSON.stringify({ thought: step.thought, tool_calls: step.calls.map(([tool, args]) => ({ tool, args: args ?? {} })) });
}

// =============================================================================
// TURN RULES — what a provider refuses
// =============================================================================

/**
 * The rules a provider enforces on a turn: the conversation is in `history` (never `messages`),
 * its entries start with the user's, roles alternate, the last entry is the user's, nothing is
 * empty, and every tool call is answered exactly once in the user entry right after it, results
 * before any text.
 */
function turnProblems(request: { readonly history: readonly QuestionHistory[]; readonly tools: readonly Tool[] }): string[] {
	const problems: string[] = [];
	const { history } = request;
	if ('messages' in request) problems.push('the request carries messages');
	const names = request.tools.map((tool) => tool.name);
	if (new Set(names).size !== names.length) problems.push('tool names are not unique');
	if (history[0]?.role !== 'user') problems.push("the first entry is not the user's");
	if (history.at(-1)?.role !== 'user') problems.push("the last entry is not the user's");
	history.forEach((entry, i) => {
		if (i > 0 && entry.role === history[i - 1].role) problems.push(`entries ${i - 1} and ${i} are both the ${entry.role}'s`);
		const content = itemsOf(entry);
		if (!content.length || content.some((item) => item.type === 'text' && !String(item.value).trim())) problems.push(`entry ${i} is empty or holds empty text`);
		const asked = entry.role === 'assistant' ? callIdsOf(content) : [];
		const after = history[i + 1];
		const answered = after?.role === 'user' ? resultIdsOf(itemsOf(after)) : [];
		if (entry.role === 'assistant' && [...asked].sort().join() !== [...answered].sort().join()) problems.push(`the calls of entry ${i} are not each answered once in entry ${i + 1}`);
		if (entry.role === 'user') {
			const firstText = content.findIndex((item) => item.type === 'text');
			const lastResult = content.map((item) => item.type).lastIndexOf('toolResult');
			if (firstText !== -1 && lastResult > firstText) problems.push(`entry ${i} has text before a tool result`);
			const before = history[i - 1];
			const made = before?.role === 'assistant' ? callIdsOf(itemsOf(before)) : [];
			if (resultIdsOf(content).some((callId) => !made.includes(callId))) problems.push(`entry ${i} answers a call the entry before it did not make`);
		}
	});
	return problems;
}

/** A history entry's content as items; a string is one text item. */
function itemsOf(entry: QuestionHistory): Item[] {
	if (typeof entry.content === 'string') return entry.content ? [{ type: 'text', value: entry.content }] : [];
	return entry.content;
}

/** The ids of the tool calls among items. */
function callIdsOf(items: readonly Item[]): string[] {
	return items.filter(isToolCallItem).map((item) => item.value.id);
}

/** The call ids the tool results among items answer. */
function resultIdsOf(items: readonly Item[]): string[] {
	return items.filter(isToolResultItem).map((item) => item.value.callId);
}

// =============================================================================
// READING A REQUEST — under either adapter
// =============================================================================

/** One result entry as the model read it: its tool, then what the loop recorded (key, summary or error, note). */
export type ShownResult = { tool: string; key?: string; summary?: string; error?: string; note?: string } & Record<string, unknown>;

/** Matches a text step of the transcript and the results it shows. */
const TEXT_STEP = /^Step \d+\./;
const TEXT_RESULTS = '\nTool results:\n';

/**
 * Every result a request shows the model, oldest first, under either adapter. A result the session
 * wrote itself (a call it did not run) shows as its text under `error`.
 */
export function resultsIn(request: ModelRequest): ShownResult[] {
	if (request.kind === 'text') {
		return request.spec.context.flatMap((item) => {
			const at = item.indexOf(TEXT_RESULTS);
			return TEXT_STEP.test(item) && at !== -1 ? (JSON.parse(item.slice(at + TEXT_RESULTS.length)) as ShownResult[]) : [];
		});
	}
	const tools = new Map<string, string>();
	const shown: ShownResult[] = [];
	for (const entry of request.history) {
		for (const item of itemsOf(entry)) {
			if (isToolCallItem(item)) tools.set(item.value.id, item.value.name);
			if (!isToolResultItem(item)) continue;
			const tool = tools.get(item.value.callId) ?? '';
			const content = item.value.content;
			try {
				shown.push({ ...(JSON.parse(content) as Record<string, unknown>), tool });
			} catch {
				shown.push({ tool, error: content });
			}
		}
	}
	return shown;
}

/**
 * The notes a request's newest user entry holds, under either adapter: the loop's refusals, late
 * returns, the user's messages and other notes, and the session's own.
 */
export function notesIn(request: ModelRequest): string[] {
	if (request.kind === 'text') {
		const { context } = request.spec;
		const lastStep = context.findLastIndex((item) => TEXT_STEP.test(item));
		return context.slice(lastStep + 1);
	}
	const last = request.history.at(-1);
	return last ? itemsOf(last).flatMap((item) => (item.type === 'text' ? [String(item.value)] : [])) : [];
}
