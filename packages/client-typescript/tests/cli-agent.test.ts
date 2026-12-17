/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * `rocketride agent ask` and the parameter options of `deploy source-config`,
 * against a stubbed client — no server (the Python twin is `test_cli_agent.py`).
 *
 * The pure rules (parameters, operands, which source is asked, what a close
 * body prints) are tested directly; the verb runs through commander with a
 * client that answers `interfaces`, `getService` and `submit` from the test.
 */

import { afterEach, beforeEach, describe, expect, it, jest } from '@jest/globals';
import { Command } from 'commander';
import * as common from '../src/cli/common';
import { addressSource, answerReport, askOperands, askParams, askRefusal, localSource, localSourceComponent, publishedSource, registerAgentCommands } from '../src/cli/commands/agent';
import { executeDeploySourceConfig, registerDeployCommands, storedParams } from '../src/cli/commands/deploy';
import { Output } from '../src/cli/output';
import type { AskSource } from '../src/cli/commands/agent';

type DeployClient = NonNullable<Awaited<ReturnType<typeof common.connectDeploy>>>;

const AGENT: AskSource = { nodeId: 'agent_1', name: 'agent_1', kind: 'dispatched', entry: 'data', lanes: ['questions'] };
const LISTENER: AskSource = { nodeId: 'telegram_1', name: 'telegram_1', kind: 'listener', entry: 'data', lanes: ['text'] };

let logs: string[];
let errors: string[];
let stdout: string[];
let exitCode: number | undefined;

beforeEach(() => {
	logs = [];
	errors = [];
	stdout = [];
	exitCode = undefined;
	jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
		logs.push(args.map(String).join(' '));
	});
	jest.spyOn(console, 'error').mockImplementation((...args: unknown[]) => {
		errors.push(args.map(String).join(' '));
	});
	// The command's own runner, without its process exit: the code is kept for
	// the test, and what finish() prints (the JSON) is kept apart from the lines
	jest.spyOn(common, 'runCliCommand').mockImplementation(async (options, fn) => {
		const out = new Output((options as { json?: string | boolean }).json);
		exitCode = await fn(out);
		jest.spyOn(console, 'log').mockImplementation((...args: unknown[]) => {
			stdout.push(args.map(String).join(' '));
		});
		out.finish();
	});
});

afterEach(() => {
	jest.restoreAllMocks();
});

// =============================================================================
// Parameters (T5, T16, T49)
// =============================================================================

describe('askParams', () => {
	it('sends --param as literal text and --param-json as its JSON type', () => {
		expect(askParams(['email=me@example.com', 'count=30'], ['timeout=30', 'temperature=0.5', 'on=true', 'none=null', 'tags=["a",1]', 'cfg={"k":2}', 'label="x"'])).toEqual({
			params: { email: 'me@example.com', count: '30', timeout: 30, temperature: 0.5, on: true, none: null, tags: ['a', 1], cfg: { k: 2 }, label: 'x' },
		});
	});

	it('names the option and the entry for a --param-json value that is not JSON', () => {
		for (const value of ['hello', '', 'NaN', 'Infinity', '{bad}']) {
			const parsed = askParams(undefined, [`p=${value}`]);
			expect('problem' in parsed && parsed.problem.startsWith(`--param-json p: '${value}' is not JSON`)).toBe(true);
		}
	});

	it('refuses a --param-json entry without a name, and a name both options give', () => {
		expect(askParams(undefined, ['=1'])).toEqual({ problem: "--param-json takes name=<json>, got '=1'" });
		expect(askParams(undefined, ['1'])).toEqual({ problem: "--param-json takes name=<json>, got '1'" });
		expect(askParams(['n=1'], ['n=1'])).toEqual({ problem: "'n' is given by both --param and --param-json" });
	});
});

// =============================================================================
// Which source is asked (T18, T21, T22)
// =============================================================================

describe('the source asked', () => {
	it('reads the source segment of an address only', () => {
		expect(addressSource('acme.brief.agent_2')).toBe('agent_2');
		expect(addressSource('@Production/acme.brief.agent_2:3')).toBe('agent_2');
		expect(addressSource('acme.brief')).toBeUndefined();
		expect(addressSource('acme.brief:3')).toBeUndefined();
		expect(addressSource('=control/0123abcd')).toBeUndefined();
	});

	it('is the one the address names, not the first listed; --source overrides it', () => {
		const sources = { 'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT };
		expect(publishedSource(sources, 'acme.brief.agent_1', undefined)).toEqual({ source: AGENT });
		expect(publishedSource(sources, 'acme.brief.agent_1', 'telegram_1')).toEqual({ source: LISTENER });
	});

	it('says so when a published pipeline has several sources and none is named', () => {
		const sources = { 'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT };
		const picked = publishedSource(sources, 'acme.brief', undefined);
		expect('problem' in picked && picked.problem).toBe('acme.brief has several sources (telegram_1, agent_1), and which one is its default is not published');
		expect(publishedSource({ 'acme.brief.agent_1': AGENT }, 'acme.brief', undefined)).toEqual({ source: AGENT });
		const missing = publishedSource(sources, 'acme.brief.nope', undefined);
		expect('problem' in missing && missing.problem).toBe('"nope" is not a source of acme.brief.nope');
	});

	it("is a local pipeline's sole Source-mode component, not components[0]", () => {
		const pipeline = {
			components: [
				{ id: 'llm_1', provider: 'llm_openai', config: {} },
				{ id: 'agent_1', provider: 'agent_source', config: { mode: 'Source' } },
			],
		};
		const id = (picked: ReturnType<typeof localSourceComponent>) => ('component' in picked ? picked.component.id : picked.problem);
		expect(id(localSourceComponent(pipeline, undefined))).toBe('agent_1');
		// --source first, then the pipeline's own "source", then the Source-mode component
		expect(id(localSourceComponent({ ...pipeline, source: 'llm_1' }, undefined))).toBe('llm_1');
		expect(id(localSourceComponent({ ...pipeline, source: 'llm_1' }, 'agent_1'))).toBe('agent_1');
	});

	it('says so when a local pipeline has several or no source components', () => {
		const two = {
			components: [
				{ id: 'a', provider: 'chat', config: { mode: 'Source' } },
				{ id: 'b', provider: 'webhook', config: { mode: 'Source' } },
			],
		};
		expect(localSourceComponent(two, undefined)).toEqual({ problem: 'it has several source components (a, b)', hint: 'pass --source <id>' });
		const none = localSourceComponent({ components: [{ id: 'x', provider: 'p' }] }, undefined);
		expect('problem' in none && none.problem).toBe('it names no source component');
		const missing = localSourceComponent(two, 'c');
		expect('problem' in missing && missing.problem).toBe('it has no component "c"');
	});

	it("reads a local source's kind from its service definition", () => {
		const component = { id: 'telegram_1', provider: 'telegram' };
		const described = localSource(component, { sourceKind: 'listener', lanes: { _source: ['text'] } });
		expect(described).toEqual(LISTENER);
		expect(askRefusal(described)).toMatch(/^"telegram_1" is a listener source/);
		// A service that declares no kind is a scan, as the server reads it
		expect(localSource(component, { lanes: { _source: ['text'] } }).kind).toBe('scan');
		expect(localSource(component, { sourceKind: 'dispatched', classType: ['tool'] }).entry).toBe('tool');
	});
});

// =============================================================================
// What a close body prints (T19, T20, T23)
// =============================================================================

describe('answerReport', () => {
	it('prints text results when there are no answers', () => {
		expect(answerReport({ text: ['hello\n\n'], result_types: { text: 'text' }, name: 'Prompt', token: 't' })).toEqual({ lines: ['hello'], failure: null });
	});

	it('has no lines for a body with no result data', () => {
		expect(answerReport({ name: 'Prompt', token: 't' })).toEqual({ lines: [], failure: null });
	});

	it('names a media result instead of printing it', () => {
		expect(answerReport({ image: ['aGVsbG8='], result_types: { image: 'image' } }).lines).toEqual(['(image result "image": see --json)']);
	});

	it('fails on an error even with answers', () => {
		expect(answerReport({ answers: ['partial'], error: { message: 'boom' } })).toEqual({ lines: ['partial'], failure: 'The run failed: {"message":"boom"}' });
	});
});

// =============================================================================
// The verb, through commander (T17, T19, T20, T23, T24)
// =============================================================================

/** A client that answers the three calls `agent ask` makes. */
function stubClient(options: { sources?: Record<string, AskSource>; services?: Record<string, unknown>; answer?: unknown } = {}) {
	const client = {
		interfaces: jest.fn(async (address: string) => ({ address, sources: options.sources ?? {} })),
		getService: jest.fn(async (provider: string) => (options.services ?? {})[provider] ?? {}),
		submit: jest.fn(async (_args: Record<string, unknown>) => options.answer ?? { answers: ['42'] }),
	};
	jest.spyOn(common, 'connectClient').mockImplementation(async () => client as unknown as Awaited<ReturnType<typeof common.connectClient>>);
	return client;
}

/** Run `rocketride agent ask ...` through commander; throws on a parse error. */
async function ask(argv: string[]): Promise<void> {
	const program = new Command();
	program.exitOverride();
	program.configureOutput({ writeErr: () => {} });
	registerAgentCommands(program);
	await program.parseAsync(['agent', 'ask', '--uri', 'http://127.0.0.1:9', '--apikey', 'k', ...argv], { from: 'user' });
}

describe('rocketride agent ask', () => {
	it('parses the --pipeline form and the address form (one operand is the prompt)', () => {
		expect(askOperands('What changed?', undefined)).toEqual({ address: undefined, prompt: 'What changed?' });
		expect(askOperands('acme.brief', 'q')).toEqual({ address: 'acme.brief', prompt: 'q' });
	});

	it('asks a local pipeline with only the prompt as operand', async () => {
		jest.spyOn(common, 'loadPipelineConfig').mockImplementation(() => ({ components: [{ id: 'agent_1', provider: 'agent_source', config: { mode: 'Source' } }] }) as unknown as ReturnType<typeof common.loadPipelineConfig>);
		const client = stubClient({ services: { agent_source: { sourceKind: 'dispatched', lanes: { _source: ['questions'] } } } });
		await ask(['--pipeline', 'brief.pipe', 'What changed?', '--quiet']);
		expect(exitCode).toBe(0);
		expect(client.submit).toHaveBeenCalledTimes(1);
	});

	it('keeps the prompt after a --param in the address form', async () => {
		const client = stubClient({ sources: { 'acme.brief.agent_1': AGENT } });
		await ask(['acme.brief', '--param', 'a=1', 'q', '--quiet']);
		expect(exitCode).toBe(0);
		expect(client.submit.mock.calls[0][0]).toMatchObject({ name: 'acme.brief', params: { a: '1' } });
	});

	it('exits nonzero under --json for a failed close, and prints the whole body', async () => {
		const body = { answers: ['partial'], error: { message: 'boom' }, token: 't' };
		stubClient({ sources: { 'acme.brief.agent_1': AGENT }, answer: body });
		await ask(['acme.brief', 'q', '--json']);
		expect(exitCode).toBe(1);
		expect(JSON.parse(stdout.join('\n'))).toEqual(body);
		expect(errors.join('\n')).toContain('The run failed: {"message":"boom"}');
	});

	it('exits nonzero in human mode for a failed close with answers', async () => {
		stubClient({ sources: { 'acme.brief.agent_1': AGENT }, answer: { answers: ['partial'], error: { message: 'boom' } } });
		await ask(['acme.brief', 'q', '--quiet']);
		expect(exitCode).toBe(1);
		expect(logs.join('\n')).toContain('partial');
	});

	it('prints text results in human mode', async () => {
		stubClient({ sources: { 'acme.brief.agent_1': AGENT }, answer: { text: ['hello'], result_types: { text: 'text' } } });
		await ask(['acme.brief', 'q', '--quiet']);
		expect(exitCode).toBe(0);
		expect(logs.join('\n')).toContain('hello');
		expect(logs.join('\n')).not.toContain('no answer');
	});

	it('checks the source the address names, not the first listed', async () => {
		const client = stubClient({ sources: { 'acme.brief.telegram_1': LISTENER, 'acme.brief.agent_1': AGENT } });
		await ask(['acme.brief.agent_1', 'q', '--quiet']);
		expect(exitCode).toBe(0);
		expect(client.submit.mock.calls[0][0]).toMatchObject({ name: 'acme.brief.agent_1', mimetype: 'application/rocketride-question' });
	});

	it('refuses a local listener before anything is submitted', async () => {
		jest.spyOn(common, 'loadPipelineConfig').mockImplementation(() => ({ components: [{ id: 'telegram_1', provider: 'telegram', config: { mode: 'Source' } }] }) as unknown as ReturnType<typeof common.loadPipelineConfig>);
		const client = stubClient({ services: { telegram: { sourceKind: 'listener', lanes: { _source: ['text'] } } } });
		await ask(['--pipeline', 'b.pipe', 'q']);
		expect(exitCode).toBe(1);
		expect(client.submit).not.toHaveBeenCalled();
		expect(errors.join('\n')).toContain('"telegram_1" is a listener source');
	});

	it('asks a local Source-mode component that follows an LLM', async () => {
		jest.spyOn(common, 'loadPipelineConfig').mockImplementation(
			() =>
				({
					components: [
						{ id: 'llm_1', provider: 'llm_openai', config: {} },
						{ id: 'agent_1', provider: 'agent_source', config: { mode: 'Source' } },
					],
				}) as unknown as ReturnType<typeof common.loadPipelineConfig>
		);
		const client = stubClient({ services: { llm_openai: { lanes: { questions: ['answers'] } }, agent_source: { sourceKind: 'dispatched', lanes: { _source: ['questions'] } } } });
		await ask(['--pipeline', 'b.pipe', 'q', '--quiet']);
		expect(exitCode).toBe(0);
		expect(client.submit.mock.calls[0][0]).toMatchObject({ mimetype: 'application/rocketride-question' });
	});

	it('sends --param-json typed', async () => {
		const client = stubClient({ sources: { 'acme.brief.agent_1': AGENT } });
		await ask(['acme.brief', 'q', '--quiet', '--param', 'email=a@b.c', '--param-json', 'timeout=30']);
		expect(client.submit.mock.calls[0][0]).toMatchObject({ params: { email: 'a@b.c', timeout: 30 } });
	});
});

// =============================================================================
// deploy source-config: the stored parameters (T25, T49)
// =============================================================================

describe('rocketride deploy source-config parameters', () => {
	it('keeps, replaces or clears the stored map', () => {
		expect(storedParams(undefined, undefined, undefined)).toEqual({ params: undefined });
		expect(storedParams(undefined, undefined, true)).toEqual({ params: {} });
		expect(storedParams(['a=1'], ['b=2'], undefined)).toEqual({ params: { a: '1', b: 2 } });
		expect(storedParams(['a=1'], undefined, true)).toEqual({ problem: '--clear-params cannot be combined with --param or --param-json' });
		expect(storedParams(undefined, ['b=2'], true)).toEqual({ problem: '--clear-params cannot be combined with --param or --param-json' });
	});

	it('sends an empty map for --clear-params, parsed by commander', async () => {
		const setSourceConfig = jest.fn(async (..._args: unknown[]) => ({ schedules: { s: { traceLevel: 'full', debugOut: false, params: {} } } }));
		const client = { deploy: { setSourceConfig, get: jest.fn(async () => ({ schedules: {} })) } };
		jest.spyOn(common, 'connectDeploy').mockImplementation(async () => client as unknown as DeployClient);
		const program = new Command();
		program.exitOverride();
		program.configureOutput({ writeErr: () => {} });
		registerDeployCommands(program);
		await program.parseAsync(['deploy', 'source-config', 'p', 's', '--uri', 'https://deploy.test', '--apikey', 'k', '--trace-level', 'full', '--no-debug-out', '--clear-params'], { from: 'user' });
		expect(exitCode).toBe(0);
		expect(setSourceConfig.mock.calls[0][3]).toEqual({ traceLevel: 'full', debugOut: false, params: {} });
	});

	it('leaves the stored map alone when no parameter option is given', async () => {
		const setSourceConfig = jest.fn(async (..._args: unknown[]) => ({ schedules: {} }));
		jest.spyOn(common, 'connectDeploy').mockImplementation(async () => ({ deploy: { setSourceConfig } }) as unknown as DeployClient);
		expect(await executeDeploySourceConfig('p', 's', { traceLevel: 'full', debugOut: true }, new Output(undefined))).toBe(0);
		expect(setSourceConfig.mock.calls[0][3]).toEqual({ traceLevel: 'full', debugOut: true });
	});
});
