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
// AGENT TESTS — a conversation stays in its team, keys stay out of saves, the
// step and cost limits pause a turn, Undo never loses or overwrites work, and a
// turn reports what it did with no user content
// =============================================================================

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';

import type { ChatMessage } from 'shell';
import { TurnController } from 'shell/src/components/chat/turns/turnController';
import type { ChatTurn } from 'shell/src/components/chat/types';
import { CachedVfs } from 'shell/src/modules/explorer/CachedVfs';
import type { IVirtualFileSystem } from 'shell/src/modules/explorer/types';

import { agentConnectionsSection, PipeException } from 'rocketride';
import { StagedFileSystem } from '../vfs/stagedFileSystem';
import { AgentSession } from './agent';
import { grantsFrom, setAgentHost, type AgentHost, type AgentLimits, type ApprovalSettings } from './host';
import { DEFAULT_MODEL, ModelFailure, PROVIDER_IDS } from './model';
import { openChatModel, readModelOffers } from './modelEngine';
import { PRICES } from './usage';
import type { AgentSessionFile } from './sessions';
import { FilesystemTools } from './toolkits/filesystem';
import type { UndoRecord } from './toolkits/undo';
import { CONTINUE, CONTINUE_TEXT, OPEN_CONNECTIONS, TurnError, UNDO, usageMeta } from './turn';

// =============================================================================
// HELPERS
// =============================================================================

/** What a node without native tool calling answers a turn question with, before any provider call. */
const TOOLS_UNSUPPORTED = { answers: [{ error: { code: 'tools_unsupported', message: 'this node has no native tool calling' } }] };

/** What a model send hands submit(). */
interface Submitted {
	pipeline: { project_id: string; parameters?: Record<string, string>; components: Array<{ id: string; provider: string; config: Record<string, unknown> }> };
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

/** A host in team a over a workspace, with the given limits. */
function hostOver(vfs: StagedFileSystem, limits: AgentLimits = { steps: 60, costUsd: 2 }): AgentHost {
	return { ...hostIn('team-a'), vfs, limits: { read: () => limits } };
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
// LIMITS
// =============================================================================

test('at the step limit the turn plans no more, answers with the best effort, and pauses for Continue', async () => {
	const read = planReply(['read_file', { path: 'a.txt' }]);
	store(scripted([read, read, 'I read a.txt twice; the rest is left.']));
	setAgentHost(hostOver(workspace({ 'a.txt': 'alpha' }).vfs, { steps: 2, costUsd: 0 }));
	const { turn: ended } = await AgentSession.newSession().execute('Read a lot.', undefined, turn());
	assert.deepEqual({ outcome: ended.outcome, reason: ended.reason, waves: ended.usage.waves, finalText: ended.finalText, request: ended.request?.kind }, { outcome: 'needs_input', reason: 'limited', waves: 2, finalText: 'I read a.txt twice; the rest is left.', request: 'continue' });
});

test('a request that could pass the cost limit is never sent, and the turn pauses for Continue, even in Auto', async () => {
	const replies = [planReply(['read_file', { path: 'a.txt' }])];
	store(scripted(replies));
	const auto: ApprovalSettings = { read: () => ({ mode: 'auto', grants: grantsFrom(() => false) }), subscribe: () => () => undefined, grant: () => undefined };
	setAgentHost({ ...hostIn('team-a'), limits: { read: () => ({ steps: 60, costUsd: 0.01 }) }, approvals: { run: auto, controls: { ...auto, setMode: () => undefined } } });
	const { turn: ended } = await AgentSession.newSession().execute('Read the files.', undefined, turn());
	assert.equal(replies.length, 1, 'no model request was sent: neither the plan nor the best-effort summary');
	assert.deepEqual({ outcome: ended.outcome, reason: ended.reason, request: ended.request?.kind }, { outcome: 'needs_input', reason: 'cost_limit', request: 'continue' });
});

test('a model with no known price pauses at the limit too, and no invented dollar figure is shown', async () => {
	const replies = [planReply(['read_file', { path: 'a.txt' }])];
	store(scripted(replies));
	setAgentHost(hostOver(workspace({}).vfs, { steps: 60, costUsd: 0.01 }));
	const session = AgentSession.newSession();
	session.setModel({ provider: 'openai', model: 'model-with-no-row' });
	const { turn: ended } = await session.execute('Read the files.', undefined, turn());
	assert.equal(replies.length, 1, 'no model request was sent');
	assert.deepEqual({ reason: ended.reason, cost: ended.usage.cost, request: ended.request?.kind }, { reason: 'cost_limit', cost: undefined, request: 'continue' });
	assert.ok(!/est\./.test(ended.finalText), ended.finalText);
});

// =============================================================================
// UNDO — the latest turn's file changes, put back or refused
// =============================================================================

/** The bot rows that close turns, as the chat shows them with their cards. */
function closingRows(session: AgentSession, chat: TurnController): ChatMessage[] {
	return session.decorate(chat.snapshot().messages).filter((m) => m.card);
}

/** Waits for a condition, a tick at a time. */
async function until(ready: () => boolean): Promise<void> {
	for (let i = 0; i < 5000 && !ready(); i++) await new Promise((resolve) => setImmediate(resolve));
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
	const press = { openFile: () => undefined, openVariables: () => undefined, openSettings: () => undefined, send: () => undefined, note: (text: string) => void notes.push(text) };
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
// THE MODEL'S CONNECTION — none chosen, a refused key, and one pipeline per provider
// =============================================================================

/**
 * An engine as connections behave on it: a control holds the key its connection had when it started
 * or was last restarted, and a submit of a running pipeline is answered by its control. A key that is
 * not 'good' is refused. Its models have no native tool calling, which the node decides before the key is used.
 */
function connectedEngine(key: { now: string }, replies: string[]): Record<string, unknown> & { started: Submitted[]; restarted: string[] } {
	const controls = new Map<string, string>();
	const started: Submitted[] = [];
	const restarted: string[] = [];
	return {
		started,
		restarted,
		submit: async (o: Submitted) => {
			const token = `tk_${o.pipeline.project_id}`;
			if (!controls.has(token)) {
				controls.set(token, key.now);
				started.push(o);
			}
			if (isTurn(o)) return { token, ...TOOLS_UNSUPPORTED };
			return { token, answers: [controls.get(token) === 'good' ? replies.shift() : "**LLM error** — AuthenticationError: Error code: 401 - {'error': {'message': 'invalid x-api-key'}}"] };
		},
		restart: async ({ token }: { token: string }) => {
			if (!controls.has(token)) throw new Error('Access denied: not your control, or it no longer exists');
			controls.set(token, key.now);
			restarted.push(token);
		},
	};
}

/** What submit() throws when the run's node has no connection to use. */
const authRequired = (pipelineKey?: string): PipeException => new PipeException({ message: 'llm_1 has no connection to use', code: 'TASK_AUTH_REQUIRED', ...(pipelineKey ? { pipelineKey } : {}) });

test("with no connection the turn ends on the connection card: Choose connections opens the agent's page, and Continue sends the reply", async () => {
	let submits = 0;
	store({
		submit: async () => {
			submits++;
			throw authRequired('dev:rocket-agent-anthropic');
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
	const press = { openFile: () => undefined, openVariables: () => undefined, openSettings: (section: string) => void opened.push(section), send: (text: string) => void sent.push(text) };
	assert.equal(session.cardAction(row.id, { kind: 'action', id: OPEN_CONNECTIONS }, press), true);
	assert.deepEqual(opened, [agentConnectionsSection('dev:rocket-agent-anthropic')]);
	assert.equal(session.cardAction(row.id, { kind: 'action', id: CONTINUE }, press), true);
	assert.deepEqual(sent, [CONTINUE_TEXT]);
});

test("a server refusal with a code, such as out of credit, is sent once, keeps nothing on the meter, and the turn shows the server's own words", async () => {
	const refusal = 'Out of credits: add capacity on the Billing page (dev:rocket-agent-anthropic)';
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

test('a refusal a restarted control repeats ends on the refused card, and after the fix Continue restarts the control, which answers', async () => {
	const key = { now: 'wrong' };
	const engine = connectedEngine(key, [doneReply('Answered.')]);
	store(engine);
	setAgentHost(hostOver(workspace({}).vfs));
	const session = AgentSession.newSession();
	const { turn: refused } = await session.execute('Build it.', undefined, turn());
	assert.deepEqual(engine.restarted, ['tk_rocket-agent-anthropic'], 'the refusal was tried once more after the control read its connection again');
	assert.deepEqual({ outcome: refused.outcome, kind: refused.request?.kind, section: refused.request?.section }, { outcome: 'needs_input', kind: 'connection', section: agentConnectionsSection('dev:rocket-agent-anthropic') });
	assert.match(refused.finalText, /^Anthropic refused the key in the agent's connection\. Fix it in Agent Connections, then press Continue\.$/);
	// step: the running control still holds the wrong key, so the fix only shows once the fresh try restarts it
	key.now = 'good';
	const { turn: fixed } = await session.execute(CONTINUE_TEXT, undefined, turn());
	assert.equal(engine.restarted.length, 2);
	assert.equal(engine.started.length, 1, 'every send ran on the one control, which was restarted in place and never stopped');
	assert.deepEqual({ outcome: fixed.outcome, finalText: fixed.finalText }, { outcome: 'done', finalText: 'Answered.' });
});

test("a provider's models share one pipeline that holds no key and takes the model per call; a refusal naming no agent points at the provider's", async () => {
	const question = { role: '', instructions: [], history: [], goals: [], context: [], question: 'Hi.', expectJson: false, cachePrefix: false };
	for (const { provider, title, models } of await readModelOffers(() => ({ credentials: { agents: async () => [] } }) as never)) {
		const picked = models.slice(0, 2).map(({ model }) => model);
		const sent: Submitted[] = [];
		const client = { submit: async (o: Submitted) => (sent.push(o), { token: 'tk', answers: ['Hello.'] }) };
		for (const model of picked) await openChatModel({ provider, model }, () => client as never).send({ kind: 'text', spec: question });
		const [first, second] = sent;
		assert.deepEqual(
			sent.map((o) => o.params),
			picked.map((model) => ({ model }))
		);
		assert.deepEqual(second.pipeline, first.pipeline, 'a model switch sends the same pipeline');
		assert.deepEqual({ project: first.pipeline.project_id, parameters: first.pipeline.parameters }, { project: `rocket-agent-${provider}`, parameters: { model: `llm_${provider}_1.model` } });
		assert.doesNotMatch(JSON.stringify(first.pipeline), /apikey|ROCKETRIDE_/, 'the pipeline names no key');
		assert.deepEqual({ mimetype: first.mimetype, questions: JSON.parse(first.data).questions }, { mimetype: 'application/rocketride-question', questions: [{ text: 'Hi.' }] });
		const failure = await openChatModel({ provider, model: picked[0] }, () => ({ submit: async () => Promise.reject(authRequired()) }) as never)
			.send({ kind: 'text', spec: question })
			.catch((error: unknown) => error);
		assert.ok(failure instanceof ModelFailure);
		assert.deepEqual({ retryable: failure.retryable, billed: failure.billed, key: failure.key }, { retryable: false, billed: false, key: { state: 'missing', provider: title, section: agentConnectionsSection(`dev:rocket-agent-${provider}`) } });
	}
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
	assert.deepEqual({ cost: first.usage.cost, uncounted: first.usage.uncounted }, { cost: undefined, uncounted: 1 }, 'a reply with no counts shows no dollar figure and is counted as uncounted');
	assert.match(usageMeta(first), /1 request not counted/);
});

test("the picker reads each provider's connection from the agents list, and offers only the node's own models, each with a price", async () => {
	const agent = (provider: string, choices: Record<string, unknown>) => ({ key: `dev:rocket-agent-${provider}`, name: `rocket-agent-${provider}`, nodes: [{ nodeId: `llm_${provider}_1`, title: 'LLM', type: provider, scopes: [], choices: { teams: {}, ...choices } }] });
	const read = (agents: () => Promise<unknown[]>) => readModelOffers(() => ({ credentials: { agents } }) as never);
	const connections = async (agents: () => Promise<unknown[]>) => Object.fromEntries((await read(agents)).map((offer) => [offer.provider, offer.connection]));
	assert.deepEqual(await connections(async () => [agent('anthropic', { user: 'c1' }), agent('openai', {})]), { anthropic: 'chosen', openai: 'missing' });
	assert.deepEqual(await connections(async () => [agent('openai', { teams: { t1: 'c2' } })]), { anthropic: 'unknown', openai: 'chosen' }, 'an agent that never ran is not listed');
	assert.deepEqual(
		await connections(async () => {
			throw new Error('offline');
		}),
		{ anthropic: 'unknown', openai: 'unknown' }
	);
	const offers = await read(async () => []);
	assert.deepEqual(
		offers.map((offer) => [offer.provider, offer.section]),
		PROVIDER_IDS.map((provider) => [provider, agentConnectionsSection(`dev:rocket-agent-${provider}`)])
	);
	for (const { provider, models } of offers) {
		const services = readFileSync(path.join(__dirname, `../../../../../nodes/src/nodes/llm_${provider}/services.json`), 'utf8');
		assert.ok(models.length > 0, provider);
		for (const { model } of models) {
			assert.ok(services.includes(`"${model}": {`), `${model} is a model of llm_${provider}`);
			assert.ok(
				PRICES.some((row) => row.model === model),
				`${model} has a price`
			);
		}
	}
});

// =============================================================================
// THE CONVERSATION'S MODEL
// =============================================================================

test("a conversation keeps its model: a turn asks it, it is saved with it, and another conversation's pick does not move it; a model no longer offered reads as the default", async () => {
	const openai = { provider: 'openai', model: 'gpt-5.4' } as const;
	const opus = { provider: 'anthropic', model: 'claude-opus-5' } as const;
	const engine = connectedEngine({ now: 'good' }, [doneReply('Answered.')]);
	const written = store(engine, [
		{ version: 2, sessionId: MODEL_SESSION, title: 'Old save', date: 1, contextRefs: [], messages: [], scopeKey: 'team-a', model: openai },
		{ version: 2, sessionId: DROPPED_MODEL_SESSION, title: 'Older save', date: 1, contextRefs: [], messages: [], scopeKey: 'team-a', model: { provider: 'openai', model: 'gpt-6-1-sol' } },
	]);
	let last = { ...DEFAULT_MODEL };
	setAgentHost({ ...hostOver(workspace({}).vfs), lastModel: { read: () => last, write: (choice) => void (last = choice as typeof last) } });
	assert.deepEqual((await AgentSession.getSession(DROPPED_MODEL_SESSION)).model, DEFAULT_MODEL);
	const stored = await AgentSession.getSession(MODEL_SESSION);
	// step: a pick in one conversation is what the next new one starts from, and nothing else
	AgentSession.newSession().setModel(opus);
	assert.deepEqual(stored.model, openai);
	assert.deepEqual(AgentSession.newSession().model, opus);
	assert.equal(written.size, 0, 'a conversation with no file gets none from a pick');
	const { turn: ended } = await stored.execute('Build it.', undefined, turn());
	const [sent] = engine.started;
	assert.deepEqual({ node: sent.pipeline.components[1].provider, model: sent.params.model, asked: ended.model }, { node: 'llm_openai', model: 'gpt-5.4', asked: 'gpt-5.4' });
	await stored.save(stored.messages);
	assert.deepEqual((written.get(sessionPath(MODEL_SESSION)) as AgentSessionFile).model, openai);
	// step: a stored conversation saves its own pick at once
	stored.setModel(opus);
	await until(() => (written.get(sessionPath(MODEL_SESSION)) as AgentSessionFile).model?.model === opus.model);
});

// =============================================================================
// WHAT A TURN REPORTS
// =============================================================================

test('a turn reports its end, each model request and each tool call, priced from real counts, with no user content', async () => {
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
	const requests = events.filter(([event]) => event === 'agent_model:request').reduce((sum, [, props]) => sum + (typeof props.usd === 'number' ? props.usd : 0), 0);
	assert.ok(requests > 0, 'the text answers were priced from their counts');
	assert.deepEqual({ card: ended.usage.cost?.usd, end: end.usd, uncounted: end.uncounted }, { card: requests, end: requests, uncounted: 0 }, 'the card, the turn end and the requests read one meter');
	assert.ok(
		events.every(([, props]) => props.turn_id === ended.turnId && props.conversation_id === session.sessionId && props.model === 'claude-sonnet-5-5'),
		'every event carries the turn, the conversation and the model'
	);
	assert.doesNotMatch(JSON.stringify(events), /secret-plan|launch codes|Read it|for me/, 'no path, content, reply or request reaches an event');
});
