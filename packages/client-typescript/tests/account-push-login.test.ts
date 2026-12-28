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

/**
 * An account the server pushes while a login waits for its answer is the
 * account once the login has stored the answer: the answer no longer
 * replaces it (R02-C08-01-b1, as the Python client does).
 */

import { afterEach, it as test, jest } from '@jest/globals';
import assert from 'node:assert/strict';
import { RocketRideClient } from '../src/client/client';
import { TransportWebSocket } from '../src/client/core/TransportWebSocket';
import { AuthenticationException } from '../src/client/exceptions/index';
import type { DAPMessage } from '../src/client/types';

afterEach(() => {
	jest.restoreAllMocks();
});

const SIGNED_IN = { userId: 'user-1', userToken: 'rr_real_key', apps: [], serverFeatures: ['process'] };
/** As the server sends it: the whole account, its token blanked. */
const PUSHED = { userId: 'user-1', userToken: '', apps: [{ id: 'acme.clock' }] };

/** A client whose login is answered with `answer`; each of `pushes` reaches it while the answer is on its way. */
function loggingIn(pushes: Record<string, unknown>[], answer: Partial<DAPMessage>): RocketRideClient {
	jest.spyOn(TransportWebSocket.prototype, 'connect').mockResolvedValue();
	jest.spyOn(TransportWebSocket.prototype, 'disconnect').mockResolvedValue();
	const client = new RocketRideClient({ env: {}, persist: false });
	jest.spyOn(client, 'request').mockImplementation(async () => {
		for (const body of pushes) await client.onEvent({ type: 'event', seq: 7, event: 'apaext_account', body });
		return { type: 'response', command: 'auth', seq: 1, request_seq: 0, ...answer } as DAPMessage;
	});
	return client;
}

test('a push that arrives while the login waits for its answer is the account after the login', async () => {
	const client = loggingIn([PUSHED], { success: true, body: { ...SIGNED_IN } });
	try {
		await client.login('rr_real_key');
		const account = client.getAccountInfo() as unknown as Record<string, unknown>;
		assert.deepEqual(account.apps, PUSHED.apps);
		// The login's features and token stay, as for any push
		assert.deepEqual(account.serverFeatures, ['process']);
		assert.equal(account.userToken, 'rr_real_key');
		assert.equal(client.getApiKey(), 'rr_real_key');
	} finally {
		await client.detach();
	}
});

test('the newest push during a login is the one kept', async () => {
	const newer = { ...PUSHED, apps: [{ id: 'acme.clock' }, { id: 'acme.notes' }] };
	const client = loggingIn([PUSHED, newer], { success: true, body: { ...SIGNED_IN } });
	try {
		await client.login('rr_real_key');
		assert.deepEqual((client.getAccountInfo() as unknown as Record<string, unknown>).apps, newer.apps);
	} finally {
		await client.detach();
	}
});

test('a push for another user during a login is not applied', async () => {
	const client = loggingIn([{ ...PUSHED, userId: 'user-2' }], { success: true, body: { ...SIGNED_IN } });
	try {
		await client.login('rr_real_key');
		assert.deepEqual(client.getAccountInfo(), SIGNED_IN);
	} finally {
		await client.detach();
	}
});

test('a push during a refused login brings no account', async () => {
	const client = loggingIn([PUSHED], { success: false, message: 'no' });
	try {
		await assert.rejects(client.login('rr_real_key'), AuthenticationException);
		assert.equal(client.getAccountInfo(), undefined);
	} finally {
		await client.detach();
	}
});
