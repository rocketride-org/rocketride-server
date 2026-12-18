// MIT License
//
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
// CONFIRM SLOT — a displaced confirmation is answered, never left waiting
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { holdConfirm } from './confirmSlot';
import type { IConfirmSlot } from './confirmSlot';

test('a confirmation displaced by another settles as cancelled', async () => {
	// A Delete's confirmation, then a refused Play's connections offer that replaces its dialog
	const slot: IConfirmSlot = { current: null };
	const deleting = new Promise<boolean>((resolve) => holdConfirm(slot, resolve));
	const offering = new Promise<boolean>((resolve) => holdConfirm(slot, resolve));

	// The Delete's caller hears "cancelled" at once; the connections offer is the one now pending
	assert.equal(await deleting, false);
	slot.current?.(true);
	assert.equal(await offering, true);
});

test('the first confirmation waits in the slot with nothing to displace', () => {
	const slot: IConfirmSlot = { current: null };
	const answers: boolean[] = [];
	holdConfirm(slot, (confirmed) => answers.push(confirmed));
	assert.deepEqual(answers, []);
	assert.equal(typeof slot.current, 'function');
});
