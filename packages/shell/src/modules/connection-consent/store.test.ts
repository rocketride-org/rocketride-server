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
 * node:test suite for the allowed list's store (store.ts): the first listener
 * reads `client.consent.list`, no server is a state of its own, a failed read
 * says why, a session change or a sign-out drops what was read for someone
 * else, and the window's focus reads again. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ConsentListing, ConsentRecord } from 'rocketride';

import type { IConsentApi } from './api';
import { createConsentStore } from './store';

/** One waiting request, as `list` answers it. */
const LISTING: ConsentListing = {
	grants: [],
	requests: [{ id: 'r-1', state: 'waiting', owner: { kind: 'org', id: 'org-me', name: 'Northwind' }, subject: { kind: 'pipeline', publisherOrgId: 'org-acme', publisher: 'acme', publisherName: null, name: 'acme.steak', title: null, version: 4 } as ConsentRecord['subject'], uses: [], requestedBy: 'u-7', answeredBy: null, createdAt: null, updatedAt: null }],
};

/**
 * A stand-in for `client.consent` whose `list` answers what the test says.
 *
 * @param answer - What `list` answers, or an error it throws.
 * @returns The stand-in and how many times `list` was asked.
 */
function api(answer: () => ConsentListing) {
	const calls = { list: 0 };
	const seam: IConsentApi = {
		list: async () => {
			calls.list += 1;
			return answer();
		},
		answer: async () => ({ grants: [], refused: [] }),
		request: async () => ({ requests: [], refused: [] }),
		revoke: async (id) => ({ id, revoked: true }),
		refuse: async () => undefined,
	};
	return { seam, calls };
}

/** Lets pending promises settle. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test('the first listener reads the listing', async () => {
	const { seam, calls } = api(() => LISTING);
	const store = createConsentStore({ getApi: () => seam });
	store.subscribe(() => undefined);
	await settle();
	assert.equal(calls.list, 1);
	assert.deepEqual(store.getState(), { phase: 'ready', error: null, listing: LISTING });
});

test('with no server to ask the store says so', async () => {
	const store = createConsentStore({ getApi: () => null });
	store.subscribe(() => undefined);
	await settle();
	assert.deepEqual(store.getState(), { phase: 'offline', error: null, listing: null });
});

test('a failed read says why and keeps what was read before', async () => {
	let fail = false;
	const { seam } = api(() => {
		if (fail) throw new Error('the server is gone');
		return LISTING;
	});
	const store = createConsentStore({ getApi: () => seam });
	store.subscribe(() => undefined);
	await settle();
	fail = true;
	await store.reload();
	assert.deepEqual(store.getState(), { phase: 'error', error: 'the server is gone', listing: LISTING });
});

test('a session change drops the listing and reads again; a sign-out empties it', async () => {
	const { seam, calls } = api(() => LISTING);
	let session = (): void => undefined;
	let signOut = (): void => undefined;
	const store = createConsentStore({
		getApi: () => seam,
		onSessionChange: (listener) => {
			session = listener;
			return () => undefined;
		},
		onSignOut: (listener) => {
			signOut = listener;
			return () => undefined;
		},
	});
	store.subscribe(() => undefined);
	await settle();
	session();
	assert.equal(store.getState().listing, null, 'another person may be signed in: nothing of the last one shows');
	await settle();
	assert.equal(calls.list, 2);
	signOut();
	assert.deepEqual(store.getState(), { phase: 'offline', error: null, listing: null });
});

test('the window getting focus reads again while anyone listens', async () => {
	const { seam, calls } = api(() => LISTING);
	let focus = (): void => undefined;
	const store = createConsentStore({
		getApi: () => seam,
		onFocus: (listener) => {
			focus = listener;
			return () => {
				focus = () => undefined;
			};
		},
	});
	const stop = store.subscribe(() => undefined);
	await settle();
	focus();
	await settle();
	assert.equal(calls.list, 2);
	stop();
	focus();
	await settle();
	assert.equal(calls.list, 2, 'no one listens: nothing is read');
});
