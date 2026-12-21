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

/**
 * First-use writes against the real retained registry and the real mirrored
 * prefs store. Each prefs write comes back from the workspace manager as its
 * own snapshot, on a later task, and replaces the realm's copy: the writes of
 * one tick must therefore reach the manager as one record, or the realm sees
 * every in-between record again (a tour already closed would read as due).
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { createRetainedRegistry } from '../../ops/retained';
import { writeFirstUse } from './firstUse';
import { createMirroredPrefsStore, prefsTopic, typedPrefs, type FirstUseRecord, type ShellPrefsMap, type TypedPrefsStore } from './prefsStore';

// =============================================================================
// HELPERS
// =============================================================================

/** Waits for timers (the registry delivers each snapshot on a fresh task). */
const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * A realm wired to a stand-in workspace manager: the manager merges each
 * `shell.setPref` after a microtask, as the real one does, and republishes the
 * shell partition on the retained registry.
 */
async function world(initial: FirstUseRecord = {}) {
	const registry = createRetainedRegistry();
	let shellPrefs: Record<string, unknown> = { firstUse: initial };
	const ops: unknown[] = [];
	const bus = {
		subscribe: (topic: string, cb: (snapshot: unknown) => void) => registry.subscribe(topic, cb),
		emitOp(op: string, params: unknown) {
			if (op === 'shell.prefs.attach') {
				registry.publish(prefsTopic('shell'), shellPrefs);
				return;
			}
			if (op !== 'shell.setPref') return;
			ops.push(params);
			const { key, value } = params as { key: string; value: unknown };
			void Promise.resolve().then(() => {
				shellPrefs = { ...shellPrefs, [key]: value };
				registry.publish(prefsTopic('shell'), shellPrefs);
			});
		},
	};
	const { store: raw, dispose } = createMirroredPrefsStore(bus, 'shell');
	const store = typedPrefs<ShellPrefsMap>(raw);
	await store.ready;
	// step: every record the realm's copy shows, in order, from here on
	const seen: FirstUseRecord[] = [];
	store.subscribe(() => seen.push({ ...(store.get('firstUse') ?? {}) }));
	return { store, ops, seen, manager: () => shellPrefs.firstUse as FirstUseRecord, dispose };
}

// =============================================================================
// ONE WRITE PER TICK
// =============================================================================

test('the changes of one tick are written once, together', async () => {
	const w = await world();
	writeFirstUse(w.store, { A: true });
	writeFirstUse(w.store, { B: true });
	writeFirstUse(w.store, { R: false });
	await sleep(20);
	assert.equal(w.ops.length, 1);
	assert.deepEqual(w.manager(), { A: true, B: true, R: false });
	w.dispose();
});

test('no record the realm sees shows part of the changes of one tick', async () => {
	const w = await world();
	writeFirstUse(w.store, { A: true });
	writeFirstUse(w.store, { B: true });
	await sleep(20);
	assert.ok(w.seen.length > 0);
	for (const record of w.seen) assert.ok(!record.A || record.B === true, `a record with A but not B: ${JSON.stringify(record)}`);
	assert.deepEqual(w.store.get('firstUse'), { A: true, B: true });
	w.dispose();
});

test('the copy in the realm has the changes before any timer runs', async () => {
	const w = await world();
	let fired = false;
	setTimeout(() => (fired = true), 0);
	writeFirstUse(w.store, { A: true });
	writeFirstUse(w.store, { B: true });
	await Promise.resolve();
	assert.deepEqual(w.store.get('firstUse'), { A: true, B: true });
	assert.equal(fired, false);
	await sleep(20);
	w.dispose();
});

test('a later change to the same key wins, and keys already there are kept', async () => {
	const w = await world({ mode: 'builder', X: true });
	writeFirstUse(w.store, { A: true });
	writeFirstUse(w.store, { A: false, B: true });
	await sleep(20);
	assert.equal(w.ops.length, 1);
	assert.deepEqual(w.manager(), { mode: 'builder', X: true, A: false, B: true });
	assert.deepEqual(w.store.get('firstUse'), { mode: 'builder', X: true, A: false, B: true });
	w.dispose();
});

test('changes in separate ticks are separate writes, and both land', async () => {
	const w = await world();
	writeFirstUse(w.store, { A: true });
	await sleep(0);
	writeFirstUse(w.store, { B: true });
	await sleep(20);
	assert.equal(w.ops.length, 2);
	assert.deepEqual(w.manager(), { A: true, B: true });
	w.dispose();
});

test('a change asked for while a write is under way is written too, not lost', async () => {
	let record: FirstUseRecord = {};
	const sets: FirstUseRecord[] = [];
	const stub = {
		get: () => record,
		set(_key: 'firstUse', value: FirstUseRecord) {
			sets.push(value);
			record = value;
			// step: a subscriber that answers the write with a write of its own
			if (sets.length === 1) writeFirstUse(stub, { B: true });
		},
	} as unknown as TypedPrefsStore<ShellPrefsMap>;
	writeFirstUse(stub, { A: true });
	await sleep(0);
	assert.equal(sets.length, 2);
	assert.deepEqual(sets[1], { A: true, B: true });
});
