// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Each prefs write comes back from the workspace manager as its own snapshot and replaces the realm's
// copy, so the writes of one tick must go out as ONE record, or a tour already closed reads as due again.

import assert from 'node:assert/strict';
import test from 'node:test';
import { writeFirstUse } from './firstUse';
import type { FirstUseRecord, ShellPrefsMap, TypedPrefsStore } from './prefsStore';

/** A prefs store holding `record`; `sets` is every record written to it, in order. */
function prefs(record: FirstUseRecord, onSet: (sets: FirstUseRecord[]) => void = () => undefined) {
	const sets: FirstUseRecord[] = [];
	const store = {
		get: () => record,
		set(_key: 'firstUse', value: FirstUseRecord) {
			sets.push((record = value));
			onSet(sets);
		},
	} as unknown as TypedPrefsStore<ShellPrefsMap>;
	return { store, sets };
}

test('the changes of one tick are written once, before any timer, over the stored record, a later change winning', async () => {
	const { store, sets } = prefs({ mode: 'builder', X: true });
	writeFirstUse(store, { A: true, C: true });
	writeFirstUse(store, { A: false, B: true });
	assert.equal(sets.length, 0);
	await Promise.resolve();
	assert.deepEqual(sets, [{ mode: 'builder', X: true, A: false, B: true, C: true }]);
	writeFirstUse(store, { D: true });
	await Promise.resolve();
	assert.equal(sets.length, 2, 'the next tick is a write of its own');
});

test('a change asked for while a write is under way is written too, not lost', async () => {
	const { store, sets } = prefs({}, (s) => s.length === 1 && writeFirstUse(store, { B: true }));
	writeFirstUse(store, { A: true });
	await new Promise((resolve) => setTimeout(resolve, 0));
	assert.deepEqual(sets, [{ A: true }, { A: true, B: true }]);
});
