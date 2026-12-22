// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// MODULE RAIL — a setting hides a listed module in its place
// =============================================================================
//
// Source Control shows while the workspace is in manual-commit mode and keeps
// its place in the list while it is hidden. Everything else in the list shows,
// in the list's order.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { railModules, SOURCE_CONTROL_MODULE } from './moduleRail';

/** A stored list with Source Control in the second place and an installed catalog module. */
const LIST = ['builtin.explorer', SOURCE_CONTROL_MODULE, 'builtin.agent', 'builtin.apps', 'rocketride.sql', 'builtin.toolStore'];

test('Source Control shows in its place while the workspace is in manual-commit mode', () => {
	assert.deepEqual(railModules(LIST, { manualCommit: true }), LIST);
});

test('in auto-commit mode Source Control is hidden and the rest keep the list order', () => {
	assert.deepEqual(railModules(LIST, { manualCommit: false }), ['builtin.explorer', 'builtin.agent', 'builtin.apps', 'rocketride.sql', 'builtin.toolStore']);
});

test('hidden, it keeps its place: back in manual mode it shows where it was', () => {
	const hidden = railModules(LIST, { manualCommit: false });
	assert.ok(!hidden.includes(SOURCE_CONTROL_MODULE));
	assert.equal(railModules(LIST, { manualCommit: true }).indexOf(SOURCE_CONTROL_MODULE), 1);
});

test('a list without Source Control shows none in either mode, and nothing is added here', () => {
	const list = ['builtin.explorer', 'builtin.agent', 'builtin.toolStore'];
	assert.deepEqual(railModules(list, { manualCommit: true }), list);
	assert.deepEqual(railModules(list, { manualCommit: false }), list);
});

test('Builder mode shows the Agent and Pipelines, whatever the list holds', () => {
	assert.deepEqual(railModules(LIST, { manualCommit: true, builder: true }), ['builtin.agent', 'builtin.pipelines']);
	assert.deepEqual(railModules([], { manualCommit: false, builder: true }), ['builtin.agent', 'builtin.pipelines']);
});
