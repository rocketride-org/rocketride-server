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

/**
 * The server probe behind the settings pages: a server that did not answer is
 * `unreachable`, and only a server that answered is ever reported as lacking
 * cloud support.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { probeServer } from '../shared/util/serverProbe';
import type { IProbeClient, IProbeResponse } from '../shared/util/serverProbe';

/** What a fake server does at each step of the probe. */
interface IFakeServer {
	/** The connection fails with this error. */
	attachError?: Error;
	/** The request fails with this error. */
	requestError?: Error;
	/** The response to the probe. */
	response?: IProbeResponse;
}

/** A client over a fake server, recording what the probe did with it. */
function harness(server: IFakeServer): { make: (uri: string) => IProbeClient<string>; calls: string[] } {
	const calls: string[] = [];
	const make = (uri: string): IProbeClient<string> => ({
		attach: async (target, options) => {
			calls.push(`attach ${uri} ${target} ${options.timeout}`);
			if (server.attachError) throw server.attachError;
		},
		buildRequest: (command) => command,
		request: async (message, timeout) => {
			calls.push(`request ${message} ${timeout}`);
			if (server.requestError) throw server.requestError;
			return server.response ?? {};
		},
		disconnect: async () => {
			calls.push('disconnect');
		},
	});
	return { make, calls };
}

test('a cloud server that answers reports its capabilities, version and platform', async () => {
	const { make, calls } = harness({ response: { success: true, body: { version: { version: '4.0.0.1', hash: 'abc', stamp: 's' }, capabilities: ['saas'], platform: 'win32' } } });
	assert.deepEqual(await probeServer('http://localhost:5565', make, 5000), { version: '4.0.0.1', capabilities: ['saas'], platform: 'win32' });
	assert.deepEqual(calls, ['attach http://localhost:5565 http://localhost:5565 5000', 'request rrext_public_probe 5000', 'disconnect']);
});

test('an answer is read as given: a plain version string, no platform, capabilities that are not strings dropped', async () => {
	const plain = harness({ response: { body: { version: '3.1.2', capabilities: ['oss', 7, null] } } });
	assert.deepEqual(await probeServer('http://host', plain.make, 5000), { version: '3.1.2', capabilities: ['oss'] });
	const empty = harness({ response: { body: null } });
	assert.deepEqual(await probeServer('http://host', empty.make, 5000), { version: '', capabilities: [] });
});

test('a server that turns the connection away did not answer: unreachable, never "no cloud support"', async () => {
	for (const error of [new Error('Failed to connect to ws://localhost:5565/task/service: Unexpected server response: 403'), new Error('connect ECONNREFUSED 127.0.0.1:5565'), new Error('Connection timeout after 5000ms')]) {
		const { make, calls } = harness({ attachError: error });
		assert.deepEqual(await probeServer('http://localhost:5565', make, 5000), { version: '', capabilities: [], unreachable: true }, error.message);
		assert.deepEqual(calls, ['attach http://localhost:5565 http://localhost:5565 5000', 'disconnect'], 'no request is sent on a connection that never opened');
	}
});

test('a request that goes unanswered is unreachable too', async () => {
	const { make, calls } = harness({ requestError: new Error('Request timed out after 5000ms') });
	assert.deepEqual(await probeServer('http://localhost:5565', make, 5000), { version: '', capabilities: [], unreachable: true });
	assert.equal(calls[calls.length - 1], 'disconnect');
});

test('a server that refuses the probe command answered: reachable, with no capabilities', async () => {
	const { make } = harness({ response: { success: false } });
	assert.deepEqual(await probeServer('http://old-server', make, 5000), { version: '', capabilities: [] });
});

test('no address is unreachable and opens no connection', async () => {
	const { make, calls } = harness({});
	assert.deepEqual(await probeServer('', make, 5000), { version: '', capabilities: [], unreachable: true });
	assert.deepEqual(calls, []);
});

test('a disconnect that fails does not change the result', async () => {
	const make = (): IProbeClient<string> => ({
		attach: async () => undefined,
		buildRequest: (command) => command,
		request: async () => ({ body: { capabilities: ['saas'] } }),
		disconnect: async () => {
			throw new Error('socket already closed');
		},
	});
	assert.deepEqual(await probeServer('http://localhost:5565', make, 5000), { version: '', capabilities: ['saas'] });
});
