// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { snapshotPrefsApi } from './PrefsContext';

test('snapshotPrefsApi: a write reads back before the next snapshot renders, so a landed save is not reported as dropped', () => {
	const patches: Record<string, unknown>[] = [];
	const prefs = snapshotPrefsApi({ theme: 'dark' }, (patch) => void patches.push(patch));
	prefs.setPref('graph.savedQueries', { c: [] });
	assert.deepEqual(prefs.getPref('graph.savedQueries'), { c: [] });
	assert.equal(prefs.getPref('theme'), 'dark');
	assert.deepEqual(patches, [{ 'graph.savedQueries': { c: [] } }]);
});

test('snapshotPrefsApi: a write the store refused is not read back, so it is not reported as saved', () => {
	const prefs = snapshotPrefsApi({}, () => false);
	prefs.setPref('sql.savedQueries', { c: [] });
	assert.equal(prefs.getPref('sql.savedQueries'), undefined);
});
