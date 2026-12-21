// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Day 1 greeting (greeting.ts plainGreeting): the
 * part of the day by the hour, with and without a name. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { plainGreeting } from './greeting';

/** A local time today. */
const at = (h: number, m: number): Date => {
	const d = new Date(2026, 0, 15);
	d.setHours(h, m, 0, 0);
	return d;
};

test('the part of the day follows the hour', () => {
	assert.equal(plainGreeting('Ada', at(11, 59)), 'Good morning, Ada');
	assert.equal(plainGreeting('Ada', at(12, 0)), 'Good afternoon, Ada');
	assert.equal(plainGreeting('Ada', at(17, 59)), 'Good afternoon, Ada');
	assert.equal(plainGreeting('Ada', at(18, 0)), 'Good evening, Ada');
	assert.equal(plainGreeting('Ada', at(0, 0)), 'Good morning, Ada');
});

test('without a name, the greeting alone', () => {
	assert.equal(plainGreeting(undefined, at(9, 0)), 'Good morning');
	assert.equal(plainGreeting('', at(9, 0)), 'Good morning');
});

test('no greeting has an em-dash', () => {
	for (let h = 0; h < 24; h++) {
		assert.ok(!plainGreeting('Ada', at(h, 30)).includes('\u2014'));
		assert.ok(!plainGreeting(undefined, at(h, 30)).includes('\u2014'));
	}
});
