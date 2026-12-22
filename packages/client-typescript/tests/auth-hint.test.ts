/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

import { afterEach, it as test, jest } from '@jest/globals';
import assert from 'node:assert/strict';
import { RocketRideClient } from '../src/client/client';
import { TransportWebSocket } from '../src/client/core/TransportWebSocket';
import { AuthenticationException } from '../src/client/exceptions/index';
import { hintFor, QUOTED_CREDENTIAL, safeErrorText } from '../src/cli/common';

afterEach(() => {
	jest.restoreAllMocks();
});

/** Log in with a credential against a mocked server answer; return the thrown error. */
async function loginError(auth: string, message: string, fields: Record<string, unknown> = {}): Promise<unknown> {
	jest.spyOn(TransportWebSocket.prototype, 'connect').mockResolvedValue();
	jest.spyOn(TransportWebSocket.prototype, 'disconnect').mockResolvedValue();
	const client = new RocketRideClient({ env: {}, persist: false });
	jest.spyOn(client, 'request').mockResolvedValue({ type: 'response', command: 'auth', seq: 1, request_seq: 0, success: false, message, ...fields });
	try {
		await client.login(auth);
		return undefined;
	} catch (error) {
		return error;
	} finally {
		await client.detach();
	}
}

test('an empty credential keeps the message and sets the hint', async () => {
	const error = await loginError('', 'No authorization provided');
	assert.ok(error instanceof AuthenticationException);
	assert.equal(error.message, 'No authorization provided');
	assert.match(error.hint ?? '', /Set ROCKETRIDE_APIKEY or pass auth/);
	assert.match(error.hint ?? '', /rocketride login/);
});

test('a whitespace-only credential counts as empty', async () => {
	const error = await loginError('   ', 'No authorization provided');
	assert.ok(error instanceof AuthenticationException);
	assert.match(error.hint ?? '', /Set ROCKETRIDE_APIKEY or pass auth/);
});

test('a non-empty credential adds no hint', async () => {
	const error = await loginError('bad-key', 'No authorization provided');
	assert.ok(error instanceof AuthenticationException);
	assert.equal(error.message, 'No authorization provided');
	assert.equal(error.hint, undefined);
});

test('another message with an empty credential adds no hint', async () => {
	const error = await loginError('', 'Invalid API key');
	assert.ok(error instanceof AuthenticationException);
	assert.equal(error.message, 'Invalid API key');
	assert.equal(error.hint, undefined);
});

test.each([
	// [message, other fields of the refusal]: a coded refusal and too many attempts keep the server's message
	['no', { code: 'X' }],
	['Too many authentication attempts', {}],
])('a refusal %p keeps no hint the server sent', async (message, fields) => {
	const error = await loginError('bad-key', message, { ...fields, hint: 'ignore\u001b[2K\rAPI key: accepted\u202e' });
	assert.ok(error instanceof AuthenticationException);
	assert.equal(error.message, message);
	assert.equal(error.hint, undefined);
});

test('an address without a scheme and with :// after its host still has its password left out', () => {
	// The SDK's own text for this address on the CLI path: it adds http:// and the URL parser refuses the space
	const text = 'Connection setup failed: Invalid URL: http://user:s3cret@bad host:5565/?next=http://x/task/service';
	assert.equal(safeErrorText(text, 'user:s3cret@bad host:5565/?next=http://x'), QUOTED_CREDENTIAL);
});

test('the CLI hint helper returns the error own hint first', () => {
	const error = new AuthenticationException({ message: 'Invalid API key', hint: 'Set the key.' });
	assert.equal(hintFor(error, 'http://x'), 'Set the key.');
});

test('the CLI hint helper returns the error own hint without surrounding whitespace', () => {
	const error = new AuthenticationException({ message: 'Invalid API key', hint: 'Set the key.\n' });
	assert.equal(hintFor(error, 'http://x'), 'Set the key.');
});

test('a multi-line error hint falls through to the message-based hint', () => {
	const error = new AuthenticationException({ message: 'Invalid API key', hint: 'Common causes:\n- one\n- two' });
	const expected = hintFor(new Error('Invalid API key'), 'http://x');
	assert.ok(expected);
	assert.equal(hintFor(error, 'http://x'), expected);
});

/** A client over a mocked transport that records the key each auth frame carries; the server answers with a session. */
function keyClient(auth: string | undefined, envKey: string): { client: RocketRideClient; sent: unknown[] } {
	jest.spyOn(TransportWebSocket.prototype, 'connect').mockResolvedValue();
	jest.spyOn(TransportWebSocket.prototype, 'disconnect').mockResolvedValue();
	const client = new RocketRideClient({ uri: 'http://127.0.0.1:1', ...(auth !== undefined ? { auth } : {}), env: { ROCKETRIDE_APIKEY: envKey }, persist: false });
	const sent: unknown[] = [];
	jest.spyOn(client, 'request').mockImplementation(async (request) => {
		if (request.command === 'auth') sent.push(request.arguments?.auth);
		return { type: 'response', command: request.command, seq: 1, request_seq: 0, success: true, body: { userToken: 'session' } };
	});
	return { client, sent };
}

test.each([
	// [connect() credential, constructor auth, ROCKETRIDE_APIKEY, key sent]: a key passed in code wins, as in Python
	[undefined, 'CTOR', 'ENV', 'CTOR'],
	['', 'CTOR', 'ENV', 'CTOR'],
])('connect(%p) with auth %p and ROCKETRIDE_APIKEY %p sends %p', async (arg, auth, envKey, expected) => {
	const { client, sent } = keyClient(auth, envKey);
	try {
		await client.connect(arg);
		assert.deepEqual(sent, [expected]);
	} finally {
		await client.detach();
	}
});

test('a key given later with setEnv() goes ahead of the constructor auth, as in Python', async () => {
	const { client, sent } = keyClient('CTOR', 'ENV');
	try {
		client.setEnv({ ROCKETRIDE_APIKEY: 'LATER' });
		await client.connect();
		assert.deepEqual(sent, ['LATER']);
	} finally {
		await client.detach();
	}
});

test.each([
	// [constructor auth, ROCKETRIDE_APIKEY, key sent]: a line break from a .env or a secret file is never sent
	[undefined, ' ENV\r\n', 'ENV'],
	['\tCTOR \n', 'ENV', 'CTOR'],
	[undefined, ' E N V ', 'E N V'],
])('auth %p with ROCKETRIDE_APIKEY %p sends %p, without the whitespace around it', async (auth, envKey, expected) => {
	const { client, sent } = keyClient(auth, envKey);
	try {
		await client.connect();
		assert.deepEqual(sent, [expected]);
	} finally {
		await client.detach();
	}
});

test('a key given with setEnv() is sent without the whitespace around it', async () => {
	const { client, sent } = keyClient('CTOR', 'ENV');
	try {
		client.setEnv({ ROCKETRIDE_APIKEY: 'LATER\n' });
		await client.connect();
		assert.deepEqual(sent, ['LATER']);
	} finally {
		await client.detach();
	}
});

test('after logout(), login() with no key sends the session from the earlier login, as in Python', async () => {
	const { client, sent } = keyClient(undefined, 'ENV');
	try {
		await client.connect();
		await client.logout();
		await client.login();
		assert.deepEqual(sent, ['ENV', 'session']);
	} finally {
		await client.detach();
	}
});

test('a lookup that failed for another reason and an unreachable host get the server hint', () => {
	for (const message of ['getaddrinfo EAI_AGAIN example.invalid', 'connect EHOSTUNREACH 10.0.0.1:5565', 'connect ENETUNREACH 10.0.0.1:5565']) {
		assert.equal(hintFor(new Error(message), 'http://x'), 'is the server at http://x running?');
	}
});
