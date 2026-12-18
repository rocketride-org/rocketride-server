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
 * The sign-out edge the extension sends its webviews: in every connection
 * mode a sign-out (the credential gone while the realms hold an account) is
 * one edge, and a dropped connection (a null account, the credential still
 * stored) is none.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { createSignOutEdge, credentialPresent } from '../shared/util/signOutEdge';

/** An edge over a credential the test flips, counting the broadcasts. */
function harness(initiallyPresent = true): { edge: ReturnType<typeof createSignOutEdge>; sent: () => number; setPresent: (present: boolean) => void } {
	let present = initiallyPresent;
	let count = 0;
	const edge = createSignOutEdge({
		credentialPresent: async () => present,
		broadcast: () => {
			count += 1;
		},
	});
	return { edge, sent: () => count, setPresent: (next) => (present = next) };
}

test('an on-prem sign-out (the API key cleared, then the disconnect) is one edge', async () => {
	const { edge, sent, setPresent } = harness();
	await edge.accountPublished(true);

	setPresent(false);
	await edge.accountPublished(false);

	assert.equal(sent(), 1);
});

test('a dropped connection is no edge: the account goes null, the credential is still stored', async () => {
	const { edge, sent } = harness();
	await edge.accountPublished(true);

	await edge.accountPublished(false);
	await edge.accountPublished(true);

	assert.equal(sent(), 0);
});

test('a cloud sign-out seen by both checks is one edge', async () => {
	// The session is deleted (credentialChanged), then the connection drops (null account)
	const { edge, sent, setPresent } = harness();
	await edge.accountPublished(true);

	setPresent(false);
	await edge.credentialChanged();
	await edge.accountPublished(false);

	assert.equal(sent(), 1);
});

test('no account held, no edge; the next account arms it again', async () => {
	const { edge, sent, setPresent } = harness(false);
	await edge.credentialChanged();
	assert.equal(sent(), 0, 'nothing to end before any account');

	setPresent(true);
	await edge.accountPublished(true);
	setPresent(false);
	await edge.credentialChanged();
	assert.equal(sent(), 1);
});

/**
 * The realms as the host feeds them: the account they hold now, and, for
 * each broadcast, the account it ended (the last one published, which a
 * realm still holding it clears). Credential reads wait until the test
 * releases them.
 */
function realmsHarness(): {
	publish: (account: string | null) => Promise<void>;
	credentialChanged: () => Promise<void>;
	release: (present: boolean) => void;
	held: () => string | null;
	ended: string[];
} {
	let held: string | null = null;
	let last: string | null = null;
	const ended: string[] = [];
	const pending: Array<(present: boolean) => void> = [];
	const edge = createSignOutEdge({
		credentialPresent: () => new Promise<boolean>((resolve) => pending.push(resolve)),
		broadcast: () => {
			ended.push(last ?? '(none)');
			held = null;
		},
	});
	return {
		publish: (account) => {
			held = account;
			if (account !== null) last = account;
			return edge.accountPublished(account !== null);
		},
		credentialChanged: () => edge.credentialChanged(),
		release: (present) => pending.shift()?.(present),
		held: () => held,
		ended,
	};
}

/** Lets queued checks start their credential reads. */
const settle = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

test("a check still reading the store when a new account is published never ends the new account", async () => {
	const realms = realmsHarness();
	await realms.publish('ada');

	// Ada's connection drops and her check reads the store; Bob signs in meanwhile
	const adaCheck = realms.publish(null);
	await settle();
	await realms.publish('bob');
	realms.release(false);
	await adaCheck;

	assert.equal(realms.held(), 'bob', 'the realms keep Bob');
	assert.deepEqual(realms.ended, [], 'the stale check ended no one');

	// Bob's own sign-out ends Bob
	const bobCheck = realms.credentialChanged();
	await settle();
	realms.release(false);
	await bobCheck;
	assert.deepEqual(realms.ended, ['bob']);
});

test('a check asked for before a new account, and run after it, sends nothing', async () => {
	const realms = realmsHarness();
	await realms.publish('ada');

	// Two checks for Ada queue; Bob is published while the first one reads
	const first = realms.credentialChanged();
	const second = realms.credentialChanged();
	await settle();
	await realms.publish('bob');
	realms.release(true);
	await first;
	await settle();
	realms.release(false);
	await second;

	assert.equal(realms.held(), 'bob');
	assert.deepEqual(realms.ended, []);
});

test('a sign-out with no newer account ends the account the realms held', async () => {
	const realms = realmsHarness();
	await realms.publish('ada');

	// Ada signs out: her connection drops, and the store has no credential
	const check = realms.publish(null);
	await settle();
	realms.release(false);
	await check;

	assert.deepEqual(realms.ended, ['ada']);
	assert.equal(realms.held(), null);
});

test('an unreadable credential store is no evidence of a sign-out', async () => {
	let count = 0;
	const edge = createSignOutEdge({
		credentialPresent: async () => {
			throw new Error('secret storage unavailable');
		},
		broadcast: () => {
			count += 1;
		},
	});
	await edge.accountPublished(true);
	await edge.accountPublished(false);
	assert.equal(count, 0);
});

test('the credential a person signs in with, by mode', async () => {
	const signedIn = async (): Promise<boolean> => true;
	const signedOut = async (): Promise<boolean> => false;

	assert.equal(await credentialPresent('cloud', signedIn, ''), true);
	assert.equal(await credentialPresent('cloud', signedOut, 'key'), false, 'cloud reads the session, never the key');
	assert.equal(await credentialPresent('onprem', signedOut, 'key'), true);
	assert.equal(await credentialPresent('onprem', signedIn, '  '), false, 'a blank key is no key');
	// No sign-in in these modes: never a sign-out
	for (const mode of ['local', 'docker', 'service']) {
		assert.equal(await credentialPresent(mode, signedOut, ''), true, mode);
	}
});
