// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the Settings nav: everything that is not one of
 * Settings' own groups sits under "App settings", the apps' plain sections
 * first, then each app's group folded under its name. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import type React from 'react';
import { findAll, shallow } from '../../util/testShallow';
import { buildSettingsNav } from '../workspace/settingsNav';
import { SettingsNav } from './SettingsNav';
import type { ISettingsNavProps } from './SettingsNav';

test("an app's group sits under App settings, after the apps' plain sections", () => {
	const menu = buildSettingsNav([
		{ id: 'account:profile', title: 'Profile', group: { id: 'account', label: 'Account' }, order: 10 },
		{ id: 'general', title: 'General' },
		{ id: 'builder', title: 'Builder', group: { id: 'rocket-builder', label: 'Rocket Builder' } },
		{ id: 'search', title: 'Search' },
	]);
	const tree = shallow(SettingsNav as (p: ISettingsNavProps) => React.ReactElement, { menu, activeId: '', onSelect: () => {} }).render();

	// The nav in order: labels, rows and folds
	const drawn = findAll(tree, (el) => el.type === 'p' || 'entry' in (el.props as object) || 'entries' in (el.props as object)).map((el) => {
		const props = el.props as { children?: unknown; entry?: { id: string }; label?: string };
		if (el.type === 'p') return `label:${String(props.children)}`;
		return props.entry ? `row:${props.entry.id}` : `fold:${props.label}`;
	});
	assert.deepEqual(drawn, ['label:Account', 'row:account:profile', 'label:App settings', 'row:general', 'row:search', 'fold:Rocket Builder']);
});
