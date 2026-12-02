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

test('a check still running for the old account never ends a newer one', async () => {
	let release: (present: boolean) => void = () => {};
	let count = 0;
	const edge = createSignOutEdge({
		credentialPresent: () =>
			new Promise<boolean>((resolve) => {
				release = resolve;
			}),
		broadcast: () => {
			count += 1;
		},
	});
	await edge.accountPublished(true);

	// The sign-out's check reads the store, and a new sign-in lands meanwhile
	const signOut = edge.accountPublished(false);
	const signIn = edge.accountPublished(true);
	await new Promise((r) => setTimeout(r, 0));
	release(false);
	await Promise.all([signOut, signIn]);
	assert.equal(count, 1, 'the old account ended once');

	// The new account is armed: its own sign-out is its own edge
	const next = edge.credentialChanged();
	await new Promise((r) => setTimeout(r, 0));
	release(false);
	await next;
	assert.equal(count, 2);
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
