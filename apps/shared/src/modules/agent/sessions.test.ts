// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the session store: a rewrite of the catalog or of a
 * conversation keeps what another tab wrote meanwhile, a damaged file is
 * never rewritten, a group delete takes only what it was asked to, and what
 * is stored holds no secret. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import type { ChatMessage } from 'shell';
import { AgentSession } from './agent';
import { configureSessions, deleteAgentGroup, deleteAgentGroupIfEmpty, deleteSession, getAgentGroups, getAgentSessions, saveAgentGroup, saveSessionMeta } from './sessions';

// =============================================================================
// Fixtures
// =============================================================================

/** The store's files, by path, each with its version: what the stand-in client reads and writes. */
const files = new Map<string, { text: string; version: number }>();

/** Every path the stand-in client wrote, in order. */
const writes: string[] = [];

/** Runs once before the next versioned write lands, as another tab's write in between would. */
let meanwhile: (() => void) | null = null;

/** Stores a value (a string as it is, so a file can be broken JSON). */
function put(path: string, value: unknown): void {
	files.set(path, { text: typeof value === 'string' ? value : JSON.stringify(value), version: (files.get(path)?.version ?? 0) + 1 });
}

/** A stored file's value. */
function stored<T>(path: string): T {
	return JSON.parse(files.get(path)!.text) as T;
}

/** Reads a file as the store does: a missing one, or one that is not JSON, fails. */
async function read(path: string): Promise<{ value: unknown; version: string }> {
	const file = files.get(path);
	if (!file) throw new Error(`File not found: ${path}`);
	try {
		return { value: JSON.parse(file.text), version: String(file.version) };
	} catch {
		throw new Error(`File is not valid JSON: ${path}`);
	}
}

/** A client over {@link files} that refuses a write over a version it was not given, as the server does. */
(globalThis as { __shellTestClient?: unknown }).__shellTestClient = {
	fsReadString: async (path: string) => {
		if (!files.has(path)) throw new Error(`File not found: ${path}`);
		return files.get(path)!.text;
	},
	fsReadJson: async (path: string) => (await read(path)).value,
	fsReadJsonVersioned: read,
	fsWriteJson: async (path: string, value: unknown) => {
		writes.push(path);
		put(path, value);
	},
	fsWriteJsonVersioned: async (path: string, value: unknown, options?: { ifVersion?: string | null }) => {
		const other = meanwhile;
		meanwhile = null;
		other?.();
		const now = files.has(path) ? String(files.get(path)!.version) : null;
		if (options?.ifVersion !== undefined && options.ifVersion !== now) throw Object.assign(new Error('changed'), { code: 'STORE_VERSION_MISMATCH' });
		writes.push(path);
		put(path, value);
	},
	fsDelete: async (path: string) => {
		if (!files.delete(path)) throw new Error(`File not found: ${path}`);
	},
};

configureSessions('rocketride.playground');

/** A group row. */
function group(id: string) {
	return { id, title: id, date: 1 };
}

// =============================================================================
// Tests
// =============================================================================

describe('deleteAgentGroupIfEmpty', () => {
	beforeEach(() => files.clear());

	it('removes a group no session is under', async () => {
		await saveAgentGroup(group('acme.desk'));

		assert.equal(await deleteAgentGroupIfEmpty('acme.desk'), true);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), []);
	});

	it('keeps a group a session is under, and the session', async () => {
		await saveAgentGroup(group('acme.desk'));
		await saveSessionMeta({ sessionId: 's1', date: 2, title: 'kept', group: 'acme.desk' });

		assert.equal(await deleteAgentGroupIfEmpty('acme.desk'), false);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.desk']);
	});

	it('keeps a group whose session committed after the caller looked, queued ahead of the delete', async () => {
		// A host saw the group empty; a conversation's row commits before its delete runs
		await saveAgentGroup(group('acme.desk'));
		const committed = saveSessionMeta({ sessionId: 's2', date: 3, title: 'late', group: 'acme.desk' });
		const removed = deleteAgentGroupIfEmpty('acme.desk');

		await committed;
		assert.equal(await removed, false);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.desk']);
	});

	it('leaves another group alone', async () => {
		await saveAgentGroup(group('acme.desk'));
		await saveAgentGroup(group('acme.other'));

		await deleteAgentGroupIfEmpty('acme.desk');
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.other']);
	});
});

describe('getAgentSessions', () => {
	beforeEach(() => files.clear());

	it("lists only the asking workspace's chats, taking an older row's workspace from its file once", async () => {
		const dir = '.agents/rocketride.playground';
		const [a, b, old, bad] = ['a', 'b', 'c', 'd'].map((digit) => `${digit.repeat(8)}-1111-4111-8111-111111111111`);
		// Rows written before the catalog recorded workspaces; `bad` is a file that cannot be read
		put(`${dir}/${a}.json`, { sessionId: a, scopeKey: 'team-a' });
		put(`${dir}/${b}.json`, { sessionId: b, scopeKey: 'team-b' });
		put(`${dir}/${old}.json`, { sessionId: old });
		put(`${dir}/${bad}.json`, 'not json');
		put(`${dir}/catalog.json`, { version: 1, sessions: [a, b, old, bad].map((sessionId, at) => ({ sessionId, date: 4 - at, title: sessionId })) });
		writes.length = 0;
		const ids = async (offset: number, count: number, scopeKey?: string) => (await getAgentSessions(offset, count, undefined, scopeKey)).map((row) => row.sessionId);

		// A host with one workspace lists every row and writes nothing
		assert.deepEqual(await ids(0, 10), [a, b, old, bad]);
		assert.deepEqual(writes, []);
		// A workspace pages through its own; the unstamped chat goes to the first that lists it
		assert.deepEqual(await ids(0, 1, 'team-a'), [a]);
		assert.deepEqual(await ids(1, 1, 'team-a'), [old]);
		assert.deepEqual(await ids(0, 10, 'team-b'), [b]);
		assert.deepEqual(await ids(0, 10, ''), []);
		// The marks are written once, and the unreadable chat keeps its row
		assert.deepEqual(writes, [`${dir}/catalog.json`]);
		assert.deepEqual(await ids(0, 10), [a, b, old, bad]);
	});
});

// =============================================================================
// The catalog
// =============================================================================

const CATALOG = '.agents/rocketride.playground/catalog.json';
const file = (id: string): string => `.agents/rocketride.playground/${id}.json`;
/** Session ids: GUIDs, as the store takes no other. */
const [ONE, TWO, THREE] = [1, 2, 3].map((n) => `00000000-0000-4000-8000-00000000000${n}`);
const row = (sessionId: string, groupId = 'acme.desk', date = 1) => ({ sessionId, date, title: sessionId, group: groupId });
const listed = async (): Promise<string[]> => (await getAgentSessions(0, 100)).map((r) => r.sessionId);

describe('the catalog', () => {
	beforeEach(() => {
		files.clear();
		meanwhile = null;
	});

	it("keeps a row another tab wrote between this one's read and write", async () => {
		put(CATALOG, { version: 1, sessions: [row(ONE)] });
		meanwhile = () => put(CATALOG, { version: 1, sessions: [row(ONE), row(TWO)] });
		await saveSessionMeta(row(THREE));
		assert.deepEqual((await listed()).sort(), [ONE, TWO, THREE]);
	});

	for (const [what, value] of [['sessions is not a list', { version: 1, sessions: { 0: row(ONE) } }], ['the file is a list', []], ['groups is not a list', { version: 1, sessions: [], groups: 'x' }], ['the file is null', null]] as const) {
		it(`says it is damaged and never rewrites it when ${what}`, async () => {
			put(CATALOG, value);
			const before = files.get(CATALOG)!.text;
			await assert.rejects(listed(), /conversation list could not be read/);
			await assert.rejects(saveSessionMeta(row(TWO)), /conversation list could not be read/);
			await assert.rejects(saveAgentGroup(group('acme.desk')), /conversation list could not be read/);
			assert.equal(files.get(CATALOG)!.text, before);
		});
	}

	it('refuses a file that is not JSON', async () => {
		put(CATALOG, 'not json{');
		await assert.rejects(saveSessionMeta(row(TWO)), /not valid JSON/);
		assert.equal(files.get(CATALOG)!.text, 'not json{');
	});

	it('lists the good rows beside one it cannot read, lists new ones, and keeps the unreadable one stored', async () => {
		put(CATALOG, { version: 1, sessions: [null, row(ONE)], groups: [{ odd: true }] });
		assert.deepEqual(await listed(), [ONE]);
		await saveSessionMeta(row(TWO, 'acme.desk', 2));
		assert.deepEqual(await listed(), [TWO, ONE]);
		assert.deepEqual(stored<{ sessions: unknown[] }>(CATALOG).sessions.at(-1), null);
		assert.deepEqual(stored<{ groups: unknown[] }>(CATALOG).groups, [{ odd: true }]);
	});
});

describe('deleteSession', () => {
	beforeEach(() => files.clear());

	it('finishes a delete whose catalog write failed when it is asked again', async () => {
		put(CATALOG, { version: 1, sessions: [row(ONE), row(TWO)] });
		put(file(ONE), {});
		meanwhile = () => {
			throw new Error('the store went away');
		};
		await assert.rejects(deleteSession(ONE), /went away/);
		assert.equal(files.has(file(ONE)), false);
		assert.deepEqual(await listed(), [ONE, TWO]);

		await deleteSession(ONE);
		assert.deepEqual(await listed(), [TWO]);
	});
});

describe('deleteAgentGroup', () => {
	beforeEach(() => files.clear());

	it('deletes the sessions named and the group', async () => {
		put(CATALOG, { version: 1, sessions: [row(ONE), row(TWO, 'acme.other')], groups: [group('acme.desk'), group('acme.other')] });
		put(file(ONE), {});
		put(file(TWO), {});
		await deleteAgentGroup('acme.desk', [ONE, TWO]);
		assert.deepEqual(await listed(), [TWO], "another group's session is never deleted with it");
		assert.equal(files.has(file(ONE)), false);
		assert.equal(files.has(file(TWO)), true);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.other']);
	});

	it('keeps a session the caller did not name, and then the group', async () => {
		put(CATALOG, { version: 1, sessions: [row(ONE), row(TWO)], groups: [group('acme.desk')] });
		put(file(ONE), {});
		put(file(TWO), {});
		await deleteAgentGroup('acme.desk', [ONE]);
		assert.deepEqual(await listed(), [TWO]);
		assert.equal(files.has(file(TWO)), true);
		assert.deepEqual((await getAgentGroups()).map((g) => g.id), ['acme.desk']);
	});
});

// =============================================================================
// One conversation written from two panes
// =============================================================================

describe('AgentSession.saveRows', () => {
	beforeEach(() => {
		files.clear();
		meanwhile = null;
	});

	const message = (id: number, text: string, body?: unknown): ChatMessage => ({ id, text, sender: id % 2 ? 'user' : 'bot', timestamp: '', ...(body ? { body: { kind: 'answer', data: body } } : {}) });
	const texts = (id: string): string[] => stored<{ messages: ChatMessage[] }>(file(id)).messages.map((m) => m.text);

	it("keeps both panes' turns, and a pane's stale copy of the other's row never replaces it", async () => {
		const first = AgentSession.newSession('acme.desk');
		await first.saveRows([message(1, 'q1'), message(2, 'running')]);
		const second = await AgentSession.readSession(first.sessionId);
		// both write while the other's turn runs; the second read q1's answer as still running
		await Promise.all([first.saveRows([message(1, 'q1'), message(2, 'a1')]), second.saveRows([message(3, 'q2'), message(4, 'a2')])]);
		assert.deepEqual(texts(first.sessionId), ['q1', 'a1', 'q2', 'a2']);
	});

	it('keeps a turn another tab stored between the read and the write', async () => {
		const session = AgentSession.newSession('acme.desk');
		await session.saveRows([message(1, 'q1')]);
		const path = file(session.sessionId);
		meanwhile = () => put(path, { ...stored<object>(path), messages: [message(1, 'q1'), message(3, 'theirs')] });
		await session.saveRows([message(1, 'q1'), message(5, 'mine')]);
		assert.deepEqual(texts(session.sessionId), ['q1', 'theirs', 'mine']);
	});

	it('does not bring back a conversation deleted meanwhile, nor open one', async () => {
		const session = AgentSession.newSession('acme.desk');
		await session.saveRows([message(1, 'q1')]);
		await AgentSession.deleteSession(session.sessionId);
		assert.equal(await session.saveRows([message(1, 'q1'), message(2, 'a1')]), null);
		assert.equal(files.has(file(session.sessionId)), false);
		await assert.rejects(AgentSession.readSession(session.sessionId), /deleted/);
	});

	it('leaves a damaged conversation file alone', async () => {
		const session = AgentSession.newSession('acme.desk');
		await session.saveRows([message(1, 'q1')]);
		put(file(session.sessionId), { messages: {} });
		await assert.rejects(session.saveRows([message(1, 'q1')]), /damaged/);
		assert.deepEqual(stored(file(session.sessionId)), { messages: {} });
	});

	it("redacts a row's body, in saveRows and in save", async () => {
		const secret = 'sk-ant-api03-abcdefghijklmnopqrstuvwx';
		const answer = message(2, `key ${secret}`, { state: 'done', result: { text: [`key ${secret}`], result_types: { text: 'text' } } });
		for (const save of ['save', 'saveRows'] as const) {
			const session = AgentSession.newSession('acme.desk');
			await session[save]([answer]);
			assert.ok(!files.get(file(session.sessionId))!.text.includes(secret));
			assert.deepEqual(stored<{ messages: ChatMessage[] }>(file(session.sessionId)).messages[0].body, { kind: 'answer', data: { state: 'done', result: { text: ['key [redacted]'], result_types: { text: 'text' } } } });
		}
	});

	it("save() still replaces the whole list, so the chat's removed rows go", async () => {
		const session = AgentSession.newSession();
		await session.save([message(1, 'q1'), message(2, 'a1')]);
		await session.save([message(1, 'q1 edited')]);
		assert.deepEqual(texts(session.sessionId), ['q1 edited']);
	});
});
