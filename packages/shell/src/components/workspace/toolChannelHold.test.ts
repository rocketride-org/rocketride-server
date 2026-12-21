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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// Tests for the op lane's hold: a call that reaches a controller's channel
// before it serves anything waits for the serve instead of being dropped.

import { mock, test } from 'node:test';
import assert from 'node:assert/strict';
import { createToolChannel } from './toolChannel';
import type { IToolPeer, ToolChannel } from './toolChannel';
import { TOOL_RELAY_BUFFER_LIMIT } from './toolRelay';

/** Ten zero-delay hops flush any delivery chain (see toolOps.test.ts). */
const settle = async (): Promise<void> => {
	for (let i = 0; i < 10; i++) await new Promise((resolve) => setTimeout(resolve, 0));
};

/** Two channels over a pipe that delivers each post on a fresh macrotask. */
function channelPair(): { frame: ToolChannel; controller: ToolChannel } {
	const subs = [new Set<(m: unknown) => void>(), new Set<(m: unknown) => void>()];
	const peer = (mine: number): IToolPeer => ({
		post: (message) => setTimeout(() => subs[1 - mine].forEach((cb) => cb(message)), 0),
		subscribe: (cb) => {
			subs[mine].add(cb);
			return () => subs[mine].delete(cb);
		},
	});
	return { frame: createToolChannel(peer(0)), controller: createToolChannel(peer(1)) };
}

test('a call that arrives before its op is served is held, then answered once served', async () => {
	const { frame, controller } = channelPair();
	const echo = frame.call('test.echo', 'early', { timeoutMs: 500 });
	const other = frame.call('test.other', undefined, { timeoutMs: 500 });
	await settle();

	let runs = 0;
	controller.serveOp('test.echo', (text) => `echo:${text}:${++runs}`);
	controller.serveOp('test.other', () => 'other');
	assert.deepEqual(await Promise.all([echo, other]), ['echo:early:1', 'other']);
	await settle();
	assert.equal(runs, 1);
});

test('a controller that starts serving and then stops keeps a held call for its next serve', async () => {
	const { frame, controller } = channelPair();
	const answer = frame.call('test.echo', 'early', { timeoutMs: 500 });
	await settle();

	let stoppedRuns = 0;
	const stop = controller.serveOp('test.echo', () => ++stoppedRuns);
	stop();
	await settle();

	controller.serveOp('test.echo', (text) => `echo:${text}`);
	assert.equal(await answer, 'echo:early');
	assert.equal(stoppedRuns, 0);
});

test('a caller gives up only once the wall clock passes its deadline, and its held call is then not run', async (t) => {
	t.after(() => mock.timers.reset());
	mock.timers.enable({ apis: ['Date'], now: 1_000 });
	const { frame, controller } = channelPair();
	let gaveUp = false;
	const late = assert.rejects(frame.call('test.echo', 'late', { timeoutMs: 20 }), /did not answer/).then(() => (gaveUp = true));
	await new Promise((resolve) => setTimeout(resolve, 60));
	assert.equal(gaveUp, false, 'its timer fired, but the wall clock is short of the deadline');
	mock.timers.tick(20);
	await late;
	let ran = false;
	controller.serveOp('test.echo', () => (ran = true));
	await settle();
	assert.equal(ran, false);
});

test('a caller whose wall clock was set back further than its timeout still gives up on its timer', async (t) => {
	t.after(() => mock.timers.reset());
	mock.timers.enable({ apis: ['Date'], now: 1_000 });
	const late = channelPair().frame.call('test.echo', 'late', { timeoutMs: 20 });
	mock.timers.setTime(0);
	await assert.rejects(late, /did not answer/);
});

test('a timeout beyond the timer maximum, or Infinity, waits on one clamped timer at a time', () => {
	const real = globalThis.setTimeout;
	const timers: { cb: () => void; ms: number }[] = [];
	globalThis.setTimeout = ((cb: () => void, ms: number) => (timers.push({ cb, ms }), 0)) as unknown as typeof setTimeout;
	try {
		const channel = createToolChannel({ post: () => {}, subscribe: () => () => {} });
		for (const timeoutMs of [2 ** 32, Infinity]) {
			timers.length = 0;
			void channel.call('test.echo', undefined, { timeoutMs });
			timers[0].cb();
			assert.deepEqual(
				timers.map((t) => t.ms),
				[0x7fffffff, 0x7fffffff],
				'armed, then re-armed once, never above the maximum'
			);
		}
	} finally {
		globalThis.setTimeout = real;
	}
});

test('the hold is capped: a call beyond the cap drops the oldest, which gets an error reply and is never run', async () => {
	let feed: (m: unknown) => void = () => {};
	const replies: { id?: string; ok?: boolean; error?: string }[] = [];
	const controller = createToolChannel({ post: (m) => replies.push(m as object), subscribe: (cb) => ((feed = cb), () => {}) });
	const ran: unknown[] = [];
	for (let i = 0; i <= TOOL_RELAY_BUFFER_LIMIT; i++) feed({ __rrtool: 'call', id: `peer:${i}`, op: 'test.echo', args: i });
	assert.deepEqual([replies.length, replies[0].id, replies[0].ok], [1, 'peer:0', false]);
	assert.match(replies[0].error ?? '', /dropped/);

	controller.serveOp('test.echo', (i) => ran.push(i));
	await settle();
	assert.deepEqual([ran.length, ran[0]], [TOOL_RELAY_BUFFER_LIMIT, 1]);
});
