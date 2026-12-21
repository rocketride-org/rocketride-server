// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CONNECT A MODEL TESTS — the provider order, the key field, the name, the connect
// (add, test, choose, check the key, set the model; a failed step undoes the add),
// and what the start screen reads (modelEngine.readModelSetup)
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { CredentialTypeInfo } from 'rocketride';
import { chooseConnection, connectionName, connectProvider, keyFieldOf, NO_ANSWER, providerMenu } from './connectModel';
import type { ModelChoice, Provider } from './model';
import { levelOf, readModelSetup } from './modelEngine';

// =============================================================================
// HELPERS
// =============================================================================

const listed = (id: string, title = id): Provider => ({ id, title, credentialType: id, models: { kind: 'listed', offers: [{ model: `m-${id}`, title: id }], default: `m-${id}` } });
const ANTHROPIC = listed('anthropic', 'Anthropic');
const OPENAI = listed('openai', 'OpenAI');
const TYPED: Provider = { id: 'openai_api', title: 'OpenAI-Compatible API', credentialType: 'openai_compatible', models: { kind: 'typed' } };

/** A refusal the server answered (the client's error carries its result); any other error is an answer that was lost. */
const refusal = (message: string): Error => Object.assign(new Error(message), { dapResult: { message } });

type Conn = { type: string; scope?: string; id?: string; scopeId?: string };
type Who = { workspaceAdmin?: boolean; homeTeam?: { id: string; name: string }; teamsAdministered?: Array<{ id: string; name: string }> };

/**
 * One fake client: the engine's Anthropic and OpenAI nodes, the person's connections and agents, and
 * a pipeline that answers `answer` (unset: submit throws). Each credentials step can be made to fail.
 * `calls` records each call by name; a lost create still saves, as the server would.
 */
function fake(o: { conns?: Conn[]; agents?: unknown[] | (() => never); user?: string; who?: Who; createFails?: unknown[]; lostCreate?: boolean; listFailsAfterCreate?: boolean; chooseFails?: unknown; deleteFails?: boolean; answer?: string } = {}) {
	const calls: Array<[string, ...unknown[]]> = [];
	const conns = [...(o.conns ?? [])];
	const createFails = [...(o.createFails ?? [])];
	let created = false;
	const node = (title: string, type: string) => ({ title, classType: ['llm'], lanes: { questions: ['answers'] }, credentials: { type }, properties: [{ name: 'model', path: 'model', type: 'string', default: `m-${type}`, enum: { [`m-${type}`]: { title: type } } }] });
	const services: Record<string, ReturnType<typeof node>> = { 'rocketride.llm_anthropic': node('Anthropic', 'anthropic'), 'rocketride.llm_openai': node('OpenAI', 'openai') };
	const client = {
		user: o.user ?? 'u1',
		getServices: async () => ({ services: Object.fromEntries(Object.entries(services).map(([name, { properties: _, ...summary }]) => [name, summary])) }),
		getService: async (name: string) => services[name],
		terminate: async () => undefined,
		submit: async (params: unknown) => {
			calls.push(['submit', params]);
			if (o.answer === undefined) throw new Error('no engine in this test');
			return { token: 't', answers: [o.answer] };
		},
		credentials: {
			list: async () => {
				calls.push(['list']);
				if (created && o.listFailsAfterCreate) throw new Error('offline');
				return conns.map(({ type, scope = 'user', id, scopeId }, i) => ({ id: id ?? `c${i}`, scope, scopeId: scopeId ?? (scope === 'user' ? client.user : 'o1'), type, name: id ?? type, status: 'active' }));
			},
			create: async (params: { name: string; type: string }) => {
				calls.push(['create', params]);
				const failure = createFails.shift();
				if (failure) throw failure;
				created = true;
				if (o.lostCreate) {
					conns.push({ type: params.type, id: params.name });
					throw new Error('Request timed out after 30000ms');
				}
				return { id: 'new-id', name: params.name };
			},
			choose: async (...args: unknown[]) => {
				calls.push(['choose', ...args]);
				if (o.chooseFails) throw o.chooseFails;
				return { teams: {} };
			},
			delete: async (id: string) => {
				calls.push(['delete', id]);
				if (o.deleteFails) throw new Error('offline');
			},
			context: async () => ({ user: { id: client.user, name: client.user }, workspace: { id: 'o1', name: 'Org' }, homeTeam: null, ...o.who }),
			agents: typeof o.agents === 'function' ? o.agents : async () => o.agents ?? [],
		},
	};
	return { client, c: client as never, calls, conns, seq: () => calls.map(([name]) => name).join(' ') };
}

/** Provider ids, space-separated. */
const ids = (providers: readonly Provider[] | undefined): string | undefined => providers?.map((p) => p.id).join(' ');

/** An agent listing whose provider node chose `choice` at the person's level (or none). */
const agentOf = (provider: string, choice?: string) => ({ key: `rocketride.rocket-agent-${provider}`, name: provider, nodes: [{ nodeId: `llm_${provider}_1`, title: '', type: provider, scopes: [], choices: { ...(choice ? { user: choice } : {}), teams: {} } }] });

/** Connects Anthropic with a key on `f`, recording the model set. */
async function connect(f: ReturnType<typeof fake>, key = 'sk-ant-123') {
	const models: ModelChoice[] = [];
	const result = await connectProvider(f.c, ANTHROPIC, 'apikey', key, (choice) => void models.push(choice));
	return { result, message: result.ok ? '' : result.message, models };
}

// =============================================================================
// THE MENU, THE KEY FIELD, THE NAME
// =============================================================================

test('the featured providers the engine has come first in their order, then the rest by title, typed last', () => {
	const { featured, more } = providerMenu([TYPED, listed('xai', 'xAI'), OPENAI, ANTHROPIC, listed('baidu', 'Baidu')]);
	assert.equal(ids([...featured, ...more]), 'anthropic openai baidu xai openai_api');
});

test('only a type that takes one secret, with nothing else to fill or choose, is connected with a key alone', () => {
	const key = { name: 'apikey', path: 'apikey', type: 'string', secret: true };
	const cases: Array<[Record<string, unknown>[] | undefined, string | undefined]> = [
		[[key], 'apikey'],
		[[key, { name: 'url', path: 'url', type: 'string' }], 'apikey'],
		[[key, { name: 'region', path: 'region', default: 'g', enum: ['g'] }], 'apikey'],
		[[key, { name: 'region', path: 'region', default: 'g', enum: ['g', 'cn'] }], undefined],
		[[key, { name: 'region', path: 'region', default: 'g', enum: { g: {}, cn: {} } }], undefined],
		[[key, { name: 'url', path: 'url', type: 'string', required: true }], undefined],
		[[key, { ...key, name: 'b', path: 'b' }], undefined],
		[[key, { name: 'token', path: 'token', type: 'oauth2' }], undefined],
		[[], undefined],
		[undefined, undefined],
	];
	for (const [fields, want] of cases) assert.equal(keyFieldOf(fields && ({ type: 't', label: 't', description: '', fields } as CredentialTypeInfo)), want, JSON.stringify(fields));
});

test('a new connection is named for its type, else the first free number, compared without case', () => {
	assert.equal(connectionName('anthropic', ['openai']), 'anthropic');
	assert.equal(connectionName('anthropic', ['Anthropic', 'anthropic-2']), 'anthropic-3');
});

// =============================================================================
// THE CONNECT
// =============================================================================

test('connect adds the trimmed key as the person own, chooses it at the person level, checks it, then sets the default model', async () => {
	const f = fake();
	const { result, models } = await connect(f, '  sk-ant-123  ');
	assert.deepEqual(result, { ok: true });
	assert.equal(f.seq(), 'list create choose submit');
	assert.deepEqual(f.calls[1][1], { type: 'anthropic', scope: 'user', name: 'anthropic', fields: {}, secretFields: { apikey: 'sk-ant-123' } });
	assert.deepEqual(f.calls[2].slice(1), ['rocketride.rocket-agent-anthropic', 'llm_anthropic_1', [{ level: { kind: 'user' }, connectionId: 'new-id' }]]);
	assert.deepEqual(models, [{ provider: 'anthropic', model: 'm-anthropic' }]);
	const empty = fake();
	assert.equal((await connect(empty, '   ')).message, 'Enter your Anthropic API key.');
	assert.equal(empty.seq(), '', 'an empty key is never saved');
});

test('a name taken meanwhile is tried once more under the next number', async () => {
	const f = fake({ conns: [{ type: 'anthropic' }], createFails: [refusal('A connection named anthropic-2 already exists.')] });
	assert.deepEqual((await connect(f)).result, { ok: true });
	assert.equal(f.calls.flatMap(([n, p]) => (n === 'create' ? [(p as { name: string }).name] : [])).join(' '), 'anthropic-2 anthropic-3');
});

test('a refusal that repeats the key removes the connection, sets no model, and never shows the key', async () => {
	const f = fake({ chooseFails: refusal('rejected sk-ant-secret-123456') });
	const { message, models } = await connect(f, 'sk-ant-secret-123456');
	assert.equal(message, 'Could not set up Anthropic for the agent. rejected [your key]. Try again.');
	assert.equal(f.seq(), 'list create choose delete');
	assert.deepEqual(models, []);
});

test('a refused choice removes the connection; if that fails too, the message says where the key is', async () => {
	const f = fake({ chooseFails: refusal('Not allowed') });
	assert.equal((await connect(f)).message, 'Could not set up Anthropic for the agent. Not allowed. Try again.');
	assert.equal(f.seq(), 'list create choose delete');
	assert.match((await connect(fake({ chooseFails: refusal('No'), deleteFails: true }))).message, /saved as "anthropic" in Agent Connections\.$/);
});

test('a refused save stops there; a lost one removes what the server saved anyway, or says where it may be', async () => {
	const refused = fake({ createFails: [refusal('The key is too long')] });
	assert.equal((await connect(refused)).message, 'Could not save your Anthropic key. The key is too long.');
	assert.equal(refused.seq(), 'list create');
	const lost = fake({ lostCreate: true });
	assert.equal((await connect(lost)).message, `Could not save your Anthropic key. ${NO_ANSWER}`);
	assert.deepEqual(lost.calls.slice(2), [['list'], ['delete', 'anthropic']]);
	const unread = fake({ lostCreate: true, listFailsAfterCreate: true });
	assert.match((await connect(unread)).message, /may have been saved as "anthropic" in Agent Connections\.$/);
});

test("one tiny request checks the key: a refusal in a node's own words removes it and sets no model", async () => {
	const f = fake({ answer: '**LLM error** — ValueError: GMI Cloud: GMI Cloud refused the key: check the connection chosen for this node in Agent Connections' });
	const { message, models } = await connect(f);
	assert.equal(message, 'Anthropic did not accept this key. Check the key and try again.');
	assert.equal(f.seq(), 'list create choose submit delete');
	assert.deepEqual(models, [], 'so a kept prompt does not go out');
});

test('a key check that accepts, or cannot tell, lets the connect go ahead', async () => {
	for (const o of [{ answer: 'OK' }, { answer: "**LLM error** — ValueError: GMI Cloud: the model does not exist at GMI Cloud: check the node's Model" }]) {
		const f = fake(o);
		assert.deepEqual((await connect(f)).result, { ok: true }, JSON.stringify(o));
		assert.equal(f.seq(), 'list create choose submit');
	}
});

test('using a connection the person has only chooses it, at their own level unless one is given, then sets the model', async () => {
	const f = fake();
	const models: ModelChoice[] = [];
	assert.deepEqual(await chooseConnection(f.c, OPENAI, 'mine', (choice) => void models.push(choice)), { ok: true });
	assert.deepEqual(f.calls, [['choose', 'rocketride.rocket-agent-openai', 'llm_openai_1', [{ level: { kind: 'user' }, connectionId: 'mine' }]]]);
	assert.deepEqual(models, [{ provider: 'openai', model: 'm-openai' }]);
	assert.equal((await chooseConnection(fake({ chooseFails: refusal('Not yours') }).c, OPENAI, 'x', () => undefined)).ok, false);
	assert.deepEqual(await chooseConnection(fake({ chooseFails: new Error('timed out') }).c, OPENAI, 'x', () => undefined), { ok: false, message: `Could not set up OpenAI for the agent. ${NO_ANSWER}` });
});

// =============================================================================
// WHAT THE START SCREEN READS
// =============================================================================

test("the person's own unchosen connection is offered for one press, the org's is named as the org's, and a chosen one is ready", async () => {
	const none = await readModelSetup(() => fake().c);
	assert.deepEqual([none?.providers.map((p) => p.id), none?.ready, none?.unchosen.size], [['anthropic', 'openai'], [], 0]);
	const setup = await readModelSetup(() => fake({ conns: [{ type: 'anthropic' }, { type: 'openai', scope: 'org' }], agents: [agentOf('anthropic'), agentOf('openai')] }).c);
	assert.deepEqual([setup?.ready, [...(setup?.unchosen.keys() ?? [])], setup?.shared.get('openai')], [[], ['anthropic'], { level: 'org', connectionId: 'c1', mayChoose: false }]);
	const chosen = await readModelSetup(() => fake({ conns: [{ type: 'anthropic' }], agents: [agentOf('anthropic', 'c0')] }).c);
	assert.equal(ids(chosen?.ready), 'anthropic');
});

test('a setup that cannot be told is null, never ready: agents unread, no client, or an unread provider node with nothing else ready', async () => {
	const offline = (): never => {
		throw new Error('offline');
	};
	assert.equal(await readModelSetup(() => fake({ conns: [{ type: 'openai' }], agents: offline }).c), null);
	assert.equal(await readModelSetup(() => undefined), null);
	const f = fake({ conns: [{ type: 'anthropic' }], agents: [agentOf('anthropic', 'c0')] });
	const unread = { ...f.client, getService: async (name: string) => (name === 'rocketride.llm_anthropic' ? Promise.reject(new Error('busy')) : f.client.getService(name)) };
	assert.equal(await readModelSetup(() => unread as never), null);
});

test("this page's choice is ready before the agent lists it, only while its connection is one of the reader's usable connections", async () => {
	const f = fake({ conns: [{ type: 'openai', id: 'mine' }], user: 'alice' });
	await chooseConnection(f.c, OPENAI, 'mine', () => undefined);
	assert.equal(ids((await readModelSetup(() => f.c))?.ready), 'openai');
	f.conns.splice(0, 1, { type: 'openai', id: 'another' });
	assert.deepEqual((await readModelSetup(() => f.c))?.ready, [], 'its connection was deleted; another is not chosen');
});

test('an admin of the level may choose its connection at that level, the team before the workspace; a member may not', async () => {
	const home = { id: 't1', name: 'Team' };
	const org = { type: 'openai', scope: 'org', id: 'org-openai' };
	const team = { type: 'openai', scope: 'team', scopeId: 't1', id: 'team-openai' };
	const cases: Array<[Conn[], Who, unknown]> = [
		[[org], { workspaceAdmin: true }, { level: 'org', connectionId: 'org-openai', mayChoose: true }],
		[[org, team], { homeTeam: home, teamsAdministered: [home] }, { level: 'team', connectionId: 'team-openai', teamId: 't1', mayChoose: true }],
		[[org], { homeTeam: home, teamsAdministered: [home] }, { level: 'org', connectionId: 'org-openai', mayChoose: false }],
		[[team], { homeTeam: home, teamsAdministered: [] }, { level: 'team', connectionId: 'team-openai', teamId: 't1', mayChoose: false }],
	];
	for (const [conns, who, want] of cases) assert.deepEqual((await readModelSetup(() => fake({ conns, who, agents: [agentOf('openai')] }).c))?.shared.get('openai'), want, JSON.stringify(who));
	// step: the admin's press chooses at the workspace's level, and the provider is ready after
	const admin = fake({ conns: [org], who: { workspaceAdmin: true } });
	await chooseConnection(admin.c, OPENAI, 'org-openai', () => undefined, levelOf({ level: 'org', connectionId: 'org-openai', mayChoose: true }));
	assert.deepEqual((admin.calls[0][3] as Array<{ level: unknown }>)[0].level, { kind: 'org' });
	assert.equal(ids((await readModelSetup(() => admin.c))?.ready), 'openai');
});
