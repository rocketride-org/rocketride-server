// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test for the Settings section merge: a registered section with a host
 * section's id takes its place, and the host's comes back on unregister.
 * Run via `./builder shell:test`.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { getRegisteredSettingsSections, registerSettingsSections } from '../workspace/settingsSections';
import { mergeSettingsSections } from './settingsMerge';

test('a registered section replaces the host section of its id in place, until it unregisters', () => {
	const own = [{ id: 'account:profile' }, { id: 'account:appearance', from: 'host' }, { id: 'privacy' }];
	const unregister = registerSettingsSections({
		id: 'home.desktop',
		getSections: () => [{ id: 'account:appearance', title: 'Appearance', render: () => null, from: 'app' }] as never,
		subscribe: () => () => {},
	});
	const merged = mergeSettingsSections(own, getRegisteredSettingsSections() as never as typeof own);
	assert.deepEqual(merged.map((s) => [s.id, (s as { from?: string }).from]), [['account:profile', undefined], ['account:appearance', 'app'], ['privacy', undefined]]);

	unregister();
	const after = mergeSettingsSections(own, getRegisteredSettingsSections() as never as typeof own);
	assert.deepEqual(after, own);
});
