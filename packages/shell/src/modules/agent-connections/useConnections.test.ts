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
 * node:test suite for the realm's connections hook and the realm's wiring:
 * what the hook answers for each store state (`connectionsOf`), whom the
 * screens answer for (`identityKey`), the connection manager's events the
 * store follows (`onIdentityEvents`, `onSignOutEvent`) and the window's
 * focus (`onWindowFocus`). Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createMemoryAgentConnectionsApi } from './memoryApi';
import { sampleFor } from './sampleWorkspace';
import { createAgentConnectionsStore } from './store';
import type { IConnectionsData, IStoreState } from './store';
import { connectionsOf, identityKey, onIdentityEvents, onSignOutEvent, onWindowFocus } from './useConnections';
import type { IIdentityAccount, IIdentityEvents } from './useConnections';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * The sample workspace as a store holds it once loaded, for its workspace admin.
 *
 * @returns The loaded data.
 */
async function sampleData(): Promise<IConnectionsData> {
	const api = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const [context, connections, types] = await Promise.all([api.context(), api.listConnections(), api.connectionTypes()]);
	return { context, connections, types, identity: 'rod/acme' };
}

/**
 * A connection manager that records its listeners, and lets the test emit.
 *
 * @returns The manager and its emit.
 */
function recordingManager(): { manager: IIdentityEvents; emit: (event: string) => void } {
	const handlers = new Map<string, Set<() => void>>();
	const manager: IIdentityEvents = {
		on(event, handler) {
			if (!handlers.has(event)) handlers.set(event, new Set());
			handlers.get(event)!.add(handler);
			return () => handlers.get(event)?.delete(handler);
		},
	};
	return { manager, emit: (event) => handlers.get(event)?.forEach((handler) => handler()) };
}

/** A store the hook's answer names for refresh; it is never loaded here. */
const store = createAgentConnectionsStore({ getApi: () => null });

// =============================================================================
// THE HOOK'S ANSWER
// =============================================================================

test('with nothing read yet the hook says loading, with empty lists and no caller', () => {
	const answer = connectionsOf({ phase: 'loading', error: null, data: null }, store);
	assert.equal(answer.status, 'loading');
	assert.deepEqual(answer.connections, []);
	assert.deepEqual(answer.types, []);
	assert.equal(answer.context, null);
	assert.equal(answer.refresh, store.reload);
});

test('with data read the hook is ready and answers the store’s connections, types and caller', async () => {
	const data = await sampleData();
	const answer = connectionsOf({ phase: 'ready', error: null, data }, store);
	assert.equal(answer.status, 'ready');
	assert.equal(answer.connections, data.connections);
	assert.equal(answer.types, data.types);
	assert.equal(answer.context, data.context);
	assert.equal(answer.refresh, store.reload);
});

test('a reload with data on screen stays ready, with the data it has', async () => {
	const data = await sampleData();
	const answer = connectionsOf({ phase: 'loading', error: null, data }, store);
	assert.equal(answer.status, 'ready');
	assert.equal(answer.connections, data.connections);
	assert.equal(answer.context, data.context);
});

test('a failed load and no server to ask are both an error; with no data, empty lists and no caller', () => {
	const states: IStoreState[] = [
		{ phase: 'error', error: 'Session expired', data: null },
		{ phase: 'offline', error: null, data: null },
	];
	for (const state of states) {
		const answer = connectionsOf(state, store);
		assert.equal(answer.status, 'error', state.phase);
		assert.deepEqual(answer.connections, []);
		assert.deepEqual(answer.types, []);
		assert.equal(answer.context, null);
	}
});

test('a reload that fails with data kept is an error that still answers the kept data', async () => {
	const data = await sampleData();
	const answer = connectionsOf({ phase: 'error', error: 'down', data }, store);
	assert.equal(answer.status, 'error');
	assert.equal(answer.connections, data.connections);
	assert.equal(answer.types, data.types);
	assert.equal(answer.context, data.context);
});

// =============================================================================
// THE IDENTITY AND THE EVENTS
// =============================================================================

test('the identity key is the signed-in person in their workspace', () => {
	// The same person and workspace, however the rest of the account changed, is the same key
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'acme' } }), 'u1/acme');
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'acme' }, displayName: 'Rod' } as IIdentityAccount), 'u1/acme');
	// Another workspace, or none, is another key
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'globex' } }), 'u1/globex');
	assert.equal(identityKey({ userId: 'u1', organization: null }), 'u1/');
	// No one signed in
	assert.equal(identityKey(undefined), null);
	assert.equal(identityKey({ organization: { id: 'acme' } }), null);
});

test('the store reloads on a connect as well as on an account update, and stops listening to both', () => {
	const { manager, emit } = recordingManager();
	let calls = 0;
	const off = onIdentityEvents(manager, () => calls++);

	// A connect with no account update still reloads; so does an account update; a logout does not
	emit('shell:connected');
	emit('shell:accountUpdate');
	emit('shell:logout');
	assert.equal(calls, 2);

	// Unsubscribed: neither reaches it
	off();
	emit('shell:connected');
	emit('shell:accountUpdate');
	assert.equal(calls, 2);
});

test('a sign-out reaches the store through the shell’s logout event, until it stops listening', () => {
	const { manager, emit } = recordingManager();
	let signedOut = 0;
	const off = onSignOutEvent(manager, () => signedOut++);

	// Only the logout event signs out; a connect or an account update does not
	emit('shell:connected');
	emit('shell:accountUpdate');
	emit('shell:logout');
	assert.equal(signedOut, 1);
	off();
	emit('shell:logout');
	assert.equal(signedOut, 1);
});

// =============================================================================
// THE WINDOW'S FOCUS
// =============================================================================

test('with no window, listening for focus does nothing and stopping is harmless', () => {
	assert.equal(typeof (globalThis as { window?: unknown }).window, 'undefined');
	let calls = 0;
	const off = onWindowFocus(() => calls++);
	assert.equal(typeof off, 'function');
	off();
	assert.equal(calls, 0);
});

test('with a window, each focus calls the listener until it stops listening', () => {
	// A stand-in window: an event target, which is what the listener needs of it
	const scope = globalThis as { window?: unknown };
	const win = new EventTarget();
	scope.window = win;
	try {
		let calls = 0;
		const off = onWindowFocus(() => calls++);
		win.dispatchEvent(new Event('focus'));
		win.dispatchEvent(new Event('blur'));
		assert.equal(calls, 1);
		off();
		win.dispatchEvent(new Event('focus'));
		assert.equal(calls, 1);
	} finally {
		delete scope.window;
	}
});
