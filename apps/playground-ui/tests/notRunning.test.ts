// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * When the pane reads again an agent that is not running (core/notRunning.ts).
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { NOT_RUNNING_MAX_ATTEMPTS, NOT_RUNNING_MAX_MS, retryDelay } from '../src/core/notRunning';

test('retryDelay: any other failure is not read again', () => {
	for (const code of [undefined, '', 'TASK_AUTH_REQUIRED', 'TASK_NOT_FOUND', 'NETWORK']) {
		assert.equal(retryDelay(code, 0), null);
	}
});

test('retryDelay: an agent that is not running is read again after 4 seconds, then ever later, up to a minute', () => {
	const delays = Array.from({ length: 7 }, (_, attempt) => retryDelay('TASK_NOT_REGISTERED', attempt));
	assert.deepEqual(delays, [4_000, 8_000, 16_000, 32_000, 60_000, 60_000, 60_000]);
	assert.equal(Math.max(...(delays as number[])), NOT_RUNNING_MAX_MS);
});

test('retryDelay: the pane stops asking after its last attempt', () => {
	assert.equal(retryDelay('TASK_NOT_REGISTERED', NOT_RUNNING_MAX_ATTEMPTS - 1), NOT_RUNNING_MAX_MS);
	assert.equal(retryDelay('TASK_NOT_REGISTERED', NOT_RUNNING_MAX_ATTEMPTS), null);
	assert.equal(retryDelay('TASK_NOT_REGISTERED', NOT_RUNNING_MAX_ATTEMPTS + 5), null);
	assert.equal(retryDelay('TASK_NOT_REGISTERED', -1), null);
	assert.equal(retryDelay('TASK_NOT_REGISTERED', Number.NaN), null);
});
