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
import { followBilling, oneAtATime, readUnder } from './useLiveCredits';

/** Lets every promise that is ready run before the test looks. */
const settled = (): Promise<void> => new Promise<void>((resolve) => setImmediate(resolve));

/**
 * A client whose subscription the test answers by hand: `calls` lists what
 * was asked of it, in order.
 */
function heldClient(): { client: Parameters<typeof followBilling>[0]; calls: string[]; take: () => Promise<void>; refuse: () => Promise<void> } {
	const calls: string[] = [];
	let answer: { take: () => void; refuse: (error: Error) => void } | undefined;
	return {
		client: {
			addMonitor: (key, types) => {
				calls.push(`add ${key.token} ${types.join(',')}`);
				return new Promise<void>((resolve, reject) => {
					answer = { take: resolve, refuse: reject };
				});
			},
			removeMonitor: async (key, types) => {
				calls.push(`remove ${key.token} ${types.join(',')}`);
			},
		},
		calls,
		take: async () => {
			answer?.take();
			await settled();
		},
		refuse: async () => {
			answer?.refuse(new Error('refused'));
			await settled();
		},
	};
}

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

test('a read is newer than the sign-in reply it began under, not than one that arrived while it was out', async () => {
	const reply = { current: 'first reply' };
	let finish: ((balance: number) => void) | undefined;
	const reading = readUnder(
		reply,
		() =>
			new Promise<number>((resolve) => {
				finish = resolve;
			})
	);
	// A new sign-in reply arrives while the read is out
	reply.current = 'second reply';
	finish?.(90);
	assert.deepEqual(await reading, { since: 'first reply', balance: 90 });
});

test('the balances are read once when the subscription is answered, taken or refused', async () => {
	const taken = heldClient();
	let reads = 0;
	followBilling(taken.client, () => void reads++);
	await settled();
	assert.equal(reads, 0, 'not before the answer');
	await taken.take();
	assert.equal(reads, 1);

	const refused = heldClient();
	followBilling(refused.client, () => void reads++);
	await refused.refuse();
	assert.equal(reads, 2);
});

test('a subscription that was taken is given up when the page is left', async () => {
	const held = heldClient();
	const unfollow = followBilling(held.client);
	await held.take();
	unfollow();
	await settled();
	assert.deepEqual(held.calls, ['add * billing', 'remove * billing']);
});

test('a subscription the client refused is not given up: that would take the count of another listener', async () => {
	const held = heldClient();
	const unfollow = followBilling(held.client);
	await held.refuse();
	unfollow();
	await settled();
	assert.deepEqual(held.calls, ['add * billing']);
});

test('a page left before the server answered gives the subscription up once it is taken, and not when it is refused', async () => {
	const taken = heldClient();
	followBilling(taken.client)();
	await settled();
	assert.deepEqual(taken.calls, ['add * billing'], 'nothing is given up before the answer');
	await taken.take();
	assert.deepEqual(taken.calls, ['add * billing', 'remove * billing']);

	const refused = heldClient();
	followBilling(refused.client)();
	await refused.refuse();
	assert.deepEqual(refused.calls, ['add * billing']);
});
