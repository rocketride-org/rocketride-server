// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test for the first-use name field's rule: letters in any language plus
 * spaces, hyphens, apostrophes and periods; anything else is taken out with a
 * reason, and what the prefilled name already holds stays. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { cleanName, nameInitials, nameReady } from './nameRule';

test('cleanName keeps names, takes out the rest and says why', () => {
	assert.deepEqual(cleanName("Zoë O'Brien-Núñez Jr."), { value: "Zoë O'Brien-Núñez Jr.", why: null });
	assert.deepEqual(cleanName('李 小龍'), { value: '李 小龍', why: null });
	assert.deepEqual(cleanName('  Ann  2Lee!'), { value: 'Ann Lee', why: 'chars' });
	assert.deepEqual(cleanName('a'.repeat(60)), { value: 'a'.repeat(50), why: 'long' });
	assert.deepEqual(cleanName('Sam (2)', 'Sam (2)'), { value: 'Sam (2)', why: null });
});

test('digits of other scripts are not letters: taken out, and no name on their own', () => {
	assert.deepEqual(cleanName('١٢٣'), { value: '', why: 'chars' });
	assert.deepEqual(cleanName('Ann १'), { value: 'Ann ', why: 'chars' });
	assert.equal(nameReady('١٢٣', ''), false);
	// The prefilled name, unchanged, still goes on
	assert.equal(nameReady('١٢٣', '١٢٣'), true);
});

test('a letter outside the first plane is kept whole; emoji are taken out; the length counts whole characters', () => {
	assert.deepEqual(cleanName('\u{20BB7}田'), { value: '\u{20BB7}田', why: null });
	assert.deepEqual(cleanName('Ann\u{1F600}'), { value: 'Ann', why: 'chars' });
	assert.deepEqual(cleanName('\u{20BB7}'.repeat(60)), { value: '\u{20BB7}'.repeat(50), why: 'long' });
});

test('initials are whole characters', () => {
	assert.deepEqual(nameInitials('\u{20BB7}田 太郎'), ['\u{20BB7}', '太']);
	assert.deepEqual(nameInitials('ann lee'), ['A', 'L']);
});
