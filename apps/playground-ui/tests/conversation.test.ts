// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * One conversation's turns (core/useConversation.ts), driven through the hook
 * over a stand-in store and agent: a turn is stored when it is sent, one the
 * page left behind comes back interrupted and can be sent again, two panes or
 * tabs keep each other's turns, a question's history holds the answers before
 * it, and what is stored holds no secret and still draws. Then the recent
 * agents list (core/useRecentAgents.ts) over the same store.
 */

import { afterEach, beforeEach, mock, test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import React from 'react';
import type { ChatMessage, RocketRideClient } from 'shell';
import { installFakeDom } from '../../../packages/shell/src/util/testDom';
import type { AgentSessionMeta } from '../src/core/history';
import type { AgentInfo, AnswerBodyData, UploadBodyData } from '../src/core/model';
import type { ConversationApi, UseConversationOptions } from '../src/core/useConversation';

const load = createRequire(__filename);
// The shell first: its federation runtime reads more of a page than the stand-in has.
const { ConnectionManager } = load('shell') as { ConnectionManager: { getInstance: () => unknown } };
const page = installFakeDom();
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
const { deleteConversation, loadTree } = load('../src/core/history') as typeof import('../src/core/history');
const { useRecentAgents } = load('../src/core/useRecentAgents') as typeof import('../src/core/useRecentAgents');
const HOOK = load.resolve('../src/core/useConversation');

// =============================================================================
// THE STORE AND THE AGENT
// =============================================================================

const files = new Map<string, { text: string; version: number }>();
/** Set to make every write fail, as with no connection. */
let writesFail = false;

/** What was sent, oldest first; each waits until the test answers or fails it. */
interface Sent {
	text: string;
	history: string[];
	answer: (result: Record<string, unknown>) => void;
	fail: (message: string) => void;
}
let sent: Sent[] = [];

const missing = (path: string): Error => new Error(`File not found: ${path}`);
const client = {
	fsReadString: async (path: string) => {
		if (!files.has(path)) throw missing(path);
		return files.get(path)!.text;
	},
	fsReadJson: async (path: string) => {
		if (!files.has(path)) throw missing(path);
		return JSON.parse(files.get(path)!.text);
	},
	fsReadJsonVersioned: async (path: string) => {
		if (!files.has(path)) throw missing(path);
		return { value: JSON.parse(files.get(path)!.text), version: String(files.get(path)!.version) };
	},
	fsWriteJsonVersioned: async (path: string, value: unknown, options?: { ifVersion?: string | null }) => {
		if (writesFail) throw new Error('Not connected');
		const now = files.has(path) ? String(files.get(path)!.version) : null;
		if (options?.ifVersion !== undefined && options.ifVersion !== now) throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' });
		files.set(path, { text: JSON.stringify(value), version: Number(now ?? 0) + 1 });
	},
	fsDelete: async (path: string) => void files.delete(path),
	pipe: async (_address: string, file: { name: string }, mime: string) => {
		let bytes = '';
		let settle: Omit<Sent, 'text' | 'history'>;
		const result = new Promise<Record<string, unknown>>((answer, reject) => (settle = { answer, fail: (message) => reject(new Error(message)) }));
		return {
			isOpened: false,
			open: async () => undefined,
			cancel: async () => undefined,
			write: async (chunk: Uint8Array) => void (bytes += new TextDecoder().decode(chunk)),
			close: async () => {
				const question = mime.includes('question') ? (JSON.parse(bytes) as { questions: Array<{ text: string }>; history?: Array<{ content: string }> }) : null;
				sent.push({ text: question ? question.questions[0].text : file.name, history: (question?.history ?? []).map((h) => h.content), ...settle });
				return result;
			},
		};
	},
};
ConnectionManager.getInstance = () => ({ getClient: () => client, emit: () => undefined });

/** An answer that is one text. */
const says = (text: string) => ({ text: [text], result_types: { text: 'text' } });

const agent = { listing: { name: 'Desk' }, source: { address: 'acme.desk.chat', typed: 'questions', kind: 'request', entry: 'data', lanes: ['questions', 'tags'], fileLanes: ['tags'] } } as unknown as AgentInfo;

// =============================================================================
// PANES
// =============================================================================

const act = (fn: () => unknown): Promise<void> => React.act(async () => void (await fn()));
/** Lets everything queued run. */
const settle = (): Promise<void> => act(() => new Promise((resolve) => setTimeout(resolve, 10)));

interface Pane {
	api: () => ConversationApi;
	rows: () => string[];
	saved: AgentSessionMeta[];
	close: () => Promise<void>;
}
const opened: Pane[] = [];

/**
 * Opens a pane on a conversation (null: a new one).
 *
 * @param sessionId - The conversation.
 * @param tab - The hook as another tab or a reloaded page has it; this page's by default.
 */
async function openPane(sessionId: string | null, tab = load(HOOK) as typeof import('../src/core/useConversation')): Promise<Pane> {
	let api!: ConversationApi;
	const saved: AgentSessionMeta[] = [];
	const options: UseConversationOptions = { client: client as unknown as RocketRideClient, agent, agentId: 'acme.desk.chat', sessionId, onSaved: (meta) => void saved.push(meta) };
	const Probe = (): null => {
		api = tab.useConversation(options);
		return null;
	};
	const root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as never);
	await act(() => root.render(React.createElement(Probe)));
	await settle();
	let open = true;
	const pane: Pane = {
		api: () => api,
		rows: () => api.messages.map(shows),
		saved,
		close: async () => {
			if (open) await act(() => root.unmount());
			open = false;
		},
	};
	opened.push(pane);
	return pane;
}

/** The hook with nothing of this page in it: another tab, or this one reloaded. */
function otherTab(): typeof import('../src/core/useConversation') {
	const here = load.cache[HOOK];
	delete load.cache[HOOK];
	const tab = load(HOOK) as typeof import('../src/core/useConversation');
	load.cache[HOOK] = here;
	return tab;
}

/** A row in a word: a question's text, an answer's text or state, an upload's file states. */
function shows(row: ChatMessage): string {
	if (row.body?.kind === 'upload') return (row.body.data as UploadBodyData).files.map((f) => `${f.name} ${f.state}`).join(', ');
	if (row.body?.kind !== 'answer') return row.text;
	const data = row.body.data as AnswerBodyData;
	return data.state === 'done' ? row.text : data.queued && data.state === 'running' ? 'queued' : data.state;
}

/** The clock and the intervals (a page's beats, a pane's reads) are the test's to move. */
const holdClock = (): void => mock.timers.enable({ apis: ['Date', 'setInterval'], now: Date.now() });
/** Moves the clock with every interval on it, as time passes in open pages. */
const pass = async (ms: number): Promise<void> => {
	await act(() => mock.timers.tick(ms));
	await settle();
};
/** Moves the clock alone, as time passes for a page that is gone. */
const goneFor = (ms: number): void => mock.timers.setTime(Date.now() + ms);

const path = (id: string): string => `.agents/rocketride.playground/${id}.json`;
const stored = (id: string): ChatMessage[] => (JSON.parse(files.get(path(id))!.text) as { messages: ChatMessage[] }).messages;
const ask = async (pane: Pane, text: string): Promise<void> => {
	await act(() => pane.api().sendText(text));
	await settle();
};
const answer = async (text: string, reply = `re ${text}`): Promise<void> => {
	const request = sent.find((s) => s.text === text);
	assert.ok(request, `"${text}" was sent`);
	await act(() => request.answer(says(reply)));
	await settle();
};

beforeEach(() => {
	files.clear();
	sent = [];
	writesFail = false;
});
afterEach(async () => {
	// a request left unanswered beats on, and holds the process open; one that fails sends the question queued after it
	for (let n = 0; n < sent.length; n++) {
		sent[n].fail('the test ended');
		await settle();
	}
	mock.timers.reset();
	for (const pane of opened.splice(0)) await pane.close();
});

// =============================================================================
// TESTS
// =============================================================================

test('a question is stored, and its conversation listed, while its answer runs; after the page went it is interrupted and can be sent again', async () => {
	holdClock();
	const first = await openPane(null);
	await ask(first, 'q1');
	const id = first.api().savedId!;
	assert.deepEqual(stored(id).map(shows), ['q1', 'running']);
	assert.equal(first.saved[0].title, 'q1');

	goneFor(120_000);
	const reloaded = await openPane(id, otherTab());
	assert.deepEqual(reloaded.rows(), ['q1', 'interrupted']);
	const again = reloaded.api().sendAgain(reloaded.api().messages[1].id);
	await act(() => again!());
	await settle();
	await act(() => sent[1].answer(says('a1')));
	await settle();
	assert.deepEqual(reloaded.rows(), ['q1', 'interrupted', 'q1', 'a1']);
});

test('an upload the page left behind shows its files failed, and is not offered again without them', async () => {
	holdClock();
	const first = await openPane(null);
	await act(() => first.api().sendFiles([new File(['x'], 'a.txt', { type: 'text/plain' })]));
	await settle();
	goneFor(120_000);
	const reloaded = await openPane(first.api().savedId, otherTab());
	assert.deepEqual(reloaded.rows(), ['a.txt failed', 'interrupted']);
	assert.equal(reloaded.api().sendAgain(reloaded.api().messages[1].id), null);
});

test('a pane left mid-turn and opened again shows the turn running, then its answer, and no turn is lost', async () => {
	const first = await openPane(null);
	await ask(first, 'q1');
	const id = first.api().savedId!;
	await first.close();

	const back = await openPane(id);
	assert.deepEqual(back.rows(), ['q1', 'running']);
	await ask(back, 'q2');
	await answer('q1');
	assert.deepEqual(back.rows(), ['q1', 're q1', 'q2', 'running']);
	await answer('q2');
	assert.deepEqual(back.rows(), ['q1', 're q1', 'q2', 're q2']);
	assert.deepEqual(stored(id).map(shows), ['q1', 're q1', 'q2', 're q2']);
});

test("two tabs of one conversation keep each other's turns, whichever settles last", async () => {
	const one = await openPane(null);
	await ask(one, 'base');
	await answer('base');
	const id = one.api().savedId!;
	const two = await openPane(id, otherTab());
	await ask(one, 'q1');
	await ask(two, 'q2');
	// the second tab read q1's answer as running; its save must not store that
	await answer('q1');
	await answer('q2');
	assert.deepEqual(stored(id).map(shows), ['base', 're base', 'q1', 're q1', 'q2', 're q2']);
	assert.deepEqual(two.rows(), ['base', 're base', 'q1', 're q1', 'q2', 're q2']);
});

test('a second tab shows a running answer as running, however long it takes, offers no second send, and shows it once it came', async () => {
	holdClock();
	const one = await openPane(null);
	await ask(one, 'q1');
	const two = await openPane(one.api().savedId, otherTab());
	assert.deepEqual(two.rows(), ['q1', 'running']);
	for (let minute = 0; minute < 5; minute++) await pass(60_000);
	assert.deepEqual(two.rows(), ['q1', 'running']);
	assert.deepEqual(await openPane(one.api().savedId, otherTab()).then((late) => late.rows()), ['q1', 'running']);
	await answer('q1');
	await pass(15_000);
	assert.deepEqual(two.rows(), ['q1', 're q1']);
	assert.equal(one.saved.length, 2, 'a beat does not rewrite the list');
});

test('a pane opened mid-turn hears an answer its closed pane could not store, and why', async () => {
	const first = await openPane(null);
	await ask(first, 'q1');
	const id = first.api().savedId!;
	await first.close();
	const back = await openPane(id);
	writesFail = true;
	await answer('q1');
	assert.deepEqual(back.rows(), ['q1', 're q1']);
	assert.equal(back.api().saveError, 'Not connected');

	// the pane that heard it writes it once the store takes writes again
	writesFail = false;
	await ask(back, 'q2');
	assert.equal(back.api().saveError, null);
	assert.deepEqual(back.rows(), ['q1', 're q1', 'q2', 'running']);
	assert.deepEqual(stored(id).map(shows), ['q1', 're q1', 'q2', 'running']);
});

test('a beat that makes the first save that succeeds lists the conversation', async () => {
	holdClock();
	const pane = await openPane(null);
	writesFail = true;
	await ask(pane, 'q1');
	assert.equal(pane.api().savedId, null);
	writesFail = false;
	await pass(30_000);
	assert.equal(pane.api().saveError, null);
	assert.deepEqual([pane.saved.length, stored(pane.api().savedId!).map(shows)], [1, ['q1', 'running']]);
	await pass(30_000);
	assert.equal(pane.saved.length, 1, 'the beats after it do not rewrite the list');
});

test('a queued question is stored as running once it is sent, for the other tabs', async () => {
	const pane = await openPane(null);
	await ask(pane, 'q1');
	await ask(pane, 'q2');
	const id = pane.api().savedId!;
	assert.deepEqual(stored(id).map(shows), ['q1', 'running', 'q2', 'queued']);
	await answer('q1');
	assert.deepEqual(stored(id).map(shows), ['q1', 're q1', 'q2', 'running']);
});

test('two tabs that send in the same millisecond keep both turns', async () => {
	const one = await openPane(null);
	await ask(one, 'base');
	await answer('base');
	const id = one.api().savedId!;
	const [two, three] = [await openPane(id, otherTab()), await openPane(id, otherTab())];
	mock.timers.enable({ apis: ['Date'], now: Date.now() });
	await ask(two, 'q1');
	await ask(three, 'q2');
	await answer('q1');
	await answer('q2');
	assert.deepEqual(stored(id).map(shows), ['base', 're base', 'q1', 're q1', 'q2', 're q2']);
});

test('a question sent while an answer runs waits for it, and its history holds that answer, or none when it failed', async () => {
	const pane = await openPane(null);
	await ask(pane, 'q1');
	await ask(pane, 'q2');
	await ask(pane, 'q3');
	assert.deepEqual(sent.map((s) => s.text), ['q1']);
	assert.deepEqual(pane.rows(), ['q1', 'running', 'q2', 'queued', 'q3', 'queued']);
	await answer('q1');
	assert.deepEqual(sent.map((s) => [s.text, s.history]), [['q1', []], ['q2', ['q1', 're q1']]]);
	await act(() => sent[1].fail('boom'));
	await settle();
	assert.deepEqual(sent[2].history, ['q1', 're q1', 'q2']);
	await answer('q3');
	assert.deepEqual(pane.rows(), ['q1', 're q1', 'q2', 'failed', 'q3', 're q3']);
});

test('a question waiting in a conversation that is deleted is not sent, nor is the one after it', async () => {
	const pane = await openPane(null);
	await ask(pane, 'q1');
	await ask(pane, 'q2');
	await ask(pane, 'q3');
	const id = pane.api().savedId!;
	await deleteConversation(id);
	await answer('q1');
	assert.deepEqual(sent.map((s) => s.text), ['q1']);
	assert.deepEqual(pane.rows(), ['q1', 're q1', 'q2', 'failed', 'q3', 'failed']);
	assert.equal(files.has(path(id)), false);
});

test('a conversation that could not be saved says so until a save succeeds; one deleted meanwhile is not brought back', async () => {
	const pane = await openPane(null);
	writesFail = true;
	await ask(pane, 'q1');
	assert.equal(pane.api().saveError, 'Not connected');
	assert.equal(pane.saved.length, 0);
	writesFail = false;
	await answer('q1');
	assert.equal(pane.api().saveError, null);
	const id = pane.api().savedId!;
	assert.deepEqual(stored(id).map(shows), ['q1', 're q1']);

	await deleteConversation(id);
	await ask(pane, 'q2');
	assert.match(pane.api().saveError ?? '', /deleted/);
	assert.equal(files.has(path(id)), false);
});

test('what is stored holds no secret, and a reopened answer keeps the shape it is drawn by', async () => {
	const pane = await openPane(null);
	await ask(pane, 'q1');
	const image = { mime_type: 'image/png', image: 'iVBORw0KGgo=' };
	const result = { record: [{ password: 'PW-1', pin: 1, total: 3 }, { password: 67890 }], json: ['{"password": 12345, "total": 3}'], token: ['LANE-1', 4096], pic: [image], result_types: { record: 'answers', json: 'answers', token: 'text', pic: 'image' } };
	await act(() => sent[0].answer(result));
	await settle();
	const id = pane.api().savedId!;
	assert.doesNotMatch(files.get(path(id))!.text, /PW-1|12345|67890|LANE-1/);
	assert.deepEqual((pane.api().messages[1].body!.data as AnswerBodyData).result, result, 'the open pane still shows the answer as it came');

	const reopened = await openPane(id, otherTab());
	assert.deepEqual((reopened.api().messages[1].body!.data as AnswerBodyData).result, { record: [{ password: '[redacted]', pin: 1, total: 3 }, { password: '[redacted]' }], json: ['{"password": "[redacted]", "total": 3}'], token: ['[redacted]', 4096], pic: [image], result_types: result.result_types });
});

test("a refusal's connection ids are stored as they are, so its buttons still work when reopened", async () => {
	const { storedRow } = load('../src/core/conversationRows') as typeof import('../src/core/conversationRows');
	const row = { id: 1, text: '', sender: 'bot', timestamp: '', body: { kind: 'answer', data: { state: 'failed', startedAt: 1, thinking: [], missing: [{ node: 'n', credentialId: 'c-1' }] } } } as unknown as ChatMessage;
	assert.deepEqual(storedRow(row), row);
});

// =============================================================================
// THE LIST
// =============================================================================

const CATALOG = '.agents/rocketride.playground/catalog.json';
/** A session id: a GUID, as the store takes no other. */
const guid = (n: number): string => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`;

/** Mounts the list's hook. */
async function openList(): Promise<ReturnType<typeof useRecentAgents>[]> {
	const seen: ReturnType<typeof useRecentAgents>[] = [];
	const Probe = (): null => {
		seen.push(useRecentAgents(true));
		return null;
	};
	const root = createRoot(page.document.body.appendChild(page.document.createElement('div')) as never);
	await act(() => root.render(React.createElement(Probe)));
	await settle();
	opened.push({ close: () => act(() => root.unmount()) } as Pane);
	return seen;
}

test('the list holds every conversation, so the count a removal states is what it deletes', async () => {
	const sessions = [...Array.from({ length: 2001 }, (_, n) => ({ sessionId: guid(n + 1), date: n + 10, title: 't', group: 'acme.big' })), { sessionId: guid(9999), date: 1, title: 'oldest', group: 'acme.old' }];
	files.set(CATALOG, { text: JSON.stringify({ version: 1, sessions, groups: [] }), version: 1 });
	assert.deepEqual((await loadTree()).map((node) => [node.group.id, node.conversations.length]), [['acme.big', 2001], ['acme.old', 1]]);

	// one more is added elsewhere after the list was read: it was not counted, so it stays
	const list = await openList();
	const counted = list.at(-1)!.tree.find((node) => node.group.id === 'acme.old')!.conversations.map((c) => c.sessionId);
	files.set(CATALOG, { text: JSON.stringify({ version: 1, sessions: [...sessions, { sessionId: guid(10000), date: 2, title: 'new', group: 'acme.old' }], groups: [] }), version: 2 });
	await act(() => list.at(-1)!.removeAgent('acme.old', counted));
	assert.deepEqual(list.at(-1)!.tree.find((node) => node.group.id === 'acme.old')?.conversations.map((c) => c.title), ['new']);
});

test('removing an agent keeps out the conversations it named, and lists one it did not', async () => {
	files.set(CATALOG, { text: JSON.stringify({ version: 1, sessions: [{ sessionId: guid(1), date: 1, title: 'named', group: 'acme.desk' }], groups: [] }), version: 1 });
	const list = await openList();
	await act(() => list.at(-1)!.removeAgent('acme.desk', [guid(1)]));
	// both began before the removal, and their last saves land after it
	await act(() => list.at(-1)!.commit({ sessionId: guid(1), date: 1, title: 'named', group: 'acme.desk' }));
	await act(() => list.at(-1)!.commit({ sessionId: guid(2), date: 1, title: 'not named', group: 'acme.desk' }));
	assert.deepEqual(list.at(-1)!.tree.flatMap((node) => node.conversations.map((c) => c.title)), ['not named']);
});

test('a saved conversation the damaged list cannot take is named, and the list file is left alone', async () => {
	files.set(CATALOG, { text: '{"sessions":{}}', version: 1 });
	const list = await openList();
	assert.match(list.at(-1)!.error ?? '', /could not be read/);
	await act(() => list.at(-1)!.commit({ sessionId: guid(1), date: 1, title: 'my question', group: 'acme.desk' }));
	assert.match(list.at(-1)!.error ?? '', /^"my question" is saved but could not be added to this list: .*damaged/);
	assert.equal(files.get(CATALOG)!.text, '{"sessions":{}}');
});
