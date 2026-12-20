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
// AGENT TESTS — a conversation stays in its team, keys stay out of saves, Undo
// never loses or overwrites work, and a turn reports what it did with no user
// content
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { CachedVfs, TurnController } from 'shell';
import type { ChatMessage, ChatTurn, IVirtualFileSystem } from 'shell';

import { agentConnectionsSection, CONNECTIONS_LANDING_SECTION, PipeException } from 'rocketride';
import { StagedFileSystem } from '../vfs/stagedFileSystem';
import { AgentSession, NO_MODEL_MESSAGE } from './agent';
import { setAgentHost, type AgentHost } from './host';
import { ModelFailure, modelAmong, type ModelChoice } from './model';
import { openChatModel, providersOf, readModelOffers, turnModel } from './modelEngine';
import type { AgentSessionFile } from './sessions';
import { FilesystemTools } from './toolkits/filesystem';
import type { UndoRecord } from './toolkits/undo';
import { CONTINUE, CONTINUE_TEXT, keyRequest, NO_PROVIDER_QUESTION, noProviderRequest, OPEN_CONNECTIONS, ownName, TurnError, turnCard, turnReport, UNDO, usageMeta, type AgentReport, type TurnResult } from './turn';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A node's full definition as `getService(name)` serves it: an LLM chat node unless told otherwise.
 * Its model field lists `models` (id to title), or takes any name when there are none. Its summary in
 * the services list is the same without `properties` (summariesOf).
 */
function node(o: { title: string; credentials?: string; models?: Record<string, string>; default?: string; classType?: string[]; lanes?: Record<string, string[]> }): Record<string, unknown> {
	const listed = o.models && { default: o.default, enum: Object.fromEntries(Object.entries(o.models).map(([model, title]) => [model, { title, properties: [] }])) };
	return {
		title: o.title,
		classType: o.classType ?? ['llm'],
		lanes: o.lanes ?? { questions: ['answers'] },
		properties: [{ name: 'model', path: 'model', type: 'string', param: true, ...listed }],
		...(o.credentials ? { credentials: { type: o.credentials, scopes: [] } } : {}),
	};
}

/** The engine's nodes in these tests: three providers, and the nodes the rule leaves out. */
const SERVICES = {
	'rocketride.llm_anthropic': node({ title: 'Anthropic', credentials: 'anthropic', default: 'claude-sonnet-5-5', models: { 'claude-sonnet-4-6': 'Claude Sonnet 4.6 (deprecated)', 'claude-sonnet-5-5': 'Claude Sonnet 5.5', 'claude-opus-5': 'Claude Opus 5', 'claude-fable-5-1': 'Anthropic: Claude Fable 5.1', custom: 'Custom model' } }),
	'rocketride.llm_openai': node({ title: 'OpenAI', credentials: 'openai', default: 'gpt-5.2', models: { 'gpt-5.2': 'GPT-5.2', 'gpt-5.4': 'GPT-5.4', 'gpt-6-sol': 'GPT-6 Sol', 'gpt-6.1-sol': 'GPT-6.1 Sol', custom: 'Custom model' } }),
	'rocketride.llm_openai_api': node({ title: 'OpenAI-Compatible API', credentials: 'openai_compatible' }),
	// its key is still in its config, so it declares no credential type
	'rocketride.llm_glm': node({ title: 'GLM', default: 'glm-5', models: { 'glm-5': 'GLM-5' } }),
	'rocketride.image_vision_openai': node({ title: 'OpenAI Vision', credentials: 'openai', classType: ['image'], lanes: { image: ['text'] }, default: 'gpt-5.4', models: { 'gpt-5.4': 'GPT-5.4' } }),
	// an LLM node that takes documents, not questions, does not chat
	'rocketride.llm_summary': node({ title: 'Summary', credentials: 'openai', lanes: { documents: ['text'] }, default: 'gpt-5.4', models: { 'gpt-5.4': 'GPT-5.4' } }),
	search_exa: node({ title: 'Exa', credentials: 'exa', classType: ['search'], lanes: { questions: ['answers', 'text'] } }),
};

/** The services list as `getServices()` serves it: each node's summary, which holds no `properties`. */
function summariesOf(services: Record<string, Record<string, unknown>>): Record<string, Record<string, unknown>> {
	return Object.fromEntries(Object.entries(services).map(([name, definition]) => [name, Object.fromEntries(Object.entries(definition).filter(([key]) => key !== 'properties'))]));
}

/**
 * The engine's node calls: the services list, and one node's full definition. Each single-node
 * request is recorded in `asked`; `failing` names the nodes whose request fails.
 */
function nodeReads(services: Record<string, Record<string, unknown>>, asked: string[] = [], failing: ReadonlySet<string> = new Set()): { getServices: () => Promise<{ services: Record<string, Record<string, unknown>> }>; getService: (name: string) => Promise<Record<string, unknown>> } {
	return {
		getServices: async () => ({ services: summariesOf(services) }),
		getService: async (name: string) => {
			asked.push(name);
			if (failing.has(name) || !Object.hasOwn(services, name)) throw new Error(`no ${name} node`);
			return services[name];
		},
	};
}

/** One active connection of the person's, as `credentials.list` gives it. */
function connection(scope: 'user' | 'team' | 'org', scopeId: string, type: string, problem?: string): Record<string, unknown> {
	return { id: `${scope}-${type}`, scope, scopeId, scopeName: scopeId, type, name: type, origin: '', status: 'active', fields: {}, scopes: [], createdAt: null, updatedAt: null, canEdit: true, ...(problem ? { problem } : {}) };
}

/** The person's home team. */
const HOME_TEAM = { id: 'team-home', name: 'Home' };

/** The client calls a turn reads its model with: the engine's nodes, and the person's own Anthropic and OpenAI connections. */
const MODEL_READS = {
	...nodeReads(SERVICES),
	credentials: { list: async () => [connection('user', 'u1', 'anthropic'), connection('user', 'u1', 'openai')], context: async () => ({ homeTeam: HOME_TEAM }), agents: async () => [] },
};

/** What a node without native tool calling answers a turn question with, before any provider call. */
const TOOLS_UNSUPPORTED = { answers: [{ error: { code: 'tools_unsupported', message: 'this node has no native tool calling' } }] };

/** What a model send hands submit(): the published pipeline's address, the model, and the question. */
interface Submitted {
	name: string;
	params: { model: string };
	data: string;
	mimetype: string;
}

/** Whether a submit carries a turn (native tool calling) rather than a text question. */
const isTurn = (o: Submitted): boolean => 'messages' in JSON.parse(o.data);

/** Session ids of the stored conversations. */
const TEAM_A_SESSION = '11111111-1111-4111-8111-111111111111';
const OLD_SESSION = '22222222-2222-4222-8222-222222222222';
const SAVED_SESSION = '55555555-5555-4555-8555-555555555555';
const MODEL_SESSION = '66666666-6666-4666-8666-666666666666';
const DROPPED_MODEL_SESSION = '88888888-8888-4888-8888-888888888888';
const OPEN_SESSION = '77777777-7777-4777-8777-777777777777';
const CLOSED_SESSION = '99999999-9999-4999-8999-999999999999';

/** Where a conversation is saved. */
const sessionPath = (sessionId: string): string => `.agents/agent.test/${sessionId}.json`;

/**
 * A fake store holding a conversation started in team a, one saved before
 * conversations had a team, and `extra`. Unless the test gives an engine,
 * starting a model pipeline fails.
 *
 * @param engine - The engine calls a run makes.
 * @param extra - More conversations it holds.
 * @returns What was written, by path; a written session is what the next getSession reads.
 */
function store(engine: Record<string, unknown> = {}, extra: AgentSessionFile[] = []): Map<string, unknown> {
	const written = new Map<string, unknown>();
	const session = (sessionId: string, scopeKey?: string): AgentSessionFile => ({ version: 1, sessionId, title: 'Edit', date: 1, contextRefs: [], messages: [], ...(scopeKey !== undefined ? { scopeKey } : {}) });
	const files = new Map([session(TEAM_A_SESSION, 'team-a'), session(OLD_SESSION), ...extra].map((file): [string, string] => [sessionPath(file.sessionId), JSON.stringify(file)]));
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
		fsReadString: async (path: string) => {
			if (!files.has(path)) throw new Error('File not found');
			return files.get(path);
		},
		fsReadJson: async () => {
			throw new Error('File not found');
		},
		fsWriteJson: async (path: string, value: unknown) => {
			written.set(path, value);
			files.set(path, JSON.stringify(value));
		},
		submit: async () => {
			throw new Error('no engine in this test');
		},
		...MODEL_READS,
		...engine,
	};
	AgentSession.configure('agent.test');
	return written;
}

/** An engine whose model has no native tool calling and answers text questions from `replies`, taking each in turn; once they run out, a model call never returns. */
function scripted(replies: string[]): Record<string, unknown> {
	return {
		submit: async (o: Submitted) => {
			if (isTurn(o)) return { token: 'tk_model', ...TOOLS_UNSUPPORTED };
			const next = replies.shift();
			return next === undefined ? new Promise(() => undefined) : { token: 'tk_model', answers: [next] };
		},
	};
}

/** A reply asking for tool calls. */
function planReply(...calls: Array<[tool: string, args: Record<string, unknown>]>): string {
	return JSON.stringify({ thought: 'working', tool_calls: calls.map(([tool, args]) => ({ tool, args })) });
}

/** A reply that finishes with `answer`. */
function doneReply(answer: string): string {
	return JSON.stringify({ thought: 'finishing', done: true, answer });
}

/** A host in a team, with no workspace. */
function hostIn(scopeKey: string): AgentHost {
	return { vfs: undefined as never, scopeKey, scaffoldApp: async () => ({ appId: 'x', folder: 'x-ui' }), packApp: async () => new Uint8Array(), devSession: () => null, leasePreview: async () => ({ ok: false, why: 'no preview in this test' }) };
}

/** A host in team a over a workspace. */
function hostOver(vfs: StagedFileSystem): AgentHost {
	return { ...hostIn('team-a'), vfs };
}

/** A chat turn with no messages sent during it and nobody to answer a card. */
function turn(): ChatTurn {
	return { history: [], signal: new AbortController().signal, takeQueued: () => [], ask: () => ({ answer: Promise.resolve('stopped'), approve: () => undefined }) };
}

/** A server in memory. `log` lists every change it took; a test may edit `files` directly, as a teammate would. */
function memoryBackend(seed: Record<string, string>): IVirtualFileSystem & { files: Map<string, string>; log: string[] } {
	const files = new Map(Object.entries(seed));
	const log: string[] = [];
	return {
		files,
		log,
		list: async () => [...files.keys()].map((name) => ({ name, type: 'file' as const })),
		read: async (path) => {
			if (!files.has(path)) throw new Error(`No such file: ${path}`);
			return files.get(path);
		},
		write: async (path, content) => {
			log.push(`write ${path}`);
			files.set(path, String(content));
		},
		rename: async (from, to) => {
			log.push(`rename ${from} ${to}`);
			files.set(to, files.get(from) ?? '');
			files.delete(from);
		},
		delete: async (path) => {
			log.push(`delete ${path}`);
			files.delete(path);
		},
		mkdir: async () => undefined,
	};
}

/** The real view over a server: Auto writes through, manual stages. */
function workspace(seed: Record<string, string>, mode: 'auto' | 'manual' = 'auto'): { backend: ReturnType<typeof memoryBackend>; vfs: StagedFileSystem } {
	const backend = memoryBackend(seed);
	return { backend, vfs: new StagedFileSystem(new CachedVfs(backend), null, { writeThrough: mode === 'auto' }) };
}

/** What the view serves for a path, or null when nothing. */
function shown(vfs: StagedFileSystem, path: string): Promise<string | null> {
	return vfs.read(path).then(String, () => null);
}

// =============================================================================
// TEAMS AND KEYS
// =============================================================================

test('a conversation from another team is refused, one saved before scopes records its team before the model or a pasted key is reached, and a group is never taken for a scope', async () => {
	const key = `sk-proj-${'h'.repeat(40)}`;
	const written = store();
	setAgentHost(hostIn('team-b'));
	// step: the scope rule refuses first, so the key goes nowhere and nothing is saved
	const other = await AgentSession.getSession(TEAM_A_SESSION);
	await assert.rejects(other.execute(`Use ${key}`, undefined, turn()), /belongs to team a/);
	assert.equal(written.size, 0);
	// step: a turn can end without the idle save (a pasted key, or an unmount at a team switch), so the team is saved first
	const old = await AgentSession.getSession(OLD_SESSION);
	await assert.rejects(old.execute(`Use ${key}`, undefined, turn()), /looks like it contains a key/);
	assert.equal((written.get(sessionPath(OLD_SESSION)) as AgentSessionFile).scopeKey, 'team-b');
	assert.ok(![...written.values()].some((file) => JSON.stringify(file).includes(key)), 'a saved file holds the key');
	// step: the playground lists a new conversation under the group its catalog row carries
	const grouped = AgentSession.newSession('conn-x');
	assert.deepEqual({ group: grouped.meta().group, scopeKey: grouped.scopeKey }, { group: 'conn-x', scopeKey: undefined });
});

test('a key in a stored turn, its card or a run record is redacted when the session saves again', async () => {
	const key = `sk-proj-${'s'.repeat(40)}`;
	const written = store({}, [
		{
			version: 2,
			sessionId: SAVED_SESSION,
			title: 'Old save',
			date: 1,
			contextRefs: [],
			scopeKey: 'team-a',
			messages: [
				{ id: 1, text: 'Check the key.', sender: 'user', timestamp: '09:00' },
				{ id: 2, text: 'Is [redacted] right?', sender: 'bot', timestamp: '09:00' },
			],
			turns: [{ turnId: 't1', messageId: 2, outcome: 'needs_input', reason: 'needs_input', finalText: `Is ${key} right?`, files: [], checks: [], usage: { waves: 1, modelRequests: 1, toolCalls: 1 }, request: { id: 'r1', kind: 'question', question: `Is ${key} right?`, choices: [`Yes, ${key}`] } }],
			runsStarted: [{ token: 'tk_owned_run_token', projectId: 'p1', source: `chat ${key}`, startTime: 1, scopeKey: 'team-a', conversationId: SAVED_SESSION }],
		},
	]);
	setAgentHost(hostIn('team-a'));
	const session = await AgentSession.getSession(SAVED_SESSION);
	await session.save(session.messages);
	const file = written.get(sessionPath(SAVED_SESSION)) as AgentSessionFile;
	assert.ok(!JSON.stringify(file).includes(key), 'the file holds the key');
	assert.equal(file.runsStarted?.[0].token, 'tk_owned_run_token', 'the run token stays readable, so the conversation can still stop its run');
});

// =============================================================================
// UNDO — the latest turn's file changes, put back or refused
// =============================================================================

/** The bot rows that close turns, as the chat shows them with their cards. */
function closingRows(session: AgentSession, chat: TurnController): ChatMessage[] {
	return session.decorate(chat.snapshot().messages).filter((m) => m.card);
}

/**
 * Waits for a condition, a tick at a time, for up to 10 s. A turn hashes files on Node's thread pool,
 * which a tick does not wait for: a count of ticks would be a time limit of a fraction of a second.
 */
async function until(ready: () => boolean): Promise<void> {
	const deadline = performance.now() + 10_000;
	while (!ready() && performance.now() < deadline) await new Promise((resolve) => setImmediate(resolve));
	assert.ok(ready(), 'the condition never came true');
}

test("Undo on the latest turn's card outlives a refused message, puts the file back and is gone after; another team's workspace has no Undo", async () => {
	store(scripted([planReply(['read_file', { path: 'a.txt' }]), planReply(['edit_file', { path: 'a.txt', oldString: 'alpha', newString: 'ALPHA' }]), doneReply('Changed a.txt.')]));
	const { backend, vfs } = workspace({ 'a.txt': 'alpha' });
	setAgentHost(hostOver(vfs));
	const session = AgentSession.newSession();
	// step: the chat the Agent tab drives
	const chat = new TurnController({ initialMessages: session.messages, request: () => async (text, sink, turn) => (await session.execute(text, sink, turn)).results, stopGraceMs: 0 });
	chat.send('Change a.txt.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	assert.equal(backend.files.get('a.txt'), 'ALPHA');
	const [row] = closingRows(session, chat);
	// step: a message refused before its turn starts is no newer turn, so the Undo stays
	chat.send(`Use sk-proj-${'h'.repeat(40)}`);
	await until(() => chat.snapshot().phase === 'idle' && chat.snapshot().messages.some((m) => m.isError));
	assert.ok(closingRows(session, chat)[0].card?.actions, 'the refused message took the Undo');
	const notes: string[] = [];
	const press = { openFile: () => undefined, openSettings: () => undefined, send: () => undefined, note: (text: string) => void notes.push(text) };
	// step: after a team switch the host has another workspace, and the turn's changes are not in it
	setAgentHost(hostOver(workspace({}).vfs));
	assert.equal(closingRows(session, chat)[0].card?.actions, undefined);
	assert.equal(session.cardAction(row.id, { kind: 'action', id: UNDO }, press), false);
	setAgentHost(hostOver(vfs));
	assert.equal(session.cardAction(row.id, { kind: 'action', id: UNDO }, press), true);
	await until(() => notes.length === 1);
	assert.equal(backend.files.get('a.txt'), 'alpha');
	assert.equal(closingRows(session, chat)[0].card?.actions, undefined, 'one level: Undo is gone');
});

test('a running turn belongs to the conversation: a second look-up gets the same session and chat mid-turn, a waiting card can still be answered, and only the chat closing stops the turn', async () => {
	const written = store(scripted([planReply(['delete_file', { path: 'a.txt' }]), doneReply('Deleted a.txt.'), planReply(['delete_file', { path: 'b.txt' }])]));
	const { backend, vfs } = workspace({ 'a.txt': 'alpha', 'b.txt': 'beta' });
	let close = (): void => undefined;
	setAgentHost({ ...hostOver(vfs), onChatClosed: (_id, closed) => ((close = closed), () => undefined) });
	const saved = (): AgentSessionFile | undefined => written.get(sessionPath(OPEN_SESSION)) as AgentSessionFile | undefined;
	const session = await AgentSession.getSession(OPEN_SESSION);
	// step: the conversation's chat, which every tab's useChatMessages runs
	const chat = session.chat;
	assert.ok(chat);
	chat.send('Delete a.txt.');
	await until(() => chat.snapshot().asks.length === 1);
	// step: a tab drawn again mid-turn looks the conversation up and gets the same running chat
	assert.equal(await AgentSession.getSession(OPEN_SESSION), session);
	assert.equal(AgentSession.loaded(OPEN_SESSION), session);
	assert.equal(session.chat, chat);
	assert.equal(chat.snapshot().phase, 'running');
	chat.answerAsk(chat.snapshot().asks[0].id, 'approve');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	assert.equal(backend.files.has('a.txt'), false);
	await until(() => saved()?.messages.at(-1)?.text === 'Deleted a.txt.');
	// step: the host's close: the last tab closed while a card waits and a message is queued
	chat.send('Delete b.txt.');
	await until(() => chat.snapshot().asks.length === 1);
	chat.send('Then c.txt.');
	close();
	assert.equal(AgentSession.loaded(OPEN_SESSION), null);
	// step: a reopen right away reads the file once the closed chat's last saves land
	const reopened = await AgentSession.getSession(OPEN_SESSION);
	assert.notEqual(reopened, session);
	assert.ok(reopened.messages.at(-1)?.text.startsWith('Stopped by you: the Agent tab closed.'), reopened.messages.at(-1)?.text);
	assert.ok(!reopened.messages.some((m) => m.queued), 'a row was saved still queued');
	assert.deepEqual(
		reopened.messages.map((m) => m.text),
		saved()?.messages.map((m) => m.text)
	);
	assert.equal(backend.files.get('b.txt'), 'beta');
});

test('a conversation whose chat closed refuses a late request before a turn starts: nothing is counted, reported or sent to the model', async () => {
	let submits = 0;
	store({
		submit: async () => {
			submits++;
			throw new Error('no engine in this test');
		},
	});
	const events: string[] = [];
	let close = (): void => undefined;
	setAgentHost({ ...hostOver(workspace({}).vfs), onChatClosed: (_id, closed) => ((close = closed), () => undefined), report: (event) => void events.push(event) });
	const session = await AgentSession.getSession(CLOSED_SESSION);
	close();
	await assert.rejects(session.execute('Build it.', undefined, turn()), { message: 'Refused: the Agent tab closed.' });
	assert.deepEqual({ turns: session.turns.length, events, submits }, { turns: 0, events: [], submits: 0 });
});

/** The agent's file tools over a view, as one run has them, and their Undo record. A delete's approval is the loop's; these let it through. */
function agentTools(vfs: StagedFileSystem): { record: UndoRecord; tool: (name: string, args: Record<string, unknown>) => Promise<string> } {
	const files = new FilesystemTools(vfs);
	const tools = files.tools();
	return { record: files.undo, tool: async (name, args) => (await (tools.find((t) => t.name === name) ?? assert.fail(name)).prepare(args)).run() };
}

/** The seed of the turn below. */
const SEED = { 'a.txt': 'alpha', 'd.txt': 'delta', 'r.txt': 'rho' };

/** One turn of each kind of change: a.txt edited, c.txt created, d.txt deleted, r.txt renamed to s.txt. */
async function changeEach(tool: (name: string, args: Record<string, unknown>) => Promise<string>): Promise<void> {
	await tool('read_file', { path: 'a.txt' });
	await tool('edit_file', { path: 'a.txt', oldString: 'alpha', newString: 'ALPHA' });
	await tool('write_file', { path: 'c.txt', content: 'gamma' });
	await tool('delete_file', { path: 'd.txt' });
	await tool('rename', { oldPath: 'r.txt', newPath: 's.txt' });
}

test('auto: Undo puts back a modified, a created, a deleted and a renamed file on the server', async () => {
	const { backend, vfs } = workspace(SEED);
	const { record, tool } = agentTools(vfs);
	await changeEach(tool);
	assert.deepEqual(Object.fromEntries(backend.files), { 'a.txt': 'ALPHA', 'c.txt': 'gamma', 's.txt': 'rho' });
	assert.equal((await record.undo()).kind, 'undone');
	assert.deepEqual(Object.fromEntries(backend.files), SEED);
	assert.deepEqual({ a: await shown(vfs, 'a.txt'), c: await shown(vfs, 'c.txt'), s: await shown(vfs, 's.txt') }, { a: 'alpha', c: null, s: null }, 'the view serves what the server holds');
});

test('manual: Undo drops what the turn staged, writes nothing to the server, and leaves nothing pending', async () => {
	const { backend, vfs } = workspace(SEED, 'manual');
	const { record, tool } = agentTools(vfs);
	await changeEach(tool);
	assert.ok(vfs.hasPendingChanges(), 'the turn staged its changes');
	assert.equal((await record.undo()).kind, 'undone');
	assert.deepEqual({ pending: vfs.hasPendingChanges(), log: backend.log }, { pending: false, log: [] });
	assert.deepEqual({ a: await shown(vfs, 'a.txt'), c: await shown(vfs, 'c.txt'), d: await shown(vfs, 'd.txt'), r: await shown(vfs, 'r.txt'), s: await shown(vfs, 's.txt') }, { a: 'alpha', c: null, d: 'delta', r: 'rho', s: null });
});

test('an editor with unsaved changes on any path refuses the whole Undo, and names it', async () => {
	const { backend, vfs } = workspace(SEED);
	const { record, tool } = agentTools(vfs);
	await changeEach(tool);
	vfs.registerOverlay('a.txt', { getContent: () => 'ALPHA, and typing', isDirty: () => true });
	const outcome = await record.undo();
	assert.deepEqual({ kind: outcome.kind, named: outcome.text.includes('a.txt') }, { kind: 'refused', named: true });
	assert.deepEqual(Object.fromEntries(backend.files), { 'a.txt': 'ALPHA', 'c.txt': 'gamma', 's.txt': 'rho' }, 'no other path was put back either');
});

test("auto: a teammate's server edit to a file the agent created refuses the Undo: the check reads the server afresh", async () => {
	const { backend, vfs } = workspace({});
	const { record, tool } = agentTools(vfs);
	await tool('write_file', { path: 'c.txt', content: 'gamma' });
	// step: another browser writes the server copy, which this page has not seen
	backend.files.set('c.txt', 'gamma, and a teammate');
	assert.equal((await record.undo()).kind, 'refused');
	assert.equal(backend.files.get('c.txt'), 'gamma, and a teammate', "the teammate's file is not deleted");
});

// =============================================================================
// THE MODEL'S CONNECTION — none chosen, a refused key, and one published pipeline per provider
// =============================================================================

/**
 * An engine as connections behave on it: the caller's control of a published pipeline holds the key
 * its connection had when it started, and a submit naming the pipeline is answered by that control
 * while it runs. A key that is not 'good' is refused. Its models have no native tool calling, which
 * the node decides before the key is used.
 */
function connectedEngine(key: { now: string }, replies: string[], refusal = "**LLM error** — AuthenticationError: Error code: 401 - {'error': {'message': 'invalid x-api-key'}}"): Record<string, unknown> & { started: Submitted[]; terminated: string[] } {
	const controls = new Map<string, string>();
	const started: Submitted[] = [];
	const terminated: string[] = [];
	return {
		started,
		terminated,
		submit: async (o: Submitted) => {
			const token = `tk_${o.name}`;
			if (!controls.has(token)) {
				controls.set(token, key.now);
				started.push(o);
			}
			if (isTurn(o)) return { token, ...TOOLS_UNSUPPORTED };
			return { token, answers: [controls.get(token) === 'good' ? replies.shift() : refusal] };
		},
		terminate: async (token: string) => {
			if (!controls.has(token)) throw new Error('Access denied: not your control, or it no longer exists');
			controls.delete(token);
			terminated.push(token);
		},
	};
}

/** The key the server keeps the choices for a provider's published pipeline under, and the address a send names. */
const agentKey = (provider: string): string => `rocketride.rocket-agent-${provider}`;
const addressOf = (provider: string): string => `${agentKey(provider)}.webhook_1`;

/** What submit() throws when the run's node has no connection to use. */
const authRequired = (pipelineKey?: string): PipeException => new PipeException({ message: 'llm_1 has no connection to use', code: 'TASK_AUTH_REQUIRED', ...(pipelineKey ? { pipelineKey } : {}) });

test("with no connection the turn ends on the connection card: Choose connections opens the agent's page, and Continue sends the reply", async () => {
	let submits = 0;
	store({
		submit: async () => {
			submits++;
			throw authRequired(agentKey('anthropic'));
		},
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const chat = new TurnController({ initialMessages: session.messages, request: () => async (text, sink, turn) => (await session.execute(text, sink, turn)).results, stopGraceMs: 0 });
	chat.send('Build it.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	assert.equal(submits, 1, 'a refused start is not tried again');
	assert.equal(row.text, 'The agent has no Anthropic connection to use. Choose one in Agent Connections, then press Continue.');
	assert.deepEqual(
		row.card?.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_CONNECTIONS, 'Choose connections'],
			[CONTINUE, 'Continue'],
		]
	);
	assert.equal(session.turns[0].outcome, 'needs_input');
	const opened: string[] = [];
	const sent: string[] = [];
	const press = { openFile: () => undefined, openSettings: (section: string) => void opened.push(section), send: (text: string) => void sent.push(text) };
	assert.equal(session.cardAction(row.id, { kind: 'action', id: OPEN_CONNECTIONS }, press), true);
	assert.deepEqual(opened, [agentConnectionsSection(agentKey('anthropic'))]);
	assert.equal(session.cardAction(row.id, { kind: 'action', id: CONTINUE }, press), true);
	assert.deepEqual(sent, [CONTINUE_TEXT]);
});

test("ask_user kind connection ends the turn on the connection card naming the node, and an agent Agent Connections doesn't list opens the landing", async () => {
	const question = 'llm_openai_1 has no OpenAI connection it may use. Choose one, then press Continue.';
	store(scripted([planReply(['ask_user', { question, kind: 'connection', node: 'llm_openai_1', agent: 'dev:not-listed' }])]));
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: asked } = await session.execute('Build the support bot.', undefined, turn());
	assert.deepEqual(
		{ outcome: asked.outcome, kind: asked.request?.kind, node: asked.request?.node, section: asked.request?.section },
		{ outcome: 'needs_input', kind: 'connection', node: 'llm_openai_1', section: CONNECTIONS_LANDING_SECTION }
	);
	assert.ok(asked.finalText.startsWith(question), 'the question is the answer the row shows');
	const card = turnCard(asked);
	assert.deepEqual(card.lines, ['llm_openai_1 needs a connection']);
	assert.deepEqual(
		card.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_CONNECTIONS, 'Choose connections'],
			[CONTINUE, 'Continue'],
		]
	);
});

test("a saved turn whose request is of a kind no longer asked (ask_user's old variable) still shows Continue, with where credentials live now, disabled once answered", () => {
	const saved = { kind: 'variable', id: 'v1', question: 'Set ROCKETRIDE_OPENAI_KEY in Variables, then press Continue.', variable: 'ROCKETRIDE_OPENAI_KEY' } as unknown as NonNullable<TurnResult['request']>;
	const base = { outcome: 'needs_input', files: [], checks: [], finalText: saved.question, request: saved } as unknown as TurnResult;
	const card = turnCard(base);
	assert.deepEqual(card.lines, ['Credentials now live in Agent Connections: choose one there for the agent or the node that needs it, then press Continue.']);
	assert.deepEqual(
		card.actions?.map((action) => [action.id, action.label, action.disabled ?? false]),
		[[CONTINUE, 'Continue', false]]
	);
	const answered = turnCard({ ...base, request: { ...saved, answeredBy: 'user' } } as TurnResult);
	assert.deepEqual(
		answered.actions?.map((action) => action.disabled ?? false),
		[true]
	);
});

test("a server refusal with a code, such as out of credit, is sent once, keeps nothing on the meter, and the turn shows the server's own words", async () => {
	const refusal = 'Out of credits: add capacity on the Billing page (rocketride.rocket-agent-anthropic)';
	let submits = 0;
	store({
		submit: async () => {
			submits++;
			throw new PipeException({ message: refusal, code: 'OUT_OF_CREDITS' });
		},
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const failed = await session.execute('Build it.', undefined, turn()).catch((error: unknown) => error);
	assert.ok(failed instanceof TurnError);
	assert.equal(submits, 1, 'a coded refusal is not tried again');
	assert.deepEqual({ shown: failed.message, requests: failed.turn.usage.modelRequests, uncounted: failed.turn.usage.uncounted }, { shown: refusal, requests: 0, uncounted: undefined });
});

test('a refusal a new control repeats ends on the refused card, and after the fix Continue ends that control and starts another, which answers', async () => {
	const key = { now: 'wrong' };
	const engine = connectedEngine(key, [doneReply('Answered.')]);
	store(engine);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual(engine.terminated, [`tk_${addressOf('anthropic')}`], 'the refusal was tried once more, on a new control that read its connection again');
	assert.deepEqual({ outcome: refused.outcome, kind: refused.request?.kind, section: refused.request?.section }, { outcome: 'needs_input', kind: 'connection', section: agentConnectionsSection(agentKey('anthropic')) });
	assert.match(refused.finalText, /^Anthropic refused the key in the agent's connection\. Fix it in Agent Connections, then press Continue\.$/);
	// step: the running control still holds the wrong key, so the fix only shows once the fresh try ends it and starts another
	key.now = 'good';
	const { turn: fixed } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.equal(engine.terminated.length, 2);
	assert.equal(engine.started.length, 3, 'each fresh try started a control of the published pipeline, which read the connection as it was then');
	assert.deepEqual({ outcome: fixed.outcome, finalText: fixed.finalText }, { outcome: 'done', finalText: 'Answered.' });
});

test("a key refused in a node's own words (GMI Cloud, Kimi, GLM, MiniMax, Baidu Qianfan) ends on the refused card, which keeps no model", async () => {
	const refusal = '**LLM error** — ValueError: GMI Cloud: GMI Cloud refused the key: check the connection chosen for this node in Agent Connections';
	store(connectedEngine({ now: 'wrong' }, [], refusal));
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual({ outcome: refused.outcome, kind: refused.request?.kind, node: refused.request?.node }, { outcome: 'needs_input', kind: 'connection', node: undefined });
	assert.match(refused.finalText, /^Anthropic refused the key in the agent's connection\. Fix it in Agent Connections, then press Continue\.$/);
	assert.equal(session.model, undefined, 'the next turn takes whichever provider gets connected');
});

test("every model of a provider is sent to the one pipeline RocketRide publishes for it, by name, with the model per call and nothing else, and a refusal naming no agent points at that pipeline's connections", async () => {
	const question = { role: '', instructions: [], history: [], goals: [], context: [], question: 'Hi.', expectJson: false, cachePrefix: false };
	for (const { id: provider, title, models } of providersOf(summariesOf(SERVICES) as never, SERVICES as never)) {
		const picked = models.kind === 'listed' ? models.offers.slice(0, 2).map(({ model }) => model) : ['my-llama', 'my-qwen'];
		const sent: Submitted[] = [];
		const client = { ...MODEL_READS, submit: async (o: Submitted) => (sent.push(o), { token: 'tk', answers: ['Hello.'] }) };
		for (const model of picked) await openChatModel({ provider, model }, () => client as never).send({ kind: 'text', spec: question });
		const [first] = sent;
		assert.deepEqual(
			sent.map((o) => [o.name, o.params]),
			picked.map((model) => [addressOf(provider), { model }]),
			'a typed name runs on the same pipeline as a listed one'
		);
		assert.deepEqual(Object.keys(first).sort(), ['data', 'mimetype', 'name', 'params'], 'no pipeline body, key or ttl goes with a send');
		assert.deepEqual({ mimetype: first.mimetype, questions: JSON.parse(first.data).questions }, { mimetype: 'application/rocketride-question', questions: [{ text: 'Hi.' }] });
		const failure = await openChatModel({ provider, model: picked[0] }, () => ({ ...MODEL_READS, submit: async () => Promise.reject(authRequired()) }) as never)
			.send({ kind: 'text', spec: question })
			.catch((error: unknown) => error);
		assert.ok(failure instanceof ModelFailure);
		assert.deepEqual({ retryable: failure.retryable, billed: failure.billed, key: failure.key }, { retryable: false, billed: false, key: { state: 'missing', provider: title, section: agentConnectionsSection(agentKey(provider)) } });
	}
});

test("a provider is a chat node that takes a connection, and offers the models its node lists, in its order and with its titles, but the custom branch and those it marks deprecated, starting on its node's default: vision nodes, nodes with the key in their config and other answering nodes are not providers", () => {
	const services = {
		...SERVICES,
		// its default is retired: it starts on the first model it still offers
		'rocketride.llm_kimi': node({ title: 'Kimi', credentials: 'kimi', default: 'kimi-k2', models: { 'kimi-k2': 'Kimi K2 (deprecated)', 'kimi-k2.6': 'Kimi K2.6', custom: 'Custom model' } }),
		// every model it lists is retired: it offers nothing, so it is no provider
		'rocketride.llm_minimax': node({ title: 'MiniMax', credentials: 'minimax', default: 'MiniMax-M1', models: { 'MiniMax-M1': 'MiniMax M1 (deprecated)', custom: 'Custom model' } }),
	};
	const providers = providersOf(summariesOf(services) as never, services as never);
	assert.deepEqual(
		providers.map(({ id, title, credentialType }) => [id, title, credentialType]),
		[
			['anthropic', 'Anthropic', 'anthropic'],
			['kimi', 'Kimi', 'kimi'],
			['openai', 'OpenAI', 'openai'],
			['openai_api', 'OpenAI-Compatible API', 'openai_compatible'],
		]
	);
	assert.deepEqual(
		providers[0].models,
		{
			kind: 'listed',
			offers: [
				{ model: 'claude-sonnet-5-5', title: 'Claude Sonnet 5.5' },
				{ model: 'claude-opus-5', title: 'Claude Opus 5' },
				{ model: 'claude-fable-5-1', title: 'Anthropic: Claude Fable 5.1' },
			],
			default: 'claude-sonnet-5-5',
		},
		"the node's order, titles and default, without its deprecated models and its custom branch"
	);
	assert.deepEqual(providers[1].models, { kind: 'listed', offers: [{ model: 'kimi-k2.6', title: 'Kimi K2.6' }], default: 'kimi-k2.6' }, 'a retired default is not offered, so the provider starts on its first model');
	assert.deepEqual(providers[3].models, { kind: 'typed' }, 'a free-text model field takes the name the user types');
});

test('a model that refuses tools is asked in text, and its next turn skips the native try', async () => {
	const asked: string[] = [];
	const engine = scripted([doneReply('First.'), doneReply('Second.')]);
	const answer = engine.submit as (o: Submitted) => Promise<unknown>;
	store({ ...engine, submit: async (o: Submitted) => (asked.push(isTurn(o) ? 'turn' : 'text'), answer(o)) });
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	// step: a refusal holds for the page, so this test asks a model no other test does
	session.setModel({ provider: 'anthropic', model: 'claude-fable-5-1' });
	const { turn: first } = await session.execute('Build it.', undefined, turn());
	const { turn: second } = await session.execute('And again.', undefined, turn());
	assert.deepEqual([first.finalText, second.finalText], ['First.', 'Second.']);
	assert.deepEqual(asked, ['turn', 'text', 'text'], 'one turn question, refused, then only text, in the next turn too');
	assert.deepEqual({ tokens: first.usage.tokens, uncounted: first.usage.uncounted }, { tokens: undefined, uncounted: 1 }, 'a reply with no counts shows no tokens and is counted as uncounted');
	assert.match(usageMeta(first), /1 request not counted/);
});

test("the picker has a tab per provider with a usable connection at the person's own, home-team or org level, reads each one's choice under its published pipeline, and counts only the home team's choice", async () => {
	const agent = (provider: string, choices: Record<string, unknown>) => ({ key: agentKey(provider), name: `Agent: ${provider}`, nodes: [{ nodeId: `llm_${provider}_1`, title: 'LLM', type: provider, scopes: [], choices: { teams: {}, ...choices } }] });
	const services = {
		...SERVICES,
		'rocketride.llm_gemini': node({ title: 'Gemini', credentials: 'gemini', default: 'models/gemini-3.1-pro-preview', models: { 'models/gemini-3.1-pro-preview': 'Gemini 3.1 Pro Preview' } }),
		'rocketride.llm_mistral': node({ title: 'Mistral AI', credentials: 'mistral', default: 'mistral-large-2512', models: { 'mistral-large-2512': 'Mistral Large' } }),
		'rocketride.llm_xai': node({ title: 'xAI', credentials: 'xai', default: 'grok-3', models: { 'grok-3': 'Grok 3' } }),
	};
	let connections = [
		connection('user', 'u1', 'anthropic'),
		connection('team', HOME_TEAM.id, 'gemini'),
		connection('org', 'org-1', 'mistral'),
		// another team's connection: the person's runs never read it
		connection('team', 'team-other', 'openai'),
		connection('user', 'u1', 'xai', 'saved with an address of its own'),
	];
	const asked: string[] = [];
	const client = {
		...nodeReads(services, asked),
		credentials: {
			list: async () => connections,
			context: async () => ({ homeTeam: HOME_TEAM }),
			agents: async () => [agent('anthropic', { teams: { 'team-other': 'c9' } }), agent('gemini', { teams: { [HOME_TEAM.id]: 'c2' } }), { ...agent('mistral', { user: 'c3' }), key: 'dev:rocket-agent-mistral' }],
		},
	};
	const offers = await readModelOffers(() => client as never);
	assert.deepEqual(
		offers?.map(({ id, connection: chosen, section }) => [id, chosen, section]),
		[
			['anthropic', 'missing', agentConnectionsSection(agentKey('anthropic'))],
			['gemini', 'chosen', agentConnectionsSection(agentKey('gemini'))],
			// a choice kept under the browser-built pipeline's old key is not this pipeline's, and its org has not run it yet
			['mistral', 'unknown', agentConnectionsSection(agentKey('mistral'))],
		]
	);
	await readModelOffers(() => client as never);
	assert.deepEqual(asked, ['rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api', 'rocketride.llm_gemini', 'rocketride.llm_mistral', 'rocketride.llm_xai'], "only the providers' nodes are read singly, once per page");
	connections = [];
	assert.deepEqual(await readModelOffers(() => client as never), [], 'no usable connection, no tab');
	const offline = {
		...client,
		credentials: {
			...client.credentials,
			list: async () => {
				throw new Error('offline');
			},
		},
	};
	assert.equal(await readModelOffers(() => offline as never), null);
});

test('a provider whose node cannot be read is left out of that read alone, and the next read asks for it again; a failed services list is read again too', async (t) => {
	const logged: string[] = [];
	t.mock.method(console, 'log', (message: string) => void logged.push(message));
	const asked: string[] = [];
	const failing = new Set(['rocketride.llm_openai']);
	let listFails = true;
	const reads = nodeReads(SERVICES, asked, failing);
	const client = {
		...MODEL_READS,
		getServices: async () => {
			if (listFails) throw new Error('services unavailable');
			return reads.getServices();
		},
		getService: reads.getService,
	};
	assert.equal(await readModelOffers(() => client as never), null, 'no services list, no picker');
	assert.deepEqual(asked, [], 'no node is read without the list');
	listFails = false;
	const partial = await readModelOffers(() => client as never);
	assert.deepEqual(partial?.map(({ id }) => id), ['anthropic'], "OpenAI's node could not be read, so only it is missing");
	assert.ok(logged.includes('[agent] could not read the rocketride.llm_openai node: no rocketride.llm_openai node'), 'the failed node is logged');
	failing.clear();
	const whole = await readModelOffers(() => client as never);
	assert.deepEqual(whole?.map(({ id }) => id), ['anthropic', 'openai']);
	assert.deepEqual(asked, ['rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api', 'rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api'], 'the incomplete read was not kept');
	await readModelOffers(() => client as never);
	assert.equal(asked.length, 6, 'the complete read is kept');
});

test('a send to a provider whose node could not be read fails as retryable, and one the engine lacks does not', async (t) => {
	t.mock.method(console, 'log', () => undefined);
	const question = { role: '', instructions: [], history: [], goals: [], context: [], question: 'Hi.', expectJson: false, cachePrefix: false };
	const reads = nodeReads(SERVICES, [], new Set(['rocketride.llm_openai']));
	const client = { ...MODEL_READS, getServices: reads.getServices, getService: reads.getService };
	const failureOf = async (provider: string) =>
		openChatModel({ provider, model: 'any' } as never, () => client as never)
			.send({ kind: 'text', spec: question })
			.catch((error: unknown) => error);

	const unread = await failureOf('openai');
	assert.ok(unread instanceof ModelFailure);
	assert.deepEqual({ message: unread.message, retryable: unread.retryable }, { message: "The agent could not read the engine's openai models.", retryable: true });

	// A read that left nothing out: a provider it does not hold is one the engine lacks
	const whole = nodeReads(SERVICES);
	const absent = await openChatModel({ provider: 'nosuch', model: 'any' } as never, () => ({ ...MODEL_READS, getServices: whole.getServices, getService: whole.getService }) as never)
		.send({ kind: 'text', spec: question })
		.catch((error: unknown) => error);
	assert.ok(absent instanceof ModelFailure);
	assert.equal(absent.retryable, false);
});

test("a turn keeps the conversation's model when its provider's node could not be read, and moves to the last pick when a whole read lacks the provider", async (t) => {
	t.mock.method(console, 'log', () => undefined);
	const own = { provider: 'openai', model: 'gpt-5.4' } as const;
	const last = { provider: 'anthropic', model: 'claude-opus-5' } as const;

	const failing = nodeReads(SERVICES, [], new Set(['rocketride.llm_openai']));
	const unread = { ...MODEL_READS, getServices: failing.getServices, getService: failing.getService };
	assert.deepEqual((await turnModel(() => unread as never, [own, last])).choice, own, 'not moved to the last pick over a failed read');

	// A whole read without the provider: the engine has none, so the turn asks the last pick
	const { 'rocketride.llm_openai': _dropped, ...withoutOpenAi } = SERVICES;
	const whole = nodeReads(withoutOpenAi);
	const lacking = { ...MODEL_READS, getServices: whole.getServices, getService: whole.getService };
	assert.deepEqual((await turnModel(() => lacking as never, [own, last])).choice, last);

	// Another provider's node failing says nothing about this one: the engine still has no OpenAI
	const other = nodeReads(withoutOpenAi, [], new Set(['rocketride.llm_openai_api']));
	const otherUnread = { ...MODEL_READS, getServices: other.getServices, getService: other.getService };
	assert.deepEqual((await turnModel(() => otherUnread as never, [own, last])).choice, last, 'an unrelated failed read does not hold the turn on a provider the engine lacks');
});

// =============================================================================
// THE CONVERSATION'S MODEL
// =============================================================================

test("a conversation keeps its model: a turn asks it, it is saved with it, and another conversation's pick does not move it; a turn of one whose model is gone asks the last pick", async () => {
	const openai = { provider: 'openai', model: 'gpt-5.4' } as const;
	const opus = { provider: 'anthropic', model: 'claude-opus-5' } as const;
	const gone = { provider: 'openai', model: 'gpt-6-1-sol' } as const;
	const engine = connectedEngine({ now: 'good' }, [doneReply('Answered.'), doneReply('Answered again.')]);
	const written = store(engine, [
		{ version: 2, sessionId: MODEL_SESSION, title: 'Old save', date: 1, contextRefs: [], messages: [], scopeKey: 'team-a', model: openai },
		{ version: 2, sessionId: DROPPED_MODEL_SESSION, title: 'Older save', date: 1, contextRefs: [], messages: [], scopeKey: 'team-a', model: gone },
	]);
	let last: ModelChoice | undefined;
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const dropped = await AgentSession.getSession(DROPPED_MODEL_SESSION);
	const stored = await AgentSession.getSession(MODEL_SESSION);
	// step: a pick in one conversation is what the next new one starts from, and nothing else
	AgentSession.newSession().setModel(opus);
	assert.deepEqual(stored.model, openai);
	assert.deepEqual(AgentSession.newSession().model, opus);
	assert.equal(written.size, 0, 'a conversation with no file gets none from a pick');
	const { turn: ended } = await stored.execute('Build it.', undefined, turn());
	const { turn: fellBack } = await dropped.execute('Build it.', undefined, turn());
	assert.deepEqual(
		engine.started.map((sent) => [sent.name, sent.params.model]),
		[
			[addressOf('openai'), 'gpt-5.4'],
			[addressOf('anthropic'), 'claude-opus-5'],
		]
	);
	assert.deepEqual({ asked: ended.model, fellBack: fellBack.model, kept: dropped.model }, { asked: 'gpt-5.4', fellBack: 'claude-opus-5', kept: gone }, 'the fallback is for the turn; the conversation keeps its own');
	await stored.save(stored.messages);
	assert.deepEqual((written.get(sessionPath(MODEL_SESSION)) as AgentSessionFile).model, openai);
	// step: a stored conversation saves its own pick at once
	stored.setModel(opus);
	await until(() => (written.get(sessionPath(MODEL_SESSION)) as AgentSessionFile).model?.model === opus.model);
});

test("the model a turn asks: the conversation's own while offered, then the last pick, then Anthropic's node default while Anthropic shows, then the first provider at its node's default", () => {
	const [anthropic, openai, typed] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	const own = { provider: 'openai', model: 'gpt-6-sol' };
	const last = { provider: 'anthropic', model: 'claude-opus-5' };
	const anthropicStart = { provider: 'anthropic', model: 'claude-sonnet-5-5' };
	assert.deepEqual(modelAmong([anthropic, openai], [own, last]), own);
	assert.deepEqual(modelAmong([anthropic], [own, last]), last, 'its provider is out of reach');
	assert.deepEqual(modelAmong([anthropic, openai], [{ provider: 'openai', model: 'gpt-6-1-sol' }, undefined]), anthropicStart, 'its model is gone, and nothing was picked');
	assert.deepEqual(modelAmong([anthropic, openai], [{ provider: 'anthropic', model: 'claude-sonnet-4-6' }, undefined]), anthropicStart, 'its model is one its node marks deprecated, so it is not taken');
	assert.deepEqual(modelAmong([openai, anthropic], [undefined, undefined]), anthropicStart, 'nothing picked: Anthropic first, whatever the order');
	assert.deepEqual(modelAmong([openai], [last, last]), { provider: 'openai', model: 'gpt-5.2' }, "no Anthropic: OpenAI's node default");
	assert.deepEqual(modelAmong([typed, openai], [{ provider: 'openai_api', model: 'my-llama' }, undefined]), { provider: 'openai_api', model: 'my-llama' }, 'a typed name is taken as typed');
	assert.equal(modelAmong([typed], [last, undefined]), undefined, 'a provider that takes typed names has no default');
	assert.equal(modelAmong([], [own, last]), undefined);
});

test("the start screen's model is the one the turn asks, by the turn's rule: a last pick whose provider is reachable but not ready is that provider's, not a ready one's default", () => {
	const [anthropic, openai, typed] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	let last: ModelChoice | undefined = { provider: 'openai', model: 'gpt-5.4' };
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const session = AgentSession.newSession();
	// step: OpenAI is reachable (an org connection) but no level chose it; Anthropic is chosen
	assert.deepEqual(session.readyModel([anthropic], [anthropic, openai]), { provider: 'openai', model: 'gpt-5.4' }, 'the turn asks OpenAI, so the start screen is not ready');
	assert.deepEqual(session.readyModel([anthropic]), { provider: 'anthropic', model: 'claude-sonnet-5-5' }, 'with only the ready ones given, as before');
	last = undefined;
	const fresh = AgentSession.newSession();
	assert.deepEqual(fresh.readyModel([openai], [anthropic, openai]), { provider: 'openai', model: 'gpt-5.2' }, 'nothing picked: a ready provider first');
	assert.equal(fresh.readyModel([typed], [typed]), undefined, 'a typed provider with no name picked is not taken');
});

test("a new conversation with nothing picked starts on Anthropic's node default and keeps it; with no model to give it and none readable, its turn fails saying so and sends nothing", async () => {
	const engine = connectedEngine({ now: 'good' }, [doneReply('Answered.')]);
	const written = store(engine);
	let last: ModelChoice | undefined;
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const session = AgentSession.newSession();
	assert.equal(session.model, undefined, 'no model before the models are read');
	const { turn: ended } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual({ asked: ended.model, kept: session.model }, { asked: 'claude-sonnet-5-5', kept: { provider: 'anthropic', model: 'claude-sonnet-5-5' } });
	// step: another conversation's pick does not move this one, which kept the model its first turn asked
	AgentSession.newSession().setModel({ provider: 'openai', model: 'gpt-5.4' });
	assert.deepEqual(session.model, { provider: 'anthropic', model: 'claude-sonnet-5-5' });
	await session.save(session.messages);
	assert.deepEqual((written.get(sessionPath(session.sessionId)) as AgentSessionFile).model, { provider: 'anthropic', model: 'claude-sonnet-5-5' });

	// step: no client, so no model can be read, and the conversation has none of its own and no last pick
	last = undefined;
	const sends = engine.started.length;
	const unread = AgentSession.newSession();
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = undefined;
	const failed = await unread.execute('Build it.', undefined, turn()).catch((error: unknown) => error);
	assert.ok(failed instanceof Error);
	assert.equal(failed.message, NO_MODEL_MESSAGE);
	assert.equal(engine.started.length, sends, 'nothing was sent');
});

// =============================================================================
// WHAT A TURN REPORTS
// =============================================================================

test('a turn reports its end, each model request and each tool call, with real token counts and no user content', async () => {
	const events: Array<[string, Record<string, unknown>]> = [];
	const engine = scripted([planReply(['read_file', { path: 'secret-plan.txt' }]), doneReply('Read it.')]);
	const answer = engine.submit as (o: Submitted) => Promise<object>;
	// step: each text answer carries the response node's `tokens` key
	store({ ...engine, submit: async (o: Submitted) => (isTurn(o) ? answer(o) : { ...(await answer(o)), tokens: { input: 1000, output: 100, cache_read: 0, cache_creation: 0 } }) });
	setAgentHost({ ...hostOver(workspace({ 'secret-plan.txt': 'launch codes' }).vfs), report: (event, props) => void events.push([event, props]) });
	const session = AgentSession.newSession();
	const { turn: ended } = await session.execute('Read secret-plan.txt for me.', undefined, turn());
	assert.deepEqual(
		events.map(([event, props]) => `${event}:${String(props.outcome)}`),
		['agent_model:request:unsupported', 'agent_model:request:answered', 'agent_tool:call:ok', 'agent_model:request:answered', 'agent_turn:end:done']
	);
	const end = events[events.length - 1][1];
	const requests = events.filter(([event]) => event === 'agent_model:request').reduce((sum, [, props]) => sum + (typeof props.input_tokens === 'number' ? props.input_tokens + Number(props.output_tokens) : 0), 0);
	assert.deepEqual({ requests, end: Number(end.input_tokens) + Number(end.output_tokens), uncounted: end.uncounted }, { requests: 2200, end: 2200, uncounted: 0 }, 'the turn end and the requests read one meter');
	assert.equal(usageMeta(ended), 'claude-sonnet-5-5 · 2,200 tokens', 'the card shows the tokens, with no price');
	assert.ok(
		events.every(([, props]) => props.turn_id === ended.turnId && props.conversation_id === session.sessionId && props.model === 'claude-sonnet-5-5'),
		'every event carries the turn, the conversation and the model'
	);
	assert.doesNotMatch(JSON.stringify(events), /secret-plan|launch codes|Read it|for me/, 'no path, content, reply or request reaches an event');
	// step: a listed id may hold a slash; a typed name is the user's own text
	const named: unknown[] = [];
	const report: AgentReport = (_event, props) => void named.push(props.model);
	const call = { tool: ownName('read_file', () => true), outcome: 'ok', ms: 1, wave: 0 } as const;
	turnReport(report, { turnId: ended.turnId, conversationId: session.sessionId, model: 'models/gemini-3.1-pro-preview', modelListed: true })('agent_tool:call', call);
	turnReport(report, { turnId: ended.turnId, conversationId: session.sessionId, model: 'acme-private-llama', modelListed: false })('agent_tool:call', call);
	assert.deepEqual(named, ['models/gemini-3.1-pro-preview', 'other']);
});

// =============================================================================
// THE FIRST RUN: NO MODEL CONNECTED YET
// =============================================================================

test('with no connection to any provider, the turn asks for one on a Needs you card that opens the Connections page, sends nothing, and keeps no model', async () => {
	let submits = 0;
	store({
		submit: async () => {
			submits++;
			throw new Error('no model in this test');
		},
		credentials: { list: async () => [], context: async () => ({ homeTeam: HOME_TEAM }), agents: async () => [] },
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { results, turn: asked } = await session.execute('Build it.', undefined, turn());
	assert.equal(submits, 0, 'no model was asked');
	assert.deepEqual(
		results.map((r) => r.text),
		['Add a connection to a model provider in Agent Connections, then press Continue.']
	);
	assert.equal(NO_PROVIDER_QUESTION, results[0].text);
	assert.deepEqual(
		{ outcome: asked.outcome, reason: asked.reason, kind: asked.request?.kind, section: asked.request?.section, finalText: asked.finalText },
		{ outcome: 'needs_input', reason: 'needs_input', kind: 'connection', section: CONNECTIONS_LANDING_SECTION, finalText: NO_PROVIDER_QUESTION }
	);
	const card = turnCard(asked);
	assert.equal(card.title, 'Needs you');
	assert.deepEqual(
		card.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_CONNECTIONS, 'Choose connections'],
			[CONTINUE, 'Continue'],
		]
	);
	assert.equal(session.model, undefined, 'no model is kept from a turn that asked for a connection');
	assert.equal(session.hasOpenRequest, true, 'the card waits on the user');

	// step: Continue with still nothing connected answers the first request and asks again
	const { turn: again } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.equal(again.request?.kind, 'connection');
	assert.notEqual(again.request?.id, asked.request?.id);
	assert.equal(asked.request?.answeredBy, again.turnId, 'Continue answered the first request');
	assert.equal(session.hasOpenRequest, true, 'the new request is open');
});

test('the old error stays only for models that could not be read: with no client the turn still fails saying so', async () => {
	store();
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = undefined;
	const failed = await session.execute('Build it.', undefined, turn()).catch((error: unknown) => error);
	assert.ok(failed instanceof Error);
	assert.equal(failed.message, NO_MODEL_MESSAGE);
});

test('a turn that ends on a connection card keeps no model, so Continue asks the provider connected since, while a model the user picked still comes first', async () => {
	let agents: unknown[] = [];
	const asked: string[] = [];
	store({
		submit: async (o: Submitted) => {
			asked.push(o.name);
			if (o.name === addressOf('anthropic')) throw authRequired(agentKey('anthropic'));
			if (isTurn(o)) return { token: `tk_${o.name}`, ...TOOLS_UNSUPPORTED };
			return { token: `tk_${o.name}`, answers: [doneReply('Answered.')] };
		},
		credentials: { list: async () => [connection('user', 'u1', 'anthropic'), connection('user', 'u1', 'openai')], context: async () => ({ homeTeam: HOME_TEAM }), agents: async () => agents },
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	// step: two providers reachable, neither chosen: the default provider is asked, and refused
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual({ outcome: refused.outcome, kind: refused.request?.kind }, { outcome: 'needs_input', kind: 'connection' });
	assert.equal(session.model, undefined, 'the refused provider is not locked in');
	assert.equal(session.hasOpenRequest, true);

	// step: the user chooses their OpenAI connection for its agent, then presses Continue
	agents = [{ key: agentKey('openai'), name: 'OpenAI', nodes: [{ nodeId: 'llm_openai_1', title: 'OpenAI', type: 'openai', scopes: [], choices: { user: 'user-openai', teams: {} } }] }];
	const { turn: answered } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.deepEqual({ outcome: answered.outcome, model: answered.model }, { outcome: 'done', model: 'gpt-5.2' });
	assert.equal(asked[asked.length - 1], addressOf('openai'));
	assert.deepEqual(session.model, { provider: 'openai', model: 'gpt-5.2' }, 'the model that answered is kept');
	assert.equal(session.hasOpenRequest, false, 'Continue answered the card');

	// step: a conversation whose user picked Anthropic asks Anthropic, chosen connection or not
	const picked = AgentSession.newSession();
	picked.setModel({ provider: 'anthropic', model: 'claude-opus-5' });
	await picked.execute('Build it.', undefined, turn());
	assert.equal(asked[asked.length - 1], addressOf('anthropic'));
	assert.deepEqual(picked.model, { provider: 'anthropic', model: 'claude-opus-5' });
});

test("a turn that ends on a connection ask_user asked for keeps the model it ran on, so another conversation's pick does not move its Continue", async () => {
	const sent: Array<[string, string]> = [];
	const replies = [planReply(['ask_user', { question: 'llm_openai_1 has no OpenAI connection it may use. Choose one, then press Continue.', kind: 'connection', node: 'llm_openai_1' }]), doneReply('Answered.')];
	store({
		submit: async (o: Submitted) => {
			sent.push([o.name, o.params.model]);
			if (isTurn(o)) return { token: `tk_${o.name}`, ...TOOLS_UNSUPPORTED };
			return { token: `tk_${o.name}`, answers: [replies.shift()] };
		},
	});
	let last: ModelChoice | undefined;
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const session = AgentSession.newSession();
	// step: nothing picked, so the turn runs on Anthropic's node default; the model asks for a node's connection
	const { turn: asked } = await session.execute('Build the support bot.', undefined, turn());
	assert.deepEqual({ outcome: asked.outcome, kind: asked.request?.kind, node: asked.request?.node, model: asked.model }, { outcome: 'needs_input', kind: 'connection', node: 'llm_openai_1', model: 'claude-sonnet-5-5' });
	assert.deepEqual(session.model, { provider: 'anthropic', model: 'claude-sonnet-5-5' }, 'the model that ran is kept: the card is about the pipeline, not the model');
	// step: another conversation's pick does not move this one, and Continue asks the model the first turn ran on
	AgentSession.newSession().setModel({ provider: 'openai', model: 'gpt-5.4' });
	assert.deepEqual(session.model, { provider: 'anthropic', model: 'claude-sonnet-5-5' });
	const { turn: answered } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.deepEqual({ outcome: answered.outcome, model: answered.model }, { outcome: 'done', model: 'claude-sonnet-5-5' });
	assert.deepEqual(sent[sent.length - 1], [addressOf('anthropic'), 'claude-sonnet-5-5']);
});

test("the requests for the model's own connection name no node, which is how a turn that ends on one keeps no model", () => {
	assert.equal(keyRequest({ provider: 'Anthropic', section: 's', state: 'missing' }).node, undefined);
	assert.equal(keyRequest({ provider: 'Anthropic', section: 's', state: 'rejected' }).node, undefined);
	assert.equal(noProviderRequest().node, undefined);
});

test('a conversation remembers the error row it was loaded ending on, and only that one', async () => {
	const failed = '44444444-4444-4444-8444-444444444441';
	const answered = '44444444-4444-4444-8444-444444444442';
	const row = (id: number, sender: 'user' | 'bot', isError?: true): ChatMessage => ({ id, text: `row ${id}`, sender, timestamp: '09:00', ...(isError ? { isError } : {}) });
	store({}, [
		{ version: 2, sessionId: failed, title: 'Failed', date: 1, contextRefs: [], messages: [row(1, 'user'), row(2, 'bot', true)] },
		{ version: 2, sessionId: answered, title: 'Answered', date: 1, contextRefs: [], messages: [row(1, 'user'), row(2, 'bot', true), row(3, 'user'), row(4, 'bot')] },
	]);
	assert.equal((await AgentSession.getSession(failed)).restoredError, 2);
	assert.equal((await AgentSession.getSession(answered)).restoredError, undefined, 'an error the thread went on from is not its last row');
	assert.equal(AgentSession.newSession().restoredError, undefined);
});
