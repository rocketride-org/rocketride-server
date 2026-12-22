// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// ROCKET APP VIEW — a blocked account draws the developer-id gate, never the workspace
// =============================================================================
//
// RocketApp itself cannot be rendered under node:test (it needs the running
// shell's providers), so its placement decision lives in rocketAppView.ts
// and RocketApp draws whatever it answers. Run via `rocket-ui:test`.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { rocketAppViewOf } from './rocketAppView';

test('a blocked or loading account draws the gate, before the workspace and before its placeholder', () => {
	assert.equal(rocketAppViewOf(true, true), 'gate', 'a workspace that finished booting behind the gate stays behind it');
	assert.equal(rocketAppViewOf(true, false), 'gate');
});

test('the product: the placeholder while the workspace boots, then the workspace', () => {
	assert.equal(rocketAppViewOf(false, false), 'initialising');
	assert.equal(rocketAppViewOf(false, true), 'workspace');
});
