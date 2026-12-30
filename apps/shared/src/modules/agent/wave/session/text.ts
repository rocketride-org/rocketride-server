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
// TEXT CONVERSATION — the turn flattened into one text question, read with parseReply
// =============================================================================

/**
 * The adapter for every node without native tool calling: the engine refuses a tools question from
 * those with `tools_unsupported` before any provider call, and the session moves here. Each request
 * is today's text question: the tools described in the instructions, the JSON reply format, the
 * earlier turns as history, and the turn so far as context, one item per step (the model's thought,
 * then its tool results or its answer) followed by the notes after it. The model never sees call
 * ids: this file mints them, and shows results in call order.
 */

import type { ModelRequest, ModelResponse } from '../../model';
import { TEXT_RESPONSE_FORMAT } from '../../prompts';
import { isJsonObject } from '../../toolkits/common';
import { tryParse, type Parsed } from '../memory';
import type { QuestionSpec, ToolCall, ToolSpec } from '../plan';
import type { CallId, Conversation, Opening, PlannedCall, Reading, Round } from './index';

/** The question of every step's request. */
const NEXT_QUESTION = 'Plan the next set of tool calls, or set done=true if the goal is already met.';

/** The role of the conclusion: a plain answer, not a plan. */
const CONCLUDE_ROLE = 'You are a helpful assistant.';

const CONCLUDE_QUESTION = 'Based on the above, provide a complete and accurate final answer. The work stopped before it was finished: if something the goal needs is still unknown, say what is missing rather than guessing. Do not put source code or file contents in the answer, and do not ask the user to create, edit or paste files: only you change files. Say briefly what was done, what was not, and what you would do next.';

/** Opens the text conversation. */
export function textConversation(o: Opening): Conversation {
	return new TextConversation(o);
}

class TextConversation implements Conversation {
	readonly adapter = 'text' as const;
	/** The turn so far as context items, oldest first. */
	private readonly items: string[] = [];
	/** The last reply with calls, until answer() shows it with its results. */
	private last: { readonly thought: string; readonly calls: readonly PlannedCall[]; readonly problems: readonly string[] } | undefined;
	private steps = 0;
	private minted = 0;
	private concluding = false;

	constructor(private readonly o: Opening) {}

	answer(round: Round): void {
		const byId = new Map(round.results.map((result) => [result.id, result.entry]));
		if (byId.size !== round.results.length) throw new Error('A call was answered twice.');
		const { last } = this;
		this.last = undefined;
		if (last) {
			const entries = last.calls.map((call) => {
				const entry = byId.get(call.id);
				if (!entry) throw new Error(`Call ${call.id} was left unanswered.`);
				byId.delete(call.id);
				return entry;
			});
			this.items.push(this.step(last.thought, `Tool results:\n${JSON.stringify(entries, null, 2)}`), ...last.problems.map((problem) => `Skipped: ${problem}`));
		}
		if (byId.size) throw new Error(`The last reply made no call ${[...byId.keys()].join(', ')}.`);
		this.items.push(...round.notes.filter((note) => note.trim()));
	}

	retry(problems: readonly string[]): void {
		this.answer({ results: [], notes: [`Your previous reply was not usable: ${problems.join('; ')}. Reply with exactly one of the two shapes in Response Format, and nothing around it. The tools are: ${this.o.prefix.tools.map((tool) => tool.name).join(', ')}.`] });
	}

	resume(): void {
		throw new Error('A text reply carries no stop reason, so it is never cut.');
	}

	conclude(): void {
		this.concluding = true;
	}

	request(): ModelRequest {
		const { prefix, history, request } = this.o;
		const asked = { history: [...history], goals: [request], context: [...this.items], expectJson: false };
		const spec: QuestionSpec = this.concluding
			? { ...asked, role: CONCLUDE_ROLE, instructions: [], question: CONCLUDE_QUESTION, cachePrefix: false }
			: {
					...asked,
					role: prefix.role,
					instructions: [...prefix.instructions, { title: 'Available Tools', text: catalog(prefix.tools) }, { title: 'Response Format', text: TEXT_RESPONSE_FORMAT }],
					question: NEXT_QUESTION,
					cachePrefix: true,
				};
		return { kind: 'text', spec };
	}

	take(response: ModelResponse): Reading {
		if (response.kind !== 'text') throw new Error(`A text conversation got a ${response.kind} answer.`);
		if (this.concluding) return { kind: 'answer', thought: '', answer: plainConclusion(response.text), cut: false };
		const reply = parseReply(response.text);
		// step: done=true beside calls is not a finish, since a done reply has no calls; the calls run
		const [first, ...rest] = reply.toolCalls.map((call): PlannedCall => ({ ...call, id: `t${++this.minted}` as CallId }));
		if (first) {
			this.last = { thought: reply.thought, calls: [first, ...rest], problems: reply.problems };
			return { kind: 'calls', thought: reply.thought, calls: [first, ...rest] };
		}
		if (reply.done) {
			this.items.push(this.step(reply.thought, `Your answer:\n${reply.answer}`));
			return { kind: 'answer', thought: reply.thought, answer: reply.answer, cut: false };
		}
		return { kind: 'unusable', thought: reply.thought, problems: reply.problems, cut: false };
	}

	/** One step of the transcript: its number and the model's thought, then what came of it. */
	private step(thought: string, body: string): string {
		this.steps++;
		return `Step ${this.steps}.${thought.trim() ? ` ${thought}` : ''}\n${body}`;
	}
}

/** Writes the tool catalog: one compact JSON line per tool, memory.peek last. */
function catalog(tools: readonly ToolSpec[]): string {
	return tools.map(({ name, description, parameters }) => JSON.stringify({ name, description, parameters })).join('\n');
}

// =============================================================================
// REPLY — reading the model's reply and repairing what can be repaired
// =============================================================================

/**
 * Models get the reply format wrong in small, regular ways. parseReply finds
 * the JSON in the model's text and repairs those slips once, so the
 * conversation can trust the TextReply it gets. This is a port of Wave's
 * `normalize_plan` (`nodes/src/nodes/agent_rocketride/planner.py`); the problem
 * strings are worded for the model to act on, so they match it word for word.
 */

/** A text reply, read: its reasoning, its tool calls, and whether it asked to finish. */
interface TextReply {
	/** Why the model chose this reply. */
	thought: string;
	/** The tool calls to run, in order. */
	toolCalls: ToolCall[];
	/** Whether the reply asked to finish with a non-blank answer and no call was dropped. */
	done: boolean;
	/** The final answer text, when done. */
	answer: string;
	/** Problems found while parsing the reply, worded for the model. */
	problems: string[];
}

// =============================================================================
// SCAN — one walk of the reply, finding the JSON at its top level
// =============================================================================

/**
 * Where a JSON value can open in a reply: an array, or an object by its first key (quoted either way,
 * or bare) or by its close. The quote may be curly, a backtick or escaped, a comment may stand before
 * it, and zero-width characters count as space. Any other `{` is a brace in prose, matched alone.
 */
const JSON_OPEN = /\[|\{[\s\u200b-\u200d\u2060]*(?:["'`\\/}\u2018-\u201f]|[\w$]+\s*:)|\{/g;

/** What a string can open with, straight or curly: text with none of these holds no string. */
const QUOTE = /["'`\u2018-\u201f]/;

/**
 * A Markdown link's label, up to the `(` of its target: one line with no bracket, brace or backslash,
 * whose only quotes are backticks in pairs and apostrophes after three word characters, where no
 * string opens (a prefix such as `b'` is shorter). Its `]` then stands outside any string: prose.
 */
const LINK_LABEL = /^\[(?:\w{3}'|[^\][{}"'`\\\n\u2018-\u201f]|`(?:\w{3}'|[^\][{}"'`\\\n\u2018-\u201f])*`)*\]\($/;

/** The keys that make a JSON object a reply: a call, a plan of calls, or a finish. */
const REPLY_KEYS = ['tool', 'tool_calls', 'answer', 'done'];

/**
 * Walks a reply once and returns the JSON values at its top level, in order, and whether a tool-call
 * markup call opens there after them. A reply that is JSON as a whole, or one fence of it, is that one
 * value (`whole`). Otherwise
 * each value runs from its opening to the bracket that closes it, with strings and their escapes
 * passed over, so a fence, a call or markup inside a string is that string's text. The walk ends at
 * the first value that does not parse, closed or cut short: where it ends is unknown, so nothing
 * after its opening is top level. One with no quote in it holds no string, so it ends where it
 * closes and is prose: an object literal or a style rule; so is a link label (LINK_LABEL). The walk ends at markup too: JSON after
 * that is a parameter's value. Braces in prose that close are passed over whole; markup that opens
 * inside them, or after one left open, is read only when no quote stands between the two.
 */
function scanReply(text: string): { values: unknown[]; markup: boolean; whole?: true } {
	const whole = tryParse((WHOLE_FENCE.exec(text)?.[1] ?? text).trim());
	if (whole.ok) return { values: [whole.value], markup: false, whole: true };
	const values: unknown[] = [];
	for (let from = 0, call = -1; ; ) {
		JSON_OPEN.lastIndex = MARKUP_CALL.lastIndex = from;
		const brace = JSON_OPEN.exec(text);
		const open = brace?.index ?? text.length;
		if (call < from) call = MARKUP_CALL.exec(text)?.index ?? text.length;
		if (call < open) return { values, markup: true };
		let at = open;
		for (let depth = 0, quoted = false; at < text.length; at++) {
			const ch = text[at];
			if (quoted) {
				if (ch === '\\') at++;
				else if (ch === '"') quoted = false;
			} else if (ch === '"') quoted = true;
			else if (ch === '{' || ch === '[') depth++;
			else if ((ch === '}' || ch === ']') && --depth === 0) break;
		}
		const parsed = tryParse(text.slice(open, at + 1));
		const json = brace?.[0] !== '{';
		if (parsed.ok) values.push(parsed.value);
		else if (at >= text.length || call < at) return { values, markup: !json && call < text.length && !QUOTE.test(text.slice(open, call)) };
		else if (json && QUOTE.test(text.slice(open, at)) && !LINK_LABEL.test(text.slice(open, at + 2))) return { values, markup: false };
		from = at + 1;
	}
}

// =============================================================================
// REPAIR — one rule per slip
// =============================================================================

/** Names a parsed JSON value's type the way the model's reply is described to it. */
function jsonType(value: unknown): string {
	if (value === null) return 'null';
	if (Array.isArray(value)) return 'array';
	return typeof value;
}

/** Reads a field as text: absent is empty, text stays, anything else is written out. */
function asText(value: unknown): string {
	if (value === undefined || value === null) return '';
	if (typeof value === 'string') return value;
	return typeof value === 'object' ? JSON.stringify(value) : String(value);
}

/** Reads `done`, where the text "true" counts as true and "false" does not. */
function readDone(value: unknown): boolean {
	if (typeof value === 'string') return value.trim().toLowerCase() === 'true';
	return value === true;
}

/** The keys of a call that name or describe it rather than hold an argument. */
const CALL_KEYS = new Set(['tool', 'name', 'function', 'args', 'arguments', 'input', 'parameters', 'id', 'type']);

/**
 * An entry's non-call keys are its arguments, values untouched. `name` is an argument whenever
 * `tool` is given, and `input`/`parameters` are when `plainText` says they hold plain text, since
 * a tool may take arguments by those names.
 */
function flatArgs(entry: Record<string, unknown>, plainText: boolean): Record<string, unknown> {
	const named = typeof entry.tool === 'string' && entry.tool !== '';
	return Object.fromEntries(
		Object.entries(entry).filter(([key]) => {
			if (key === 'name') return named;
			if (key === 'input' || key === 'parameters') return plainText;
			return !CALL_KEYS.has(key);
		})
	);
}

/**
 * Reads one `tool_calls` entry as `{tool, args}`, or returns null with a problem recorded. Unlike
 * Python Wave, which reads only `args` and OpenAI's `arguments`, it takes the first non-null of
 * `entry.args`, `fn.arguments`, `entry.input`, `fn.input`, `entry.parameters`, `fn.parameters`
 * (`fn` = the `function` object), parsing JSON text: Claude writes Anthropic's `{name, input}` and
 * sometimes flat arguments, which otherwise ran as `{}` and failed untraceably. With none, the
 * entry's other keys are the arguments (flatArgs). Non-JSON text in the entry's own
 * `input`/`parameters` with other keys beside it is an argument of that name, read flat.
 */
function readCall(entry: unknown, index: number, problems: string[]): ToolCall | null {
	if (!isJsonObject(entry)) {
		problems.push(`tool_calls[${index}] was not an object`);
		return null;
	}
	const fn = isJsonObject(entry.function) ? entry.function : entry;
	const name = entry.tool || fn.name;
	const sources = [entry.args, fn.arguments, entry.input, fn.input, entry.parameters, fn.parameters];
	// A null source counts as absent: "args": null beside OpenAI's arguments still means those arguments.
	const taken = sources.findIndex((value) => value !== undefined && value !== null);
	let args: unknown = taken === -1 ? flatArgs(entry, false) : sources[taken];
	if (typeof args === 'string') {
		const text = args.trim();
		const parsed: Parsed = text ? tryParse(text) : { ok: true, value: {} };
		const ownText = taken === 2 || taken === 4;
		if (ownText && !(text && parsed.ok && isJsonObject(parsed.value)) && Object.keys(flatArgs(entry, false)).length) {
			args = flatArgs(entry, true);
		} else if (parsed.ok) {
			args = parsed.value;
		} else {
			problems.push(`tool_calls[${index}] arguments were not valid JSON`);
			return null;
		}
	}
	if (typeof name !== 'string' || !name) {
		problems.push(`tool_calls[${index}] named no tool`);
		return null;
	}
	if (!isJsonObject(args)) {
		problems.push(`tool_calls[${index}] args were not an object`);
		return null;
	}
	return { tool: name, args };
}

/**
 * Reads `tool_calls`. Only a missing or null value means "no calls"; any other
 * is checked like a call, so it cannot vanish. A single call object is wrapped
 * in a list. `dropped` is true when anything the reply described was lost.
 */
function readCalls(raw: unknown, problems: string[]): { calls: ToolCall[]; dropped: boolean } {
	let entries: unknown = raw ?? [];
	if (isJsonObject(entries)) entries = [entries];
	if (!Array.isArray(entries)) {
		problems.push('tool_calls was not a list');
		return { calls: [], dropped: true };
	}
	const calls: ToolCall[] = [];
	entries.forEach((entry, index) => {
		const call = readCall(entry, index, problems);
		if (call) calls.push(call);
	});
	return { calls, dropped: calls.length < entries.length };
}

/**
 * A reply that is itself one call, `{tool, args}` with no `tool_calls` around it, as some models write a
 * single step: that call, without the reply's own keys. Undefined for any other reply.
 */
function bareCall(reply: Record<string, unknown>): Record<string, unknown> | undefined {
	if (typeof reply.tool !== 'string' || !reply.tool) return undefined;
	const { thought: _thought, done: _done, answer: _answer, ...call } = reply;
	return call;
}

/**
 * The conclusion as the person reads it. It is asked for as plain text, but a model that has answered in
 * JSON all turn may wrap it the same way, under `answer` or a key of its own: then the text inside is the
 * conclusion. A tool call, where words were asked for, is none, so it reads as blank and the loop reports instead.
 */
function plainConclusion(text: string): string {
	const parsed = tryParse((WHOLE_FENCE.exec(text)?.[1] ?? text).trim());
	if (!parsed.ok || typeof parsed.value !== 'object' || parsed.value === null) {
		// markup is read only in text that is not JSON: inside a JSON wrapper it is a value, the `thought` say
		const markup = MARKUP_OPEN.exec(text);
		return markup ? text.slice(0, markup.index).trim() : text;
	}
	const inner = isJsonObject(parsed.value) ? parsed.value.answer : undefined;
	const answer = typeof inner === 'object' ? allText(inner) : asText(inner);
	return answer.trim() ? answer : allText(parsed.value);
}

/** A text that is one fenced block, untagged or tagged json, with nothing around it. */
const WHOLE_FENCE = /^\s*```(?:json)?[ \t]*\r?\n([\s\S]*?)```\s*$/i;

/** Every text in a JSON value, a paragraph each, passing over tool calls and the model's own `thought`; blank when there is none. */
function allText(value: unknown): string {
	if (typeof value === 'string') return value.trim() ? value : '';
	if (typeof value !== 'object' || value === null) return '';
	if ('tool' in value || 'tool_calls' in value || 'function' in value) return '';
	if ('name' in value && ['args', 'arguments', 'input', 'parameters'].some((key) => key in value)) return '';
	return Object.entries(value)
		.filter(([key]) => key !== 'thought')
		.map(([, inner]) => allText(inner))
		.filter(Boolean)
		.join('\n\n');
}

/** A reply that asked for nothing, with the reason it could not be used. */
function unusable(problem: string): TextReply {
	return { thought: '', toolCalls: [], done: false, answer: '', problems: [problem] };
}

// =============================================================================
// MARKUP — tool calls written as provider tool-call markup
// =============================================================================

/**
 * Provider tool-call markup: some models write their calls as the tags their provider uses internally,
 * `<P calls><P invoke name="tool"><P parameter name="key" string="true">value</P parameter></P invoke></P calls>`,
 * where P is a marker the provider puts on every tag, or nothing. Every closing tag must carry the marker of its
 * opening tag, so tags inside a value (source code, say) are not taken for the markup's own.
 */
const MARKUP_OPEN = /<([^\s<>/"'=]{0,24})\s*\w*calls\s*>(?=\s*<\1\s*invoke\s)/;
const MARKUP_BLOCK = /<([^\s<>/"'=]{0,24})\s*(\w*calls)\s*>(\s*<\1\s*invoke\s[\s\S]*?)<\/\1\s*\2\s*>/g;
const MARKUP_INVOKE = /<([^\s<>/"'=]{0,24})\s*invoke\s+name="([^"]+)"\s*>([\s\S]*?)<\/\1\s*invoke\s*>/g;
/** An opened call, with or without the wrapper around it, and wider than MARKUP_INVOKE reads: JSON after a call written loosely is still a value. */
const MARKUP_CALL = /<[^\s<>/"'=]{0,24}\s*invoke\s/gi;
const MARKUP_PARAMETER = /<([^\s<>/"'=]{0,24})\s*parameter\s+name="([^"]+)"\s+string="(true|false)"\s*>([\s\S]*?)<\/\1\s*parameter\s*>/g;

/**
 * Reads the calls of a reply written as provider tool-call markup, the text before them as the thought.
 * `string="true"` marks a value that is text as it stands; any other is JSON. Undefined unless all of the
 * markup reads: a reply cut short could otherwise run half a call, such as a file write missing its end.
 */
function markupReply(text: string): TextReply | undefined {
	const toolCalls: ToolCall[] = [];
	let whole = true;
	let end = -1;
	const outside = text.replace(MARKUP_BLOCK, (block: string, _marker, _tag, calls: string, at: number) => {
		// a later block must stand at top level too, after no brace but an empty pair: one may open JSON that holds it
		const gap = text.slice(Math.max(end, 0), at).replace(/\{\s*\}/g, '');
		// a block inside a fence is shown, not called: an odd count of fence marks before it leaves one open
		if (gap.split('```').length % 2 === 0 || (end >= 0 && (gap.includes('{') || !scanReply(gap + block).markup))) whole = false;
		end = at + block.length;
		const besideCalls = calls.replace(MARKUP_INVOKE, (_call, _mark, tool: string, body: string) => {
			const args: [string, unknown][] = [];
			const besideArgs = body.replace(MARKUP_PARAMETER, (_parameter, _own, key: string, isText: string, value: string) => {
				const parsed: Parsed = isText === 'true' ? { ok: true, value } : tryParse(value);
				if (parsed.ok) args.push([key, parsed.value]);
				else whole = false;
				return '';
			});
			if (besideArgs.trim()) whole = false;
			toolCalls.push({ tool, args: Object.fromEntries(args) });
			return '';
		});
		if (besideCalls.trim()) whole = false;
		return '';
	});
	// text after the markup means it was shown, not called: a provider's own markup ends the reply
	if (!whole || toolCalls.length === 0 || MARKUP_OPEN.test(outside) || text.slice(end).trim()) return undefined;
	return { thought: text.slice(0, MARKUP_OPEN.exec(text)?.index).trim(), toolCalls, done: false, answer: '', problems: [] };
}

// =============================================================================
// PARSE — the one entry point
// =============================================================================

/**
 * Turns the model's text reply into a TextReply, repairing what is safe and naming each dropped
 * thing in words the model can act on. `done` holds only when the reply asked to finish with a non-
 * blank answer and no call was dropped. Only the first form at the reply's top level runs (scanReply):
 * the first JSON value shaped like a reply, else markup when the JSON before it gave nothing to act on.
 * A bare `{tool, args}` is a call only as the whole reply or the whole of one fence, and markup only
 * outside fences: among other text either may be a call the model is quoting, from a page it read, say.
 * @param text - Bare JSON, JSON in a fence or among prose, or tool-call markup.
 */
function parseReply(text: string): TextReply {
	const { values, markup, whole } = scanReply(text);
	const found = values.find((value) => isJsonObject(value) && REPLY_KEYS.some((key) => key in value)) ?? values[0];
	if (!whole && isJsonObject(found) && (found.tool_calls ?? null) === null && bareCall(found)) return unusable('a tool call with other text around it is not run');
	const reply = found !== undefined || !markup ? jsonReply(found) : unusable('the tool-call markup was cut short or malformed');
	return !markup || reply.done || reply.toolCalls.length > 0 ? reply : (markupReply(text) ?? reply);
}

/** Reads a reply written as JSON, the format the model was asked for; undefined when no JSON was found. */
function jsonReply(reply: unknown): TextReply {
	if (reply === undefined) return unusable('the reply was not valid JSON');
	if (!isJsonObject(reply)) return unusable(`the reply was a JSON ${jsonType(reply)}, not an object`);

	const problems: string[] = [];
	const { calls, dropped } = readCalls(reply.tool_calls ?? bareCall(reply), problems);
	const answer = asText(reply.answer);

	let done = readDone(reply.done);
	// an answer with nothing else is a finish: some models leave `done` out once they have nothing to call
	if (reply.done === undefined && reply.tool_calls === undefined && answer.trim()) done = true;
	if (done && !answer.trim()) {
		problems.push('it set done=true without an answer');
		done = false;
	}
	if (done && dropped) done = false;
	if (!done && calls.length === 0 && problems.length === 0) {
		problems.push('it had neither done=true nor any tool_calls');
	}

	return { thought: asText(reply.thought), toolCalls: calls, done, answer, problems };
}
