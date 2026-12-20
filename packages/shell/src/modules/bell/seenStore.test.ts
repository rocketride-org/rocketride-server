// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// node:test suite for the bell's seen time in the shell prefs: one time per
// workspace, written without losing the others. Run by `./builder shell:test`.

import assert from 'node:assert/strict';
import test from 'node:test';
import { typedPrefs } from '../../components/workspace/prefsStore';
import type { PrefsStore, ShellPrefsMap } from '../../components/workspace/prefsStore';
import { readSeen, writeSeen } from './inboxModel';

/**
 * An in-memory prefs store over a plain object.
 *
 * @param initial - The starting values.
 * @returns The store.
 */
function memoryStore(initial: Record<string, unknown> = {}): PrefsStore {
	const data: Record<string, unknown> = { ...initial };
	const listeners = new Set<() => void>();
	return {
		snapshot: () => ({ ...data }),
		get: (key) => data[key],
		set: (key, value) => {
			data[key] = value;
			for (const cb of listeners) cb();
		},
		subscribe: (cb) => {
			listeners.add(cb);
			return () => {
				listeners.delete(cb);
			};
		},
		ready: Promise.resolve(),
	};
}

test('readSeen is null on an empty store and for a workspace never opened', () => {
	const p = typedPrefs<ShellPrefsMap>(memoryStore());
	assert.equal(readSeen(p, 'org-1'), null);
	writeSeen(p, 'org-2', 5);
	assert.equal(readSeen(p, 'org-1'), null);
});

test("writeSeen sets one workspace's time and keeps the others", () => {
	const p = typedPrefs<ShellPrefsMap>(memoryStore({ bellSeenAt: { 'org-2': 50 } }));
	let notified = 0;
	p.subscribe(() => notified++);
	writeSeen(p, 'org-1', 100);
	assert.deepEqual(p.get('bellSeenAt'), { 'org-1': 100, 'org-2': 50 });
	assert.equal(readSeen(p, 'org-1'), 100);
	assert.equal(readSeen(p, 'org-2'), 50);
	assert.equal(notified, 1);
});
