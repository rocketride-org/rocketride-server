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

/**
 * node:test suite for how often the balances are read again as the org is
 * credited and debited. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { oneAtATime } from './useLiveCredits';

/** A read the test finishes by hand: `started` counts the reads begun, `finish` ends the one that is out. */
function heldRead(): { read: () => Promise<void>; started: () => number; finish: () => Promise<void> } {
	let started = 0;
	let release: (() => void) | undefined;
	return {
		read: () => {
			started += 1;
			return new Promise<void>((resolve) => {
				release = resolve;
			});
		},
		started: () => started,
		finish: async () => {
			release?.();
			// The loop's own continuation runs before the test reads the count
			await new Promise<void>((resolve) => setImmediate(resolve));
		},
	};
}

test('a burst of debits during a read costs one more read, not one each', async () => {
	const held = heldRead();
	const refresh = oneAtATime(held.read);

	refresh();
	refresh();
	refresh();
	refresh();
	assert.equal(held.started(), 1);

	await held.finish();
	assert.equal(held.started(), 2);

	await held.finish();
	assert.equal(held.started(), 2);
});

test('a debit after the reads are over is read again', async () => {
	const held = heldRead();
	const refresh = oneAtATime(held.read);

	refresh();
	await held.finish();
	refresh();

	assert.equal(held.started(), 2);
});
