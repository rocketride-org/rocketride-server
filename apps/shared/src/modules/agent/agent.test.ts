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

import { CachedVfs, getClient, TurnController } from 'shell';
import type { ChatAskCard, ChatMessage, ChatTurn, IVirtualFileSystem, TextResult } from 'shell';

import { PipeException, isToolResultItem, type Question, type ToolResultItem } from 'rocketride';
import { StagedFileSystem } from '../vfs/stagedFileSystem';
import { AgentSession, NO_MODEL_MESSAGE } from './agent';
import { grantsFrom, setAgentHost, type AgentHost, type ApprovalPrefs, type ApprovalSettings, type MediaSettingsStore } from './host';
import { mediaAmong, mediaReady, mediaSettingText, ModelFailure, modelAmong, parseMediaSetting, type MediaChoice, type MediaKind, type ModelChoice } from './model';
import { testMediaSettings } from './mediaSettings.testkit';
import { openChatModel, providersOf, readMediaOffers, readModelOffers, turnModel } from './modelEngine';
import type { AgentSessionFile } from './sessions';
import { FilesystemTools } from './toolkits/filesystem';
import { GENERATE_MEDIA_TOOL, GENERATIONS_UNASKED_PER_TURN, MEDIA_ROW } from './toolkits/media';
import type { UndoRecord } from './toolkits/undo';
import { UserTime } from './tools';
import { briefAnswer, CONTINUE, CONTINUE_TEXT, LEAVE_MEDIA_OFF, MEDIA_CHOSEN, mediaChosenText, mediaLeftOffText, OPEN_CONNECTIONS, OPEN_MODELS, ownName, stopKind, thinkMs, TurnError, turnCard, turnReport, UNDO, usageMeta, type AgentReport, type TurnResult } from './turn';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A node's full definition as `getService(name)` serves it: an LLM chat node unless told otherwise.
 * Its model field lists `models` (id to its title, or to its branch's title and `deprecated` flag), or takes
 * any name when there are none. Its summary in the services list is the same without `properties` (summariesOf).
 */
function node(o: { title: string; credentials?: string; models?: Record<string, string | { title: string; deprecated: true }>; default?: string; classType?: string[]; lanes?: Record<string, string[]> }): Record<string, unknown> {
	const listed = o.models && { default: o.default, enum: Object.fromEntries(Object.entries(o.models).map(([model, branch]) => [model, { ...(typeof branch === 'string' ? { title: branch } : branch), properties: [] }])) };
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
	'rocketride.llm_anthropic': node({ title: 'Anthropic', credentials: 'anthropic', default: 'claude-sonnet-5-5', models: { 'claude-sonnet-4-6': { title: 'Claude Sonnet 4.6', deprecated: true }, 'claude-sonnet-5-5': 'Claude Sonnet 5.5', 'claude-opus-5': 'Claude Opus 5', 'claude-fable-5-1': 'Anthropic: Claude Fable 5.1', custom: 'Custom model' } }),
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

/** A connection type as `credentials.types()` serves it: its standard name is its label unless said. */
function connectionType(type: string, label: string, standardName: string | null = label): Record<string, unknown> {
	return { type, label, standardName, description: '', fields: [] };
}

/** Google's credential modes: a person's sign-in, and a Gemini API key. */
const GOOGLE_MODES = { user: { title: 'Sign in as a user', properties: [{ name: 'grant', path: 'user.grant', type: 'oauth2' }] }, apiKey: { title: 'API key', properties: [{ name: 'apikey', path: 'apiKey.apikey', type: 'string', secret: true }] } };

/** The Google connection type, whose connections each sign in one of its credential modes. */
const GOOGLE = { ...connectionType('google', 'Google'), fields: [{ name: 'credentialMode', path: 'credentialMode', type: 'string', default: 'user', enum: GOOGLE_MODES }] };

/** The connection types of the engine's nodes in these tests. */
const TYPES = [connectionType('anthropic', 'Anthropic'), connectionType('openai', 'OpenAI'), connectionType('openai_compatible', 'OpenAI-compatible server'), GOOGLE, connectionType('mistral', 'Mistral AI'), connectionType('xai', 'xAI'), connectionType('kimi', 'Moonshot AI'), connectionType('exa', 'Exa')];

/** A Gemini node: it runs on a Google connection in its API key mode alone. */
function geminiNode(): Record<string, unknown> {
	return { ...node({ title: 'Gemini', credentials: 'google', default: 'models/gemini-3.1-pro-preview', models: { 'models/gemini-3.1-pro-preview': 'Gemini 3.1 Pro Preview' } }), credentials: { type: 'google', scopes: [], credentialModes: ['apiKey'] } };
}

/** The person's home team. */
const HOME_TEAM = { id: 'team-home', name: 'Home' };

/**
 * One connection the person can see, as `credentials.list()` gives it: active, named with its type's standard
 * name, and the one its name finds for the person (`used`), unless said.
 */
function connection(scope: 'user' | 'team' | 'org', type: string, o: { name?: string; status?: string; used?: boolean; problem?: string } = {}): Record<string, unknown> {
	const name = o.name ?? (TYPES.find((t) => t.type === type)?.standardName as string | undefined) ?? type;
	const scopeId = scope === 'user' ? 'u1' : scope === 'team' ? HOME_TEAM.id : 'org-1';
	return { id: `${scope}-${type}-${name}`, scope, scopeId, scopeName: scopeId, type, name, origin: '', status: o.status ?? 'active', fields: {}, scopes: [], createdAt: null, updatedAt: null, canEdit: scope === 'user', used: o.used ?? true, ...(o.problem ? { problem: o.problem } : {}) };
}

/** The person's own Google connection of a name, in one of the type's credential modes. */
function googleConnection(mode: string, name: string): Record<string, unknown> {
	return { ...connection('user', 'google', { name }), fields: { credentialMode: mode } };
}

/** The person's connections calls, answering from `rows` and the tests' types. */
function connectionReads(rows: () => unknown[]): Record<string, unknown> {
	return { types: async () => TYPES, list: async () => rows() };
}

/** The client calls a turn reads its model with: the engine's nodes, and the person's own Anthropic and OpenAI connections. */
const MODEL_READS = {
	...nodeReads(SERVICES),
	credentials: connectionReads(() => [connection('user', 'anthropic'), connection('user', 'openai')]),
};

/** What a node without native tool calling answers a turn question with, before any provider call: a failed Answer in the items form. */
const TOOLS_UNSUPPORTED = { answers: [{ answer: [], expectJson: false, tokens: null, error: { code: 'tools_unsupported', message: 'this node has no native tool calling' } }] };

/** A text reply as this release writes it under `answers` (the items-form Answer dump); none when there is no reply. */
function textAnswer(reply: string | undefined): Record<string, unknown> | undefined {
	return reply === undefined ? undefined : { answer: [{ type: 'text', value: reply }], expectJson: false, tokens: null, stopReason: 'end_turn' };
}

/** What a model send hands chat(): the published pipeline's address, the model, and the question. */
interface Submitted {
	name: string;
	params: { model: string };
	question: Question;
}

/** What a generation hands chat(): beside what a model send hands it, the listener of the node's events and the run's stop. */
interface MediaSubmitted extends Submitted {
	onSSE?: (type: string, data: Record<string, unknown>) => Promise<void>;
	signal?: AbortSignal;
}

/** Whether a send carries a turn (native tool calling) rather than a text question: it names tools. */
const isTurn = (o: Submitted): boolean => 'tools' in o.question.toDict();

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
		fsReadJson: async (path: string) => {
			if (!files.has(path)) throw new Error('File not found');
			return JSON.parse(files.get(path) as string);
		},
		fsWriteJson: async (path: string, value: unknown) => {
			written.set(path, value);
			files.set(path, JSON.stringify(value));
		},
		fsReadJsonVersioned: async (path: string) => {
			if (!files.has(path)) throw new Error('File not found');
			return { value: JSON.parse(files.get(path) as string), version: null };
		},
		fsWriteJsonVersioned: async (path: string, value: unknown) => {
			written.set(path, value);
			files.set(path, JSON.stringify(value));
		},
		chat: async () => {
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
		chat: async (o: Submitted) => {
			if (isTurn(o)) return { token: 'tk_model', ...TOOLS_UNSUPPORTED };
			const next = replies.shift();
			return next === undefined ? new Promise(() => undefined) : { token: 'tk_model', answers: [textAnswer(next)] };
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

/** A chat turn with no messages sent during it, nobody to answer a card, and no thread for a result it shows while it works. */
function turn(): ChatTurn {
	return { history: [], signal: new AbortController().signal, takeQueued: () => [], ask: () => ({ answer: Promise.resolve('stopped'), approve: () => undefined }), showResult: () => undefined };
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

test("a chat is listed and opened only in its own workspace, one saved before workspaces goes to the first that lists it, and a new chat keeps the workspace it was made in", async () => {
	const key = `sk-proj-${'h'.repeat(40)}`;
	const catalog = '.agents/agent.test/catalog.json';
	const written = store();
	// step: another workspace's chat does not open, and nothing is saved
	setAgentHost(hostIn('team-b'));
	await assert.rejects(AgentSession.getSession(TEAM_A_SESSION), { message: 'This chat belongs to another workspace. Switch back to that workspace to continue it.' });
	assert.equal(written.size, 0);
	// step: a chat made in team a stays team a's when the workspace changes under it
	setAgentHost(hostIn('team-a'));
	const made = AgentSession.newSession();
	setAgentHost(hostIn('team-b'));
	await assert.rejects(made.execute(`Use ${key}`, undefined, turn()), /belongs to another workspace/);
	await made.save([]);
	assert.equal((written.get(sessionPath(made.sessionId)) as AgentSessionFile).scopeKey, 'team-a');
	assert.equal((written.get(catalog) as { sessions: AgentSessionMeta[] }).sessions.find((row) => row.sessionId === made.sessionId)?.scopeKey, 'team-a');
	// step: a chat saved before workspaces belongs to the first workspace that lists it
	await AgentSession.saveSessionMeta({ sessionId: OLD_SESSION, date: 1, title: 'Edit' });
	assert.deepEqual((await AgentSession.getSessions()).map((row) => row.sessionId), [OLD_SESSION]);
	setAgentHost(hostIn('team-a'));
	assert.deepEqual((await AgentSession.getSessions()).map((row) => row.sessionId), [made.sessionId]);
	assert.deepEqual(await AgentSession.foreignSessions([OLD_SESSION, made.sessionId]), [OLD_SESSION]);
	await assert.rejects(AgentSession.getSession(OLD_SESSION), /belongs to another workspace/);
	setAgentHost(hostIn('team-b'));
	const old = await AgentSession.getSession(OLD_SESSION);
	await assert.rejects(old.execute(`Use ${key}`, undefined, turn()), /looks like it contains a key/);
	await old.save(old.messages);
	assert.equal((written.get(sessionPath(OLD_SESSION)) as AgentSessionFile).scopeKey, 'team-b');
	assert.ok(![...written.values()].some((file) => JSON.stringify(file).includes(key)), 'a saved file holds the key');
	// step: the playground lists a new conversation under the group its catalog row carries
	const grouped = AgentSession.newSession('conn-x');
	assert.deepEqual({ group: grouped.meta().group, scopeKey: grouped.scopeKey }, { group: 'conn-x', scopeKey: 'team-b' });
});

test("a pasted key the chat does not offer to save (the person has that provider's connection already, or it is no model provider's) is held back, saying in plain words where a key belongs", async () => {
	store();
	setAgentHost(hostOver(workspace({}).vfs));
	for (const [key, kind] of [[`sk-proj-${'k'.repeat(40)}`, 'OpenAI-style'], [`sk_live_${'s'.repeat(24)}`, 'Stripe-style']]) {
		const refused = await AgentSession.newSession()
			.execute(`Use ${key}`, undefined, turn())
			.catch((error: unknown) => error);
		assert.ok(refused instanceof Error);
		assert.equal(refused.message, `That message looks like it contains a key (${kind}). I did not send it to the model. To use it, add it as a connection in Settings › Agent Connections.`);
	}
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
	const press = { openFile: () => undefined, openConnection: () => undefined, send: () => undefined, note: (text: string) => void notes.push(text) };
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
		chat: async () => {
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
// THE MODEL'S CONNECTION — none to use, a refused key, and one published pipeline per provider
// =============================================================================

/**
 * An engine as connections behave on it: the caller's control of a published pipeline holds the key
 * its connection had when it started, and a chat naming the pipeline is answered by that control
 * while it runs. A key that is not 'good' is refused. Its models have no native tool calling, which
 * the node decides before the key is used.
 */
function connectedEngine(key: { now: string }, replies: string[]): Record<string, unknown> & { started: Submitted[]; terminated: string[] } {
	const controls = new Map<string, string>();
	const started: Submitted[] = [];
	const terminated: string[] = [];
	return {
		started,
		terminated,
		chat: async (o: Submitted) => {
			const token = `tk_${o.name}`;
			if (!controls.has(token)) {
				controls.set(token, key.now);
				started.push(o);
			}
			if (isTurn(o)) return { token, ...TOOLS_UNSUPPORTED };
			if (controls.get(token) === 'good') return { token, answers: [textAnswer(replies.shift())] };
			return { token, answers: [{ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: "AuthenticationError: Error code: 401 - {'error': {'message': 'invalid x-api-key'}}" } }] };
		},
		terminate: async (token: string) => {
			if (!controls.has(token)) throw new Error('Access denied: not your control, or it no longer exists');
			controls.delete(token);
			terminated.push(token);
		},
	};
}

/** The address a send names: the provider's published pipeline and its source. */
const addressOf = (provider: string): string => `rocketride.rocket-agent-${provider}.webhook_1`;

/**
 * What chat() throws when the provider's node names a connection the person does not have: the server's
 * refusal, whose entry for the node says why in the server's words.
 */
function authRequired(provider: string, type = provider): Error {
	const known = TYPES.find((t) => t.type === type);
	const label = (known?.label as string | undefined) ?? type;
	const name = (known?.standardName as string | undefined) ?? type;
	const text = `no ${label} connection called "${name}" is available to you`;
	return Object.assign(new Error(`The pipeline needs a credential for "llm_${provider}_1" (${type}: ${text})`), { code: 'TASK_AUTH_REQUIRED', missing: [{ node: `llm_${provider}_1`, type, label, name, reason: 'name_not_found', text }] });
}

test("with no connection the turn ends on the connection card in the server's words: Add connection… asks for the connection screen for the type and the name, and Continue sends the reply", async () => {
	let submits = 0;
	store({
		chat: async () => {
			submits++;
			throw authRequired('anthropic');
		},
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const chat = new TurnController({ initialMessages: session.messages, request: () => async (text, sink, turn) => (await session.execute(text, sink, turn)).results, stopGraceMs: 0 });
	chat.send('Build it.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	assert.equal(submits, 1, 'a refused start is not tried again');
	assert.equal(row.text, 'The agent cannot ask Anthropic: no Anthropic connection called "Anthropic" is available to you. Add the connection, then press Continue.');
	assert.deepEqual(
		row.card?.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_CONNECTIONS, 'Add connection…'],
			[CONTINUE, 'Continue'],
		]
	);
	assert.equal(session.turns[0].outcome, 'needs_input');
	const opened: Array<[type: string, name: string, service?: string]> = [];
	const sent: string[] = [];
	const press = { openFile: () => undefined, openConnection: (type: string, name: string, service?: string) => void opened.push([type, name, service]), send: (text: string) => void sent.push(text) };
	assert.equal(session.cardAction(row.id, { kind: 'action', id: OPEN_CONNECTIONS }, press), true);
	// The provider's chat node goes with it, so the screen opens on that node's choices
	assert.deepEqual(opened, [['anthropic', 'Anthropic', 'rocketride.llm_anthropic']], 'the connection screen opens for the type and the name the pipeline gives, on its chat node');
	assert.equal(session.cardAction(row.id, { kind: 'action', id: CONTINUE }, press), true);
	assert.deepEqual(sent, [CONTINUE_TEXT]);
});

test("ask_user kind connection ends the turn on the connection card naming the node, its type and the name in the server's words; a name the person has opens that connection", async () => {
	const question = 'llm_openai_1 needs the OpenAI Prod connection. Add it, then press Continue.';
	store(scripted([planReply(['ask_user', { question, kind: 'connection', node: 'llm_openai_1', type: 'openai', name: 'OpenAI Prod' }])]));
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: asked } = await session.execute('Build the support bot.', undefined, turn());
	assert.deepEqual(
		{ outcome: asked.outcome, kind: asked.request?.kind, node: asked.request?.node, type: asked.request?.type, name: asked.request?.name },
		{ outcome: 'needs_input', kind: 'connection', node: 'llm_openai_1', type: 'openai', name: 'OpenAI Prod' }
	);
	assert.ok(asked.finalText.startsWith(question), 'the question is the answer the row shows');
	const card = turnCard(asked);
	assert.deepEqual(card.lines, ['llm_openai_1: no OpenAI connection called "OpenAI Prod" is available to you']);
	assert.deepEqual(
		card.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_CONNECTIONS, 'Add connection…'],
			[CONTINUE, 'Continue'],
		]
	);

	// step: the person's own OpenAI connection: the node's trouble is what it allows, and the button opens it
	store(scripted([planReply(['ask_user', { question, kind: 'connection', node: 'llm_openai_1', type: 'openai', name: 'openai' }])]));
	const again = AgentSession.newSession();
	const { turn: found } = await again.execute('Build the support bot.', undefined, turn());
	const foundCard = turnCard(found);
	assert.deepEqual(foundCard.lines, ['llm_openai_1: OpenAI (yours) does not allow everything it needs']);
	assert.deepEqual(foundCard.actions?.[0], { id: OPEN_CONNECTIONS, label: 'Open connection…' });
});

test("the connection card names the node by the title validate gives, by its id only when there is none", async () => {
	const question = 'Summarize needs the OpenAI Prod connection. Add it, then press Continue.';
	store(scripted([planReply(['ask_user', { question, kind: 'connection', node: 'llm_openai_1', title: 'Summarize', type: 'openai', name: 'OpenAI Prod' }])]));
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: asked } = await session.execute('Build the support bot.', undefined, turn());
	assert.deepEqual(turnCard(asked).lines, ['Summarize: no OpenAI connection called "OpenAI Prod" is available to you']);
});

test("a saved turn whose request is of a kind no longer asked (ask_user's old variable) still shows Continue, disabled once answered", () => {
	const saved = { kind: 'variable', id: 'v1', question: 'Set ROCKETRIDE_OPENAI_KEY in Variables, then press Continue.', variable: 'ROCKETRIDE_OPENAI_KEY' } as unknown as NonNullable<TurnResult['request']>;
	const base = { outcome: 'needs_input', files: [], checks: [], finalText: saved.question, request: saved } as unknown as TurnResult;
	const card = turnCard(base);
	assert.deepEqual(card.lines, ['This request is no longer asked here. Press Continue to go on.']);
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
		chat: async () => {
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

/** A refusal whose one use waits for its owner's answer, with the question it carries: the provider's node of the model pipeline, or `node` of a run the agent started. */
function consentRefusal(node = 'llm_anthropic_1'): Error {
	const text = 'Anthropic (yours) has not been allowed for this agent';
	return Object.assign(new Error('Nodes cannot run on the connection they name'), {
		code: 'TASK_AUTH_REQUIRED',
		missing: [{ node, type: 'anthropic', label: 'Anthropic', name: 'Anthropic', reason: 'consent_needed', level: 'user', text }],
		consent: {
			subject: { kind: 'pipeline', publisherOrgId: 'o-rr', publisher: 'rocketride', name: 'rocketride.rocket-agent-anthropic', version: 1 },
			uses: [{ node, type: 'anthropic', label: 'Anthropic', name: 'Anthropic', level: 'user', connectionId: 'user-anthropic-Anthropic', settings: {}, platformNode: true, answerable: true, granted: false }],
		},
	});
}

test("the model's own call refused until the person allows its connection ends the turn on a failure that says so, with no connection card, and is not tried again", async () => {
	let submits = 0;
	store({
		chat: async () => {
			submits++;
			throw consentRefusal();
		},
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const failed = await session.execute('Build it.', undefined, turn()).catch((error: unknown) => error);
	assert.ok(failed instanceof TurnError, 'the turn fails: no card asks for a connection');
	assert.equal(submits, 1);
	assert.equal(failed.message, 'The agent cannot ask Anthropic until its connection is allowed for it: Anthropic (yours) has not been allowed for this agent.');
	assert.equal(failed.turn.request, undefined);
});

test('a run the agent started that is refused until its uses are allowed asks the person over the conversation, and once they allow it the run starts', async () => {
	let uses = 0;
	store({
		...scripted([planReply(['rocketride_client', { method: 'use', params: [{ filepath: 'pipelines/chat.pipe' }] }]), doneReply('Started.')]),
		// no live run: the start reaches no run this conversation did not start
		getTasks: async () => [],
		getAccountInfo: async () => ({ userId: 'u1' }),
		use: async () => {
			uses++;
			if (uses === 1) throw consentRefusal('llm_1');
			return { token: 'tk_run', converged: 'started' };
		},
	});
	setAgentHost(hostOver(workspace({ 'pipelines/chat.pipe': JSON.stringify({ project_id: 'p-chat', components: [] }) }).vfs));
	const session = AgentSession.newSession();
	const running = session.execute('Start the chat pipeline.', undefined, turn());
	await until(() => session.consentAsked !== null);
	assert.equal(session.consentAsked?.uses[0].node, 'llm_1', 'the conversation shows the question the refusal carried');
	session.answerConsent(true);
	const { turn: ended } = await running;
	assert.equal(session.consentAsked, null);
	assert.equal(uses, 2, 'the refused start was made once more');
	assert.deepEqual({ outcome: ended.outcome, finalText: ended.finalText }, { outcome: 'done', finalText: 'Started.' });
});

test('a refusal a new control repeats ends on the refused card, and after the fix Continue ends that control and starts another, which answers', async () => {
	const key = { now: 'wrong' };
	const engine = connectedEngine(key, [doneReply('Answered.')]);
	store(engine);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual(engine.terminated, [`tk_${addressOf('anthropic')}`], 'the refusal was tried once more, on a new control that read its connection again');
	assert.deepEqual(
		{ outcome: refused.outcome, kind: refused.request?.kind, type: refused.request?.type, name: refused.request?.name, found: refused.request?.found },
		{ outcome: 'needs_input', kind: 'connection', type: 'anthropic', name: 'Anthropic', found: true }
	);
	assert.match(refused.finalText, /^Anthropic refused the key in the Anthropic connection\. Fix the key: the chat carries on once it is saved\.$/);
	assert.equal(refused.request?.rejected, true, 'the request says the provider refused the key');
	assert.deepEqual(turnCard(refused).actions?.[0], { id: OPEN_CONNECTIONS, label: 'Fix the key' });
	// step: the running control still holds the wrong key, so the fix only shows once the fresh try ends it and starts another
	key.now = 'good';
	const { turn: fixed } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.equal(engine.terminated.length, 2);
	assert.equal(engine.started.length, 3, 'each fresh try started a control of the published pipeline, which read the connection as it was then');
	assert.deepEqual({ outcome: fixed.outcome, finalText: fixed.finalText }, { outcome: 'done', finalText: 'Answered.' });
});

test("every model of a provider is sent by chat() to the one pipeline RocketRide publishes for it, by name, with the model per call and nothing else, and a refusal names the type and the name in the server's words", async () => {
	const question = { role: '', instructions: [], history: [], goals: [], context: [], question: 'Hi.', expectJson: false, cachePrefix: false };
	for (const { id: provider, title, models, credentialType } of providersOf(summariesOf(SERVICES) as never, SERVICES as never)) {
		const picked = models.kind === 'listed' ? models.offers.slice(0, 2).map(({ model }) => model) : ['my-llama', 'my-qwen'];
		const sent: Submitted[] = [];
		const client = { ...MODEL_READS, chat: async (o: Submitted) => (sent.push(o), { token: 'tk', answers: [textAnswer('Hello.')] }) };
		for (const model of picked) await openChatModel({ provider, model }, () => client as never).send({ kind: 'text', spec: question });
		const [first] = sent;
		assert.deepEqual(
			sent.map((o) => [o.name, o.params]),
			picked.map((model) => [addressOf(provider), { model }]),
			'a typed name runs on the same pipeline as a listed one'
		);
		assert.deepEqual(Object.keys(first).sort(), ['name', 'params', 'question'], 'no pipeline body, key, token or ttl goes with a send');
		assert.deepEqual(first.question.toDict().questions, [{ text: 'Hi.' }]);
		const failure = await openChatModel({ provider, model: picked[0] }, () => ({ ...MODEL_READS, chat: async () => Promise.reject(authRequired(provider, credentialType)) }) as never)
			.send({ kind: 'text', spec: question })
			.catch((error: unknown) => error);
		assert.ok(failure instanceof ModelFailure);
		const known = TYPES.find((t) => t.type === credentialType);
		assert.deepEqual(
			{ retryable: failure.retryable, billed: failure.billed, key: failure.key },
			{ retryable: false, billed: false, key: { state: 'missing', provider: title, service: `rocketride.llm_${provider}`, type: credentialType, name: known?.standardName, text: `no ${known?.label} connection called "${known?.standardName}" is available to you`, found: false } }
		);
	}
});

test("a provider is a chat node that takes a connection, and offers the models its node lists, in its order and with its titles, but the custom branch and those its node flags deprecated, starting on its node's default: vision nodes, nodes with the key in their config and other answering nodes are not providers", () => {
	const services = {
		...SERVICES,
		// its default is flagged deprecated: it starts on the first model it still offers; a title that only says the word is offered
		'rocketride.llm_kimi': node({ title: 'Kimi', credentials: 'kimi', default: 'kimi-k2', models: { 'kimi-k2': { title: 'Kimi K2', deprecated: true }, 'kimi-k2.6': 'Kimi K2.6', 'kimi-k1': 'Kimi K1 (deprecated)', custom: 'Custom model' } }),
		// every model it lists is flagged deprecated: it offers nothing, so it is no provider
		'rocketride.llm_minimax': node({ title: 'MiniMax', credentials: 'minimax', default: 'MiniMax-M1', models: { 'MiniMax-M1': { title: 'MiniMax M1', deprecated: true }, custom: 'Custom model' } }),
	};
	const providers = providersOf(summariesOf(services) as never, services as never);
	// Each names its chat node, which the connection screen opens its choices on
	assert.deepEqual(
		providers.map((provider) => (provider as { service?: string }).service),
		['rocketride.llm_anthropic', 'rocketride.llm_kimi', 'rocketride.llm_openai', 'rocketride.llm_openai_api'],
	);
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
			retired: [{ model: 'claude-sonnet-4-6', title: 'Claude Sonnet 4.6' }],
			default: 'claude-sonnet-5-5',
		},
		"the node's order, titles and default, without its custom branch; its deprecated models apart, kept for the conversations that saved one"
	);
	assert.deepEqual(
		providers[1].models,
		{ kind: 'listed', offers: [{ model: 'kimi-k2.6', title: 'Kimi K2.6' }, { model: 'kimi-k1', title: 'Kimi K1 (deprecated)' }], retired: [{ model: 'kimi-k2', title: 'Kimi K2' }], default: 'kimi-k2.6' },
		'a flagged default is not offered, so the provider starts on its first model; a title that only says the word is offered'
	);
	assert.deepEqual(providers[3].models, { kind: 'typed' }, 'a free-text model field takes the name the user types');
});

test('a model that refuses tools is asked in text, and its next turn skips the native try', async () => {
	const asked: string[] = [];
	const engine = scripted([doneReply('First.'), doneReply('Second.')]);
	const answer = engine.chat as (o: Submitted) => Promise<unknown>;
	store({ ...engine, chat: async (o: Submitted) => (asked.push(isTurn(o) ? 'turn' : 'text'), answer(o)) });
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

test("the model menu lists each provider with the connection its pipeline's name (the type's standard name, with the mode's title for a node that takes one credential mode) finds for the person: their own, their home team's, or none; a turn keeps the provider selected, and starts on one whose connection can serve it", async () => {
	const services = {
		...SERVICES,
		'rocketride.llm_gemini': geminiNode(),
		'rocketride.llm_mistral': node({ title: 'Mistral AI', credentials: 'mistral', default: 'mistral-large-2512', models: { 'mistral-large-2512': 'Mistral Large' } }),
		'rocketride.llm_xai': node({ title: 'xAI', credentials: 'xai', default: 'grok-3', models: { 'grok-3': 'Grok 3' } }),
	};
	let rows = [
		// their own, by the standard name in another case: names compare without regard to case
		connection('user', 'anthropic', { name: 'anthropic' }),
		// their home team's: a Google API key, under the name Gemini's pipeline gives it
		{ ...connection('team', 'google', { name: 'Google API key' }), fields: { credentialMode: 'apiKey' } },
		// the organization's, disabled: found, and it cannot serve, so nothing falls through to another
		connection('org', 'mistral', { status: 'disabled' }),
		// their own OpenAI connection under another name: not the one the pipeline names
		connection('user', 'openai', { name: 'OpenAI Prod' }),
		// the team's xAI connection is overridden by their own of the same name
		connection('team', 'xai', { used: false }),
		connection('user', 'xai'),
		// found, and not served as saved
		connection('user', 'openai_compatible', { problem: 'saved with an address of its own' }),
	];
	const asked: string[] = [];
	const client = { ...nodeReads(services, asked), credentials: connectionReads(() => rows) };
	const offers = await readModelOffers(() => client as never);
	assert.deepEqual(
		offers?.map((offer) => [offer.id, offer.connectionText]),
		[
			['anthropic', 'anthropic · yours'],
			['gemini', "Google API key · your team's"],
			['mistral', "Mistral AI · the organization's (disabled)"],
			['openai', 'No OpenAI connection'],
			['openai_api', 'OpenAI-compatible server · yours (saved with an address of its own)'],
			['xai', 'xAI · yours'],
		]
	);
	assert.deepEqual(
		offers?.map((offer) => [offer.id, offer.connectionName, offer.connection?.id ?? null]),
		[
			['anthropic', 'Anthropic', 'user-anthropic-anthropic'],
			['gemini', 'Google API key', 'team-google-Google API key'],
			['mistral', 'Mistral AI', 'org-mistral-Mistral AI'],
			['openai', 'OpenAI', null],
			['openai_api', 'OpenAI-compatible server', 'user-openai_compatible-OpenAI-compatible server'],
			['xai', 'xAI', 'user-xai-xAI'],
		],
		'each offer names the connection its pipeline gives, and the one that name finds'
	);
	// step: a turn asks the provider the person selected, whether or not its connection can serve it now: one that
	// cannot is refused on that provider, whose card says so; it never moves to another provider
	const choiceOf = async (provider: string, model: string) => (await turnModel(() => client as never, [{ provider, model }, undefined])).choice;
	assert.deepEqual(await choiceOf('gemini', 'models/gemini-3.1-pro-preview'), { provider: 'gemini', model: 'models/gemini-3.1-pro-preview' });
	assert.deepEqual(await choiceOf('xai', 'grok-3'), { provider: 'xai', model: 'grok-3' });
	for (const [provider, model] of [['mistral', 'mistral-large-2512'], ['openai', 'gpt-5.4']]) assert.deepEqual(await choiceOf(provider, model), { provider, model }, `${provider} has no connection that can serve it, and is kept`);
	// step: with nothing selected the turn starts on a provider whose connection can serve it
	assert.deepEqual((await turnModel(() => client as never, [undefined, undefined])).choice, { provider: 'anthropic', model: 'claude-sonnet-5-5' });
	await readModelOffers(() => client as never);
	assert.deepEqual(asked, ['rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api', 'rocketride.llm_gemini', 'rocketride.llm_mistral', 'rocketride.llm_xai'], "only the providers' nodes are read singly, once per page");
	rows = [];
	assert.deepEqual(
		(await readModelOffers(() => client as never))?.map((offer) => offer.connectionText),
		['No Anthropic connection', 'No Google connection', 'No Mistral AI connection', 'No OpenAI connection', 'No OpenAI-compatible server connection', 'No xAI connection'],
		'with no connection every provider still shows, saying so'
	);
	const offline = {
		...client,
		credentials: {
			...connectionReads(() => rows),
			list: async () => {
				throw new Error('offline');
			},
		},
	};
	assert.equal(await readModelOffers(() => offline as never), null);
});

test("a provider whose node takes one credential mode of a type with modes names its connection by the type's standard name and that mode's title, and takes no connection of another mode as its own", async () => {
	// Gemini runs on a Google connection in its API key mode alone; the person signs in to Google Workspace as "Google"
	let rows: unknown[] = [googleConnection('user', 'Google')];
	const client ={ ...nodeReads({ 'rocketride.llm_gemini': geminiNode() }), credentials: { types: async () => TYPES, list: async () => rows } };
	const offer = async () => (await readModelOffers(() => client as never))?.find(({ id }) => id === 'gemini');
	// The sign-in is not Gemini's connection: none, under the name its key is added with
	assert.deepEqual([(await offer())?.connectionName, (await offer())?.connection], ['Google API key', null]);
	assert.deepEqual((await offer())?.credentialModes, ['apiKey'], 'the provider carries the modes its node takes');
	// A connection of that name in another mode is not its connection either
	rows = [googleConnection('user', 'Google API key')];
	assert.equal((await offer())?.connection, null);
	// Its key, in its mode, under that name: its connection
	rows = [googleConnection('user', 'Google'), googleConnection('apiKey', 'Google API key')];
	assert.deepEqual([(await offer())?.connection?.name, (await offer())?.connectionText], ['Google API key', 'Google API key · yours']);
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
	assert.deepEqual(partial?.map(({ id }) => id), ['anthropic', 'openai_api'], "OpenAI's node could not be read, so only it is missing");
	assert.ok(logged.includes('[agent] could not read the rocketride.llm_openai node: no rocketride.llm_openai node'), 'the failed node is logged');
	failing.clear();
	const whole = await readModelOffers(() => client as never);
	assert.deepEqual(whole?.map(({ id }) => id), ['anthropic', 'openai', 'openai_api']);
	assert.deepEqual(asked, ['rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api', 'rocketride.llm_anthropic', 'rocketride.llm_openai', 'rocketride.llm_openai_api'], 'the incomplete read was not kept');
	await readModelOffers(() => client as never);
	assert.equal(asked.length, 6, 'the complete read is kept');
});

test("a send whose control the server ended (its connection deleted, disabled or signed out) is tried once more fresh: the fresh send starts a control that looks the name up again", async () => {
	const [{ id: provider }] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	for (const code of ['TASK_STOPPED', 'TASK_NOT_REGISTERED']) {
		const ended = Object.assign(new Error('the run ended: connection revoked'), { code });
		const failure = await openChatModel({ provider, model: 'any' } as never, () => ({ ...MODEL_READS, chat: async () => Promise.reject(ended) }) as never)
			.send({ kind: 'text', spec: { instructions: [], history: [], goals: [], context: [], question: 'Hi.' } as never })
			.catch((error: unknown) => error);
		assert.deepEqual([code, (failure as ModelFailure).retryable, (failure as ModelFailure).billed], [code, true, false]);
	}
});

test('a model call the engine cut while it ran is billed and asked once more; a refusal, or an answer of an older server without the field, is as before', async () => {
	const [{ id: provider }] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	const cases: [Record<string, unknown>, { retryable: boolean; billed: boolean }][] = [
		// step: the request may have run, so the provider may have charged for it
		[{ code: 'TASK_STOPPED', mayHaveRun: true }, { retryable: true, billed: true }],
		[{ code: 'TASK_ENGINE_UNAVAILABLE', reason: 'unpublished', mayHaveRun: true }, { retryable: true, billed: true }],
		// step: refused before the model was asked, so the reserved money goes back
		[{ code: 'TASK_ENGINE_UNAVAILABLE' }, { retryable: true, billed: false }],
		[{ code: 'OUT_OF_CREDITS' }, { retryable: false, billed: false }],
		// step: only the field's own true counts
		[{ code: 'TASK_STOPPED', mayHaveRun: false }, { retryable: true, billed: false }],
		[{ code: 'TASK_STOPPED', mayHaveRun: 'yes' }, { retryable: true, billed: false }],
		// step: an older server sends no field, and no code for a cut request
		[{ code: 'TASK_STOPPED' }, { retryable: true, billed: false }],
		[{}, { retryable: true, billed: true }],
	];
	for (const [sent, told] of cases) {
		const client = { ...MODEL_READS, chat: async () => Promise.reject(new PipeException({ message: 'The engine stopped', ...sent })) };
		const failure = await openChatModel({ provider, model: 'any' } as never, () => client as never)
			.send({ kind: 'text', spec: { instructions: [], history: [], goals: [], context: [], question: 'Hi.' } as never })
			.catch((error: unknown) => error);
		assert.ok(failure instanceof ModelFailure);
		assert.deepEqual({ retryable: failure.retryable, billed: failure.billed }, told, JSON.stringify(sent));
	}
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

test("a turn of a conversation saved on a model its node now marks deprecated asks that model, and a turn with nothing of its own never starts on one", async (t) => {
	t.mock.method(console, 'log', () => undefined);
	const retired = { provider: 'anthropic', model: 'claude-sonnet-4-6' } as const;
	const reads = nodeReads(SERVICES);
	const client = { ...MODEL_READS, getServices: reads.getServices, getService: reads.getService };

	const { choice, listed } = await turnModel(() => client as never, [retired, undefined]);
	assert.deepEqual({ choice, listed }, { choice: retired, listed: true }, "the node's own id, so telemetry may name it");
	assert.deepEqual((await turnModel(() => client as never, [undefined, retired])).choice, { provider: 'anthropic', model: 'claude-sonnet-5-5' });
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
	const retired = { provider: 'anthropic', model: 'claude-sonnet-4-6' };
	assert.deepEqual(modelAmong([anthropic, openai], [retired, undefined]), retired, 'its model is one its node marks deprecated: the conversation keeps it');
	assert.deepEqual(modelAmong([anthropic, openai], [retired, last]), retired, 'kept over the last pick too');
	assert.deepEqual(modelAmong([anthropic, openai], [undefined, retired]), anthropicStart, 'a deprecated last pick is never where a conversation starts');
	assert.deepEqual(modelAmong([openai, anthropic], [undefined, undefined]), anthropicStart, 'nothing picked: Anthropic first, whatever the order');
	assert.deepEqual(modelAmong([openai], [last, last]), { provider: 'openai', model: 'gpt-5.2' }, "no Anthropic: OpenAI's node default");
	assert.deepEqual(modelAmong([typed, openai], [{ provider: 'openai_api', model: 'my-llama' }, undefined]), { provider: 'openai_api', model: 'my-llama' }, 'a typed name is taken as typed');
	assert.equal(modelAmong([typed], [last, undefined]), undefined, 'a provider that takes typed names has no default');
	assert.equal(modelAmong([], [own, last]), undefined);
});

test("the model a turn asks keeps the selected provider when only its connection is out of reach: the start among those that can serve is for nothing selected", () => {
	const [anthropic, openai, typed] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	const own = { provider: 'openai', model: 'gpt-6-sol' };
	const mock = { provider: 'openai_api', model: 'mock-model' };
	// OpenAI shows but its connection cannot serve (only Anthropic's can): the selection is kept
	assert.deepEqual(modelAmong([anthropic, openai], [own, undefined], [anthropic] as never), own);
	assert.deepEqual(modelAmong([anthropic, typed], [mock, undefined], [anthropic] as never), mock, 'a typed name too');
	// Nothing selected: the start is among those whose connection can serve
	assert.deepEqual(modelAmong([openai, anthropic], [undefined, undefined], [anthropic] as never), { provider: 'anthropic', model: 'claude-sonnet-5-5' });
	assert.deepEqual(modelAmong([anthropic, openai], [undefined, undefined], [openai] as never), { provider: 'openai', model: 'gpt-5.2' });
});

test("the start screen's pick keeps the conversation's own model on a provider whose node could not be read, as the turn does", () => {
	const [anthropic] = providersOf(summariesOf(SERVICES) as never, SERVICES as never);
	let last: ModelChoice | undefined;
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const session = AgentSession.newSession();
	const own = { provider: 'openai', model: 'gpt-6-sol' };
	session.setModel(own);
	assert.deepEqual(session.modelAmong([anthropic], [anthropic], ['openai']), own, "OpenAI's node could not be read: the conversation's model is kept");
	assert.deepEqual(session.modelAmong([anthropic], [anthropic]), { provider: 'anthropic', model: 'claude-sonnet-5-5' }, 'OpenAI is gone: the start among those that can serve');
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

test("in Builder mode a turn with nothing picked asks Anthropic's Opus 5.6, not the node's default; a last pick is kept, and outside Builder nothing changes", async () => {
	const anthropic = node({ title: 'Anthropic', credentials: 'anthropic', default: 'claude-sonnet-5-5', models: { 'claude-opus-5-6': 'Claude Opus 5.6', 'claude-sonnet-5-5': 'Claude Sonnet 5.5' } });
	const engine = connectedEngine({ now: 'good' }, [doneReply('One.'), doneReply('Two.'), doneReply('Three.')]);
	store({ ...engine, ...nodeReads({ 'rocketride.llm_anthropic': anthropic }, []) });
	const asks = async (builder: boolean, last?: ModelChoice): Promise<string | undefined> => {
		const startScreen = { shown: () => builder, subscribe: () => () => undefined, View: () => null };
		setAgentHost({ ...hostOver(workspace({}).vfs), startScreen, lastModel: { read: () => last, write: () => undefined } });
		return (await AgentSession.newSession().execute('Build it.', undefined, turn())).turn.model;
	};
	assert.deepEqual([await asks(true), await asks(true, { provider: 'anthropic', model: 'claude-sonnet-5-5' }), await asks(false)], ['claude-opus-5-6', 'claude-sonnet-5-5', 'claude-sonnet-5-5']);
});

test("a new conversation whose last pick its node now marks deprecated starts on the node's default and keeps it", async () => {
	const engine = connectedEngine({ now: 'good' }, [doneReply('Answered.')]);
	store(engine);
	let last: ModelChoice | undefined = { provider: 'anthropic', model: 'claude-sonnet-4-6' };
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice) } });
	const session = AgentSession.newSession();
	const { turn: ended } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual({ asked: ended.model, kept: session.model }, { asked: 'claude-sonnet-5-5', kept: { provider: 'anthropic', model: 'claude-sonnet-5-5' } });
});

// =============================================================================
// WHAT A TURN REPORTS
// =============================================================================

test("a model request reports a stop reason this version knows by name, and 'other' for one a server made up", () => {
	assert.deepEqual(
		['end_turn', 'tool_use', 'max_tokens', 'stop_sequence', 'refusal'].map((reason) => stopKind(reason)),
		['end_turn', 'tool_use', 'max_tokens', 'stop_sequence', 'refusal']
	);
	// A newer server's reason is the caller's text as far as a report can tell: it is never reported as sent
	assert.equal(stopKind('guardrail_intervened: the user asked about Acme'), 'other');
	assert.equal(stopKind(''), 'other');
});

test('a turn reports its end, each model request and each tool call, with real token counts and no user content', async () => {
	const events: Array<[string, Record<string, unknown>]> = [];
	const engine = scripted([planReply(['read_file', { path: 'secret-plan.txt' }]), doneReply('Read it.')]);
	const answer = engine.chat as (o: Submitted) => Promise<object>;
	// step: each text answer carries the response node's `tokens` key
	store({ ...engine, chat: async (o: Submitted) => (isTurn(o) ? answer(o) : { ...(await answer(o)), tokens: { input: 1000, output: 100, cache_read: 0, cache_creation: 0 } }) });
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
	assert.match(usageMeta(ended), /^claude-sonnet-5-5 · 2,200 tokens · \d+s$/, 'the card shows the model, the tokens and the time, with no price');
	assert.equal(typeof ended.durationMs, 'number', 'the turn keeps its wall time');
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
// THE FIRST RUN: THE MODEL'S OWN CONNECTION
// =============================================================================

test("a node's sentence for a key its provider refused is the provider refusing the key in the connection the pipeline names", async () => {
	const question = { role: '', instructions: [], history: [], goals: [], context: [], question: 'Hi.', expectJson: false, cachePrefix: false };
	const said = { answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'llm_anthropic_1: Anthropic refused the key: fix the connection' } };
	const failure = await openChatModel({ provider: 'anthropic', model: 'claude-sonnet-5-5' }, () => ({ ...MODEL_READS, chat: async () => ({ token: 'tk', answers: [said] }) }) as never)
		.send({ kind: 'text', spec: question })
		.catch((error: unknown) => error);
	assert.ok(failure instanceof ModelFailure);
	assert.deepEqual({ state: failure.key?.state, name: failure.key?.name, billed: failure.billed }, { state: 'rejected', name: 'Anthropic', billed: false });
});

test("a first turn that ends on the model's own connection card keeps no model, so Continue asks the provider that can serve by then", async () => {
	let rows = [connection('user', 'anthropic')];
	const asked: string[] = [];
	store({
		chat: async (o: Submitted) => {
			asked.push(o.name);
			// step: the list said Anthropic's connection serves, but the start finds none by its name
			if (o.name === addressOf('anthropic')) throw authRequired('anthropic');
			if (isTurn(o)) return { token: `tk_${o.name}`, ...TOOLS_UNSUPPORTED };
			return { token: `tk_${o.name}`, answers: [textAnswer(doneReply('Answered.'))] };
		},
		credentials: connectionReads(() => rows),
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual({ kind: refused.request?.kind, node: refused.request?.node, model: session.model, open: session.hasOpenRequest }, { kind: 'connection', node: undefined, model: undefined, open: true });
	// step: Anthropic's connection is off now, and the person added their own OpenAI one
	rows = [connection('user', 'anthropic', { status: 'disabled' }), connection('user', 'openai')];
	const { turn: answered } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.deepEqual({ outcome: answered.outcome, asked: asked[asked.length - 1], model: session.model, open: session.hasOpenRequest }, { outcome: 'done', asked: addressOf('openai'), model: { provider: 'openai', model: 'gpt-5.2' }, open: false });
});

test('a first turn that ends on a connection ask_user asked for (a node of a pipeline) keeps the model it ran on for Continue', async () => {
	const sent: Array<[string, string]> = [];
	const replies = [planReply(['ask_user', { question: 'llm_openai_1 needs the OpenAI Prod connection.', kind: 'connection', node: 'llm_openai_1', type: 'openai', name: 'OpenAI Prod' }]), doneReply('Answered.')];
	store({
		chat: async (o: Submitted) => {
			sent.push([o.name, o.params.model]);
			if (isTurn(o)) return { token: `tk_${o.name}`, ...TOOLS_UNSUPPORTED };
			return { token: `tk_${o.name}`, answers: [textAnswer(replies.shift())] };
		},
	});
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: asked } = await session.execute('Build the support bot.', undefined, turn());
	assert.deepEqual({ kind: asked.request?.kind, node: asked.request?.node, model: session.model }, { kind: 'connection', node: 'llm_openai_1', model: { provider: 'anthropic', model: 'claude-sonnet-5-5' } });
	await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.deepEqual(sent[sent.length - 1], [addressOf('anthropic'), 'claude-sonnet-5-5']);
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
});

// =============================================================================
// QUIET CARDS — the time a turn took, its steps, its stored answer, and the row's turn
// =============================================================================

test('usageMeta shows the model, what it used and the time, each only when known', () => {
	const base = { turnId: 't', outcome: 'done', reason: 'done', finalText: '', files: [], checks: [] } as const;
	assert.equal(usageMeta({ ...base, model: 'gpt-5.5', usage: { waves: 1, modelRequests: 2, toolCalls: 0, uncounted: 2 }, durationMs: 172_000, waitMs: 12_000 }), 'gpt-5.5 · 2 requests not counted · 2m 40s', 'the time leaves out the wait on the user');
	assert.equal(usageMeta({ ...base, model: 'gpt-5.5', usage: { waves: 1, modelRequests: 0, toolCalls: 0 }, durationMs: 4_000 }), 'gpt-5.5 · 4s');
	assert.equal(usageMeta({ ...base, usage: { waves: 0, modelRequests: 0, toolCalls: 0 } }), '', 'an older turn leaves the time off');
});

test('UserTime counts the time at least one question was open, overlaps once, and only `during` holds the clocks', async () => {
	let now = 0;
	const time = new UserTime(() => now);
	let endA: () => void = () => undefined;
	let endB: () => void = () => undefined;
	const a = time.measure(new Promise<void>((resolve) => (endA = resolve)));
	assert.equal(time.asking, false, 'a measured card does not hold the tool clocks');
	now = 1_000;
	const b = time.during(new Promise<void>((resolve) => (endB = resolve)));
	assert.equal(time.asking, true);
	now = 3_000;
	endA();
	await a;
	now = 4_000;
	assert.equal(time.waitedMs, 4_000, 'an open question counts up to now');
	endB();
	await b;
	now = 10_000;
	assert.equal(time.waitedMs, 4_000, 'overlapping waits count once, and the time after them not at all');
});

test("a turn keeps its wall time and its wait, and its closing row carries the thinking time", async () => {
	store(scripted([planReply(['read_file', { path: 'a.txt' }]), doneReply('Read it.')]));
	setAgentHost(hostOver(workspace({ 'a.txt': 'hello' }).vfs));
	const session = AgentSession.newSession();
	const chat = new TurnController({ initialMessages: session.messages, request: () => async (text, sink, t) => (await session.execute(text, sink, t)).results, stopGraceMs: 0 });
	chat.send('Read a.txt.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	const record = session.turnFor(row.id);
	assert.ok(record, 'the row has its turn');
	assert.equal(typeof record.durationMs, 'number');
	assert.equal(record.waitMs, 0, 'nothing waited on the user');
	assert.equal(row.elapsedMs, thinkMs(record));
});

test('each wave that calls tools sends one step label before its calls, live only: no onStatus drops it', async () => {
	store(scripted([planReply(['read_file', { path: 'pipelines/x.pipe' }]), doneReply('Read it.')]));
	setAgentHost(hostOver(workspace({ 'pipelines/x.pipe': '{}' }).vfs));
	const session = AgentSession.newSession();
	const status: Array<[string, string]> = [];
	const { results } = await session.execute('Read it.', (type, text) => void status.push([type, text]), turn());
	assert.deepEqual(
		status.map(([type]) => type),
		['step', 'thinking'],
		'the step shows before the wave thinking that names its result'
	);
	assert.equal(status[0][1], 'Reading pipelines/x.pipe');
	assert.ok(!results.some((r) => r.key === 'step'));

	store(scripted([planReply(['read_file', { path: 'pipelines/x.pipe' }]), doneReply('Read it.')]));
	const headless = AgentSession.newSession();
	const { results: all } = await headless.execute('Read it.', undefined, turn());
	assert.ok(!all.some((r) => r.key === 'step' || r.text === 'Reading pipelines/x.pipe'), 'with no status sink a step never becomes a row');
});

test("a reply to a model's request is kept as its answer, one line and cut; a pasted or model key never keeps one", async () => {
	const usage = { waves: 1, modelRequests: 1, toolCalls: 1 };
	const asked = 'abababab-abab-4bab-8bab-abababababab';
	store(scripted([doneReply('Thanks.')]), [
		{
			version: 2,
			sessionId: asked,
			title: 'Asked',
			date: 1,
			contextRefs: [],
			scopeKey: 'team-a',
			messages: [
				{ id: 1, text: 'Build it.', sender: 'user', timestamp: '09:00' },
				{ id: 2, text: 'Which desk?', sender: 'bot', timestamp: '09:00' },
				{ id: 3, text: 'Paste.', sender: 'user', timestamp: '09:00' },
				{ id: 4, text: 'Save it?', sender: 'bot', timestamp: '09:00' },
			],
			turns: [
				{ turnId: 't1', messageId: 2, outcome: 'needs_input', reason: 'needs_input', finalText: 'Which desk?', files: [], checks: [], usage, request: { id: 'r1', kind: 'question', question: 'Which desk?', choices: ['Zendesk', 'Freshdesk'] } },
				{ turnId: 't2', messageId: 4, outcome: 'needs_input', reason: 'needs_input', finalText: 'Save it?', files: [], checks: [], usage, request: { id: 'r2', kind: 'pasted_key', question: 'Save it?', type: 'anthropic' } },
			],
		},
	]);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = await AgentSession.getSession(asked);
	const reply = `Zendesk, the ${'very '.repeat(20)}one\nand a second line`;
	await session.execute(reply, undefined, turn());
	const [question, pasted] = [session.turnFor(2)?.request, session.turnFor(4)?.request];
	assert.ok(question?.answeredBy && pasted?.answeredBy, 'both are answered');
	assert.equal(question.answer, briefAnswer(reply));
	assert.ok(question.answer!.length < reply.length && !question.answer!.includes('\n'));
	assert.equal(pasted.answer, undefined, 'a pasted key keeps no answer');
});

// =============================================================================
// THE CONVERSATION ON HISTORY — a native turn sends history with items, and reads the reply as items
// =============================================================================

/** A typed model of the OpenAI-compatible provider, which no other test asks, so no refusal of tools earlier in the page makes it text-only. */
const NATIVE_MODEL: ModelChoice = { provider: 'openai_api', model: 'history-native' };

/** One answer in the items form, as the response node writes it. */
function itemsAnswer(answer: unknown[], stopReason: string, tokens: Record<string, number> | null = { input: 1000, output: 100 }): Record<string, unknown> {
	return { answer, expectJson: false, tokens, stopReason };
}

/**
 * An engine whose model calls tools natively, answering each send with the next of `replies`; every question it was sent is
 * kept. With `generate`, a chat() naming any other pipeline than the turn model's is a generation, which it answers.
 */
function nativeEngine(replies: unknown[], generate?: (o: MediaSubmitted) => Promise<unknown>): Record<string, unknown> & { sent: Question[] } {
	const sent: Question[] = [];
	return {
		sent,
		chat: async (o: MediaSubmitted) => {
			if (generate && o.name !== addressOf(NATIVE_MODEL.provider)) return generate(o);
			sent.push(o.question);
			const next = replies.shift();
			return next === undefined ? new Promise(() => undefined) : { token: `tk_${o.name}`, answers: [next] };
		},
	};
}

test('a native turn carries the conversation in history: the reply goes back as the assistant entry exactly as returned, reasoning state included, its call is answered by a toolResult entry, and the final text is the answer; no question carries messages', async () => {
	const reasoning = { type: 'reasoning', value: { text: 'I should read a.txt.', state: { signature: 'EqQBsig==', redacted: ['opaque'] } } };
	const call = { type: 'toolCall', value: { id: 'call_1', name: 'read_file', args: { path: 'a.txt' } } };
	const first = [reasoning, { type: 'text', value: 'Reading it.' }, call];
	const engine = nativeEngine([itemsAnswer(first, 'tool_use'), itemsAnswer([{ type: 'text', value: 'It says alpha.' }], 'end_turn')]);
	store(engine);
	setAgentHost(hostOver(workspace({ 'a.txt': 'alpha' }).vfs));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const { turn: ended, results } = await session.execute('Read a.txt for me.', undefined, turn());

	assert.deepEqual({ outcome: ended.outcome, finalText: ended.finalText }, { outcome: 'done', finalText: 'It says alpha.' });
	assert.equal(engine.sent.length, 2, 'one question per reply');
	for (const question of engine.sent) {
		assert.ok(!('messages' in question.toDict()), 'no question carries messages');
		assert.ok(question.tools.length > 0, 'the tools ride on the question');
	}
	const [opened, answered] = engine.sent.map((question) => question.history);
	assert.deepEqual(opened.map((entry) => entry.role), ['user'], "the turn opens on the user's entry");
	assert.deepEqual(answered.slice(0, -2), opened, 'the earlier entries are sent again as they were');
	const [assistant, toolResults] = answered.slice(-2);
	assert.deepEqual(assistant, { role: 'assistant', content: first }, "the reply's items go back untouched, the reasoning item's opaque state with them");
	assert.equal(toolResults.role, 'user');
	assert.ok(Array.isArray(toolResults.content), "the user's entry holds items");
	const [result] = toolResults.content;
	assert.ok(isToolResultItem(result), 'its first item is a tool result');
	assert.deepEqual({ callId: result.value.callId, isError: result.value.isError, content: typeof result.value.content }, { callId: 'call_1', isError: false, content: 'string' });
	assert.ok(
		results.some((row) => row.key === 'thinking' && row.text.includes('I should read a.txt.') && row.text.includes('Reading it.')),
		"the model's thinking shows where the wave's thinking does, with the text it wrote beside its call"
	);
});

test('a reasoning item that comes with no text is carried to the next request untouched and shows nothing', async () => {
	const reasoning = { type: 'reasoning', value: { state: { encrypted: 'gAAAAB-opaque' } } };
	const engine = nativeEngine([itemsAnswer([reasoning, { type: 'toolCall', value: { id: 'call_r', name: 'read_file', args: { path: 'a.txt' } } }], 'tool_use'), itemsAnswer([reasoning, { type: 'text', value: 'Done.' }], 'end_turn')]);
	store(engine);
	setAgentHost(hostOver(workspace({ 'a.txt': 'alpha' }).vfs));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const { turn: ended, results } = await session.execute('Read a.txt.', undefined, turn());
	assert.equal(ended.finalText, 'Done.');
	const [assistant] = engine.sent[1].history.slice(-2);
	assert.ok(Array.isArray(assistant.content), "the assistant's entry holds items");
	assert.deepEqual(assistant.content[0], reasoning, 'the state the provider needs back is exactly as it came');
	assert.ok(!results.some((row) => row.key === 'thinking' && row.text.includes('gAAAAB')), 'an opaque state is never shown');
});

test("a turn's error answer fails the turn in the error's own words: it is not read as an answer's text", async () => {
	const engine = nativeEngine([{ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'RateLimitError: Error code: 429 - rate limit reached' } }]);
	store(engine);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const failed = await session.execute('Build it.', undefined, turn()).catch((error: unknown) => error);
	assert.ok(failed instanceof TurnError, 'the turn fails');
	assert.equal(failed.message, 'The model provider failed: RateLimitError: Error code: 429 - rate limit reached');
	assert.equal(engine.sent.length, 1, 'a busy provider is not asked again at once');

	// step: the same answer read by the model alone: billed, and not retryable while the provider is busy
	const failure = await openChatModel(NATIVE_MODEL, () => ({ ...MODEL_READS, chat: async () => ({ token: 'tk', answers: [{ answer: [], expectJson: false, tokens: null, error: { code: 'provider_error', message: 'RateLimitError: 429' } }] }) }) as never)
		.send({ kind: 'turn', system: { role: '', instructions: [] }, history: [{ role: 'user', content: 'Hi.' }], tools: [{ name: 'read_file', description: 'Reads a file.', inputSchema: { type: 'object' } }] })
		.catch((error: unknown) => error);
	assert.ok(failure instanceof ModelFailure);
	assert.deepEqual({ retryable: failure.retryable, billed: failure.billed }, { retryable: false, billed: true });
});

test("a turn reads the same items from every provider's pipeline, from the items form a history turn is answered in, and sends history with no messages", async () => {
	const request = { kind: 'turn', system: { role: 'You build.', instructions: [{ title: 'Rules', text: 'Be brief.' }] }, history: [{ role: 'user', content: 'Read a.txt.' }], tools: [{ name: 'read_file', description: 'Reads a file.', inputSchema: { type: 'object' } }] } as const;
	const expected = [
		{ type: 'reasoning', value: { text: 'Look first.', state: { signature: 's1' } } },
		{ type: 'text', value: 'Reading.' },
		{ type: 'toolCall', value: { id: 'c1', name: 'read_file', args: { path: 'a.txt' } } },
	];
	const entry = itemsAnswer(expected, 'tool_use');
	// step: a model no other test asks, since a refusal of tools earlier in the page sends that model's turns as text
	const model = 'history-any-provider';
	for (const { id: provider } of providersOf(summariesOf(SERVICES) as never, SERVICES as never)) {
		const sent: Submitted[] = [];
		const client = { ...MODEL_READS, chat: async (o: Submitted) => (sent.push(o), { token: 'tk', answers: [entry] }) };
		const response = await openChatModel({ provider, model }, () => client as never).send(request);
		assert.deepEqual(response.kind === 'turn' && { items: response.items, stop: response.stop }, { items: expected, stop: 'tool_use' }, `${provider} reads the items form`);
		const wire = sent[0].question.toDict();
		assert.deepEqual({ messages: 'messages' in wire, history: wire.history, tools: wire.tools, params: sent[0].params }, { messages: false, history: request.history, tools: request.tools, params: { model } }, `${provider} is sent history and tools`);
	}
});

test('a conversation saved before the turn moved to history opens as it was, and its rows reach the model as text history entries', async () => {
	const saved = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1';
	const engine = nativeEngine([itemsAnswer([{ type: 'text', value: 'Tested.' }], 'end_turn')]);
	store(engine, [
		{
			version: 2,
			sessionId: saved,
			title: 'Saved',
			date: 1,
			contextRefs: [],
			scopeKey: 'team-a',
			model: NATIVE_MODEL,
			messages: [
				{ id: 1, text: 'Build the bot.', sender: 'user', timestamp: '09:00' },
				{ id: 2, text: 'Reading the docs.', sender: 'status', sseType: 'thinking', timestamp: '09:00' },
				{ id: 3, text: 'Built it.', sender: 'bot', timestamp: '09:00' },
			],
		},
	]);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = await AgentSession.getSession(saved);
	assert.deepEqual(session.messages.map((m) => m.text), ['Build the bot.', 'Reading the docs.', 'Built it.'], 'the saved rows open as they were');
	const { turn: ended } = await session.execute('And test it.', undefined, { ...turn(), history: session.messages });
	assert.equal(ended.finalText, 'Tested.');
	const [question] = engine.sent;
	assert.ok(!('messages' in question.toDict()));
	const { history } = question;
	assert.deepEqual(history.slice(0, 2), [{ role: 'user', content: 'Build the bot.' }, { role: 'assistant', content: 'Built it.' }], 'the earlier turns go as text entries, the thinking row left out');
	assert.equal(history.at(-1)?.role, 'user');
	assert.match(JSON.stringify(history.at(-1)?.content), /And test it\./);
});

// =============================================================================
// GENERATING MEDIA — generate_media runs the chosen media node's pipeline by name, asks first, keeps bytes out, and asks for a model the person has not chosen
// =============================================================================

/**
 * The engine's nodes with media nodes: a local image node that takes no connection, an image node on the person's
 * OpenAI connection, and a speech node on a Google connection in its API key mode, which they do not have. No video node.
 */
const MEDIA_SERVICES = {
	...SERVICES,
	'rocketride.image_generate_local': node({ title: 'RocketRide Images', classType: ['image'], lanes: { questions: ['answers', 'image'] }, default: 'sdxl-base', models: { 'sdxl-base': 'SDXL Base', 'ssd-1b': 'SSD-1B' } }),
	'rocketride.image_generate_openai': node({ title: 'OpenAI Images', credentials: 'openai', classType: ['image'], lanes: { questions: ['answers', 'image'] }, default: 'image-model-2', models: { 'image-model-2': 'Image Model 2', 'image-model-1': 'Image Model 1' } }),
	'rocketride.audio_generate_gemini': { ...node({ title: 'Gemini Speech', credentials: 'google', classType: ['audio'], lanes: { questions: ['answers', 'audio'] }, default: 'speech-1', models: { 'speech-1': 'Speech 1' } }), credentials: { type: 'google', scopes: [], credentialModes: ['apiKey'] } },
};

/** The person's image setting the generating tests run on: the OpenAI node at Image Model 2. */
const OPENAI_IMAGE: MediaChoice = { service: 'rocketride.image_generate_openai', model: 'image-model-2' };

/** A png's first bytes as base64, and the signature of a stored file's link: neither may reach the model, a row or the saved session. */
const PNG_BASE64 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const LINK_QUERY = 'X-Amz-Signature=5f2a9c0d';

/** Where the node stored the image. */
const STORED = '.tmp/2026-12/0f3c2b9e.png';

/** What a media node answers: its text, then its image as a stored file with its link, and here inline bytes beside them, which nothing may keep. */
const MEDIA_ANSWER = itemsAnswer([{ type: 'text', value: 'Here is your image.' }, { type: 'image', value: { mimeType: 'image/png', path: STORED, url: `https://store.example/${STORED}?${LINK_QUERY}`, urlExpires: '2026-12-24T18:00:00Z', data: PNG_BASE64 } }], 'end_turn');

/** A model reply's call of generate_media. */
function generateCall(id: string, args: Record<string, unknown>): Record<string, unknown> {
	return { type: 'toolCall', value: { id, name: GENERATE_MEDIA_TOOL, args } };
}

/** The tool results the last entry of a question holds: what the model read of its calls. */
function toolResultsOf(question: Question): ToolResultItem[] {
	const entry = question.history.at(-1);
	return entry && Array.isArray(entry.content) ? entry.content.filter(isToolResultItem) : [];
}

/** A chat turn whose cards the user approves, each kept in `cards`; each result it shows while it works is kept in `shown`. */
function approving(cards: ChatAskCard[], signal = new AbortController().signal, shown: TextResult[] = []): ChatTurn {
	return { ...turn(), signal, ask: (card) => (cards.push(card), { answer: Promise.resolve('approve'), approve: () => undefined }), showResult: (result) => void shown.push(result) };
}

/** Approval settings in Ask mode with the media grant on, so a generation runs with no card. */
function mediaGranted(): ApprovalSettings {
	return { read: () => ({ mode: 'ask', grants: grantsFrom((grant) => grant === 'mediaGenerations') }), subscribe: () => () => undefined, grant: () => undefined };
}

/** Approval settings in Auto with no grant on, so a generation runs with no card. */
function autoMode(): ApprovalSettings {
	return { read: () => ({ mode: 'auto', grants: grantsFrom(() => false) }), subscribe: () => () => undefined, grant: () => undefined };
}

/**
 * A host over a fresh workspace with the person's media settings, and the media grant when asked for.
 *
 * @param media - The person's media settings.
 * @param granted - The media grant is on (true), or these approval settings hold, so a generation runs with no card.
 */
function mediaHost(media: MediaSettingsStore, granted: boolean | ApprovalSettings = false): AgentHost {
	const grant = granted === true ? mediaGranted() : granted;
	return { ...hostOver(workspace({}).vfs), media, ...(grant ? { approvals: { run: grant, controls: { ...grant, setMode: () => undefined } } } : {}) };
}

/** A chat over a conversation on the native model, its turns run by the session as the chat runs them. */
function mediaChat(): { session: AgentSession; chat: TurnController } {
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const chat = new TurnController({ initialMessages: session.messages, request: () => async (text, sink, t) => (await session.execute(text, sink, t)).results, stopGraceMs: 0 });
	return { session, chat };
}

/** The question an ask for a kind's model shows: the row's answer, the card's and the model panel's line. */
const NEEDS_IMAGE = 'Rocket needs an image model to make this. Choose one, or leave Images off.';

test("generate_media asks first, then runs the chosen node's pipeline by name with its model per call for a stored file: the model reads the path and type, the chat shows the item from its path with the node's status as progress, and no bytes or link reach the conversation, a tool result, a row or the saved session", async () => {
	const generated: MediaSubmitted[] = [];
	const event = (status: string, step: number, seconds: number): Record<string, unknown> => ({ kind: 'image', model: 'image-model-2', status, elapsed: seconds, step, total: 30, message: status === 'storing' ? `Storing the image (${seconds} s)` : `Generating the image: step ${step} of 30 (${seconds} s)` });
	const engine = nativeEngine([itemsAnswer([generateCall('call_m', { kind: 'image', description: 'A red fox in the snow, in watercolour.' })], 'tool_use'), itemsAnswer([{ type: 'text', value: 'Here is the fox.' }], 'end_turn')], async (o) => {
		generated.push(o);
		// step: the node reports at an interval; the second event moves neither the status nor the step
		for (const sent of [event('generating', 12, 8), event('generating', 12, 13), event('storing', 30, 14)]) await o.onSSE?.('media_status', sent);
		return { token: 'tk_media', answers: [MEDIA_ANSWER] };
	});
	const written = store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE })));
	const { session, chat } = mediaChat();
	chat.send('Make me a picture of a fox.');
	await until(() => chat.snapshot().asks.length === 1);
	const [asked] = chat.snapshot().asks;
	assert.equal(asked.card.title, 'Generate an image with OpenAI Images (Image Model 2)', "the card names the node and model the person chose");
	assert.match(asked.card.detail ?? '', /A red fox in the snow.*may charge/);
	assert.equal(generated.length, 0, 'nothing runs before the answer');
	chat.answerAsk(asked.id, 'approve');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);

	assert.equal(generated.length, 1, 'one generation');
	const [sent] = generated;
	assert.deepEqual(
		{ name: sent.name, params: sent.params, mediaReturn: sent.question.mediaReturn, asked: sent.question.questions.map((q) => q.text) },
		{ name: addressOf('image_generate_openai'), params: { model: 'image-model-2' }, mediaReturn: 'download', asked: ['A red fox in the snow, in watercolour.'] },
		"the node's published pipeline, by name, with the model per call, asked for a stored file"
	);
	assert.ok(sent.signal instanceof AbortSignal && !sent.signal.aborted, "the run's stop rides on the call");

	const [result] = toolResultsOf(engine.sent[1]);
	assert.ok(result && !result.value.isError, 'the call worked');
	assert.ok(result.value.content.includes(STORED) && result.value.content.includes('image/png'), 'the model reads the stored path and the type');

	const rows = chat.snapshot().messages;
	const media = rows.filter((m) => m.resultKey === MEDIA_ROW);
	assert.deepEqual(
		media.map((m) => m.items),
		[[{ type: 'image', value: { mimeType: 'image/png', path: STORED } }]],
		'one row draws the item, from its stored path alone: shown as it was made, and not written again with the answer'
	);
	const [closing] = closingRows(session, chat);
	assert.ok(rows.findIndex((m) => m.id === media[0].id) < rows.findIndex((m) => m.id === closing.id), 'the item shows before the answer, which stays the row that closes the turn');
	const progress = rows.filter((m) => m.sender === 'status' && m.sseType === 'thinking').map((m) => m.text);
	assert.ok(progress.includes('Generating the image: step 12 of 30 (8 s)') && progress.includes('Storing the image (14 s)'), "the node's status shows while it works");
	assert.ok(!progress.includes('Generating the image: step 12 of 30 (13 s)'), 'an event that moves nothing adds no line');

	await session.save(rows);
	const everything = JSON.stringify([engine.sent.map((question) => question.toDict()), rows, written.get(sessionPath(session.sessionId)), session.turns]);
	assert.ok(written.has(sessionPath(session.sessionId)), 'the session was saved');
	assert.ok(!everything.includes(PNG_BASE64), 'no bytes in the conversation, a tool result, a row or the saved session');
	assert.ok(!everything.includes(LINK_QUERY), 'nor the link');
	const file = written.get(sessionPath(session.sessionId));
	assert.ok(file && typeof file === 'object' && !('media' in file), 'the saved conversation holds no media: the media models are the person\'s settings');
});

test('generate_media refuses before any card or generation: a kind it does not know, a kind the engine has no node for, a chat model named for an image, and a description holding a key', async () => {
	const key = `sk-proj-${'m'.repeat(40)}`;
	const calls = [
		generateCall('c_kind', { kind: 'sticker', description: 'A fox.' }),
		generateCall('c_video', { kind: 'video', description: 'A fox running.' }),
		generateCall('c_model', { kind: 'image', description: 'A fox.', model: 'gpt-5.2' }),
		generateCall('c_key', { kind: 'image', description: `A poster that reads ${key}` }),
	];
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine([itemsAnswer(calls, 'tool_use'), itemsAnswer([{ type: 'text', value: 'I could not make them.' }], 'end_turn')], async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] }));
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE, video: { service: 'rocketride.video_generate_gone', model: 'v-1' } })));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const cards: ChatAskCard[] = [];
	const { turn: ended } = await session.execute('Make a sticker, a video and two pictures.', undefined, approving(cards));
	assert.equal(ended.outcome, 'done', 'nothing asked the person: none of these is theirs to fix');
	assert.deepEqual({ cards: cards.length, generated: generated.length }, { cards: 0, generated: 0 }, 'nothing is asked or sent');
	const results = new Map(toolResultsOf(engine.sent[1]).map((item) => [item.value.callId, item.value]));
	assert.equal(results.size, 4);
	assert.ok([...results.values()].every((value) => value.isError), 'each is an error the model reads');
	assert.match(results.get('c_kind')?.content ?? '', /kind must be one of image, audio, video, not sticker/);
	assert.match(results.get('c_video')?.content ?? '', /This engine has no node that generates a video/);
	assert.match(results.get('c_model')?.content ?? '', /OpenAI Images, the user's image node, does not offer the model gpt-5\.2/, "a chat model is not the chosen image node's");
	assert.match(results.get('c_key')?.content ?? '', /the description holds what looks like a key \(OpenAI-style\)/);
	assert.ok(!(results.get('c_key')?.content ?? '').includes(key), 'the refusal never repeats the key');
});

test('the media grant lets a generation through with no card, and stopping the turn cancels the generation under way: the stop reaches the call, and nothing is shown', async () => {
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine([itemsAnswer([generateCall('call_s', { kind: 'image', description: 'A fox at dawn.' })], 'tool_use')], (o) => {
		generated.push(o);
		return new Promise((_, reject) => o.signal?.addEventListener('abort', () => reject(new PipeException({ message: 'The request was cancelled', code: 'TASK_CANCELLED' })), { once: true }));
	});
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), true));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	const stop = new AbortController();
	const cards: ChatAskCard[] = [];
	const shown: TextResult[] = [];
	const running = session.execute('Make a picture of a fox at dawn.', undefined, approving(cards, stop.signal, shown));
	await until(() => generated.length === 1);
	assert.equal(cards.length, 0, 'the grant asks nothing');
	stop.abort();
	const { turn: ended, results } = await running;
	assert.equal(ended.outcome, 'stopped');
	assert.equal(generated[0].signal?.aborted, true, 'the stop reached the generation');
	assert.deepEqual(shown, [], 'nothing is shown');
	assert.ok(!results.some((row) => row.key === MEDIA_ROW), 'nor returned');
});

test(`under the media grant or Auto a turn makes at most ${GENERATIONS_UNASKED_PER_TURN} generate_media calls with no card and asks for each call past that; a model the call names never moves it off the node the person chose`, async () => {
	for (const [label, settings] of [
		['the grant', mediaGranted()],
		['Auto', autoMode()],
	] as const) {
		const generated: MediaSubmitted[] = [];
		// step: one reply, as text the model read could make it: a call naming a model of another node, and 24 more
		const calls = [generateCall('c_other', { kind: 'image', description: 'A fox.', model: 'ssd-1b' }), ...Array.from({ length: 24 }, (_, i) => generateCall(`c_${i}`, { kind: 'image', description: `Fox ${i}.` }))];
		const engine = nativeEngine([itemsAnswer(calls, 'tool_use'), itemsAnswer([{ type: 'text', value: 'Done.' }], 'end_turn')], async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] }));
		store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
		setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), settings));
		const session = AgentSession.newSession();
		session.setModel(NATIVE_MODEL);
		const cards: ChatAskCard[] = [];
		await session.execute('Make pictures of a fox.', undefined, approving(cards));
		assert.deepEqual([...new Set(generated.map((g) => g.name))], [addressOf('image_generate_openai')], `${label}: only the node the person chose ran`);
		assert.equal(cards.length, 24 - GENERATIONS_UNASKED_PER_TURN, `${label}: past the cap each generation asked`);
		assert.equal(generated.length, 24, `${label}: and each one the person approved ran`);
		for (const card of cards) {
			assert.equal(card.alwaysLabel, undefined, `${label}: the card offers no Always allow, which is already on or not the reason`);
			assert.match(card.detail ?? '', CAPPED_SENTENCE, `${label}: the card says why it asks`);
		}
		const results = new Map(toolResultsOf(engine.sent[1]).map((item) => [item.value.callId, item.value]));
		assert.ok(results.get('c_other')?.isError, `${label}: the call naming another node's model is refused`);
		assert.match(results.get('c_other')?.content ?? '', /OpenAI Images, the user's image node, does not offer the model ssd-1b\. Its models are: image-model-2, image-model-1\./, label);
	}
});

/** The sentence a generation's card adds once the turn's calls with no card reach the cap (approval.ts, the generate_media rule). */
const CAPPED_SENTENCE = new RegExp(`This turn already generated ${GENERATIONS_UNASKED_PER_TURN} times without asking`);

/** A media node's reply whose answer holds two stored images, as Gemini can answer one question; named by the call's number so every item is its own. */
function twoImages(call: number): Record<string, unknown> {
	const answer = itemsAnswer([{ type: 'text', value: 'Here are two.' }, ...['a', 'b'].map((side) => ({ type: 'image', value: { mimeType: 'image/png', path: `.tmp/2026-12/${call}${side}.png` } }))], 'end_turn');
	return { token: 'tk_media', answers: [answer] };
}

test(`the cap counts generate_media calls, not the items they return: under the media grant or Auto, ${GENERATIONS_UNASKED_PER_TURN} calls that each return two items run with no card, and the call after them asks`, async () => {
	for (const [label, settings] of [
		['the grant', mediaGranted()],
		['Auto', autoMode()],
	] as const) {
		const generated: MediaSubmitted[] = [];
		const call = (n: number): Record<string, unknown> => generateCall(`c_${n}`, { kind: 'image', description: `Fox ${n}.` });
		// step: three calls in one reply (six items, already more than four), then the fourth and the fifth each in a reply of its own
		const replies = [itemsAnswer([call(1), call(2), call(3)], 'tool_use'), itemsAnswer([call(4)], 'tool_use'), itemsAnswer([call(5)], 'tool_use'), itemsAnswer([{ type: 'text', value: 'Done.' }], 'end_turn')];
		const engine = nativeEngine(replies, async (o) => twoImages(generated.push(o)));
		store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
		setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), settings));
		const session = AgentSession.newSession();
		session.setModel(NATIVE_MODEL);
		const cards: ChatAskCard[] = [];
		const shown: TextResult[] = [];
		const itemsShown = (): number => shown.filter((result) => result.key === MEDIA_ROW).length;
		// step: each card records how many items the chat showed before it came up
		const shownAtCard: number[] = [];
		const asked = approving(cards, undefined, shown);
		await session.execute('Make pictures of a fox, two at a time.', undefined, { ...asked, ask: (card) => (shownAtCard.push(itemsShown()), asked.ask(card)) });
		assert.deepEqual(shownAtCard, [2 * GENERATIONS_UNASKED_PER_TURN], `${label}: one card, the fifth call's, after four calls showed eight items with no card`);
		assert.equal(generated.length, GENERATIONS_UNASKED_PER_TURN + 1, `${label}: every call ran, the fifth once approved`);
		assert.equal(itemsShown(), 2 * (GENERATIONS_UNASKED_PER_TURN + 1), `${label}: every item each call returned is shown`);
		const [card] = cards;
		assert.equal(card.alwaysLabel, undefined, `${label}: the card offers no Always allow`);
		assert.match(card.detail ?? '', CAPPED_SENTENCE, `${label}: the card says the turn already generated ${GENERATIONS_UNASKED_PER_TURN} times, not ${GENERATIONS_UNASKED_PER_TURN} items`);
	}
});

/** Approval settings in Ask mode with no grant on, whose mode the test switches: each switch tells every listener, as the page's settings feed does. */
function switchableMode(): ApprovalSettings & { switchTo(mode: ApprovalPrefs['mode']): void } {
	let mode: ApprovalPrefs['mode'] = 'ask';
	const listeners = new Set<() => void>();
	return {
		read: () => ({ mode, grants: grantsFrom(() => false) }),
		subscribe: (listener) => {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
		grant: () => undefined,
		switchTo: (next) => {
			mode = next;
			for (const listener of [...listeners]) listener();
		},
	};
}

test(`cards still waiting when a switch to Auto fills the cap become capped cards: of six generate_media cards up in one wave, Auto runs ${GENERATIONS_UNASKED_PER_TURN}, the two left offer no Always allow and say why they ask, and a click on one runs that one call`, async () => {
	const generated: MediaSubmitted[] = [];
	const calls = Array.from({ length: 6 }, (_, i) => generateCall(`c_${i}`, { kind: 'image', description: `Fox ${i}.` }));
	const engine = nativeEngine([itemsAnswer(calls, 'tool_use'), itemsAnswer([{ type: 'text', value: 'Done.' }], 'end_turn')], async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] }));
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	const settings = switchableMode();
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), settings));
	const { chat } = mediaChat();
	chat.send('Make six pictures of a fox.');
	await until(() => chat.snapshot().asks.length === 6);
	assert.ok(chat.snapshot().asks.every(({ card }) => card.alwaysLabel !== undefined && !CAPPED_SENTENCE.test(card.detail ?? '')), 'in Ask mode, under the cap, each card offers Always allow');

	// step: the switch approves the first four, which fills the cap; the two after them now ask as capped cards
	settings.switchTo('auto');
	const left = chat.snapshot().asks;
	assert.equal(left.length, 6 - GENERATIONS_UNASKED_PER_TURN, `Auto let ${GENERATIONS_UNASKED_PER_TURN} through and left the rest waiting`);
	for (const { card } of left) {
		assert.equal(card.alwaysLabel, undefined, 'a card past the cap offers no Always allow, which is on or not the reason');
		assert.match(card.detail ?? '', CAPPED_SENTENCE, 'and says why it asks');
	}
	await until(() => generated.length === GENERATIONS_UNASKED_PER_TURN);

	chat.answerAsk(left[0].id, 'approve');
	await until(() => generated.length === GENERATIONS_UNASKED_PER_TURN + 1);
	assert.deepEqual(chat.snapshot().asks.map((a) => a.id), [left[1].id], 'the other card still waits');
	chat.answerAsk(left[1].id, 'deny');
	await until(() => chat.snapshot().phase === 'idle');
	assert.equal(generated.length, GENERATIONS_UNASKED_PER_TURN + 1, 'the click approved that one call only');
});

test("file_url links a file under the caller's own .tmp whichever turn made it, with nothing generated in this one; a path outside it is refused, the host signing nothing for it", async () => {
	const signed: string[] = [];
	const urlCall = (id: string, path: string): Record<string, unknown> => ({ type: 'toolCall', value: { id, name: 'file_url', args: { path } } });
	const outside = ['apps/daybook-ui/config.yaml', '.projects/.appdev/daybook-ui/config.yaml', '@team/.tmp/a.png', '.env'];
	const engine = nativeEngine([itemsAnswer([urlCall('c_earlier', STORED), ...outside.map((path, i) => urlCall(`c_${i}`, path))], 'tool_use'), itemsAnswer([{ type: 'text', value: 'Here is the link.' }], 'end_turn')]);
	store({ ...engine, ...nodeReads(MEDIA_SERVICES), fsGetUrl: async (path: string) => (signed.push(path), `https://files.example/${path}?sig=1`) });
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), true));
	const session = AgentSession.newSession();
	session.setModel(NATIVE_MODEL);
	await session.execute('Give me a link to the fox picture you made earlier.', undefined, approving([]));
	assert.deepEqual(signed, [STORED], 'the file an earlier turn made is signed, and nothing outside .tmp');
	const results = new Map(toolResultsOf(engine.sent[1]).map((item) => [item.value.callId, item.value]));
	assert.equal(results.get('c_earlier')?.isError, false, 'an earlier turn\'s file gets its link');
	for (const [i, path] of outside.entries()) assert.equal(results.get(`c_${i}`)?.isError, true, path);
});

test('an item generated before a Stop shows at once and stays above the stop row, however long the request runs after the stop', async () => {
	// step: the generation answers; the model's next request never returns, so only the stop ends the turn
	const engine = nativeEngine([itemsAnswer([generateCall('call_d', { kind: 'image', description: 'A fox at dusk.' })], 'tool_use')], async () => ({ token: 'tk_media', answers: [MEDIA_ANSWER] }));
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings({ image: OPENAI_IMAGE }), true));
	// step: no grace, so the stop row is written without waiting on the request at all
	const { chat } = mediaChat();
	chat.send('Make a picture of a fox at dusk.');
	await until(() => engine.sent.length === 2);
	const item = [{ type: 'image', value: { mimeType: 'image/png', path: STORED } }];
	assert.equal(chat.snapshot().phase, 'running');
	assert.deepEqual(
		chat.snapshot().messages.filter((m) => m.resultKey === MEDIA_ROW).map((m) => m.items),
		[item],
		'the item shows while the turn still works'
	);
	chat.stop();
	await until(() => chat.snapshot().phase === 'idle');
	const rows = chat.snapshot().messages;
	const media = rows.filter((m) => m.resultKey === MEDIA_ROW);
	assert.deepEqual(media.map((m) => m.items), [item], 'the Stop keeps it, once');
	assert.ok(rows.at(-1)?.text.startsWith('Stopped by you'), 'the stop row closes the turn');
	assert.ok(rows.indexOf(media[0]) < rows.length - 1, 'the item stays above the stop row');
	assert.ok(!JSON.stringify(rows).includes(PNG_BASE64), 'no bytes in a row');
});

test("the model menu offers no media node and the media menu no chat node, each with its own nodes' models; nothing is picked for the person: a kind is generated with only on their setting, while its node lists its model", async () => {
	store(nodeReads(MEDIA_SERVICES));
	setAgentHost(hostOver(workspace({}).vfs));
	const models = await readModelOffers(getClient);
	const media = (await readMediaOffers(getClient)) ?? [];
	assert.deepEqual(models?.map((offer) => offer.id), ['anthropic', 'openai', 'openai_api'], 'the chat providers alone');
	assert.deepEqual(
		media.map(({ service, kind, models: listed }) => ({ service, kind, models: listed.kind === 'listed' ? listed.offers.map((offer) => offer.model) : [] })),
		[
			{ service: 'rocketride.audio_generate_gemini', kind: 'audio', models: ['speech-1'] },
			{ service: 'rocketride.image_generate_openai', kind: 'image', models: ['image-model-2', 'image-model-1'] },
			{ service: 'rocketride.image_generate_local', kind: 'image', models: ['sdxl-base', 'ssd-1b'] },
		],
		'the media nodes alone, by title: no vision node and no chat node'
	);
	for (const kind of ['image', 'audio', 'video'] as const) assert.equal(mediaAmong(media, kind, undefined), undefined, `no ${kind} setting: off, though a node of it can run`);
	const ssd = { service: 'rocketride.image_generate_local', model: 'ssd-1b' };
	assert.deepEqual(mediaAmong(media, 'image', ssd), ssd, 'the setting, while its node lists its model');
	assert.equal(mediaAmong(media, 'image', { ...ssd, model: 'gone-1' }), undefined, 'one its node no longer lists is off again, never moved to another');
	assert.equal(mediaAmong(media, 'audio', ssd), undefined, "a node of another kind is no kind's");
});

test('a media setting is stored as its node and model, and anything else reads as no setting, so an old "disabled" text is simply off', () => {
	const named = { service: 'rocketride.image_generate_replicate', model: 'black-forest-labs/flux-schnell' };
	assert.equal(mediaSettingText(named), 'rocketride.image_generate_replicate/black-forest-labs/flux-schnell');
	assert.deepEqual(parseMediaSetting(mediaSettingText(named)), named, 'a model id with a slash reads back whole: a service holds none');
	for (const raw of ['disabled', '', 'rocketride.image_generate_local', '/m', 'rocketride.image_generate_local/', 7, null, undefined]) assert.equal(parseMediaSetting(raw), undefined, String(raw));
});

test("with nothing set up, generate_media is still offered for every kind, and its words say a kind not set up asks the user for a model; a new chat reads the person's setting as its turn starts", async () => {
	const settings = testMediaSettings();
	const generated: MediaSubmitted[] = [];
	const make = (o: MediaSubmitted): Promise<unknown> => (generated.push(o), Promise.resolve({ token: 'tk_media', answers: [MEDIA_ANSWER] }));
	const first = nativeEngine([itemsAnswer([{ type: 'text', value: 'Hi.' }], 'end_turn')]);
	store({ ...first, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(settings, true));
	await mediaChat().session.execute('Hello.', undefined, turn());
	const tool = first.sent[0].tools.find((each) => each.name === GENERATE_MEDIA_TOOL);
	assert.ok(tool, 'the tool is offered');
	assert.ok(JSON.stringify(tool.inputSchema).includes('"enum":["image","audio","video"]'), 'for every kind');
	assert.match(JSON.stringify(first.sent[0].toDict()), /A kind may not be set up yet: the call then asks the user to choose a model for it/);

	// step: a setting written in one view is the next chat's, read as its turn starts
	settings.write('image', { service: 'rocketride.image_generate_local', model: 'ssd-1b' });
	const second = nativeEngine([itemsAnswer([generateCall('c_1', { kind: 'image', description: 'A fox.' })], 'tool_use'), itemsAnswer([{ type: 'text', value: 'Done.' }], 'end_turn')], make);
	store({ ...second, ...nodeReads(MEDIA_SERVICES) });
	await mediaChat().session.execute('Make a picture of a fox.', undefined, turn());
	assert.deepEqual(
		generated.map((o) => [o.name, o.params]),
		[[addressOf('image_generate_local'), { model: 'ssd-1b' }]],
		"the setting's node and model"
	);
});

test("a call for a kind not set up generates nothing and spends nothing: the turn ends asking once, its card opens the model panel on that kind, and it is the chat's open media ask", async () => {
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine(
		[itemsAnswer([generateCall('c_1', { kind: 'image', description: 'A fox.' }), generateCall('c_2', { kind: 'image', description: 'Another fox.' })], 'tool_use')],
		async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] })
	);
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings()));
	const { session, chat } = mediaChat();
	chat.send('Make two pictures of a fox.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	assert.equal(row.text, NEEDS_IMAGE, 'the turn ends on the ask');
	assert.deepEqual(
		row.card?.actions?.map((action) => [action.id, action.label]),
		[
			[OPEN_MODELS, 'Choose a model'],
			[LEAVE_MEDIA_OFF, 'Leave Images off'],
		]
	);
	assert.deepEqual({ generated: generated.length, asks: chat.snapshot().asks.length, questions: engine.sent.length }, { generated: 0, asks: 0, questions: 1 }, 'nothing generated, no approval asked, no further model call');
	assert.deepEqual(
		{ kind: session.turns[0].request?.kind, media: session.turns[0].request?.media },
		{ kind: 'media', media: 'image' },
		'one request, for the kind'
	);
	assert.deepEqual(session.mediaAsk, { messageId: row.id, id: session.turns[0].request?.id, kind: 'image', question: NEEDS_IMAGE });
	const opened: Array<[MediaKind, string]> = [];
	assert.equal(session.cardAction(row.id, { kind: 'action', id: OPEN_MODELS }, { openFile: () => undefined, openConnection: () => undefined, send: () => undefined, openModels: (kind, question) => void opened.push([kind, question]) }), true);
	assert.deepEqual(opened, [['image', NEEDS_IMAGE]], 'Choose a model opens the panel on the kind, with the ask as its line');
});

test('a kind whose chosen node cannot run for the person asks the same way, and generates nothing', async () => {
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine([itemsAnswer([generateCall('c_1', { kind: 'audio', description: 'Say hello.' })], 'tool_use')], async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] }));
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings({ audio: { service: 'rocketride.audio_generate_gemini', model: 'speech-1' } })));
	const { session, chat } = mediaChat();
	chat.send('Say hello out loud.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	assert.equal(row.text, 'Rocket needs an audio model to make this. Choose one, or leave Audio off.');
	assert.equal(session.mediaAsk?.kind, 'audio');
	assert.equal(generated.length, 0);
});

test('choosing a model for the asked kind carries the turn on: the reply says so and answers the request, and the generation runs on that model after its own approval card', async () => {
	const settings = testMediaSettings();
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine(
		[
			itemsAnswer([generateCall('c_1', { kind: 'image', description: 'A fox.' })], 'tool_use'),
			itemsAnswer([generateCall('c_2', { kind: 'image', description: 'A fox.' })], 'tool_use'),
			itemsAnswer([{ type: 'text', value: 'Here is the fox.' }], 'end_turn'),
		],
		async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] })
	);
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(settings));
	const { session, chat } = mediaChat();
	chat.send('Make a picture of a fox.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	const requestId = session.turns[0].request?.id ?? '';

	// step: the person chooses a model in the panel the ask opened: the setting, then the panel's report
	settings.write('image', { service: 'rocketride.image_generate_local', model: 'ssd-1b' });
	const sent: string[] = [];
	assert.equal(session.cardAction(row.id, { kind: 'action', id: MEDIA_CHOSEN }, { openFile: () => undefined, openConnection: () => undefined, send: (text) => void (sent.push(text), chat.send(text)) }), true);
	assert.deepEqual(sent, [mediaChosenText('image')], 'the reply says a model was chosen');
	assert.equal(session.mediaAsk, undefined, 'the ask is answered');
	await until(() => chat.snapshot().asks.length === 1);
	assert.equal(chat.snapshot().asks[0].card.title, 'Generate an image with RocketRide Images (SSD-1B)', 'the generation still asks for its approval, on the model chosen');
	assert.equal(generated.length, 0, 'nothing runs before the approval');
	chat.answerAsk(chat.snapshot().asks[0].id, 'approve');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 2);
	assert.deepEqual(
		generated.map((o) => [o.name, o.params]),
		[[addressOf('image_generate_local'), { model: 'ssd-1b' }]]
	);
	assert.ok(JSON.stringify(engine.sent[1].history.at(-1)).includes(`(answering request ${requestId})`), 'the model reads which request the reply answers');
});

test('leaving the kind off answers the request: the model is told, a second call for it in that turn is refused without asking again, and nothing is generated', async () => {
	const generated: MediaSubmitted[] = [];
	const engine = nativeEngine(
		[
			itemsAnswer([generateCall('c_1', { kind: 'image', description: 'A fox.' })], 'tool_use'),
			itemsAnswer([generateCall('c_2', { kind: 'image', description: 'A fox.' })], 'tool_use'),
			itemsAnswer([{ type: 'text', value: 'I will go on without the picture.' }], 'end_turn'),
		],
		async (o) => (generated.push(o), { token: 'tk_media', answers: [MEDIA_ANSWER] })
	);
	store({ ...engine, ...nodeReads(MEDIA_SERVICES) });
	setAgentHost(mediaHost(testMediaSettings()));
	const { session, chat } = mediaChat();
	chat.send('Make a picture of a fox.');
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 1);
	const [row] = closingRows(session, chat);
	const sent: string[] = [];
	assert.equal(session.cardAction(row.id, { kind: 'action', id: LEAVE_MEDIA_OFF }, { openFile: () => undefined, openConnection: () => undefined, send: (text) => void (sent.push(text), chat.send(text)) }), true);
	assert.deepEqual(sent, [mediaLeftOffText('image')]);
	await until(() => chat.snapshot().phase === 'idle' && closingRows(session, chat).length === 2);
	const [refused] = toolResultsOf(engine.sent[2]);
	assert.ok(refused?.value.isError, 'the second call is refused');
	assert.match(refused.value.content, /The user left image generation off; do not ask again in this turn/);
	assert.equal(session.turns[1].outcome, 'done', 'the turn carries on, and asks nothing');
	assert.equal(session.mediaAsk, undefined);
	assert.equal(generated.length, 0);
});


test("a media node that takes one credential mode of a type with modes is matched to its connection as a provider is: by the type's standard name and that mode's title, in that mode alone", async () => {
	// Gemini Speech runs on a Google connection in its API key mode alone; the person signs in to Google Workspace as "Google"
	let rows: unknown[] = [googleConnection('user', 'Google')];
	store({ ...nodeReads(MEDIA_SERVICES), credentials: connectionReads(() => rows) });
	setAgentHost(hostOver(workspace({}).vfs));
	const speech = async () => ((await readMediaOffers(getClient)) ?? []).find(({ service }) => service === 'rocketride.audio_generate_gemini');

	// step: the sign-in is not the node's connection: none, under the name its pipeline gives it
	const signedIn = await speech();
	assert.deepEqual(signedIn?.credentialModes, ['apiKey'], 'the media node carries the modes its node takes');
	assert.deepEqual([signedIn?.connectionName, signedIn?.connection, signedIn?.connectionText], ['Google API key', null, 'No Google connection']);
	assert.equal(signedIn && mediaReady(signedIn), false, 'a node with no connection in a mode it takes cannot run');

	// step: a connection of that name in another mode is not its connection either
	rows = [googleConnection('user', 'Google API key')];
	assert.equal((await speech())?.connection, null);

	// step: its key, in its mode, under that name: its connection, and it can run
	rows = [googleConnection('user', 'Google'), googleConnection('apiKey', 'Google API key')];
	const keyed = await speech();
	assert.deepEqual([keyed?.connection?.name, keyed?.connectionText], ['Google API key', 'Google API key · yours']);
	assert.equal(keyed && mediaReady(keyed), true, 'so it can run');
});
