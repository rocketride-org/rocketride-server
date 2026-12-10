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
// A dev-tool frame and the full app each hold their own copy of the store and
// write the WHOLE history bag under one key, which the prefs mirrors replace
// wholesale. Each write must keep what the other realm added, removed or
// switched off since this one last read the key.
// =============================================================================

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import type { IPrefsApi } from 'shell';
import { historyEntryReader, type HistoryEntryBase } from './types';
import { createHistoryStore } from './historyStore';
import { createRunEvents } from './runEvents';

type Entry = HistoryEntryBase & { sql: string };

/** The partition both realms read, JSON round-tripped like the real file. */
const values: Record<string, unknown> = {};
const api: IPrefsApi = {
	getPref: (key) => values[key],
	setPref: (key, value) => {
		values[key] = JSON.parse(JSON.stringify(value));
	},
};
const detach: (() => void)[] = [];

/** One realm's store, built with SQL Explorer's parameters and attached. */
function realm(prefs: IPrefsApi = api): { emitRun: (key: string, entry: Entry) => void; store: ReturnType<typeof createHistoryStore<Entry>> } {
	const { emitRun, subscribeRuns } = createRunEvents<Entry>();
	const store = createHistoryStore<Entry>({ historyKey: 'sql.history', recordingKey: 'sql.historyRecording', textField: 'sql', readEntry: historyEntryReader<Entry>('sql'), subscribeRuns });
	detach.push(store.attachPrefs(prefs));
	return { emitRun, store };
}

const run = (id: string, at: number): Entry => ({ id, sql: `SELECT ${at}`, at, ms: 1, outcome: 'rows', rows: 1, kind: 'read' });
/** Runs the store's 300 ms write batch. */
const settle = (): void => mock.timers.tick(300);
const stored = (key: string): string[] => ((values['sql.history'] as Record<string, Entry[]> | undefined)?.[key] ?? []).map((entry) => entry.id);

describe('history store — two realms, one key', () => {
	beforeEach(() => {
		for (const key of Object.keys(values)) delete values[key];
		mock.timers.enable({ apis: ['setTimeout'] });
	});
	afterEach(() => {
		detach.splice(0).forEach((off) => off());
		mock.timers.reset();
	});

	it('keeps the entry each realm appended', () => {
		const [a, b] = [realm(), realm()];
		a.emitRun('conn', run('from-a', 1));
		b.emitRun('conn', run('from-b', 2));
		settle();
		assert.deepEqual(stored('conn'), ['from-b', 'from-a']);
		b.store.removeEntry('conn', 'from-a');
		settle();
		a.emitRun('conn', run('later', 3));
		settle();
		assert.deepEqual(stored('conn'), ['later', 'from-b']);
	});

	it('keeps a removal and a switch-off the other realm made', () => {
		// A switch-off stops new records; it does not erase saved ones.
		values['sql.history'] = { conn: [run('old', 1)], private: [run('kept', 0)] };
		const [a, b] = [realm(), realm()];
		a.store.removeEntry('conn', 'old');
		a.store.setRecording('private', false);
		settle();
		b.emitRun('conn', run('new', 2));
		b.emitRun('private', run('secret', 3));
		settle();
		assert.deepEqual(stored('conn'), ['new']);
		assert.deepEqual(stored('private'), ['kept']);
		assert.deepEqual(values['sql.historyRecording'], { private: false });
		b.emitRun('private', run('later', 4));
		settle();
		assert.deepEqual(stored('private'), ['kept']);
	});

	it('does not write back the switches when this realm flipped none', () => {
		const a = realm();
		// B's mirror has not caught up with A's switch-off yet.
		const b = realm({ getPref: () => undefined, setPref: api.setPref });
		a.store.setRecording('private', false);
		b.emitRun('conn', run('new', 1));
		settle();
		assert.deepEqual(values['sql.historyRecording'], { private: false });
	});

	it('drops a held run when the other realm switched recording off while it was detached', () => {
		values['sql.history'] = { conn: [run('old', 1)] };
		const a = realm();
		const b = realm();
		// B detaches before its batch fires, so the run stays in its memory.
		b.emitRun('private', run('held', 1));
		detach.pop()!();
		a.store.removeEntry('conn', 'old');
		a.store.setRecording('private', false);
		detach.push(b.store.attachPrefs(api));
		settle();
		assert.deepEqual(stored('private'), []);
		assert.deepEqual(stored('conn'), []);
	});

	it('drops a run when this realm switches recording off after the other realm did', () => {
		const [a, b] = [realm(), realm()];
		a.store.setRecording('private', false);
		// B's toggle still reads on, so the user switches it off there too.
		b.emitRun('private', run('secret', 1));
		b.store.setRecording('private', false);
		settle();
		assert.deepEqual(stored('private'), []);
		// The same while B is detached holding the run.
		b.emitRun('other', run('held', 2));
		detach.pop()!();
		a.store.setRecording('other', false);
		b.store.setRecording('other', false);
		detach.push(b.store.attachPrefs(api));
		settle();
		assert.deepEqual(stored('other'), []);
	});
});
