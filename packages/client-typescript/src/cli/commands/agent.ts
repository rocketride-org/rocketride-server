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
 * The `--param name=value` options as a values map.
 *
 * @param given - The raw option values, in order.
 * @returns The parsed map, or `{ problem }` for one that is not `name=value`.
 */
export function askParams(given: readonly string[] | undefined): { params: Record<string, unknown> } | { problem: string } {
	const params: Record<string, unknown> = {};
	for (const entry of given ?? []) {
		const at = entry.indexOf('=');
		if (at <= 0) return { problem: `--param takes name=value, got '${entry}'` };
		params[entry.slice(0, at)] = entry.slice(at + 1);
	}
	return { params };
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
export async function executeAgentAsk(target: string | undefined, prompt: string, options: { pipeline?: string; source?: string; param?: string[]; json?: boolean | string; quiet?: boolean } & Record<string, unknown>, out: Output): Promise<number> {
	if (!prompt.trim()) return out.fail('A prompt is required', 'rocketride agent ask <address> "your question"');
	if (!target && !options.pipeline) return out.fail('Name the agent to ask', 'pass an address, or --pipeline ./pipelines/<id>/<id>.pipe');
	if (target && options.pipeline) return out.fail('Pass an address or --pipeline, not both');

	const parsed = askParams(options.param);
	if ('problem' in parsed) return out.fail(parsed.problem);

	const client = await connectClient(options);

	// Step 1: what the prompt is sent AS — the source's own declared lanes.
	// A local pipeline is read from the file (its source component's provider
	// says what it reads); a published one is read from interfaces(), which
	// also says whether it may be sent to at all.
	let lanes: string[];
	let pipeline: PipelineConfig | undefined;
	if (options.pipeline) {
		pipeline = loadPipelineConfig(options.pipeline);
		const sourceId = options.source || (pipeline as { source?: string }).source;
		const components = ((pipeline as { components?: { id?: string; provider?: string }[] }).components ?? []).filter((c) => c && typeof c.provider === 'string');
		const component = sourceId ? components.find((c) => c.id === sourceId) : components[0];
		if (!component?.provider) return out.fail(`${options.pipeline} names no source component`, 'add "source": "<component id>" to the pipeline, or pass --source');
		const definition = await client.getService(component.provider);
		lanes = ((definition?.lanes ?? {})._source ?? []) as string[];
		if (!lanes.length) return out.fail(`"${component.id}" ${NO_LANE}`);
	} else {
		const answer = await client.interfaces(target as string);
		const sources = answer.sources ?? {};
		const chosen = options.source ? Object.values(sources).find((candidate) => candidate.nodeId === options.source) : Object.values(sources)[0];
		const refusal = askRefusal(chosen);
		if (refusal) return out.fail(`Cannot ask ${target}: ${refusal}`);
		lanes = (chosen?.lanes ?? []) as string[];
	}

	const body = promptBody(lanes, prompt);
	if ('problem' in body) return out.fail(`Cannot ask ${target ?? options.pipeline}: ${body.problem}`);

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

	// Step 3: the answer. 'answers' is what a response node returns; a
	// pipeline that answers in another shape prints its close body as it is
	const answers = (answer as { answers?: unknown[] }).answers;
	if (!options.json) {
		if (Array.isArray(answers) && answers.length) {
			for (const one of answers) out.line(typeof one === 'string' ? one : JSON.stringify(one, null, 2));
		} else if ((answer as { error?: unknown }).error) {
			return out.fail(`The run failed: ${JSON.stringify((answer as { error?: unknown }).error)}`);
		} else {
			out.line('The pipeline produced no answer.');
		}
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
  rocketride agent ask acme.researchBrief "..." --param notifyEmail=me@example.com
  rocketride agent ask --pipeline pipelines/brief/brief.pipe "What changed this week?"`,
		);

	addConnectionOptions(
		agentCmd
			.command('ask')
			.description("Ask an agent one question and print its answer (--pipeline runs a local .pipe under your own control)")
			.argument('[address]', 'The pipe address to ask (omit with --pipeline)')
			.argument('<prompt>', 'The question to ask')
			.option('--pipeline <file>', 'Ask a local .pipe instead of a published address')
			.option('--source <id>', 'The source component to ask (default: the pipeline\'s own)')
			.option('--param <name=value...>', 'A per-call parameter the pipeline exposes; repeatable')
			// --json comes from addConnectionOptions, which every connected verb
			// takes: declaring it here too is a duplicate commander refuses
			.option('--quiet', 'Print the answer only (no progress lines)'),
	).action(async (address: string | undefined, prompt: string, options: Record<string, unknown>) => {
		await runCliCommand(options, (out) => executeAgentAsk(address, prompt, options as Parameters<typeof executeAgentAsk>[2], out));
	});
}
