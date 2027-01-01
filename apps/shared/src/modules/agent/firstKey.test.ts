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
// FIRST KEY TESTS — a person with no model connection is asked for a key, their
// message is kept and sent once the key is added, and a key pasted into the chat
// is offered as a connection without reaching the model or the saved conversation
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { TurnController } from 'shell';
import type { ChatMessage } from 'shell';

import { AgentSession } from './agent';
import { setAgentHost, type AgentHost } from './host';
import type { AgentSessionFile } from './sessions';

// =============================================================================
// HELPERS
// =============================================================================

/** A provider's chat node as `getService(name)` serves it: its models, and the connection type it takes. */
function node(title: string, credentials: string, models: Record<string, string>, fallback: string): Record<string, unknown> {
	return {
		title,
		classType: ['llm'],
		lanes: { questions: ['answers'] },
		properties: [{ name: 'model', path: 'model', type: 'string', default: fallback, enum: Object.fromEntries(Object.entries(models).map(([id, name]) => [id, { title: name, properties: [] }])) }],
		credentials: { type: credentials, scopes: [] },
	};
}

/** The engine's provider nodes: Anthropic, OpenAI, and Gemini, which runs on a Google connection in its API key mode alone. */
const SERVICES: Record<string, Record<string, unknown>> = {
	'rocketride.llm_anthropic': node('Anthropic', 'anthropic', { 'claude-sonnet-5-5': 'Claude Sonnet 5.5' }, 'claude-sonnet-5-5'),
	'rocketride.llm_openai': node('OpenAI', 'openai', { 'gpt-5.2': 'GPT-5.2' }, 'gpt-5.2'),
	'rocketride.llm_gemini': { ...node('Gemini', 'google', { 'models/gemini-3.1-pro-preview': 'Gemini 3.1 Pro Preview' }, 'models/gemini-3.1-pro-preview'), credentials: { type: 'google', scopes: [], credentialModes: ['apiKey'] } },
};

/** Google's credential modes: a person's sign-in, and a Gemini API key. */
const GOOGLE_MODES = {
	user: { title: 'Sign in as a user', properties: [{ name: 'grant', path: 'user.grant', type: 'oauth2' }] },
	apiKey: { title: 'API key', properties: [{ name: 'apikey', path: 'apiKey.apikey', type: 'string', secret: true }] },
};

/** The connection types the server serves. */
const TYPES = [
	{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', description: '', fields: [] },
	{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', description: '', fields: [] },
	{ type: 'google', label: 'Google', standardName: 'Google', description: '', fields: [{ name: 'credentialMode', path: 'credentialMode', type: 'string', default: 'user', enum: GOOGLE_MODES }] },
];

/** A ready connection of the person's own, as `credentials.list()` gives it. */
function mine(type: string, name: string): Record<string, unknown> {
	return { id: `user-${type}`, scope: 'user', scopeId: 'u1', scopeName: 'u1', type, name, origin: '', status: 'active', fields: {}, scopes: [], createdAt: null, updatedAt: null, canEdit: true, used: true };
}

/** Where a conversation is saved. */
const sessionPath = (sessionId: string): string => `.agents/first-key.test/${sessionId}.json`;

/**
 * A client with the engine's provider nodes, the person's connections as `rows` gives them, and a model
 * that answers every text question with `answer`. Each model send is counted in `submits`, and every write is kept.
 */
function client(rows: () => Array<Record<string, unknown>>, answer = JSON.stringify({ thought: 'done', done: true, answer: 'Answered.' })): { submits: string[]; written: Map<string, unknown> } {
	const submits: string[] = [];
	const written = new Map<string, unknown>();
	(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
		fsReadString: async () => {
			throw new Error('File not found');
		},
		fsReadJson: async () => {
			throw new Error('File not found');
		},
		fsWriteJson: async (path: string, value: unknown) => {
			written.set(path, value);
		},
		fsReadJsonVersioned: async () => {
			throw new Error('File not found');
		},
		fsWriteJsonVersioned: async (path: string, value: unknown) => {
			written.set(path, value);
		},
		getServices: async () => ({ services: Object.fromEntries(Object.entries(SERVICES).map(([name, definition]) => [name, { ...definition, properties: undefined }])) }),
		getService: async (name: string) => SERVICES[name],
		credentials: { types: async () => TYPES, list: async () => rows() },
		chat: async (o: { question: { toDict(): Record<string, unknown> } }) => {
			const sent = o.question.toDict();
			submits.push(JSON.stringify(sent));
			// a native turn (it names tools) is refused before any provider call, so the text question follows
			if ('tools' in sent) return { token: 'tk', answers: [{ error: { code: 'tools_unsupported', message: 'none' } }] };
			return { token: 'tk', answers: [answer] };
		},
	};
	AgentSession.configure('first-key.test');
	return { submits, written };
}

/** A host with no workspace and no last pick. */
function host(): AgentHost {
	return { vfs: undefined as never, scopeKey: '', scaffoldApp: async () => ({ appId: 'x', folder: 'x-ui' }), packApp: async () => new Uint8Array(), devSession: () => null, leasePreview: async () => ({ ok: false, why: 'none' }) };
}

/** The chat the Agent tab drives over a session. */
function chatOf(session: AgentSession): TurnController {
	return new TurnController({ initialMessages: session.messages, request: () => async (text, sink, turn) => (await session.execute(text, sink, turn)).results, stopGraceMs: 0 });
}

/** Waits for a condition, a tick at a time, for up to 10 s. */
async function until(ready: () => boolean): Promise<void> {
	const deadline = performance.now() + 10_000;
	while (!ready() && performance.now() < deadline) await new Promise((resolve) => setImmediate(resolve));
	assert.ok(ready(), 'the condition never came true');
}

/** The bot rows that close a turn, as the chat shows them. */
function closing(session: AgentSession, chat: TurnController): ChatMessage[] {
	return session.decorate(chat.snapshot().messages).filter((m) => m.sender === 'bot' && !m.resultKey);
}

/** What a card press may do, recording what it sends and the keys it is asked to save. */
function presses(): { sent: string[]; saved: Array<[type: string, key: string]>; handlers: Parameters<AgentSession['cardAction']>[2] } {
	const sent: string[] = [];
	const saved: Array<[type: string, key: string]> = [];
	const handlers = {
		openFile: () => undefined,
		openConnection: () => undefined,
		send: (text: string) => void sent.push(text),
		saveKey: async (type: string, key: string) => void saved.push([type, key]),
	};
	return { sent, saved, handlers };
}

// =============================================================================
// NO MODEL CONNECTION: THE KEY CARD
// =============================================================================

test("a first message with no model connection asks for a key in the chat, keeps the message, and sends nothing to a model", async () => {
	const { submits } = client(() => []);
	setAgentHost(host());
	const session = AgentSession.newSession();
	const chat = chatOf(session);
	chat.send('What can you do?');
	await until(() => chat.snapshot().phase === 'idle' && closing(session, chat).length === 1);
	const [row] = closing(session, chat);
	assert.equal(row.text, 'To answer, I need a model key.');
	assert.equal(row.isError, undefined, 'no error row');
	assert.equal(row.body?.kind, 'model-key', 'the row draws the key card');
	assert.deepEqual(
		chat.snapshot().messages.filter((m) => m.sender === 'user').map((m) => m.text),
		['What can you do?'],
		'the message is kept'
	);
	assert.equal(submits.length, 0, 'nothing reached a model');
});

test('once the key is added the kept message is sent, once', async () => {
	let rows: Array<Record<string, unknown>> = [];
	client(() => rows);
	setAgentHost(host());
	const session = AgentSession.newSession();
	const chat = chatOf(session);
	chat.send('What can you do?');
	await until(() => chat.snapshot().phase === 'idle' && closing(session, chat).length === 1);
	const [row] = closing(session, chat);
	rows = [mine('anthropic', 'Anthropic')];
	const { sent, handlers } = presses();
	assert.equal(session.cardAction(row.id, { kind: 'action', id: 'key-added' }, handlers), true);
	assert.equal(session.cardAction(row.id, { kind: 'action', id: 'key-added' }, handlers), false, 'a second report sends nothing');
	assert.deepEqual(sent, ['What can you do?']);
});

test('a connection card the key was added from carries on by itself with Continue, once', async () => {
	let refused = 0;
	client(() => [mine('anthropic', 'Anthropic')]);
	const base = (globalThis as { __shellTestClient?: Record<string, unknown> }).__shellTestClient!;
	base.chat = async () => {
		refused++;
		throw Object.assign(new Error('refused'), { code: 'TASK_AUTH_REQUIRED', missing: [{ node: 'llm_anthropic_1', type: 'anthropic', label: 'Anthropic', name: 'Anthropic', reason: 'connection_disabled', text: 'Anthropic (yours) is disabled' }] });
	};
	setAgentHost(host());
	const session = AgentSession.newSession();
	const chat = chatOf(session);
	chat.send('Build it.');
	await until(() => chat.snapshot().phase === 'idle' && closing(session, chat).length === 1);
	const [row] = closing(session, chat);
	assert.equal(refused, 1);
	const { sent, handlers } = presses();
	assert.equal(session.cardAction(row.id, { kind: 'action', id: 'key-added' }, handlers), true);
	assert.equal(session.cardAction(row.id, { kind: 'action', id: 'key-added' }, handlers), false);
	assert.deepEqual(sent, ['Continue.']);
});

// =============================================================================
// A PASTED KEY
// =============================================================================

test('a key pasted into the chat never reaches a model or the saved conversation, and one press saves it as that provider\'s connection', async () => {
	const key = `sk-ant-api03-${'k'.repeat(40)}`;
	const { submits, written } = client(() => []);
	setAgentHost(host());
	const session = AgentSession.newSession();
	const chat = chatOf(session);
	chat.send(session.screen(`here is my key ${key}`).text);
	await until(() => chat.snapshot().phase === 'idle' && closing(session, chat).length === 1);
	await session.save(chat.snapshot().messages);
	const [row] = closing(session, chat);
	assert.equal(row.text, 'That looks like your Anthropic key. I did not send it to the model.');
	const save = row.card?.actions?.find((action) => action.label === 'Save it as your Anthropic connection');
	assert.ok(save, 'the card offers to save it');
	assert.equal(submits.length, 0, 'nothing reached a model');
	assert.ok(!JSON.stringify(chat.snapshot().messages).includes(key), 'no row holds the key');

	const { saved, handlers } = presses();
	assert.equal(session.cardAction(row.id, { kind: 'action', id: save.id }, handlers), true);
	await until(() => !closing(session, chat)[0].card?.actions?.length);
	assert.deepEqual(saved, [['anthropic', key]], 'the key goes to the connection, and only there');
	assert.deepEqual(closing(session, chat)[0].card?.lines, ['Saved as your Anthropic connection.']);
	await session.save(chat.snapshot().messages);
	const file = written.get(sessionPath(session.sessionId)) as AgentSessionFile;
	assert.ok(file, 'the conversation was saved');
	assert.ok(![...written.values()].some((value) => JSON.stringify(value).includes(key)), 'no saved file holds the key');
});

test("a pasted Google key is offered as Gemini's Google connection in its API key mode, though the person's Google sign-in is there", async () => {
	const key = `AIza${'g'.repeat(35)}`;
	// the person's Google Workspace sign-in, named "Google": another mode, so it is not Gemini's connection
	client(() => [{ ...mine('google', 'Google'), fields: { credentialMode: 'user' } }]);
	setAgentHost(host());
	const session = AgentSession.newSession();
	const chat = chatOf(session);
	chat.send(session.screen(`my Gemini key is ${key}`).text);
	await until(() => chat.snapshot().phase === 'idle' && closing(session, chat).length === 1);
	const [row] = closing(session, chat);
	assert.equal(row.text, 'That looks like your Google key. I did not send it to the model.');
	const save = row.card?.actions?.find((action) => action.label === 'Save it as your Google connection');
	assert.ok(save, 'the card offers to save it');

	const { saved, handlers } = presses();
	assert.equal(session.cardAction(row.id, { kind: 'action', id: save.id }, handlers), true);
	await until(() => !closing(session, chat)[0].card?.actions?.length);
	assert.deepEqual(saved, [['google', key]], 'the key goes to a Google connection, which the key-alone add makes in the one mode Gemini takes');
});
