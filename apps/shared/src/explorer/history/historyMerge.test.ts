// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// HISTORY STORE — two realms writing one preference key
// =============================================================================
//
// A dev-tool frame and the full app (or two frames) each load their own copy
// of the store and write the WHOLE history bag under one key. The prefs
// mirrors replace a key wholesale, so each write must carry what the other
// realm wrote since this one last read the key. The 300 ms write batch runs
// on mocked timers.
// =============================================================================

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import type { IPrefsApi } from 'shell';
import { historyEntryReader, type HistoryEntryBase } from './types';
import { createHistoryStore } from './historyStore';
import { createRunEvents } from './runEvents';

type Entry = HistoryEntryBase & { sql: string };

/** One realm's copy of the store, built with SQL Explorer's parameters. */
function realm(): { emitRun: (key: string, entry: Entry) => void; store: ReturnType<typeof createHistoryStore<Entry>> } {
	const { emitRun, subscribeRuns } = createRunEvents<Entry>();
	const store = createHistoryStore<Entry>({
		historyKey: 'sql.history',
		recordingKey: 'sql.historyRecording',
		textField: 'sql',
		readEntry: historyEntryReader<Entry>('sql'),
		subscribeRuns,
	});
	return { emitRun, store };
}

/** The partition both realms mirror, JSON round-tripped like the real file. */
function sharedPrefs(initial: Record<string, unknown> = {}): { values: Record<string, unknown>; api: IPrefsApi } {
	const values: Record<string, unknown> = JSON.parse(JSON.stringify(initial));
	return {
		values,
		api: {
			getPref: (key: string) => values[key],
			setPref: (key: string, value: unknown) => { values[key] = JSON.parse(JSON.stringify(value)); },
		},
	};
}

function run(id: string, at: number): Entry {
	return { id, sql: `SELECT ${at}`, at, ms: 1, outcome: 'rows', rows: 1, kind: 'read' };
}

/** Runs the store's 300 ms write batch, if one is queued. */
const settle = (): void => mock.timers.tick(300);

function storedIds(prefs: { values: Record<string, unknown> }, key: string): string[] {
	const bag = prefs.values['sql.history'] as Record<string, Entry[]> | undefined;
	return (bag?.[key] ?? []).map((entry) => entry.id);
}

describe('history store — two realms, one key', () => {
	const detach: (() => void)[] = [];
	beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
	afterEach(() => {
		detach.splice(0).forEach((off) => off());
		mock.timers.reset();
	});

	/** Realms attached to one partition; detached after the test. */
	function attached(api: IPrefsApi, count: number): ReturnType<typeof realm>[] {
		const realms = Array.from({ length: count }, realm);
		realms.forEach((r) => detach.push(r.store.attachPrefs(api)));
		return realms;
	}

	it('keeps the entry each realm appended', () => {
		const prefs = sharedPrefs();
		const [a, b] = attached(prefs.api, 2);
		a.emitRun('conn', run('from-a', 1));
		b.emitRun('conn', run('from-b', 2));
		settle();
		assert.deepEqual(storedIds(prefs, 'conn'), ['from-b', 'from-a']);
	});

	it('does not bring back an entry the other realm removed', () => {
		const prefs = sharedPrefs({ 'sql.history': { conn: [run('old', 1)] } });
		const [a, b] = attached(prefs.api, 2);
		a.store.removeEntry('conn', 'old');
		settle();
		b.emitRun('conn', run('new', 2));
		settle();
		assert.deepEqual(storedIds(prefs, 'conn'), ['new']);
	});

	it('does not bring back an entry the other realm removed while this one was detached', () => {
		const prefs = sharedPrefs({ 'sql.history': { conn: [run('x', 1)] } });
		const [a] = attached(prefs.api, 1);
		const b = realm();
		b.store.attachPrefs(prefs.api)();
		a.store.removeEntry('conn', 'x');
		settle();

		// A dev-tool frame reconnecting re-attaches the store it kept in memory.
		detach.push(b.store.attachPrefs(prefs.api));
		settle();
		assert.deepEqual(storedIds(prefs, 'conn'), []);
	});

	it('keeps a switch-off the other realm wrote', () => {
		const prefs = sharedPrefs();
		const [a, b] = attached(prefs.api, 2);
		a.store.setRecording('private', false);
		b.emitRun('other', run('elsewhere', 1));
		settle();
		assert.deepEqual(prefs.values['sql.historyRecording'], { private: false });

		// The realm that wrote over it now honours it too.
		b.emitRun('private', run('secret', 2));
		settle();
		assert.deepEqual(storedIds(prefs, 'private'), []);
	});

	it('does not write a run taken before a switch-off from the other realm reached it', () => {
		const prefs = sharedPrefs();
		const [a, b] = attached(prefs.api, 2);
		// B still reads recording as on for 'private' when this run lands.
		a.store.setRecording('private', false);
		b.emitRun('private', run('secret', 1));
		settle();
		assert.deepEqual(prefs.values['sql.historyRecording'], { private: false });
		assert.deepEqual(storedIds(prefs, 'private'), []);
	});
});
