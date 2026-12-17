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
 * The derived pipeline builder (plan package 6b), in parity with the Python
 * SDK's `tests/test_pipeline_builder.py`.
 *
 * Derived is the whole claim: every component, setting, lane and slot it takes
 * is one the WORKSPACE'S CATALOG declares, so it cannot offer a node the
 * server does not run or a setting a node does not have. These tests build a
 * workspace catalog of their own and check both halves: what it accepts, and
 * what it refuses with what sentence.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

import { BuilderError, Catalog, PipelineBuilder } from '../src/pipeline-builder/builder';

// =============================================================================
// A WORKSPACE
// =============================================================================

/** A catalog of five components, as `syncServiceCatalog` writes the index. */
const INDEX = [
	{
		name: 'agent_source',
		classType: ['source'],
		description: 'The entry point of an agent.',
		lanes: { _source: ['questions', 'text'] },
		sourceKind: 'dispatched',
		invoke: { onComplete: { min: 0, max: 1 }, onError: { min: 0, max: 1 } },
	},
	{
		name: 'agent_rocketride',
		classType: ['agent', 'tool'],
		description: 'The agent.',
		lanes: { questions: ['answers'] },
		invoke: { llm: { min: 1, max: 1 }, memory: { min: 1, max: 1 }, tool: { min: 0 } },
	},
	{ name: 'llm_anthropic', classType: ['llm'], description: 'Claude.', lanes: {} },
	{ name: 'response_answers', classType: ['target'], description: 'Return answers.', lanes: { answers: [] } },
	{ name: 'tool_gmail', classType: ['tool'], description: 'Gmail.', lanes: {} },
	{ name: 'llm_openai', classType: ['llm'], description: 'GPT.', lanes: { questions: ['answers'] } },
	// A forward node: it reads any lane and produces what it read
	{ name: 'custom_forward', classType: ['transform'], description: 'Forward.', lanes: { '*': ['*'] } },
	{ name: 'fetch_http', classType: ['transform'], description: 'HTTP.', lanes: {} },
	// A provider whose name an ordinary object inherits
	{ name: 'constructor', classType: ['transform'], description: 'Named like a prototype member.', lanes: {} },
];

/** The per-component schemas, as the full definitions carry them (package 6a). */
const SCHEMAS: Record<string, unknown> = {
	agent_rocketride: {
		properties: [
			{ name: 'max_waves', path: 'max_waves', type: 'integer', default: 6 },
			{ name: 'instructions', path: 'instructions', type: 'array' },
		],
		params: [{ field: 'max_waves', type: 'integer', default: 6 }],
	},
	llm_anthropic: {
		properties: [{ name: 'model', path: 'model', type: 'string', default: 'claude-opus-5-5' }],
		params: [{ field: 'model', type: 'string' }],
	},
	tool_gmail: {
		properties: [
			{ name: 'access', path: 'access', type: 'string', default: 'modify' },
			{ name: 'defaultTo', path: 'google.defaultTo', type: 'string', default: '' },
		],
		params: [{ field: 'access' }, { field: 'google.defaultTo' }],
	},
	// Vendored by an OLDER provision: display fields only, no settings at all
	agent_source: { title: 'Agent', classType: ['source'] },
	response_answers: { properties: [], params: [] },
	// A selector, as the engine resolves llm_openai's `model`: each branch's
	// leaves are stored in a block named by the branch, beside the selector
	llm_openai: {
		properties: [
			{
				name: 'model',
				path: 'model',
				type: 'string',
				default: 'gpt-5.2',
				enum: {
					custom: {
						title: 'Custom model',
						properties: [
							{ name: 'customModel', path: 'custom.customModel', type: 'string' },
							{ name: 'modelTotalTokens', path: 'custom.modelTotalTokens', type: 'number' },
						],
					},
					'gpt-5.2': {
						title: 'GPT-5.2',
						properties: [{ name: 'modelTotalTokens', path: 'gpt-5.2.modelTotalTokens', type: 'constant' }],
					},
				},
			},
			{ name: 'temperature', path: 'temperature', type: 'number', default: 0 },
		],
		params: [{ field: 'model' }, { field: 'custom.customModel' }, { field: 'custom.modelTotalTokens' }, { field: 'temperature' }],
	},
	custom_forward: { properties: [], params: [] },
	// A root leaf and a grouped leaf share a short name, and two grouped
	// leaves share another
	fetch_http: {
		properties: [],
		params: [{ field: 'local.timeout' }, { field: 'timeout' }, { field: 'local.retries' }, { field: 'remote.retries' }],
	},
	constructor: { properties: [{ name: 'note', path: 'note', type: 'string' }], params: [] },
};

let workspace: string;

beforeEach(() => {
	workspace = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-builder-'));
	const root = path.join(workspace, '.rocketride');
	fs.mkdirSync(path.join(root, 'schema'), { recursive: true });
	fs.writeFileSync(path.join(root, 'services-catalog.json'), JSON.stringify(INDEX));
	for (const [name, schema] of Object.entries(SCHEMAS)) {
		fs.writeFileSync(path.join(root, 'schema', `${name}.json`), JSON.stringify(schema));
	}
});

afterEach(() => {
	fs.rmSync(workspace, { recursive: true, force: true });
});

/** A builder over that workspace. */
const builderFor = (options: { name?: string; description?: string; projectId?: string } = {}): PipelineBuilder =>
	new PipelineBuilder(options.projectId ?? 'brief', {
		workspace,
		...(options.name !== undefined ? { name: options.name } : {}),
		...(options.description !== undefined ? { description: options.description } : {}),
	});

// =============================================================================
// WHAT IT BUILDS
// =============================================================================

describe('what the builder builds', () => {
	it('is the file format the server reads', () => {
		const build = builderFor({ name: 'Research brief', description: 'Researches a topic.' });
		const source = build.add('agent_source');
		const agent = build.add('agent_rocketride', { max_waves: 8 }).reads('questions', source);
		build.add('llm_anthropic', { model: 'claude-opus-5-5' }).serves('llm', agent);
		build.add('response_answers').reads('answers', agent);

		const pipeline = build.build() as unknown as Record<string, unknown>;

		expect(pipeline.schema).toBe(2);
		expect(pipeline.version).toBe(1);
		expect(pipeline.project_id).toBe('brief');
		expect(pipeline.name).toBe('Research brief');
		// The one source is found without naming it
		expect(pipeline.source).toBe('agent_source_1');
		const components = pipeline.components as Record<string, unknown>[];
		expect(components.map((c) => c.id)).toEqual(['agent_source_1', 'agent_rocketride_1', 'llm_anthropic_1', 'response_answers_1']);
		// The wiring is the file's own: the reader declares its input, and the
		// SERVED component declares the control link
		expect(components[1].input).toEqual([{ lane: 'questions', from: 'agent_source_1' }]);
		expect(components[2].control).toEqual([{ classType: 'llm', from: 'agent_rocketride_1' }]);
		expect(components[1].config).toEqual({ max_waves: 8 });
		// Nothing empty rides along
		expect(components[0].input).toBeUndefined();
		expect(components[0].control).toBeUndefined();
	});

	it('numbers ids per provider unless the caller names them', () => {
		const build = builderFor();
		const first = build.add('llm_anthropic');
		const second = build.add('llm_anthropic');
		const named = build.add('tool_gmail', {}, 'mail');

		expect([first.id, second.id, named.id]).toEqual(['llm_anthropic_1', 'llm_anthropic_2', 'mail']);
		expect(() => build.add('tool_gmail', {}, 'mail')).toThrow(/already has a component/);
	});

	it('exposes a parameter by public name, and may require it', () => {
		const build = builderFor();
		const source = build.add('agent_source');
		const agent = build.add('agent_rocketride').reads('questions', source);
		const mail = build.add('tool_gmail').serves('onComplete', source);

		build.expose('maxWaves', agent, 'max_waves');
		build.expose('notifyEmail', mail, 'defaultTo', true);

		expect((build.build() as unknown as Record<string, unknown>).parameters).toEqual({
			maxWaves: 'agent_rocketride_1.max_waves',
			notifyEmail: { target: 'tool_gmail_1.google.defaultTo', required: true },
		});
	});

	it('writes the text of a .pipe file, and names what the workspace offers', () => {
		const build = builderFor();
		build.add('agent_source');

		const text = build.toJSON();
		expect(text.endsWith('\n')).toBe(true);
		expect((JSON.parse(text) as { project_id: string }).project_id).toBe('brief');

		expect(build.choices('source')).toEqual(['agent_source']);
		expect(build.choices('tool')).toEqual(['agent_rocketride', 'tool_gmail']);
		expect(build.choices()).toHaveLength(INDEX.length);
	});
});

// =============================================================================
// WHAT IT REFUSES
// =============================================================================

describe('what the builder refuses', () => {
	it('refuses a component the catalog does not list, naming the nearest', () => {
		const build = builderFor();

		expect(() => build.add('agent_rocketrider')).toThrow(BuilderError);
		expect(() => build.add('agent_rocketrider')).toThrow(/has no component.*agent_rocketride/s);
	});

	it('refuses a setting the component does not declare, naming what it takes', () => {
		const agent = builderFor().add('agent_rocketride');

		expect(() => agent.set({ maxWaves: 8 })).toThrow(/declares no setting 'maxWaves'/);
		expect(() => agent.set({ maxWaves: 8 })).toThrow(/instructions, max_waves/);
	});

	it('refuses a lane the producer does not produce, naming what it does', () => {
		const build = builderFor();
		const source = build.add('agent_source');
		const agent = build.add('agent_rocketride');

		expect(() => agent.reads('documents', source)).toThrow(/does not produce 'documents'/);
		expect(() => agent.reads('documents', source)).toThrow(/questions, text/);
	});

	it('refuses a slot the controller does not offer, naming what it offers', () => {
		const build = builderFor();
		const agent = build.add('agent_rocketride');
		const llm = build.add('llm_anthropic');

		expect(() => llm.serves('brain', agent)).toThrow(/offers no slot 'brain'/);
		expect(() => llm.serves('brain', agent)).toThrow(/llm, memory, tool/);
	});

	it('refuses to expose a leaf that is not a per-call parameter', () => {
		const build = builderFor();
		const agent = build.add('agent_rocketride');

		expect(() => build.expose('instructions', agent, 'instructions')).toThrow(/is not a per-call parameter/);
	});

	it('refuses a malformed public name, and the same name twice', () => {
		const build = builderFor();
		const agent = build.add('agent_rocketride');

		expect(() => build.expose('max-waves', agent, 'max_waves')).toThrow(/\[A-Za-z0-9_\]\+/);
		build.expose('maxWaves', agent, 'max_waves');
		expect(() => build.expose('maxWaves', agent, 'max_waves')).toThrow(/already exposed/);
	});

	it('says a workspace carries no settings rather than allowing anything', () => {
		// A builder whose promise is "the catalog decides" must not pretend
		// when the catalog is silent
		const source = builderFor().add('agent_source');

		expect(() => source.set({ prompt: 'hello' })).toThrow(/carries no settings/);
		expect(() => source.set({ prompt: 'hello' })).toThrow(/rocketride login/);
	});

	it('starts a run at a source only, and asks which one when there are two', () => {
		const build = builderFor();
		const source = build.add('agent_source');
		const agent = build.add('agent_rocketride').reads('questions', source);

		expect(() => build.startAt(agent)).toThrow(/is not a source/);

		build.add('agent_source', {}, 'second');
		expect(() => build.build()).toThrow(/more than one source/);
		expect((build.startAt(source).build() as unknown as Record<string, unknown>).source).toBe('agent_source_1');
	});

	it('refuses a malformed project id, an empty pipeline and a workspace with no catalog', () => {
		expect(() => builderFor({ projectId: 'acme.brief' })).toThrow(/one dot-free segment/);
		expect(() => builderFor().build()).toThrow(/no components/);

		const bare = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-bare-'));
		try {
			expect(() => new Catalog(bare)).toThrow(/services-catalog\.json/);
			expect(() => new Catalog(bare)).toThrow(/rocketride login/);
		} finally {
			fs.rmSync(bare, { recursive: true, force: true });
		}
	});
});

// =============================================================================
// REVIEW FIXES
// =============================================================================

describe('the builder after review', () => {
	it('reads a schema under the name the catalog sync writes', () => {
		// A provider name the sync percent-encodes must be found under that
		// encoding, not as written. The table is the Python suite's
		// ENCODED_SCHEMA_NAMES, which that suite checks against the sync's own
		// encoder, so the two builders read the same files
		const encoded: Record<string, string> = { 'custom%node': 'custom%25node', café: 'caf%C3%A9', '..dots': '%2E%2Edots', plain_node: 'plain_node' };
		const synced = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-synced-'));
		try {
			const root = path.join(synced, '.rocketride');
			fs.mkdirSync(path.join(root, 'schema'), { recursive: true });
			fs.writeFileSync(path.join(root, 'services-catalog.json'), JSON.stringify(Object.keys(encoded).map((name) => ({ name, classType: ['tool'], lanes: {} }))));
			const definitions: Record<string, unknown> = {};
			for (const [name, fileName] of Object.entries(encoded)) {
				definitions[name] = { properties: [{ name: 'note', path: 'note' }], params: [], title: name };
				fs.writeFileSync(path.join(root, 'schema', `${fileName}.json`), JSON.stringify(definitions[name]));
			}
			const catalog = new Catalog(synced);

			for (const [name, definition] of Object.entries(definitions)) expect(catalog.schema(name)).toEqual(definition);
			const node = new PipelineBuilder('brief', { catalog }).add('custom%node', { note: 'hi' });
			expect(node.toObject().config).toEqual({ note: 'hi' });
		} finally {
			fs.rmSync(synced, { recursive: true, force: true });
		}
	});

	it('takes a selector branch block as configuration, stored nested', () => {
		// `custom` is llm_openai's custom-model block: declared by the
		// selector, stored as a .pipe stores it
		const llm = builderFor().add('llm_openai', { model: 'custom', custom: { customModel: 'my-model' }, temperature: 0.5 });

		expect(llm.toObject().config).toEqual({ model: 'custom', custom: { customModel: 'my-model' }, temperature: 0.5 });
	});

	it('takes only what a branch declares in its block', () => {
		const llm = builderFor().add('llm_openai');

		expect(() => llm.set({ custom: { customModell: 'my-model' } })).toThrow(/declares no setting 'custom\.customModell'/);
		expect(() => llm.set({ custom: { customModell: 'my-model' } })).toThrow(/customModel, modelTotalTokens/);
		expect(() => llm.set({ custom: 'my-model' })).toThrow(/'custom' is a block of settings/);
		// A name no leaf and no branch declares is still refused, naming both
		expect(() => llm.set({ customs: {} })).toThrow(/declares no setting 'customs'; it takes: model, temperature; or the blocks: custom/);
		expect(llm.toObject().config).toEqual({});
	});

	it('takes any lane from a producer that declares *', () => {
		const build = builderFor();
		const forward = build.add('custom_forward');

		const reader = build.add('response_answers').reads('text', forward);

		expect(reader.toObject().input).toEqual([{ lane: 'text', from: 'custom_forward_1' }]);
	});

	it('leaves the builder as it was after a refused add', () => {
		// A refused setting must not leave the component behind, nor spend its id
		const build = builderFor();

		expect(() => build.add('agent_rocketride', { maxWaves: 8 }, 'agent')).toThrow(/declares no setting 'maxWaves'/);
		expect(() => build.add('agent_rocketride', { maxWaves: 8 })).toThrow(/declares no setting 'maxWaves'/);

		expect(build.add('agent_rocketride', { max_waves: 8 }, 'agent').id).toBe('agent');
		expect(build.add('agent_rocketride').id).toBe('agent_rocketride_1');
		const components = (build.build() as unknown as { components: { id: string }[] }).components;
		expect(components.map((c) => c.id)).toEqual(['agent', 'agent_rocketride_1']);
	});

	it('refuses a component another builder made', () => {
		// A handle from another pipeline would name a component this pipeline
		// does not contain
		const other = builderFor();
		const foreignSource = other.add('agent_source', {}, 'foreign');
		const foreignAgent = other.add('agent_rocketride');
		const build = builderFor();
		const agent = build.add('agent_rocketride');
		const llm = build.add('llm_anthropic');

		expect(() => build.startAt(foreignSource)).toThrow(/'foreign' was not added to this pipeline/);
		expect(() => agent.reads('questions', foreignSource)).toThrow(/'foreign' was not added to this pipeline/);
		expect(() => llm.serves('llm', foreignAgent)).toThrow(/'agent_rocketride_1' was not added to this pipeline/);
		expect(() => build.expose('maxWaves', foreignAgent, 'max_waves')).toThrow(/'agent_rocketride_1' was not added to this pipeline/);
		expect(agent.toObject().input).toBeUndefined();
		expect(llm.toObject().control).toBeUndefined();
		// The builder's own handles still work
		build.expose('maxWaves', agent, 'max_waves');
		llm.serves('llm', agent);
	});

	it('takes an ASCII public name only, as the server does', () => {
		const build = builderFor();
		const agent = build.add('agent_rocketride');

		expect(() => build.expose('café', agent, 'max_waves')).toThrow(/\[A-Za-z0-9_\]\+/);
		build.expose('cafe', agent, 'max_waves');
	});

	it('prefers an exact parameter path to a short name', () => {
		const build = builderFor();
		const http = build.add('fetch_http');

		build.expose('limit', http, 'timeout');
		build.expose('localLimit', http, 'local.timeout');

		expect((build.build() as unknown as Record<string, unknown>).parameters).toEqual({
			limit: 'fetch_http_1.timeout',
			localLimit: 'fetch_http_1.local.timeout',
		});
	});

	it('refuses an ambiguous short name, naming the paths', () => {
		// The builder never picks one of two leaves: the caller names it
		const build = builderFor();
		const http = build.add('fetch_http');

		expect(() => build.expose('retries', http, 'retries')).toThrow(new BuilderError('retries is ambiguous: name one of local.retries, remote.retries'));
		build.expose('retries', http, 'remote.retries');
		expect((build.build() as unknown as Record<string, unknown>).parameters).toEqual({ retries: 'fetch_http_1.remote.retries' });
	});

	// The names an ordinary object inherits (toString, constructor,
	// hasOwnProperty) are ordinary names: listed is listed, inherited is not

	it('finds a catalog entry and a schema only when the catalog has them', () => {
		const build = builderFor();

		expect(() => build.add('toString')).toThrow(/has no component 'toString'/);
		expect(build.catalog.schema('toString')).toEqual({});
		expect(build.add('constructor', { note: 'x' }).toObject().config).toEqual({ note: 'x' });
	});

	it('takes a setting only when the schema declares it', () => {
		const agent = builderFor().add('agent_rocketride');

		expect(() => agent.set({ toString: 'x' })).toThrow(/declares no setting 'toString'/);
		expect(() => agent.set({ hasOwnProperty: 'x' })).toThrow(/declares no setting 'hasOwnProperty'/);
		expect(agent.toObject().config).toEqual({});
	});

	it('exposes a public name an object inherits once, then refuses it', () => {
		const build = builderFor();
		const agent = build.add('agent_rocketride');

		build.expose('constructor', agent, 'max_waves');
		expect(() => build.expose('constructor', agent, 'max_waves')).toThrow(/already exposed/);
		expect((build.build() as unknown as Record<string, unknown>).parameters).toEqual({ constructor: 'agent_rocketride_1.max_waves' });
	});
});
