// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// EXECUTE GATE — unit tests for the per-connection "execute is off" state
// =============================================================================
//
// The store is module-level and keyed by endpoint key, so every test uses its
// own key.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { clearExecuteOff, executeGate, gatedControl, learnExecuteOff, subscribeExecuteGate } from '../src/sql/executeGate';
import { ALLOW_EXECUTE_OFF_TEXT } from '../src/sql/failure';

const REFUSAL = 'execute tool is disabled for this node (set allow_execute=true)';

describe('execute gate', () => {
	it('turns off once the node refuses execute', () => {
		assert.deepEqual(executeGate('gate-a'), { off: false, reason: undefined });
		assert.equal(learnExecuteOff('gate-a', `SQL execution failed: ${REFUSAL}`), true);
		assert.deepEqual(executeGate('gate-a'), { off: true, reason: ALLOW_EXECUTE_OFF_TEXT });
	});

	it("learns db_hotdata's own refusal too", () => {
		assert.equal(learnExecuteOff('gate-g', 'db_hotdata: raw SQL execution is disabled; enable allow_execute on the node'), true);
		assert.equal(executeGate('gate-g').off, true);
	});

	it('disables Apply and Run with the reason while execute is off', () => {
		assert.deepEqual(gatedControl(executeGate('gate-f'), false), { disabled: false, disabledReason: undefined });
		assert.deepEqual(gatedControl(executeGate('gate-f'), true), { disabled: true, disabledReason: undefined });
		learnExecuteOff('gate-f', REFUSAL);
		assert.deepEqual(gatedControl(executeGate('gate-f'), false), { disabled: true, disabledReason: ALLOW_EXECUTE_OFF_TEXT });
	});

	it('learns nothing from other failures, even ones naming allow_execute', () => {
		for (const message of [
			'relation "t" does not exist',
			'SQL execution failed: column "allow_execute" does not exist',
			"SQL execution failed: Error 1054: Unknown column 'allow_execute' in 'field list'",
		]) {
			assert.equal(learnExecuteOff('gate-b', message), false);
		}
		assert.equal(executeGate('gate-b').off, false);
	});

	it('keeps each connection separate, and clears', () => {
		learnExecuteOff('gate-c', REFUSAL);
		assert.equal(executeGate('gate-d').off, false);
		clearExecuteOff('gate-c');
		assert.deepEqual(executeGate('gate-c'), { off: false, reason: undefined });
	});

	it('notifies subscribers only when the state changes', () => {
		let calls = 0;
		const stop = subscribeExecuteGate(() => { calls++; });
		learnExecuteOff('gate-e', REFUSAL);
		learnExecuteOff('gate-e', REFUSAL);
		clearExecuteOff('gate-e');
		clearExecuteOff('gate-e');
		stop();
		assert.equal(calls, 2);
	});
});
