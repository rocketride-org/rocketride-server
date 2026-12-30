// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL TESTS — the provider order, what a key that was not saved says,
// and what the start screen reads (modelEngine.readModelSetup)
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { builderProviders, keyNotSavedText, NO_ANSWER, providerMenu, withoutKey } from './connectModel';
import type { Provider } from './model';
import { readModelSetup } from './modelEngine';

// =============================================================================
// HELPERS
// =============================================================================

const listed = (id: string, title = id): Provider => ({ id, service: `rocketride.llm_${id}`, title, credentialType: id, models: { kind: 'listed', offers: [{ model: `m-${id}`, title: id }], retired: [], default: `m-${id}` } });
const TYPED: Provider = { id: 'openai_api', service: 'rocketride.llm_openai_api', title: 'OpenAI-Compatible API', credentialType: 'openai_compatible', models: { kind: 'typed' } };

/** A refusal the server answered (the client's error carries its result); any other error is an answer that was lost. */
const refusal = (message: string): Error => Object.assign(new Error(message), { dapResult: { message } });

/** A provider's chat node: its summary in the services list, and its full definition with a listed model. */
function providerNode(type: string, title: string): { summary: Record<string, unknown>; definition: Record<string, unknown> } {
	const summary = { title, classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type } };
	return { summary, definition: { ...summary, properties: [{ name: 'model', type: 'string', default: `m-${type}`, enum: { [`m-${type}`]: { title: `M ${title}` } } }] } };
}

/**
 * A client with the Anthropic and OpenAI nodes, their types (standard names `Anthropic` and `OpenAI`), and the
 * person's connections as `rows` gives them. A node in `unreadable` cannot be read. A new client each call, since
 * the engine's providers are read once per client.
 */
function client(rows: Array<Record<string, unknown>>, unreadable: readonly string[] = []): () => unknown {
	const nodes = { 'rocketride.llm_anthropic': providerNode('anthropic', 'Anthropic'), 'rocketride.llm_openai': providerNode('openai', 'OpenAI') };
	const c = {
		getServices: async () => ({ services: Object.fromEntries(Object.entries(nodes).map(([name, node]) => [name, node.summary])) }),
		getService: async (name: string) => {
			if (unreadable.includes(name)) throw new Error('unreadable');
			return nodes[name as keyof typeof nodes].definition;
		},
		credentials: {
			types: async () => [
				{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] },
				{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', description: '', fields: [] },
			],
			list: async () => rows,
		},
	};
	return () => c;
}

/** One of the person's connections, named with its type's standard name and found by it (`used`). */
const row = (type: string, name: string, o: { status?: string; scope?: string } = {}): Record<string, unknown> => ({ id: `${type}-1`, scope: o.scope ?? 'user', type, name, status: o.status ?? 'active', used: true, fields: {}, scopes: [] });

// =============================================================================
// THE PROVIDERS, IN ORDER
// =============================================================================

test('the featured providers come first in their order, then the rest by title, a typed-name provider last', () => {
	const { featured, more } = providerMenu([listed('zeta', 'Zeta'), TYPED, listed('openai'), listed('alpha', 'Alpha'), listed('anthropic')]);
	assert.deepEqual(
		featured.map((p) => p.id),
		['anthropic', 'openai']
	);
	assert.deepEqual(
		more.map((p) => p.id),
		['alpha', 'zeta', 'openai_api']
	);
});

test("Builder starts Anthropic on Opus 5.6 and lists it first, whatever the node's default; without that model the node's default stands", () => {
	const offers = ['claude-sonnet-5-5', 'claude-opus-5-6'].map((model) => ({ model, title: model }));
	const node: Provider = { ...listed('anthropic'), models: { kind: 'listed', offers, retired: [], default: 'claude-sonnet-5-5' } };
	assert.deepEqual(builderProviders([node], undefined)[0].models, { kind: 'listed', offers: [offers[1], offers[0]], retired: [], default: 'claude-opus-5-6' });
	assert.deepEqual(builderProviders([listed('anthropic')], undefined)[0].models, listed('anthropic').models);
});

// =============================================================================
// A KEY THAT WAS NOT SAVED
// =============================================================================

test("a refused key says the server's own words; a lost answer says the server did not answer and the key may be saved", () => {
	assert.equal(keyNotSavedText('Anthropic', refusal('A connection of that name exists'), 'sk-x'), 'Could not save your Anthropic key. A connection of that name exists.');
	assert.equal(keyNotSavedText('Anthropic', new Error('socket closed'), 'sk-x'), `Could not save your Anthropic key. ${NO_ANSWER} Your key may have been saved in Agent Connections.`);
});

test('no message holds the key, even when the server repeats it; a key too short to tell from words is left alone', () => {
	const key = 'sk-ant-secret-123';
	const text = keyNotSavedText('Anthropic', refusal(`Bad key ${key}`), `  ${key}  `);
	assert.ok(!text.includes(key), text);
	assert.ok(text.includes('[your key]'));
	assert.equal(withoutKey('an ab', 'ab'), 'an ab');
});

// =============================================================================
// WHAT THE START SCREEN READS
// =============================================================================

test('the setup is every provider the menu shows, each with what its name finds, and ready only where that connection can serve', async () => {
	const setup = await readModelSetup(client([row('anthropic', 'Anthropic', { status: 'disabled' }), row('openai', 'OpenAI', { scope: 'org' })]) as never);
	assert.ok(setup);
	assert.deepEqual(
		setup.providers.map((p) => [p.id, p.connection?.ready ?? null]),
		[
			['anthropic', false],
			['openai', true],
		]
	);
	assert.deepEqual(
		setup.ready.map((p) => p.id),
		['openai'],
		"the workspace's connection serves the member: no choosing step"
	);
});

test('a provider with no connection of its name is offered with none and is not ready', async () => {
	const setup = await readModelSetup(client([row('openai', 'Sales')]) as never);
	assert.equal(setup?.providers.find((p) => p.id === 'openai')?.connection, null, 'a connection under another name is not the one the pipeline names');
	assert.deepEqual(setup?.ready, []);
});

test('a provider whose node could not be read leaves the setup unknown while nothing else can serve', async () => {
	assert.equal(await readModelSetup(client([], ['rocketride.llm_openai']) as never), null);
	const setup = await readModelSetup(client([row('anthropic', 'Anthropic')], ['rocketride.llm_openai']) as never);
	assert.deepEqual(
		setup?.ready.map((p) => p.id),
		['anthropic']
	);
	assert.deepEqual(setup?.unread, ['openai'], 'the provider whose node could not be read is named, so the start screen tells its model as the turn does');
	assert.equal(await readModelSetup(() => null), null, 'no client');
});
