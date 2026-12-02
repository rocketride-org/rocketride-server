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
// HISTORY STORE — a write still in flight between two realms
// =============================================================================
//
// Each realm reads its own mirrored copy of the partition, and a write reaches
// the other realm only after the manager applies it and republishes. Writes
// are queued here and delivered in order, so a realm can flush while it still
// reads what the other one has already replaced.
// =============================================================================

import { afterEach, beforeEach, describe, it, mock } from 'node:test';
import assert from 'node:assert/strict';
import type { IPrefsApi } from 'shell';
import type { HistoryEntryBase } from './types';
import { historyEntryReader } from './types';
import { createHistoryStore } from './historyStore';
import { createRunEvents } from './runEvents';

type Entry = HistoryEntryBase & { sql: string };

/** A manager's partition, the realms' mirrors of it and the writes in flight. */
function mirroredPartition(): { manager: Record<string, unknown>; mirror(): IPrefsApi; deliver(): void } {
	const manager: Record<string, unknown> = {};
	const mirrors: Record<string, unknown>[] = [];
	const inFlight: [string, unknown][] = [];
	return {
		manager,
		mirror() {
			const values: Record<string, unknown> = {};
			mirrors.push(values);
			return {
				getPref: (key: string) => values[key],
				setPref: (key: string, value: unknown) => {
					values[key] = JSON.parse(JSON.stringify(value));
					inFlight.push([key, values[key]]);
				},
			};
		},
		deliver() {
			for (const [key, value] of inFlight.splice(0)) manager[key] = value;
			for (const values of mirrors) Object.assign(values, JSON.parse(JSON.stringify(manager)));
		},
	};
}

/** One realm's copy of the store, built with SQL Explorer's parameters and attached. */
function realm(api: IPrefsApi): { emitRun: (key: string, entry: Entry) => void; store: ReturnType<typeof createHistoryStore<Entry>>; detach: () => void } {
	const { emitRun, subscribeRuns } = createRunEvents<Entry>();
	const store = createHistoryStore<Entry>({
		historyKey: 'sql.history',
		recordingKey: 'sql.historyRecording',
		textField: 'sql',
		readEntry: historyEntryReader<Entry>('sql'),
		subscribeRuns,
	});
	return { emitRun, store, detach: store.attachPrefs(api) };
}

describe('history store — a write in flight', () => {
	beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
	afterEach(() => mock.timers.reset());

	it('does not erase a switch-off from the other realm that has not reached it yet', () => {
		const partition = mirroredPartition();
		const a = realm(partition.mirror());
		const b = realm(partition.mirror());
		try {
			b.emitRun('other', { id: 'b1', sql: 'SELECT 1', at: 1, ms: 1, outcome: 'rows', rows: 1, kind: 'read' });
			a.store.setRecording('private', false);
			// B's batch fires before A's switch-off is republished to it.
			mock.timers.tick(300);
			partition.deliver();
			assert.deepEqual(partition.manager['sql.historyRecording'], { private: false });
			assert.deepEqual(Object.keys(partition.manager['sql.history'] as object), ['other']);
		} finally {
			a.detach();
			b.detach();
		}
	});

	it('drops a run it still holds when the other realm switched recording off while it was detached', () => {
		const partition = mirroredPartition();
		const a = realm(partition.mirror());
		const mirrorB = partition.mirror();
		const b = realm(mirrorB);
		let detachB = b.detach;
		try {
			// B detaches before its batch fires, so the run stays in its memory.
			b.emitRun('private', { id: 'b1', sql: 'SELECT secret', at: 1, ms: 1, outcome: 'rows', rows: 1, kind: 'read' });
			b.detach();
			a.store.setRecording('private', false);
			partition.deliver();
			detachB = b.store.attachPrefs(mirrorB);
			mock.timers.tick(300);
			partition.deliver();
			assert.deepEqual(partition.manager['sql.history'] ?? {}, {});
		} finally {
			a.detach();
			detachB();
		}
	});
});
