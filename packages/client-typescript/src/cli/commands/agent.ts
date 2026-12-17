// =============================================================================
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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
// FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
// DEALINGS IN THE SOFTWARE.
// =============================================================================

/**
 * `rocketride agent ask` — one prompt in, the answer out.
 *
 * The command line's door to an agent: a question to a published pipeline by
 * address, or to a local `.pipe` under the caller's own `@spec` control. Both
 * go through `submit`, the server's one-request door (resolve, hold, deliver
 * one request, answer with the close body), so neither form has to start a
 * run and tear it down: the control it answers on expires on its own idle
 * ttl, and a second `ask` reuses it.
 *
 * What the prompt is sent AS comes from the source itself: a source that
 * declares the `questions` lane is sent a question (`application/rocketride-question`,
 * the shape `chat()` writes), one that declares `text` is sent the text, and
 * a source that declares neither is refused by name rather than sent
 * something it cannot read. A source that is not caller-driven (a scan, a
 * listener) is refused too, saying what that source is instead.
 *
 * `agent` is a noun with subverbs, like `app`, `deploy`, `pipe` and `store`:
 * a bare `rocketride agent "<prompt>"` would be the only noun in this CLI
 * taking free text, and it would collide with every later `agent list`.
 */

import { Command } from 'commander';

import { Question } from '../../client/schema/Question';
import type { PipeSource, PipelineConfig } from '../../client/types';
import { addConnectionOptions, connectClient, loadPipelineConfig, runCliCommand } from '../common';
import type { Output } from '../output';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The kinds a caller may send to: the work arrives through the server. */
const CALLER_DRIVEN = new Set(['request', 'dispatched']);

/** The lane a prompt prefers, and what each is sent as. */
const QUESTION_LANE = 'questions';
const TEXT_LANE = 'text';

/** The MIME type that puts a prompt on the `questions` lane. */
const QUESTION_MIME = 'application/rocketride-question';

/** What a source that reads neither lane is told. */
const NO_LANE = 'reads neither questions nor text, so there is nothing to ask it';

/**
 * The ways work reaches a source, as a service declares them; any other
 * value, or none, is a scan (the server's `interfaces.source_kind`).
 */
const SOURCE_KINDS = new Set(['request', 'listener', 'scan', 'dispatched']);

/** The classType word of a tool: a source carrying it is entered by tool calls. */
const TOOL_CLASS_TYPE = 'tool';

/** Result types a response node writes as a base64 payload: named, not printed. */
const MEDIA_RESULTS = new Set(['image', 'audio', 'video']);

/** A source as `interfaces()` describes it, the part this command reads. */
export type AskSource = Pick<PipeSource, 'nodeId' | 'name' | 'kind' | 'entry' | 'lanes'>;

/** A rule's refusal: the sentence, and the next step (may be empty). */
export interface AskProblem {
	problem: string;
	hint: string;
}

// =============================================================================
// THE RULES
// =============================================================================

/**
 * How a prompt reaches one source, or why it cannot.
 *
 * @param lanes - The lanes the source declares on `_source`.
 * @returns The body and MIME type to send, or `{ problem }`.
 */
export function promptBody(lanes: readonly string[], prompt: string): { data: string; mimetype: string } | { problem: string } {
	// A question is what an agent reads: preferred wherever it is offered
	if (lanes.includes(QUESTION_LANE)) {
		const question = new Question();
		question.addQuestion(prompt);
		return { data: JSON.stringify(question), mimetype: QUESTION_MIME };
	}
	if (lanes.includes(TEXT_LANE)) return { data: prompt, mimetype: 'text/plain' };
	return { problem: NO_LANE };
}

/**
 * Why a source cannot be asked a question, or null.
 *
 * @param source - The source as `interfaces()` describes it.
 * @returns The refusal, naming what the source is, or null.
 */
export function askRefusal(source: Pick<PipeSource, 'kind' | 'entry' | 'name'> | undefined): string | null {
	if (!source) return 'this pipeline has no source to ask';
	const name = source.name || 'the source';
	if (!CALLER_DRIVEN.has(String(source.kind))) {
		return source.kind === 'listener'
			? `"${name}" is a listener source: it waits on its own channel, so a caller does not send to it`
			: `"${name}" is a scan source: it reads its work itself, so a caller does not send to it`;
	}
	if (source.entry !== 'data') return `"${name}" is entered by tool calls, not by data: use 'rocketride tool' against it`;
	return null;
}

/**
 * The `--param name=value` and `--param-json name=<json>` options as one
 * values map.
 *
 * A `--param` value is the literal text. A `--param-json` value is parsed as
 * JSON, so a number, a boolean, null, an array, an object or a quoted string
 * reaches the pipeline as that type; nothing is guessed from the parameter's
 * descriptor.
 *
 * @param given - The raw `--param` values, in order.
 * @param givenJson - The raw `--param-json` values, in order.
 * @returns The parsed map, or `{ problem }` for an entry that is not
 *          `name=value`, a `--param-json` value that is not JSON, or a name
 *          both options give.
 */
export function askParams(given: readonly string[] | undefined, givenJson?: readonly string[]): { params: Record<string, unknown> } | { problem: string } {
	const params: Record<string, unknown> = {};
	for (const entry of given ?? []) {
		const at = entry.indexOf('=');
		if (at <= 0) return { problem: `--param takes name=value, got '${entry}'` };
		params[entry.slice(0, at)] = entry.slice(at + 1);
	}
	const literal = new Set(Object.keys(params));
	for (const entry of givenJson ?? []) {
		const at = entry.indexOf('=');
		if (at <= 0) return { problem: `--param-json takes name=<json>, got '${entry}'` };
		const name = entry.slice(0, at);
		const value = entry.slice(at + 1);
		if (literal.has(name)) return { problem: `'${name}' is given by both --param and --param-json` };
		try {
			params[name] = JSON.parse(value);
		} catch {
			return { problem: `--param-json ${name}: '${value}' is not JSON (a string goes in quotes, or through --param)` };
		}
	}
	return { params };
}

/**
 * The address and the prompt from the command's one or two operands.
 *
 * One operand is the prompt (the `--pipeline` form); two are the address and
 * the prompt.
 *
 * @param first - The first operand, or undefined.
 * @param second - The second operand, or undefined.
 * @returns The address and the prompt; either may be undefined.
 */
export function askOperands(first: string | undefined, second: string | undefined): { address: string | undefined; prompt: string | undefined } {
	if (second === undefined) return { address: undefined, prompt: first };
	return { address: first, prompt: second };
}

/**
 * The source segment a target names, or undefined.
 *
 * A target is `[<root>/]developerId.pipelineId[.source][:<version>]`, or a
 * control id `=control/<hex>`, which names no source.
 *
 * @param target - The target as typed.
 * @returns The third dotted segment, or undefined for a two-segment address.
 */
export function addressSource(target: string): string | undefined {
	const address = target.slice(target.lastIndexOf('/') + 1).split(':')[0];
	const segments = address.split('.');
	return segments.length === 3 && segments[2] ? segments[2] : undefined;
}

/**
 * The source of a published pipeline a prompt goes to, as `interfaces()`
 * describes it.
 *
 * `--source` first, then the source segment of the address. With neither,
 * the pipeline's default: the server's rule is the pipeline's own `source`,
 * else its one Source component, and `interfaces()` lists the sources
 * without marking a default, so only a pipeline with one source has a
 * default the command can know.
 *
 * @param sources - `interfaces()`'s `sources`, by address.
 * @param target - The target as typed.
 * @param sourceId - `--source`, or undefined.
 * @returns `{ source }` (undefined when there is none), or `{ problem, hint }`.
 */
export function publishedSource(sources: Record<string, AskSource> | undefined, target: string, sourceId: string | undefined): { source: AskSource | undefined } | AskProblem {
	const listed = Object.values(sources ?? {}).filter((source) => source && typeof source === 'object');
	const wanted = sourceId || addressSource(target);
	if (wanted) {
		const found = listed.find((source) => source.nodeId === wanted);
		if (!found) return { problem: `"${wanted}" is not a source of ${target}`, hint: '' };
		return { source: found };
	}
	if (listed.length > 1) {
		const names = listed.map((source) => String(source.nodeId)).join(', ');
		return { problem: `${target} has several sources (${names}), and which one is its default is not published`, hint: 'name one with --source <id>, or as <address>.<source>' };
	}
	return { source: listed[0] };
}

/** One component of a local pipeline, the part this command reads. */
type LocalComponent = { id?: string; name?: string; provider?: string; config?: unknown };

/**
 * The component of a local pipeline a prompt goes to.
 *
 * `--source`, then the pipeline's own `source`, then its one component whose
 * config mode is `Source`: the rule the server applies to the same spec
 * (`pipeline.resolve_implied_source`). Never the first component by position.
 *
 * @param pipeline - The pipeline as loaded from the file.
 * @param sourceId - `--source`, or undefined.
 * @returns `{ component }`, or `{ problem, hint }`.
 */
export function localSourceComponent(pipeline: { source?: unknown; components?: unknown }, sourceId: string | undefined): { component: LocalComponent & { provider: string } } | AskProblem {
	const components = (Array.isArray(pipeline.components) ? pipeline.components : []).filter((c): c is LocalComponent => !!c && typeof c === 'object' && !Array.isArray(c));
	const wanted = sourceId || (pipeline.source as string | undefined);
	let component: LocalComponent | undefined;
	if (wanted) {
		component = components.find((c) => c.id === wanted);
		if (!component) return { problem: `it has no component "${wanted}"`, hint: '' };
	} else {
		const marked = components.filter((c) => !!c.config && typeof c.config === 'object' && !Array.isArray(c.config) && (c.config as { mode?: unknown }).mode === 'Source');
		if (marked.length > 1) return { problem: `it has several source components (${marked.map((c) => String(c.id)).join(', ')})`, hint: 'pass --source <id>' };
		if (!marked.length) return { problem: 'it names no source component', hint: 'add "source": "<component id>" to the pipeline, or pass --source' };
		component = marked[0];
	}
	if (typeof component.provider !== 'string' || !component.provider) return { problem: `"${component.id}" names no provider`, hint: '' };
	return { component: component as LocalComponent & { provider: string } };
}

/**
 * A local source component as `interfaces()` would describe it, from its
 * service definition.
 *
 * The same reading as the server's `pipe_sources`: the kind is the service's
 * `sourceKind` (a scan when it declares none), a source whose service is a
 * tool is entered by tool calls, and the lanes are those it declares on
 * `_source`.
 *
 * @param component - The source component.
 * @param definition - Its provider's service definition.
 * @returns The source as `interfaces()` would describe it.
 */
export function localSource(component: LocalComponent, definition: { classType?: unknown; invoke?: unknown; sourceKind?: unknown; lanes?: unknown } | undefined): AskSource {
	const service = definition && typeof definition === 'object' ? definition : {};
	const classTypes = typeof service.classType === 'string' ? [service.classType] : Array.isArray(service.classType) ? service.classType : [];
	const invoke = service.invoke;
	const tool = classTypes.includes(TOOL_CLASS_TYPE) || (!!invoke && typeof invoke === 'object' && !Array.isArray(invoke) && TOOL_CLASS_TYPE in invoke);
	const lanes = service.lanes && typeof service.lanes === 'object' && !Array.isArray(service.lanes) ? (service.lanes as Record<string, unknown>)._source : undefined;
	const nodeId = String(component.id || '');
	return {
		nodeId,
		name: String(component.name || nodeId),
		kind: (SOURCE_KINDS.has(String(service.sourceKind)) ? service.sourceKind : 'scan') as AskSource['kind'],
		entry: tool ? 'tool' : 'data',
		lanes: (Array.isArray(lanes) ? lanes : []).filter((lane): lane is string => typeof lane === 'string' && !!lane),
	};
}

/**
 * One result entry as a printed line: text as it is, anything else as JSON.
 *
 * @param value - The entry.
 * @returns The line, without the blank lines a response node ends its text with.
 */
function resultLine(value: unknown): string {
	return typeof value === 'string' ? value.replace(/\n+$/, '') : JSON.stringify(value, null, 2);
}

/**
 * What a close body prints in human mode, and whether the run failed.
 *
 * `answers` is what an agent's response node returns and is printed alone
 * when it is there. A body without answers prints the other results its
 * response nodes wrote (`result_types` names each key and its type, so a
 * renamed lane is found too): text, tables, JSON and documents as they are,
 * a media payload by name only. A body carrying `error` failed, whatever
 * else it holds.
 *
 * @param body - The close body `submit` returned.
 * @returns The lines to print, and the failure sentence or null.
 */
export function answerReport(body: unknown): { lines: string[]; failure: string | null } {
	const close = (body && typeof body === 'object' && !Array.isArray(body) ? body : {}) as Record<string, unknown>;
	// Any error value but none, false and '' is a failure (the Python CLI's rule)
	const error = close.error;
	const failure = error !== undefined && error !== null && error !== false && error !== '' ? `The run failed: ${JSON.stringify(error)}` : null;
	const answers = close.answers;
	if (Array.isArray(answers) && answers.length) return { lines: answers.map(resultLine), failure };
	const lines: string[] = [];
	const types = close.result_types;
	for (const [key, kind] of types && typeof types === 'object' && !Array.isArray(types) ? Object.entries(types) : []) {
		const value = close[key];
		if (key === 'answers' || value === undefined || value === null || value === '' || (Array.isArray(value) && !value.length)) continue;
		if (MEDIA_RESULTS.has(String(kind))) {
			lines.push(`(${kind} result "${key}": see --json)`);
			continue;
		}
		for (const one of Array.isArray(value) ? value : [value]) lines.push(resultLine(one));
	}
	return { lines, failure };
}

/**
 * A repeatable option's collector: each occurrence adds one value.
 *
 * @param value - This occurrence's value.
 * @param previous - The values so far (undefined before the first).
 * @returns The values with this one added.
 */
export function collectOption(value: string, previous: string[] | undefined): string[] {
	return [...(previous ?? []), value];
}

// =============================================================================
// THE VERB
// =============================================================================

/**
 * Ask an agent one question and print its answer.
 *
 * @param target - The pipe address, or undefined with `--pipeline`.
 * @param prompt - The question.
 * @param options - The command's options.
 * @param out - The CLI output.
 * @returns The process exit code.
 */
export async function executeAgentAsk(target: string | undefined, prompt: string | undefined, options: { pipeline?: string; source?: string; param?: string[]; paramJson?: string[]; json?: boolean | string; quiet?: boolean } & Record<string, unknown>, out: Output): Promise<number> {
	if (!(prompt ?? '').trim()) return out.fail('A prompt is required', 'rocketride agent ask <address> "your question"');
	if (!target && !options.pipeline) return out.fail('Name the agent to ask', 'pass an address, or --pipeline ./pipelines/<id>/<id>.pipe');
	if (target && options.pipeline) return out.fail('Pass an address or --pipeline, not both');

	const parsed = askParams(options.param, options.paramJson);
	if ('problem' in parsed) return out.fail(parsed.problem);

	// A local pipeline's source is chosen from the file before anything is
	// sent: --source, its own "source", else its one Source component
	let pipeline: PipelineConfig | undefined;
	let component: (LocalComponent & { provider: string }) | undefined;
	if (options.pipeline) {
		pipeline = loadPipelineConfig(options.pipeline);
		const picked = localSourceComponent(pipeline as { source?: unknown; components?: unknown }, options.source);
		if ('problem' in picked) return out.fail(`Cannot ask ${options.pipeline}: ${picked.problem}`, picked.hint);
		component = picked.component;
	}

	const client = await connectClient(options);

	// Step 1: the source asked, and what the prompt is sent AS — the source's
	// own declared lanes. A local one is described from its service
	// definition, a published one by interfaces(); either is refused here
	// when a caller does not send to it.
	let chosen: AskSource | undefined;
	if (component) {
		chosen = localSource(component, await client.getService(component.provider));
	} else {
		const answer = await client.interfaces(target as string);
		const picked = publishedSource(answer.sources, target as string, options.source);
		if ('problem' in picked) return out.fail(`Cannot ask ${target}: ${picked.problem}`, picked.hint);
		chosen = picked.source;
	}
	const asked = target || options.pipeline;
	const refusal = askRefusal(chosen);
	if (refusal) return out.fail(`Cannot ask ${asked}: ${refusal}`);
	const body = promptBody(chosen?.lanes ?? [], prompt as string);
	if ('problem' in body) return out.fail(`Cannot ask ${asked}: "${chosen?.name}" ${body.problem}`);

	// Step 2: the request. It runs until the pipeline answers or fails — the
	// server adds no deadline and neither does this command. Under --json the
	// answer is the envelope's result, so the stream is left off.
	const streaming = !options.json && !options.quiet;
	if (streaming) out.line('Asking…');
	const answer = await client.submit({
		...(target ? { name: target } : { pipeline: pipeline as PipelineConfig }),
		...(options.source ? { source: options.source } : {}),
		data: body.data,
		mimetype: body.mimetype,
		objinfo: { name: 'Prompt' },
		...(Object.keys(parsed.params).length ? { params: parsed.params } : {}),
		...(streaming
			? {
					onSSE: async (type: string, data: Record<string, unknown>) => {
						// The run's own narration, as it happens: every frame that
						// carries text is written through, nothing else is read
						const text = typeof data.text === 'string' ? data.text : typeof data.message === 'string' ? data.message : '';
						if (text && type !== 'error') out.line(text);
					},
				}
			: {}),
	});

	// Step 3: the answer: its answers, else its other results. A close body
	// carrying an error is a failed run in every output mode; under --json the
	// whole body is still the result, so a script reads the error from it and
	// the failure from the exit status.
	const report = answerReport(answer);
	if (!options.json) {
		for (const line of report.lines) out.line(line);
		if (!report.lines.length && !report.failure) out.line('The pipeline produced no answer.');
	}
	if (report.failure) {
		out.fail(report.failure);
		out.result(answer as unknown as Record<string, unknown>);
		return 1;
	}
	out.result(answer as unknown as Record<string, unknown>);
	return 0;
}

/**
 * Registers the `agent` command group.
 *
 * @param program - The root command.
 */
export function registerAgentCommands(program: Command): void {
	const agentCmd = program
		.command('agent')
		.description('Ask an agent a question (one prompt in, the answer out)')
		.addHelpText(
			'after',
			`
Examples:
  rocketride agent ask acme.researchBrief "Research IBM Q4 and cite sources"
  rocketride agent ask acme.researchBrief "..." --param notifyEmail=me@example.com --param-json maxResults=5
  rocketride agent ask --pipeline pipelines/brief/brief.pipe "What changed this week?"`,
		);

	addConnectionOptions(
		agentCmd
			.command('ask')
			.description("Ask an agent one question and print its answer (--pipeline runs a local .pipe under your own control)")
			// Both operands are optional to commander, which gives a lone operand
			// to the first: one operand is the prompt (--pipeline), two are the
			// address and the prompt (askOperands decides)
			.argument('[address]', 'The pipe address to ask (omit with --pipeline)')
			.argument('[prompt]', 'The question to ask')
			.option('--pipeline <file>', 'Ask a local .pipe instead of a published address')
			.option('--source <id>', 'The source component to ask (default: the pipeline\'s own)')
			// One value per flag, as the Python CLI takes them: a variadic option
			// would swallow the prompt that follows it
			.option('--param <name=value>', 'A per-call parameter the pipeline exposes, sent as text; repeatable', collectOption)
			.option('--param-json <name=json>', 'A per-call parameter whose value is JSON (a number, true, null, [..], "text"); repeatable', collectOption)
			// --json comes from addConnectionOptions, which every connected verb
			// takes: declaring it here too is a duplicate commander refuses
			.option('--quiet', 'Print the answer only (no progress lines)'),
	).action(async (first: string | undefined, second: string | undefined, options: Record<string, unknown>) => {
		const { address, prompt } = askOperands(first, second);
		await runCliCommand(options, (out) => executeAgentAsk(address, prompt, options as Parameters<typeof executeAgentAsk>[2], out));
	});
}
