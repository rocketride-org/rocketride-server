// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Only the answer to the question asked last is taken, whatever order the
 * answers come back in.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { LatestOnly } from '../shared/util/latestOnly';

test('the answer to the only question asked is current', () => {
	const latest = new LatestOnly();
	const current = latest.begin();
	assert.equal(current(), true);
});

test('an answer to an earlier question is not current, whenever it arrives', () => {
	const latest = new LatestOnly();
	// Asked while disconnected, then again once connected
	const disconnected = latest.begin();
	const connected = latest.begin();

	// The later answer first, then the earlier one, late
	assert.equal(connected(), true);
	assert.equal(disconnected(), false);
	// And the later one is still the current one afterwards
	assert.equal(connected(), true);
});

test('after the end no answer is current', () => {
	const latest = new LatestOnly();
	const current = latest.begin();
	latest.end();
	assert.equal(current(), false);
});
