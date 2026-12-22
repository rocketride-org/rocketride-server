// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the settings a node cannot answer without: a required
 * setting, or one its connection narrows, left with no value and no default.
 * The template dialog asks for them, and Play names them before it runs. The
 * module is loaded tolerantly, so each case runs where it does not exist yet
 * and fails on what it checks.
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import type { IAllowedValues, IConfigTree } from 'shell';

/** A setting the node lacks, as the module answers it. */
interface IUnset {
	path: string;
	title: string;
	placeholder?: string;
	kind: 'text' | 'number';
}

/** The module's functions, or none where the module is missing. */
interface IModule {
	unsetSettings?: (service: unknown, config: IConfigTree | undefined, allowed?: IAllowedValues) => IUnset[] | undefined;
	needsSentence?: (node: string, setting: string) => string;
	firstUnset?: (nodes: ReadonlyArray<{ id: string; title: string; service: unknown; config: IConfigTree | undefined; allowed?: IAllowedValues }>) => { nodeId: string; path: string; sentence: string } | undefined;
}

/** Loads the module, or answers none. */
async function load(): Promise<IModule> {
	return (await import('./unsetSettings').catch(() => ({}))) as IModule;
}

/** A local model server's node: a typed model its connection narrows, with no default. */
const LOCAL = {
	title: 'OpenAI-Compatible API',
	credentials: { type: 'openai_compatible', properties: [], scopes: [{ field: 'model' }] },
	properties: [
		{ name: 'model', path: 'model', type: 'string', title: 'Model', placeholder: 'llama3.1' },
		{ name: 'modelTotalTokens', path: 'modelTotalTokens', type: 'number', title: 'Tokens', default: 32768 },
		{ name: 'temperature', path: 'temperature', type: 'number', title: 'Temperature', default: 0 },
	],
};

/** A hosted model's node: a model list with a default, narrowed by its connection. */
const HOSTED = {
	title: 'Anthropic',
	credentials: { type: 'anthropic', properties: [], scopes: [{ field: 'model' }] },
	properties: [{ name: 'model', path: 'model', type: 'string', title: 'Model', default: 'opus', enum: [['opus', { title: 'Opus' }], ['haiku', { title: 'Haiku' }]] }],
};

/** A store's node: a required collection and a port, neither with a default; a host with one. */
const STORE = {
	title: 'Vector store',
	properties: [
		{ name: 'collection', path: 'collection', type: 'string', title: 'Index name', required: true },
		{ name: 'port', path: 'port', type: 'integer', title: 'Port', required: true },
		{ name: 'host', path: 'host', type: 'string', title: 'Host', required: true, default: 'localhost' },
		{ name: 'note', path: 'note', type: 'string', title: 'Note' },
	],
};

/**
 * The same node as the bulk catalogue serves it before its full definition is fetched
 * (`ai.common.node_summary`): the summary fields and the credentials' type, label and scopes, no properties.
 */
const LOCAL_SUMMARY = {
	title: 'OpenAI-Compatible API',
	classType: ['llm'],
	lanes: { questions: ['answers'] },
	credentials: { type: 'openai_compatible', label: 'OpenAI-compatible server', scopes: [{ field: 'model' }] },
};

/** What a connection allows for the model. */
const allowing = (entry: unknown): IAllowedValues => ({ model: { entry, connection: 'Local LLM' } }) as unknown as IAllowedValues;

describe('the settings a node cannot answer without', () => {
	it('a typed model its connection narrows, with no default and nothing stored, is asked for, with its title and placeholder', async () => {
		const { unsetSettings } = await load();
		assert.deepEqual(unsetSettings?.(LOCAL, { connection: 'Local LLM' }), [{ path: 'model', title: 'Model', placeholder: 'llama3.1', kind: 'text' }]);
		assert.deepEqual(
			unsetSettings?.(LOCAL, {}, allowing('*')).map(({ path }) => path),
			['model']
		);
	});

	it('a person with no connection, and the catalogue summary as served: not known yet, never "nothing to ask"', async () => {
		const { unsetSettings, firstUnset } = await load();
		// The dialog holds the summary first: it must wait for the full definition, not let Create through
		assert.equal(unsetSettings?.(LOCAL_SUMMARY, { connection: undefined } as unknown as IConfigTree), undefined);
		// Once the full definition lands, with no connection at all, the model is asked for
		assert.deepEqual(
			unsetSettings?.({ ...LOCAL_SUMMARY, ...LOCAL }, {}, undefined)?.map(({ path }) => path),
			['model']
		);
		// Play judges only what it knows: a node still at its summary is left to the server
		assert.equal(firstUnset?.([{ id: 'llm_1', title: 'OpenAI-Compatible API', service: LOCAL_SUMMARY, config: {} }]), undefined);
	});

	it('nothing is asked where a value is stored, where the connection allows exactly one, or where the setting has a default', async () => {
		const { unsetSettings } = await load();
		assert.deepEqual(unsetSettings?.(LOCAL, { model: 'llama3.1' }), []);
		assert.deepEqual(unsetSettings?.(LOCAL, {}, allowing(['llama3.1'])), []);
		assert.deepEqual(unsetSettings?.(HOSTED, {}), []);
	});

	it('a required setting with no default and nothing stored is asked for, a number as a number', async () => {
		const { unsetSettings } = await load();
		assert.deepEqual(unsetSettings?.(STORE, {}), [
			{ path: 'collection', title: 'Index name', kind: 'text' },
			{ path: 'port', title: 'Port', kind: 'number' },
		]);
		assert.deepEqual(unsetSettings?.(STORE, { collection: 'docs', port: 8000 }), []);
	});

	it('Play stops at the first node that lacks a setting, and says which node and what it needs', async () => {
		const { firstUnset } = await load();
		const nodes = [
			{ id: 'chat_1', title: 'Chat', service: { properties: [] }, config: {} },
			{ id: 'llm_1', title: 'OpenAI-Compatible API', service: LOCAL, config: { connection: 'Local LLM' }, allowed: allowing('*') },
			{ id: 'store_1', title: 'Vector store', service: STORE, config: {} },
		];
		assert.deepEqual(firstUnset?.(nodes), { nodeId: 'llm_1', path: 'model', sentence: 'OpenAI-Compatible API needs a model. Choose one.' });
		assert.equal(firstUnset?.([nodes[0], { ...nodes[1], config: { connection: 'Local LLM', model: 'llama3.1' } }]), undefined);
	});

	it('Play names the node and the setting in the person’s words', async () => {
		const { needsSentence } = await load();
		assert.equal(needsSentence?.('OpenAI-Compatible API', 'Model'), 'OpenAI-Compatible API needs a model. Choose one.');
		assert.equal(needsSentence?.('Vector store', 'Index name'), 'Vector store needs an index name. Choose one.');
	});
});
