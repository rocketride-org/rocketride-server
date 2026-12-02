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

// Tests for the tool op-call mechanism: opt-in correlation, reply-iff-tracked,
// error and timeout propagation, and reply claiming when several frame
// clients share the broadcast reply path.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createToolOpClient, createToolOpServer, asToolCallMessage, asToolReplyMessage } from './toolOps';
import type { ToolOpMap, ToolOpSpec } from './toolOps';
import { createToolChannel } from './toolChannel';
import type { IToolPeer, ToolChannel } from './toolChannel';
import { createLoopbackPeer } from './toolHost';
import { TOOL_RELAY_BUFFER_LIMIT } from './toolRelay';

type Peer = IToolPeer;

/**
 * Drains pending delivery. The peer pair posts on setTimeout(0) — a fixed
 * delay races chained deliveries when the event loop is starved (parallel
 * builder tasks). Each zero-delay hop yields one FULL loop turn, so ten
 * hops flush any delivery chain regardless of load.
 */
const settle = async (): Promise<void> => {
	for (let i = 0; i < 10; i++) {
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
};

/**
 * An in-memory frame↔controller peer pair with the hosts' asynchronous
 * delivery semantics (each post lands on a fresh macrotask) and the
 * broadcast property of the real relays: every frame-side subscriber sees
 * every controller-side post (replies included).
 */
function channelPair(): { frame: ToolChannel; framePeer: Peer; controller: ToolChannel } {
	const { frame, controller } = peerPair();
	return { frame: createToolChannel(frame), framePeer: frame, controller: createToolChannel(controller) };
}

function peerPair(): { frame: Peer; controller: Peer } {
	const frameSubs = new Set<(m: unknown) => void>();
	const controllerSubs = new Set<(m: unknown) => void>();
	const deliver = (subs: Set<(m: unknown) => void>, message: unknown) => {
		setTimeout(() => {
			for (const cb of subs) cb(message);
		}, 0);
	};
	return {
		frame: {
			post: (message) => deliver(controllerSubs, message),
			subscribe: (cb) => {
				frameSubs.add(cb);
				return () => frameSubs.delete(cb);
			},
		},
		controller: {
			post: (message) => deliver(frameSubs, message),
			subscribe: (cb) => {
				controllerSubs.add(cb);
				return () => controllerSubs.delete(cb);
			},
		},
	};
}

/** The test tool's op map — the protocol-map pattern apps use. */
interface TestOps extends ToolOpMap {
	'test.echo': ToolOpSpec<{ text: string }, string>;
	'test.fail': ToolOpSpec<undefined, never>;
	'test.unknown': ToolOpSpec<undefined, never>;
	'test.slow': ToolOpSpec<undefined, string>;
}

test('a tracked call round-trips through a plain handler', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.echo', async ({ text }) => `echo:${text}`);
	const call = createToolOpClient<TestOps>(frame);

	assert.equal(await call('test.echo', { text: 'hi' }), 'echo:hi');
	server.dispose();
});

test('a handler error becomes the caller rejection, message intact', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.fail', async () => {
		throw new Error('column does not exist');
	});
	const call = createToolOpClient<TestOps>(frame);

	await assert.rejects(call('test.fail', undefined), /column does not exist/);
	server.dispose();
});

test('an unserved op rejects instead of hanging (while the controller serves anything)', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.echo', async ({ text }) => `echo:${text}`);
	const call = createToolOpClient<TestOps>(frame);

	await assert.rejects(call('test.unknown', undefined), /No handler serves 'test.unknown'/);
	server.dispose();
});

test('a call that arrives before its op is served is held, then answered once served', async () => {
	const { frame, controller: ctrl } = channelPair();
	const call = createToolOpClient<TestOps>(frame);
	const echo = call('test.echo', { text: 'early' });
	const slow = call('test.slow', undefined);
	await settle();

	// Ops register one at a time: serving the first must not reject the
	// call still waiting for the second.
	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.echo', async ({ text }) => `echo:${text}`);
	await settle();
	server.serve('test.slow', async () => 'slow');
	assert.deepEqual(await Promise.all([echo, slow]), ['echo:early', 'slow']);
	server.dispose();
});

test('a held call whose op is never served still times out honestly', async () => {
	const { frame } = channelPair();
	const call = createToolOpClient<TestOps>(frame);
	await assert.rejects(call('test.unknown', undefined, { timeoutMs: 30 }), /did not answer within/);
});

test('the hold is bounded: past the limit the oldest held call is dropped', async () => {
	const { frame, controller: ctrl } = channelPair();
	const call = createToolOpClient<TestOps>(frame);
	const oldest = call('test.echo', { text: 'oldest' }, { timeoutMs: 200 });
	const rest = Array.from({ length: TOOL_RELAY_BUFFER_LIMIT }, (_, i) => call('test.echo', { text: String(i) }));
	await settle();

	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.echo', async ({ text }) => text);
	assert.equal((await Promise.all(rest)).length, TOOL_RELAY_BUFFER_LIMIT);
	await assert.rejects(oldest, /did not answer within/);
	server.dispose();
});

test('a loopback channel never holds its own call, and answers it once it serves', async () => {
	// On a loopback pipe the channel sees its own call: holding it would
	// replay it into a later serve, after the caller already gave up.
	const channel = createToolChannel(createLoopbackPeer());
	const call = createToolOpClient<TestOps>(channel);
	await assert.rejects(call('test.echo', { text: 'own' }, { timeoutMs: 30 }), /did not answer within/);

	const seen: string[] = [];
	const server = createToolOpServer<TestOps>(channel);
	server.serve('test.echo', async ({ text }) => {
		seen.push(text);
		return `echo:${text}`;
	});
	assert.equal(await call('test.echo', { text: 'served' }), 'echo:served');
	assert.deepEqual(seen, ['served']);
	server.dispose();
});

test('a timeout rejects with an answer-not-execution error; the late reply is dropped silently', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	let release!: () => void;
	server.serve('test.slow', () => new Promise<string>((resolve) => (release = () => resolve('late'))));
	const call = createToolOpClient<TestOps>(frame);

	await assert.rejects(call('test.slow', undefined, { timeoutMs: 20 }), /may still be executing/);
	// The handler finishes afterwards; its reply finds no pending entry and
	// must be ignored (no unhandled rejection, no resurrection).
	release();
	await settle();
	server.dispose();
});

test('each client claims only its own replies off the shared broadcast', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	server.serve('test.echo', async ({ text }) => `echo:${text}`);
	const clientA = createToolOpClient<TestOps>(frame);
	const clientB = createToolOpClient<TestOps>(frame);

	const [a, b] = await Promise.all([clientA('test.echo', { text: 'A' }), clientB('test.echo', { text: 'B' })]);
	assert.equal(a, 'echo:A');
	assert.equal(b, 'echo:B');
	server.dispose();
});

test('a plain channel EVENT runs the same handler and produces NO reply', async () => {
	const { frame, framePeer, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	const seen: unknown[] = [];
	server.serve('test.echo', async (args) => {
		seen.push(args);
		return 'ignored';
	});
	const strays: unknown[] = [];
	framePeer.subscribe((message) => {
		if (asToolReplyMessage(message)) strays.push(message);
	});

	// The uncorrelated path: sendEvent - same name, no correlation id.
	frame.sendEvent('test.echo', { via: 'event' });
	await settle();

	assert.deepEqual(seen, [{ via: 'event' }]);
	assert.equal(strays.length, 0);
	server.dispose();
});

test('unserve removes exactly its handler; dispose silences the server', async () => {
	const { frame, controller: ctrl } = channelPair();
	const server = createToolOpServer<TestOps>(ctrl);
	// A second live op keeps the registry non-empty, so the unserved name
	// gets the helpful rejection rather than the silent-timeout path.
	server.serve('test.slow', async () => 'still here');
	const unserve = server.serve('test.echo', async ({ text }) => `one:${text}`);
	unserve();
	const call = createToolOpClient<TestOps>(frame);
	await assert.rejects(call('test.echo', { text: 'x' }, { timeoutMs: 5_000 }), /No handler serves/);

	server.serve('test.echo', async ({ text }) => `two:${text}`);
	server.dispose();
	// Disposed server: the registry is empty, so the call is held for a
	// serve that never comes — only the timeout fires.
	await assert.rejects(call('test.echo', { text: 'y' }, { timeoutMs: 30 }), /did not answer within/);
});

test('wire guards narrow calls and replies and reject the other kinds', () => {
	assert.ok(asToolCallMessage({ __rrtool: 'call', id: '1', op: 'x' }));
	assert.ok(asToolReplyMessage({ __rrtool: 'reply', id: '1', ok: true }));
	assert.equal(asToolCallMessage({ __rrtool: 'state', topic: 't', snapshot: {} }), null);
	assert.equal(asToolCallMessage({ __rrtool: 'reply', id: '1', ok: true }), null);
	assert.equal(asToolReplyMessage({ __rrtool: 'event', name: 'n' }), null);
	assert.equal(asToolReplyMessage(null), null);
	assert.equal(asToolCallMessage('call'), null);
});
