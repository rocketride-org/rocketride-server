// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// HISTORY STORE — another user signs in on the same page
// =============================================================================
//
// The shell's real WorkspaceStore over one set of files per user, with the
// history store attached the way each host attaches it: `shell` (the browser
// shell: the app's partition is active, the bridge sees `loaded`) and `frame`
// (a VS Code dev-tool frame: the extension host's headless store, no workspace
// context, the bridge always attached). The store outlives the user in both.
// =============================================================================

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { createRoot } from 'react-dom/client';
import { PrefsProvider } from 'shell';
import type { IPrefsApi } from 'shell';
import { WorkspaceStore, appPartition } from 'shell/core';
import type { RocketRideClient } from 'rocketride';
import { historyEntryReader, type HistoryEntryBase } from './types';
import { createHistoryStore } from './historyStore';
import { createRunEvents } from './runEvents';

type Entry = HistoryEntryBase & { sql: string };
type HostKind = 'shell' | 'frame';

const [APP, FILE] = ['acme.sql', '.workspace/acme.sql.workspace.json'];
const PARTITION = appPartition(APP);
const scope = globalThis as Record<string, unknown>;

const run = (id: string, at = Date.now()): Entry => ({ id, sql: `SELECT '${id}'`, at, ms: 1, outcome: 'rows', rows: 1, kind: 'read' });
/** File reads asked for and not yet answered. */
const landing: Array<() => void> = [];
/** Lets the reads asked for land, and the ones they lead to (global.json, then the app's file). */
const settle = async (): Promise<void> => {
	do await React.act(async () => landing.splice(0).forEach((answer) => answer()));
	while (landing.length > 0);
};

/** One page: a workspace store, a history store and its bridge, over every user's files (a second server's under its address). */
async function page(kind: HostKind, saved: Record<string, Entry[]>) {
	const at = { userId: 'alice', uri: 'ws://engine' };
	const owner = (): string => (at.uri === 'ws://engine' ? at.userId : at.uri);
	const files: Record<string, { prefs: Record<string, unknown> }> = {};
	for (const [user, conn] of Object.entries(saved)) files[user] = { prefs: { 'sql.history': { conn } } };
	/** Reads of the app's file wait here while `hold` is on. */
	const reads = { hold: false, release: (): void => {} };
	const client = {
		getConnectionInfo: () => ({ uri: at.uri }),
		getAccountInfo: () => (at.userId ? { userId: at.userId } : undefined),
		fsReadJson: (path: string) => {
			const user = owner();
			return new Promise((resolve, reject) => {
				const answer = (): void => (path === FILE && files[user] ? resolve(structuredClone(files[user])) : reject(new Error('ENOENT')));
				if (reads.hold && path === FILE) reads.release = answer;
				else landing.push(answer);
			});
		},
		fsWriteJson: async (path: string, body: unknown) => void (path === FILE && (files[owner()] = structuredClone(body) as (typeof files)[string])),
	} as unknown as RocketRideClient;
	/** The page's own client: the store's in the shell, a mirror that follows it in a frame. */
	const mirrored = { ...at };
	scope.__shellTestClient = kind === 'shell' ? client : { getConnectionInfo: () => ({ uri: mirrored.uri }), getAccountInfo: () => (mirrored.userId ? { userId: mirrored.userId } : undefined) };

	const store = new WorkspaceStore({ defaultAppId: kind === 'shell' ? APP : 'vscode', headless: kind === 'frame' });
	const { emitRun, subscribeRuns } = createRunEvents<Entry>();
	const history = createHistoryStore<Entry>({ historyKey: 'sql.history', recordingKey: 'sql.historyRecording', textField: 'sql', readEntry: historyEntryReader<Entry>('sql'), subscribeRuns });
	const seen: { ids: string[] } = { ids: [] };
	const List: React.FC = () => {
		seen.ids = history.useHistory('conn').map((entry) => entry.id);
		return null;
	};
	const node = { nodeType: 11, addEventListener: () => {}, removeEventListener: () => {} };
	const root = createRoot({ ...node, ownerDocument: node } as unknown as HTMLElement);
	let mounted = true;
	/** Renders what the host renders on a change: a new accessor, and in the shell the workspace. */
	const render = (): void => {
		if (kind === 'shell') scope.__shellTestWorkspace = { loaded: store.getSnapshot().loaded };
		const prefs = store.prefsFor(PARTITION);
		const api: IPrefsApi = {
			getPref: (key) => prefs[key],
			setPref: (key, value) => (kind === 'shell' ? store.updatePrefs({ [key]: value }) : store.setPref(PARTITION, key, value)),
		};
		root.render(React.createElement(PrefsProvider, { value: api, children: [mounted ? React.createElement(history.HistoryPrefsBridge, { key: 'bridge' }) : null, React.createElement(List, { key: 'list' })] }));
	};
	const connectAs = async (userId: string, uri = at.uri): Promise<void> => {
		Object.assign(at, { userId, uri });
		await React.act(async () => store.setConnection(client, true));
		// The extension host mirrors the account after its prefs store took the connection.
		Object.assign(mirrored, at);
	};
	store.subscribe(render);
	store.onPrefsChanged(render);
	store.setConnection(client, false); // both hosts offer the client before it has connected
	await connectAs('alice');
	void store.ensurePartition(PARTITION);
	await settle();
	cleanup.push(() => React.act(async () => root.unmount()));
	return {
		reads,
		history,
		shown: () => seen.ids,
		file: (user: string) => ((files[user]?.prefs['sql.history'] as Record<string, Entry[]> | undefined)?.conn ?? []).map((entry) => entry.id),
		text: (user: string) => JSON.stringify(files[user] ?? {}),
		emit: (entry: Entry) => React.act(async () => emitRun('conn', entry)),
		mount: (on: boolean) => React.act(async () => ((mounted = on), render())),
		/** Signs a user in on the same page (at another server, if named) and lets their files be read. */
		signIn: async (userId: string, uri?: string) => (await connectAs(userId, uri), await settle()),
		/** The connection drops: nobody is signed in until the next signIn. */
		drop: () => React.act(async () => {
			at.userId = mirrored.userId = '';
			store.setConnection(client, false);
		}),
		/** Runs the history batch (300 ms) and the workspace save (500 ms). */
		save: async () => {
			for (const ms of [300, 500]) await React.act(async () => mock.timers.tick(ms));
			await settle();
		},
	};
}
const cleanup: Array<() => Promise<void>> = [];

for (const kind of ['shell', 'frame'] as const) {
	describe(`history store — another user on the same page (${kind})`, () => {
		beforeEach(() => {
			Object.assign(scope, { IS_REACT_ACT_ENVIRONMENT: true, window: { HTMLIFrameElement: class {} } });
			mock.timers.enable({ apis: ['setTimeout'] });
		});
		afterEach(async () => {
			for (const undo of cleanup.splice(0)) await undo();
			delete scope.__shellTestWorkspace;
			delete scope.__shellTestClient;
			mock.timers.reset();
		});

		it("each user sees and appends to their own saved entries, A to B and back to A", async () => {
			const p = await page(kind, { alice: [run('a1', 1)], bob: [run('b1', 2)] });
			await p.emit(run('a2'));
			await p.save();
			assert.deepEqual(p.file('alice'), ['a2', 'a1']);

			await p.signIn('bob');
			assert.deepEqual(p.shown(), ['b1']);
			await p.emit(run('b2'));
			await p.save();
			assert.deepEqual([p.shown(), p.file('bob'), p.file('alice')], [['b2', 'b1'], ['b2', 'b1'], ['a2', 'a1']]);

			await p.signIn('alice');
			assert.deepEqual(p.shown(), ['a2', 'a1']);
			await p.emit(run('a3'));
			await p.save();
			assert.deepEqual([p.file('alice'), p.file('bob')], [['a3', 'a2', 'a1'], ['b2', 'b1']]);
		});

		it("a run still in its batch when the user changes is not shown to nor written for the next", async () => {
			const p = await page(kind, { bob: [run('b1', 2)] });
			await p.emit(run('a-batched'));
			await p.signIn('bob');
			await p.save();
			assert.deepEqual([p.shown(), p.file('bob')], [['b1'], ['b1']]);
			assert.ok(!p.text('bob').includes('a-batched'));
		});

		it("a batch that comes due while the next user's file is read leaves that file alone", async () => {
			const p = await page(kind, { bob: [run('b1', 2)] });
			await p.emit(run('a-batched'));
			p.reads.hold = true;
			await p.signIn('bob');
			await p.save();
			if (kind === 'shell') assert.deepEqual(p.shown(), [], "nothing of alice's is listed meanwhile");
			p.reads.release();
			await settle();
			await p.save();
			assert.deepEqual(p.file('bob'), ['b1']);
			await p.emit(run('b2'));
			await p.save();
			assert.deepEqual([p.shown(), p.file('bob')], [['b2', 'b1'], ['b2', 'b1']]);
		});

		it("a run the previous user started, ending after the next signed in, is dropped", async () => {
			const p = await page(kind, { bob: [run('b1', 2)] });
			const inFlight = run('a-in-flight', Date.now() - 1000);
			p.reads.hold = true;
			await p.emit(run('a-batched'));
			await p.signIn('bob');
			await p.emit(inFlight); // ends while bob's file is read
			await p.save();
			p.reads.release();
			await settle();
			await p.emit({ ...inFlight, id: 'a-later' }); // ends once it has been
			await p.save();
			assert.deepEqual(p.file('bob'), ['b1']);
			await p.emit(run('b2'));
			await p.save();
			assert.deepEqual([p.shown(), p.file('bob')], [['b2', 'b1'], ['b2', 'b1']]);
		});

		it("the previous user's recording switch does not reach the next", async () => {
			const p = await page(kind, {});
			await React.act(async () => p.history.setRecording('conn', false));
			await p.signIn('bob');
			await p.emit(run('b1'));
			await p.save();
			assert.deepEqual(p.file('bob'), ['b1']);
			assert.ok(!p.text('bob').includes('sql.historyRecording'));
			await React.act(async () => p.history.setRecording('conn', false));
			await p.save();
			assert.ok(p.text('bob').includes('"sql.historyRecording":{"conn":false}'), "bob's own switch-off is kept");
		});

		it("what was waiting while the app was closed is dropped when the next user opens it, and theirs is kept", async () => {
			const p = await page(kind, { alice: [run('a1', 1)], bob: [run('b1', 2)] });
			await p.emit(run('a-batched'));
			await p.mount(false);
			// Queued, so it goes whatever its clock says.
			await p.emit(run('a-queued', Date.now() + 1000));
			await React.act(async () => p.history.setRecording('conn', false));
			await p.signIn('bob');
			await p.emit(run('b-queued'));
			assert.deepEqual(p.shown(), []);
			await p.mount(true);
			await p.save();
			assert.deepEqual([p.shown(), p.file('bob')], [['b-queued', 'b1'], ['b-queued', 'b1']]);
			assert.ok(!p.text('bob').includes('sql.historyRecording'));
		});

		it("a switch the next user flips while the app is closed is theirs, and the first user's list is whole after", async () => {
			const p = await page(kind, { alice: [run('a1', 1)] });
			await React.act(async () => p.history.setRecording('conn', false));
			await p.save();
			await p.mount(false);
			await p.signIn('bob');
			await React.act(async () => p.history.setRecording('conn', false));
			await p.mount(true);
			await p.save();
			assert.ok(p.text('bob').includes('"sql.historyRecording":{"conn":false}'));
			await p.mount(false);
			await p.signIn('alice');
			await p.mount(true);
			// Bob comes and goes while the app is closed: alice's saved entries do not read as removed elsewhere.
			await p.mount(false);
			await p.signIn('bob');
			await p.emit(run('b-closed'));
			await p.signIn('alice');
			await p.emit(run('a-off')); // recording is off for alice
			await p.mount(true);
			await p.save();
			assert.deepEqual([p.shown(), p.file('alice')], [['a1'], ['a1']]);
		});

		it('a run still in its batch does not follow the page to another server with the same user name', async () => {
			const p = await page(kind, { 'ws://other': [run('o1', 2)] });
			await p.emit(run('a-batched'));
			await p.signIn('alice', 'ws://other');
			await p.save();
			assert.deepEqual([p.shown(), p.file('ws://other')], [['o1'], ['o1']]);
		});

		it('the same user connecting again after a dropped connection keeps the runs not yet written', async () => {
			const p = await page(kind, { alice: [run('a1', 1)] });
			await p.emit(run('a2', Date.now() - 1000)); // started before the page first saw alice
			await p.drop();
			await p.emit(run('a3'));
			await p.signIn('alice');
			await p.save();
			assert.deepEqual([p.shown(), p.file('alice')], [['a3', 'a2', 'a1'], ['a3', 'a2', 'a1']]);
		});
	});
}
