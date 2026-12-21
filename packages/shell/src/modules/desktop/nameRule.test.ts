// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test for the first-use name field's rule: letters in any language plus
 * spaces, hyphens, apostrophes and periods; anything else is taken out with a
 * reason, and what the prefilled name already holds stays. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { cleanName } from './nameRule';

test('cleanName keeps names, takes out the rest and says why', () => {
	assert.deepEqual(cleanName("Zoë O'Brien-Núñez Jr."), { value: "Zoë O'Brien-Núñez Jr.", why: null });
	assert.deepEqual(cleanName('李 小龍'), { value: '李 小龍', why: null });
	assert.deepEqual(cleanName('  Ann  2Lee!'), { value: 'Ann Lee', why: 'chars' });
	assert.deepEqual(cleanName('a'.repeat(60)), { value: 'a'.repeat(50), why: 'long' });
	assert.deepEqual(cleanName('Sam (2)', 'Sam (2)'), { value: 'Sam (2)', why: null });
});
