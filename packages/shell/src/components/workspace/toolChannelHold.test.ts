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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createToolChannel } from './toolChannel';
import type { IToolPeer, ToolChannel } from './toolChannel';
import { createLoopbackPeer } from './toolHost';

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

	controller.serveOp('test.echo', (text) => `echo:${text}`);
	controller.serveOp('test.other', () => 'other');
	assert.deepEqual(await Promise.all([echo, other]), ['echo:early', 'other']);
});

test('a loopback channel never runs its own call, even when it serves before the call times out', async () => {
	// Non-regression guard for "a loopback call is still ignored": it passes on
	// the pre-hold channel too. One channel as both caller and controller (VS
	// Code's sidebar builtins): holding its own call would answer it here.
	const channel = createToolChannel(createLoopbackPeer());
	const ran: unknown[] = [];
	const own = assert.rejects(channel.call('test.echo', 'own', { timeoutMs: 300 }), /did not answer within/);
	await settle();

	channel.serveOp('test.echo', (text) => ran.push(text));
	await settle();
	assert.deepEqual(ran, []);
	await own;
});
