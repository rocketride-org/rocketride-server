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

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { waitUntil, type WaitHost } from './waitUntil';

/** A page that changes when told to, with timers run by hand. */
function fakeHost() {
	let listener: (() => void) | null = null;
	const timers = new Map<number, () => void>();
	let next = 1;
	const host: WaitHost = {
		watch: (cb) => {
			listener = cb;
			return () => {
				listener = null;
			};
		},
		setTimeout: (cb) => {
			timers.set(next, cb);
			return next++;
		},
		clearTimeout: (id) => {
			timers.delete(id);
		},
	};
	return {
		host,
		change: () => listener?.(),
		runTimers: () => {
			const due = [...timers.values()];
			timers.clear();
			due.forEach((cb) => cb());
		},
		watching: () => listener !== null,
		pending: () => timers.size,
	};
}

test('a check that passes at once neither watches nor schedules anything', () => {
	const page = fakeHost();
	let checks = 0;
	waitUntil(() => ++checks > 0, 400, page.host);
	assert.equal(checks, 1);
	assert.equal(page.watching(), false);
});

test('a page that sits still is not checked again', () => {
	const page = fakeHost();
	let checks = 0;
	waitUntil(() => (checks++, false), 400, page.host);
	page.runTimers();
	page.runTimers();
	assert.equal(checks, 1);
	assert.equal(page.pending(), 0);
});

test('many changes in one interval cost one check, and the wait ends once it passes', () => {
	const page = fakeHost();
	let checks = 0;
	let ready = false;
	waitUntil(() => (checks++, ready), 400, page.host);
	page.change();
	page.change();
	page.change();
	assert.equal(page.pending(), 1);
	page.runTimers();
	assert.equal(checks, 2);
	ready = true;
	page.change();
	page.runTimers();
	assert.equal(checks, 3);
	assert.equal(page.watching(), false);
	page.change();
	assert.equal(page.pending(), 0);
});

test('stopping the wait drops its timer and its watch', () => {
	const page = fakeHost();
	let checks = 0;
	const stop = waitUntil(() => (checks++, false), 400, page.host);
	page.change();
	stop();
	assert.equal(page.pending(), 0);
	assert.equal(page.watching(), false);
	page.runTimers();
	assert.equal(checks, 1);
});
