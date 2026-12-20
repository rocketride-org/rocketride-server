// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL TESTS — the start screen's providers in order, the key field, the
// connection's name, and the connect: add, test, choose for the agent, then the model;
// a step that fails says why and leaves nothing half done
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { CredentialTypeInfo } from 'rocketride';
import { chooseConnection, connectionName, connectProvider, keyFieldOf, NO_ANSWER, providerMenu } from './connectModel';
import { modelAmong, type ModelChoice, type Provider } from './model';
import { levelOf, readModelOffers, readModelSetup, turnModel } from './modelEngine';

// =============================================================================
// HELPERS
// =============================================================================

/** A provider that lists models, starting on `m-<id>`. */
function listed(id: string, title: string): Provider {
	return { id, title, credentialType: id, models: { kind: 'listed', offers: [{ model: `m-${id}`, title: `M ${id}` }], default: `m-${id}` } };
}

/** The stock engine's providers, in the engine's (title) order. */
const STOCK: Provider[] = [listed('anthropic', 'Anthropic'), listed('baidu_qianfan', 'Baidu Qianfan'), listed('deepseek', 'Deepseek'), listed('gemini', 'Gemini'), listed('glm', 'GLM (Z.ai)'), listed('gmi_cloud', 'GMI Cloud'), listed('kimi', 'Kimi (Moonshot)'), listed('minimax', 'MiniMax'), listed('mistral', 'Mistral AI'), listed('nebius', 'Nebius'), listed('openai', 'OpenAI'), { id: 'openai_api', title: 'OpenAI-Compatible API', credentialType: 'openai_compatible', models: { kind: 'typed' } }, listed('perplexity', 'Perplexity'), listed('qwen', 'Qwen'), listed('xai', 'xAI')];

/** A credential type whose fields are `fields`. */
function typeOf(fields: Record<string, unknown>[]): CredentialTypeInfo {
	return { type: 'anthropic', label: 'Anthropic', description: '', fields };
}

/** A refusal the server answered with, as the client throws it (it carries the server's result). */
function refusal(message: string): Error {
	return Object.assign(new Error(message), { dapResult: { message } });
}

/**
 * A fake client's credentials calls, recording each in `calls`. Each step can be made to fail. A create
 * whose answer is lost (`lostCreate`) still saves the connection, as the server would.
 */
function credentials(o: { names?: string[]; createFails?: unknown[]; lostCreate?: boolean; listFailsAfterCreate?: boolean; test?: unknown; testThrows?: boolean; chooseFails?: unknown; deleteFails?: boolean; answer?: string } = {}) {
	const calls: Array<[string, ...unknown[]]> = [];
	const createFails = [...(o.createFails ?? [])];
	const saved: Array<{ id: string; name: string; scope: string; type: string }> = (o.names ?? []).map((name) => ({ id: `id-${name}`, name, scope: 'user', type: 'anthropic' }));
	let created = false;
	const api = {
		list: async (filter: unknown) => {
			calls.push(['list', filter]);
			if (created && o.listFailsAfterCreate) throw new Error('offline');
			return [...saved];
		},
		create: async (params: { name: string }) => {
			calls.push(['create', params]);
			const failure = createFails.shift();
			if (failure) throw failure;
			created = true;
			if (o.lostCreate) {
				saved.push({ id: 'lost-id', name: params.name, scope: 'user', type: 'anthropic' });
				throw new Error('Request timed out after 30000ms');
			}
			return { id: 'new-id', name: params.name };
		},
		test: async (id: string) => {
			calls.push(['test', id]);
			if (o.testThrows) throw new Error('unknown subcommand test');
			return o.test ?? { ok: false, available: false, message: 'Testing is not available.' };
		},
		choose: async (agentKey: string, nodeId: string, changes: unknown) => {
			calls.push(['choose', agentKey, nodeId, changes]);
			if (o.chooseFails) throw o.chooseFails;
			return { user: 'new-id', teams: {} };
		},
		delete: async (id: string) => {
			calls.push(['delete', id]);
			if (o.deleteFails) throw new Error('offline');
		},
	};
	// step: the engine the key check asks: Anthropic's node, and a pipeline that answers `answer` (unset: no submit at all)
	const anthropicNode = { title: 'Anthropic', classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type: 'anthropic' }, properties: [{ name: 'model', path: 'model', type: 'string', default: 'm-anthropic', enum: { 'm-anthropic': { title: 'M' } } }] };
	const engineCalls = {
		getServices: async () => ({ services: { 'rocketride.llm_anthropic': { ...anthropicNode, properties: undefined } } }),
		getService: async () => anthropicNode,
		terminate: async () => undefined,
		submit: async (params: unknown) => {
			calls.push(['submit', params]);
			if (o.answer === undefined) throw new Error('no engine in this test');
			return { token: 't', answers: [o.answer] };
		},
	};
	return { client: { credentials: api, ...engineCalls } as never, calls };
}

const ANTHROPIC = STOCK[0];

// =============================================================================
// THE PROVIDERS, IN ORDER
// =============================================================================

test('the featured providers come first in their own order, then the rest by title, with OpenAI-compatible last', () => {
	const { featured, more } = providerMenu([...STOCK].reverse());
	assert.deepEqual(
		featured.map((p) => p.id),
		['anthropic', 'openai', 'gemini', 'deepseek']
	);
	assert.deepEqual(
		more.map((p) => p.title),
		['Baidu Qianfan', 'GLM (Z.ai)', 'GMI Cloud', 'Kimi (Moonshot)', 'MiniMax', 'Mistral AI', 'Nebius', 'Perplexity', 'Qwen', 'xAI', 'OpenAI-Compatible API']
	);
});

test('a featured provider the engine lacks is left out, and nothing is featured twice', () => {
	const { featured, more } = providerMenu(STOCK.filter((p) => p.id !== 'openai' && p.id !== 'gemini'));
	assert.deepEqual(
		featured.map((p) => p.id),
		['anthropic', 'deepseek']
	);
	assert.equal(more.length, STOCK.length - 4);
	assert.ok(!more.some((p) => featured.includes(p)));
});

// =============================================================================
// THE KEY FIELD
// =============================================================================

test('a type that takes one secret field, and nothing else it needs, is connected with a key alone', () => {
	assert.equal(keyFieldOf(typeOf([{ name: 'apikey', path: 'llm_anthropic.apikey', type: 'string', secret: true }])), 'llm_anthropic.apikey');
	// an optional field beside it (a base URL) does not stop it
	assert.equal(
		keyFieldOf(
			typeOf([
				{ name: 'apikey', path: 'apikey', type: 'string', secret: true },
				{ name: 'base_url', path: 'base_url', type: 'string' },
			])
		),
		'apikey'
	);
	// a group around it is walked through
	assert.equal(keyFieldOf(typeOf([{ name: 'g', type: 'object', properties: [{ name: 'apikey', path: 'g.apikey', type: 'string', secret: true }] }])), 'g.apikey');
});

test('a type whose field offers a choice (a region) is set up in Agent Connections, not left on its default', () => {
	const region = (choices: unknown) =>
		typeOf([
			{ name: 'apikey', path: 'apikey', type: 'string', secret: true },
			{ name: 'region', path: 'region', type: 'string', default: 'global', enum: choices },
		]);
	assert.equal(keyFieldOf(region(['global', 'china'])), undefined, 'a list of regions');
	assert.equal(keyFieldOf(region({ global: { title: 'Global' }, china: { title: 'China' } })), undefined, 'regions by key');
	assert.equal(keyFieldOf(region(['global'])), 'apikey', 'one value is no choice');
});

test('a type that needs more than a key is set up in Agent Connections', () => {
	assert.equal(keyFieldOf(undefined), undefined, 'a type the server does not list');
	assert.equal(keyFieldOf(typeOf([])), undefined, 'no secret at all');
	assert.equal(
		keyFieldOf(
			typeOf([
				{ name: 'a', path: 'a', secret: true },
				{ name: 'b', path: 'b', secret: true },
			])
		),
		undefined,
		'two secrets'
	);
	assert.equal(
		keyFieldOf(
			typeOf([
				{ name: 'apikey', path: 'apikey', secret: true },
				{ name: 'url', path: 'url', type: 'string', required: true },
			])
		),
		undefined,
		'a URL it must have'
	);
	assert.equal(
		keyFieldOf(
			typeOf([
				{ name: 'token', path: 'token', type: 'oauth2' },
				{ name: 'apikey', path: 'apikey', secret: true },
			])
		),
		undefined,
		'a sign-in'
	);
});

// =============================================================================
// THE NAME
// =============================================================================

test("a new connection is named for its type, or the first free number after it, in the keyring's characters", () => {
	assert.equal(connectionName('anthropic', []), 'anthropic');
	assert.equal(connectionName('anthropic', ['openai']), 'anthropic');
	assert.equal(connectionName('anthropic', ['anthropic']), 'anthropic-2');
	assert.equal(connectionName('anthropic', ['Anthropic', 'anthropic-2']), 'anthropic-3', 'names are compared without case');
	assert.equal(connectionName('openai compatible.v1', []), 'openai-compatible-v1', 'a space or a dot is not taken');
	assert.equal(connectionName('...', []), 'model');
	assert.match(connectionName('x'.repeat(80), ['x'.repeat(60)]), /^x{60}-2$/, 'at most 64 characters, the number included');
});

// =============================================================================
// THE CONNECT
// =============================================================================

test('connect adds the connection, tests it, chooses it for the agent at the person level, then sets the default model', async () => {
	const { client, calls } = credentials({ names: ['openai'], test: { ok: true, available: true } });
	const models: ModelChoice[] = [];
	const result = await connectProvider(client, ANTHROPIC, 'llm_anthropic.apikey', '  sk-ant-123  ', (choice) => void models.push(choice));
	assert.deepEqual(result, { ok: true });
	assert.deepEqual(
		calls.map(([name]) => name),
		['list', 'create', 'test', 'choose'],
		'a test that says the key works needs no key check'
	);
	assert.deepEqual(calls[0][1], { scope: 'user' });
	assert.deepEqual(calls[1][1], { type: 'anthropic', scope: 'user', name: 'anthropic', fields: {}, secretFields: { 'llm_anthropic.apikey': 'sk-ant-123' } });
	assert.deepEqual(calls[3].slice(1), ['rocketride.rocket-agent-anthropic', 'llm_anthropic_1', [{ level: { kind: 'user' }, connectionId: 'new-id' }]]);
	assert.deepEqual(models, [{ provider: 'anthropic', model: 'm-anthropic' }]);
});

test('a name the person already has gets the next number, and a name taken meanwhile is tried once more', async () => {
	const { client, calls } = credentials({ names: ['anthropic'], createFails: [refusal('A connection named anthropic-2 already exists.')] });
	const result = await connectProvider(client, ANTHROPIC, 'k', 'sk', () => undefined);
	assert.deepEqual(result, { ok: true });
	assert.deepEqual(
		calls.filter(([name]) => name === 'create').map(([, params]) => (params as { name: string }).name),
		['anthropic-2', 'anthropic-3']
	);
});

test('a refused save says so and goes no further', async () => {
	const { client, calls } = credentials({ createFails: [refusal('The key is too long')] });
	const models: ModelChoice[] = [];
	const result = await connectProvider(client, ANTHROPIC, 'k', 'sk', (choice) => void models.push(choice));
	assert.deepEqual(result, { ok: false, message: 'Could not save your Anthropic key. The key is too long.' });
	assert.deepEqual(
		calls.map(([name]) => name),
		['list', 'create']
	);
	assert.deepEqual(models, []);
});

test('a key the provider refuses on test is removed again, never chosen, and the person is told to check it', async () => {
	const { client, calls } = credentials({ test: { ok: false, available: true, message: 'invalid x-api-key' } });
	const models: ModelChoice[] = [];
	const result = await connectProvider(client, ANTHROPIC, 'k', 'sk-bad', (choice) => void models.push(choice));
	assert.deepEqual(result, { ok: false, message: 'Anthropic did not accept this key. invalid x-api-key. Check the key and try again.' });
	assert.deepEqual(
		calls.map(([name]) => name),
		['list', 'create', 'test', 'delete']
	);
	assert.deepEqual(models, []);
});

test('a server error that repeats the key never shows it to the person', async () => {
	const key = 'sk-ant-secret-123456';
	const saved = credentials({ createFails: [refusal(`Bad value ${key}`)] });
	const refusedSave = await connectProvider(saved.client, ANTHROPIC, 'k', ` ${key} `, () => undefined);
	assert.deepEqual(refusedSave, { ok: false, message: 'Could not save your Anthropic key. Bad value [your key].' });
	const tested = credentials({ test: { ok: false, available: true, message: `rejected ${key}` } });
	const refusedTest = await connectProvider(tested.client, ANTHROPIC, 'k', key, () => undefined);
	assert.equal(refusedTest.ok, false);
	assert.ok(!refusedTest.ok && !refusedTest.message.includes(key));
});

test('no test on the server, or one that cannot run, does not stop the connect', async () => {
	for (const o of [{}, { testThrows: true }]) {
		const { client } = credentials(o);
		assert.deepEqual(await connectProvider(client, ANTHROPIC, 'k', 'sk', () => undefined), { ok: true });
	}
});

test('a refused choice removes the connection; when that fails too, the message says where the key is', async () => {
	const refused = credentials({ chooseFails: refusal('Not allowed') });
	assert.deepEqual(await connectProvider(refused.client, ANTHROPIC, 'k', 'sk', () => undefined), { ok: false, message: 'Could not set up Anthropic for the agent. Not allowed. Try again.' });
	assert.deepEqual(
		refused.calls.map(([name]) => name),
		['list', 'create', 'test', 'choose', 'delete']
	);
	const stuck = credentials({ chooseFails: refusal('Not allowed'), deleteFails: true });
	const result = await connectProvider(stuck.client, ANTHROPIC, 'k', 'sk', () => undefined);
	assert.deepEqual(result, { ok: false, message: 'Could not set up Anthropic for the agent. Not allowed. Try again. Your key is saved as "anthropic" in Agent Connections.' });
});

test('an empty key, or a provider that takes a typed model name, is not connected here', async () => {
	const { client, calls } = credentials();
	assert.deepEqual(await connectProvider(client, ANTHROPIC, 'k', '   ', () => undefined), { ok: false, message: 'Enter your Anthropic API key.' });
	assert.equal((await connectProvider(client, STOCK[11], 'k', 'sk', () => undefined)).ok, false);
	assert.deepEqual(calls, []);
});

test('using a connection the person already has only chooses it, then sets the default model', async () => {
	const { client, calls } = credentials();
	const models: ModelChoice[] = [];
	assert.deepEqual(await chooseConnection(client, ANTHROPIC, 'id-anthropic', (choice) => void models.push(choice)), { ok: true });
	assert.deepEqual(
		calls.map(([name]) => name),
		['choose']
	);
	assert.deepEqual(models, [{ provider: 'anthropic', model: 'm-anthropic' }]);
	const refused = credentials({ chooseFails: refusal('Not your connection') });
	assert.deepEqual(await chooseConnection(refused.client, ANTHROPIC, 'id-anthropic', () => undefined), { ok: false, message: 'Could not set up Anthropic for the agent. Not your connection. Try again.' });
	const lost = credentials({ chooseFails: new Error('Request timed out after 30000ms') });
	assert.deepEqual(await chooseConnection(lost.client, ANTHROPIC, 'id-anthropic', () => undefined), { ok: false, message: `Could not set up Anthropic for the agent. ${NO_ANSWER}` }, 'a request the server never answered says so, not the transport error');
});

test('a save whose answer was lost says the server did not answer, and removes the connection the server saved all the same', async () => {
	const { client, calls } = credentials({ lostCreate: true });
	const result = await connectProvider(client, ANTHROPIC, 'k', 'sk-ant-123', () => undefined);
	assert.deepEqual(result, { ok: false, message: `Could not save your Anthropic key. ${NO_ANSWER}` });
	assert.deepEqual(
		calls.map(([name, ...rest]) => (name === 'delete' ? `delete ${String(rest[0])}` : name)),
		['list', 'create', 'list', 'delete lost-id']
	);
	// step: when the connections cannot be read again, the person is told where the key may be
	const unread = credentials({ lostCreate: true, listFailsAfterCreate: true });
	const told = await connectProvider(unread.client, ANTHROPIC, 'k', 'sk-ant-123', () => undefined);
	assert.deepEqual(told, { ok: false, message: `Could not save your Anthropic key. ${NO_ANSWER} Your key may have been saved as "anthropic" in Agent Connections.` });
	// step: a refusal the server answered saved nothing, so nothing is looked for
	const refused = credentials({ createFails: [refusal('No')] });
	await connectProvider(refused.client, ANTHROPIC, 'k', 'sk', () => undefined);
	assert.deepEqual(
		refused.calls.map(([name]) => name),
		['list', 'create']
	);
});

// =============================================================================
// THE KEY CHECK (the server's test cannot say)
// =============================================================================

test('with no test on the server, a key the provider refuses is caught by one tiny request: the connection is removed, never left chosen, and the person is told', async () => {
	const { client, calls } = credentials({ answer: '**LLM error** — Error code: 401 - invalid x-api-key' });
	const models: ModelChoice[] = [];
	const result = await connectProvider(client, ANTHROPIC, 'k', 'sk-bad', (choice) => void models.push(choice));
	assert.deepEqual(result, { ok: false, message: 'Anthropic did not accept this key. Check the key and try again.' });
	assert.deepEqual(
		calls.map(([name]) => name),
		['list', 'create', 'test', 'choose', 'submit', 'delete']
	);
	const submit = calls.find(([name]) => name === 'submit')?.[1] as { name: string; params: unknown };
	assert.equal(submit.name, 'rocketride.rocket-agent-anthropic.webhook_1', "the provider's own pipeline");
	assert.deepEqual(submit.params, { model: 'm-anthropic' }, "at the provider's default model");
	assert.deepEqual(models, [], 'no model is set, so the kept prompt does not go out');
});

// step: the sentence a node built on the OpenAI SDK gives a refused key (packages/ai/src/ai/common/provider_errors.py),
// as the pipeline answers it; its 401 says no more, its 403 adds the provider's words
const FIX = 'check the connection chosen for this node in Agent Connections';
const refusedKey = (node: string, service: string, said = ''): string => `**LLM error** — ValueError: ${node}: ${service} refused the key: ${FIX}${said}`;

test("a key refused in a node's own words (GMI Cloud, Kimi, GLM, MiniMax, Baidu Qianfan) is caught too, and the connection is removed", async () => {
	const answers = {
		'GMI Cloud': refusedKey('GMI Cloud', 'GMI Cloud'),
		Kimi: refusedKey('Kimi (Moonshot)', 'Moonshot AI'),
		GLM: refusedKey('GLM (Z.ai)', 'Z.ai'),
		MiniMax: refusedKey('MiniMax', 'MiniMax'),
		'Baidu Qianfan': refusedKey('Baidu Qianfan', 'Baidu Qianfan'),
		"a 403 (refused key, plan or region) also counts as refused, as other providers' 403 already does": refusedKey('GMI Cloud', 'GMI Cloud', ' (this model is not enabled for your plan)'),
	};
	for (const [which, answer] of Object.entries(answers)) {
		const { client, calls } = credentials({ answer });
		const result = await connectProvider(client, ANTHROPIC, 'k', 'sk-bad', () => undefined);
		assert.deepEqual(result, { ok: false, message: 'Anthropic did not accept this key. Check the key and try again.' }, which);
		assert.ok(
			calls.some(([name]) => name === 'delete'),
			`${which}: the connection is removed`
		);
	}
});

test("a node's other failures (no such model, a rate limit, a timeout) are not a refused key: the connect goes ahead", async () => {
	const answers = ["**LLM error** — ValueError: GMI Cloud: the model does not exist at GMI Cloud: check the node's Model", '**LLM error** — ValueError: GMI Cloud: GMI Cloud is limiting requests (rate limit): try again later', `**LLM error** — ValueError: GMI Cloud: could not reach GMI Cloud (timed out): ${FIX}`];
	for (const answer of answers) {
		const { client, calls } = credentials({ answer });
		assert.deepEqual(await connectProvider(client, ANTHROPIC, 'k', 'sk', () => undefined), { ok: true }, answer);
		assert.ok(!calls.some(([name]) => name === 'delete'), answer);
	}
});

test('with no test on the server, a key the provider answers with is connected; a check that cannot tell (the engine) does not stop the connect', async () => {
	const accepted = credentials({ answer: 'OK' });
	assert.deepEqual(await connectProvider(accepted.client, ANTHROPIC, 'k', 'sk', () => undefined), { ok: true });
	assert.deepEqual(
		accepted.calls.map(([name]) => name),
		['list', 'create', 'test', 'choose', 'submit']
	);
	const unknown = credentials({});
	assert.deepEqual(await connectProvider(unknown.client, ANTHROPIC, 'k', 'sk', () => undefined), { ok: true });
	assert.ok(!unknown.calls.some(([name]) => name === 'delete'));
});

// =============================================================================
// WHICH MODEL A TURN ASKS
// =============================================================================

test("past the user's own pick, a turn starts among the providers whose agent has a connection chosen", () => {
	const reachable = [STOCK[0], STOCK[10]];
	const openaiReady = (id: string): boolean => id === 'openai';
	assert.deepEqual(modelAmong(reachable, [undefined, undefined], openaiReady), { provider: 'openai', model: 'm-openai' });
	assert.deepEqual(
		modelAmong(reachable, [undefined, undefined], () => false),
		{ provider: 'anthropic', model: 'm-anthropic' },
		'none chosen: the default provider, as before'
	);
	assert.deepEqual(
		modelAmong(reachable, [undefined, undefined], () => true),
		{ provider: 'anthropic', model: 'm-anthropic' },
		'both chosen: the default provider'
	);
	assert.deepEqual(modelAmong(reachable, [{ provider: 'anthropic', model: 'm-anthropic' }, undefined], openaiReady), { provider: 'anthropic', model: 'm-anthropic' }, "the user's own pick still wins");
});

// =============================================================================
// WHAT THE START SCREEN READS
// =============================================================================

/** A client with the engine's Anthropic and OpenAI nodes, the person's connections, and their agents. */
function engine(connections: Array<{ type: string; scope?: string; id?: string; scopeId?: string }>, agents: unknown[] | (() => never), user = 'u1', who: { workspaceAdmin?: boolean; homeTeam?: { id: string; name: string } | null; teamsAdministered?: Array<{ id: string; name: string }> } = {}) {
	const node = (title: string, type: string, model: string) => ({ title, classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type }, properties: [{ name: 'model', path: 'model', type: 'string', default: model, enum: { [model]: { title: model } } }] });
	const services: Record<string, ReturnType<typeof node>> = { 'rocketride.llm_anthropic': node('Anthropic', 'anthropic', 'claude'), 'rocketride.llm_openai': node('OpenAI', 'openai', 'gpt') };
	const summary = (name: string) => Object.fromEntries(Object.entries(services[name]).filter(([key]) => key !== 'properties'));
	const agentsCall = typeof agents === 'function' ? agents : async () => agents;
	const chooseCalls: unknown[][] = [];
	const client = {
		getServices: async () => ({ services: Object.fromEntries(Object.keys(services).map((name) => [name, summary(name)])) }),
		getService: async (name: string) => services[name],
		credentials: {
			list: async () => connections.map(({ type, scope = 'user', id, scopeId }, i) => ({ id: id ?? `c${i}`, scope, scopeId: scopeId ?? (scope === 'user' ? user : 'o1'), type, name: type, status: 'active' })),
			context: async () => ({ user: { id: user, name: user }, workspace: { id: 'o1', name: 'Org' }, homeTeam: null, ...who }),
			agents: agentsCall,
			choose: async (agentKey: string, nodeId: string, changes: unknown) => {
				chooseCalls.push([agentKey, nodeId, changes]);
				return { teams: {} };
			},
		},
		chooseCalls,
	};
	return client;
}

/** An agent listing whose provider node chose `choice` at the person's level (or none). */
const agentOf = (provider: string, choice?: string) => ({ key: `rocketride.rocket-agent-${provider}`, name: provider, nodes: [{ nodeId: `llm_${provider}_1`, title: '', type: provider, scopes: [], choices: { ...(choice ? { user: choice } : {}), teams: {} } }] });

test('with no connection, nothing is ready and nothing can be used: the card offers every provider', async () => {
	const setup = await readModelSetup(() => engine([], []) as never);
	assert.ok(setup);
	assert.deepEqual(
		setup.providers.map((p) => p.id),
		['anthropic', 'openai']
	);
	assert.deepEqual(setup.ready, []);
	assert.equal(setup.unchosen.size, 0);
});

test("a connection of the person's own not chosen for its agent is offered for one press; an org's one is named as the org's, and a chosen one is ready", async () => {
	const unchosen = await readModelSetup(() => engine([{ type: 'anthropic' }, { type: 'openai', scope: 'org' }], [agentOf('anthropic'), agentOf('openai')]) as never);
	assert.deepEqual(unchosen?.ready, []);
	assert.deepEqual(
		unchosen?.reachable.map((p) => p.id),
		['anthropic', 'openai']
	);
	assert.deepEqual([...(unchosen?.unchosen.keys() ?? [])], ['anthropic']);
	assert.equal(unchosen?.unchosen.get('anthropic')?.id, 'c0');
	assert.deepEqual([...(unchosen?.shared ?? [])], [['openai', { level: 'org', connectionId: 'c1', mayChoose: false }]], 'a member may not choose it');
	const chosen = await readModelSetup(() => engine([{ type: 'anthropic' }], [agentOf('anthropic', 'c0')]) as never);
	assert.deepEqual(
		chosen?.ready.map((p) => p.id),
		['anthropic']
	);
});

test('a setup that cannot be told is null, never ready: agents that cannot be read, no client, or a provider node that could not be read with nothing else ready', async () => {
	const unreadAgents = await readModelSetup(
		() =>
			engine([{ type: 'openai' }], () => {
				throw new Error('offline');
			}) as never
	);
	assert.equal(unreadAgents, null);
	assert.equal(await readModelSetup(() => undefined), null);
	const flaky = engine([{ type: 'anthropic' }], [agentOf('anthropic', 'c0')]);
	const unreadNode = { ...flaky, getService: async (name: string) => (name === 'rocketride.llm_anthropic' ? Promise.reject(new Error('busy')) : flaky.getService(name)) };
	assert.equal(await readModelSetup(() => unreadNode as never), null, 'the unread node may be the one that is set up');
});

test("a choice this page made holds only for the account that made it, and only while its connection is still the person's", async () => {
	const own = engine([{ type: 'openai', id: 'mine' }], [], 'alice');
	assert.deepEqual(await chooseConnection(own as never, STOCK[10], 'mine', () => undefined), { ok: true });
	assert.deepEqual(
		(await readModelSetup(() => own as never))?.ready.map((p) => p.id),
		['openai']
	);
	// step: another person signs in on the same page (the same client) and has an OpenAI connection of their own, not chosen
	const other = Object.assign(own, engine([{ type: 'openai', id: 'theirs' }], [], 'bob'));
	const setup = await readModelSetup(() => other as never);
	assert.deepEqual(setup?.ready, [], "another account never sees this page's choice");
	assert.deepEqual([...(setup?.unchosen.keys() ?? [])], ['openai'], 'their own connection is offered for one press');
	assert.equal((await turnModel(() => other as never, [undefined, undefined])).choice?.provider, 'openai');
	// step: back to the first account, whose chosen connection was deleted meanwhile; another of theirs is not chosen
	const deleted = Object.assign(own, engine([{ type: 'openai', id: 'another' }], [], 'alice'));
	assert.deepEqual((await readModelSetup(() => deleted as never))?.ready, [], 'the deleted connection no longer counts as chosen');
	assert.deepEqual(
		(await readModelOffers(() => deleted as never))?.map((offer) => offer.connection),
		['unknown']
	);
});

test('an agent its org never ran is ready once this page chose a connection for it, and the picker says it is chosen', async () => {
	const client = engine([{ type: 'openai' }], []);
	assert.deepEqual((await readModelSetup(() => client as never))?.ready, []);
	assert.deepEqual(
		(await readModelOffers(() => client as never))?.map((offer) => offer.connection),
		['unknown']
	);
	const result = await chooseConnection(client as never, STOCK[10], 'c0', () => undefined);
	assert.deepEqual(result, { ok: true });
	assert.deepEqual(
		(await readModelSetup(() => client as never))?.ready.map((p) => p.id),
		['openai']
	);
	assert.deepEqual(
		(await readModelOffers(() => client as never))?.map((offer) => offer.connection),
		['chosen']
	);
});

test("a workspace admin may choose the workspace's connection for the agent, at the workspace's level, and it is ready after", async () => {
	const admin = engine([{ type: 'openai', scope: 'org', id: 'org-openai' }], [], 'admin', { workspaceAdmin: true });
	const setup = await readModelSetup(() => admin as never);
	const shared = setup?.shared.get('openai');
	assert.deepEqual(shared, { level: 'org', connectionId: 'org-openai', mayChoose: true });
	assert.ok(shared);
	assert.deepEqual(levelOf(shared), { kind: 'org' });
	const models: ModelChoice[] = [];
	assert.deepEqual(await chooseConnection(admin as never, STOCK[10], shared.connectionId, (choice) => void models.push(choice), levelOf(shared)), { ok: true });
	assert.deepEqual(admin.chooseCalls, [['rocketride.rocket-agent-openai', 'llm_openai_1', [{ level: { kind: 'org' }, connectionId: 'org-openai' }]]]);
	assert.deepEqual(models, [{ provider: 'openai', model: 'm-openai' }]);
	assert.deepEqual(
		(await readModelSetup(() => admin as never))?.ready.map((p) => p.id),
		['openai'],
		'the page knows it chose it, before the agent is listed with the choice'
	);
});

test("a home team's connection may be chosen by an admin of that team, at the team's level; a member may not", async () => {
	const home = { id: 't1', name: 'Team' };
	const teamAdmin = engine([{ type: 'openai', scope: 'team', scopeId: 't1', id: 'team-openai' }], [agentOf('openai')], 'lead', { homeTeam: home, teamsAdministered: [home] });
	const shared = (await readModelSetup(() => teamAdmin as never))?.shared.get('openai');
	assert.deepEqual(shared, { level: 'team', connectionId: 'team-openai', teamId: 't1', mayChoose: true });
	assert.ok(shared);
	assert.deepEqual(levelOf(shared), { kind: 'team', teamId: 't1' });
	const member = engine([{ type: 'openai', scope: 'team', scopeId: 't1', id: 'team-openai' }], [agentOf('openai')], 'member', { homeTeam: home, teamsAdministered: [] });
	assert.equal((await readModelSetup(() => member as never))?.shared.get('openai')?.mayChoose, false);
	const otherAdmin = engine([{ type: 'openai', scope: 'org', id: 'org-openai' }], [agentOf('openai')], 'lead2', { homeTeam: home, teamsAdministered: [home], workspaceAdmin: false });
	assert.equal((await readModelSetup(() => otherAdmin as never))?.shared.get('openai')?.mayChoose, false, "a team's admin may not choose the workspace's");
});

test("a team's admin who is not the workspace's is offered the team's connection when the workspace also has one", async () => {
	const home = { id: 't1', name: 'Team' };
	const c = engine(
		[
			{ type: 'openai', scope: 'org', id: 'org-openai' },
			{ type: 'openai', scope: 'team', scopeId: 't1', id: 'team-openai' },
		],
		[agentOf('openai')],
		'lead',
		{ homeTeam: home, teamsAdministered: [home], workspaceAdmin: false }
	);
	assert.deepEqual((await readModelSetup(() => c as never))?.shared.get('openai'), { level: 'team', connectionId: 'team-openai', teamId: 't1', mayChoose: true });
});

test("choosing a connection with no level given still chooses it at the person's own level", async () => {
	const own = engine([{ type: 'openai', id: 'mine' }], [agentOf('openai')], 'carol');
	assert.deepEqual(await chooseConnection(own as never, STOCK[10], 'mine', () => undefined), { ok: true });
	assert.deepEqual(own.chooseCalls, [['rocketride.rocket-agent-openai', 'llm_openai_1', [{ level: { kind: 'user' }, connectionId: 'mine' }]]]);
});
