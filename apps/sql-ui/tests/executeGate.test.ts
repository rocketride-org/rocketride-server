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
import { clearExecuteOff, executeGate, gatedControl, learnExecuteOff, refreshSchemaAndRecheck, subscribeExecuteGate } from '../src/sql/executeGate';
import type { SqlSession } from '../src/connect';
import { ALLOW_EXECUTE_OFF_TEXT } from '../src/sql/failure';

const REFUSAL = 'execute tool is disabled for this node (set allow_execute=true)';

describe('execute gate', () => {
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
		assert.equal(learnExecuteOff('gate-b', 'SQL execution failed: column "allow_execute" does not exist'), false);
		// The refusal's words inside a database error are a quoted name.
		assert.equal(learnExecuteOff('gate-b', "Table 'shop.execute tool is disabled' doesn't exist"), false);
		assert.equal(executeGate('gate-b').off, false);
	});

	it('lets statements through again on Refresh Schema', async () => {
		learnExecuteOff('gate-h', REFUSAL);
		const session = { endpoint: { key: 'gate-h' }, dialect: async () => 'mysql', refreshSchema: async () => ({ tables: [] }) };
		await refreshSchemaAndRecheck(session as unknown as SqlSession);
		assert.equal(executeGate('gate-h').off, false);
	});

	it('keeps each connection separate, and notifies only when the state changes', () => {
		learnExecuteOff('gate-d', REFUSAL);
		let calls = 0;
		const stop = subscribeExecuteGate(() => { calls++; });
		learnExecuteOff('gate-e', REFUSAL);
		learnExecuteOff('gate-e', REFUSAL);
		clearExecuteOff('gate-e');
		clearExecuteOff('gate-e');
		stop();
		assert.equal(calls, 2);
		assert.equal(executeGate('gate-e').off, false);
		assert.equal(executeGate('gate-d').off, true);
	});
});
