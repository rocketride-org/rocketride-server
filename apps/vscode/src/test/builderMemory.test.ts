// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// BUILDER MEMORY — what the App Builder holds outlives its unmount behind the gate
// =============================================================================
//
// The host retracts the app's :session topic once the builder takes a
// credential and never sends it again, and the Console and Errors feeds are
// never replayed; the builder unmounts behind the developer-id gate. The
// webview's memory hands both back to the next mount, under the identity
// rule: a different known user or organization starts fresh; an unknown
// account neither drops nor re-owns; an entry made while unknown is adopted
// by the first known identity.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { createBuilderMemory, createTakenSessions, sessionIdentityOf } from '../providers/views/app/builderMemory';

const ALICE_ACME = sessionIdentityOf({ userId: 'alice', organization: { id: 'acme' } });
const ALICE_OTHER = sessionIdentityOf({ userId: 'alice', organization: { id: 'other' } });
const BOB_ACME = sessionIdentityOf({ userId: 'bob', organization: { id: 'acme' } });
const UNKNOWN = sessionIdentityOf(undefined);

test('a credential taken before the gate is handed to the next mount under the same identity', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	sessions.take('acme.shop', ALICE_ACME, 'preview', 'preview-token');
	// The builder unmounted behind the gate; the gate opened; it mounts again
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: 'preview-token' });
	// Another app's builder has none
	assert.deepEqual(sessions.of('acme.other', ALICE_ACME), { authToken: '', previewToken: '' });
});

test('another known user or organization starts with none, and the old credentials are dropped', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	assert.deepEqual(sessions.of('acme.shop', ALICE_OTHER), { authToken: '', previewToken: '' });
	// Dropped, not merely hidden: back under the first identity there is nothing either
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: '', previewToken: '' });
	sessions.take('acme.shop', ALICE_ACME, 'window', 'again');
	assert.deepEqual(sessions.of('acme.shop', BOB_ACME), { authToken: '', previewToken: '' });
});

test('a credential taken while the account was not known is kept once it is known (adopted, not dropped)', () => {
	const sessions = createTakenSessions();
	// The handoff arrives while the engine is disconnected (no account yet)
	sessions.take('acme.shop', UNKNOWN, 'window', 'window-token');
	sessions.take('acme.shop', UNKNOWN, 'preview', 'preview-token');
	// The account arrives, the gate stands and opens, the builder mounts again
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: 'preview-token' });
	// Adopted by that identity: another one after it starts fresh
	assert.deepEqual(sessions.of('acme.shop', BOB_ACME), { authToken: '', previewToken: '' });
});

test('a mount while the account is not known keeps a known entry: neither dropped nor re-owned', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	// A disconnect: the account is not known for a moment
	assert.deepEqual(sessions.of('acme.shop', UNKNOWN), { authToken: 'window-token', previewToken: '' });
	// Still Alice's afterwards, and still dropped for Bob
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: '' });
	assert.deepEqual(sessions.of('acme.shop', BOB_ACME), { authToken: '', previewToken: '' });
});

test("the preview's sign-out drops its own session and keeps the window's", () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	sessions.take('acme.shop', ALICE_ACME, 'preview', 'preview-token');
	sessions.dropPreview('acme.shop', ALICE_ACME);
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: '' });
});

test('an empty credential is not recorded, and an account with no user has no identity', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', '');
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: '', previewToken: '' });
	assert.equal(UNKNOWN, '');
	assert.equal(sessionIdentityOf({ organization: { id: 'acme' } }), '');
	assert.equal(ALICE_ACME, 'alice/acme');
});

test("an entry made while the account was not known is claimed when the account arrives, so another account never adopts it", () => {
	const sessions = createTakenSessions();
	const backlogs = createBuilderMemory(() => ({ console: [] as string[], errors: [] as string[] }));
	// The builder mounts offline and takes a handoff, rows arrive
	const atMount = backlogs.of('acme.shop', UNKNOWN);
	sessions.take('acme.shop', UNKNOWN, 'window', 'alice-token');
	atMount.console.push("alice's build output");
	// Alice's account arrives while the builder stays mounted: it follows the account (AppWebview), claiming both
	assert.equal(backlogs.of('acme.shop', ALICE_ACME), atMount, 'the same arrays: claimed, not replaced');
	assert.equal(sessions.of('acme.shop', ALICE_ACME).authToken, 'alice-token');
	// Later another account mounts the builder: nothing of Alice's is handed over
	assert.deepEqual(backlogs.of('acme.shop', BOB_ACME), { console: [], errors: [] });
	assert.deepEqual(sessions.of('acme.shop', BOB_ACME), { authToken: '', previewToken: '' });
});

test("the Console and Errors backlogs outlive the builder's unmount: the next mount gets the same rows", () => {
	const backlogs = createBuilderMemory(() => ({ console: [] as string[], errors: [] as string[] }));
	// The builder pushes into the arrays it was given at mount
	const first = backlogs.of('acme.shop', ALICE_ACME);
	first.console.push('pnpm install: done');
	first.errors.push('TypeError: x is undefined');
	// Unmounted behind the gate; mounts again
	const second = backlogs.of('acme.shop', ALICE_ACME);
	assert.deepEqual(second, { console: ['pnpm install: done'], errors: ['TypeError: x is undefined'] });
	assert.equal(second.console, first.console, 'the same array: rows pushed after the remount are kept too');
	// Another organization's builder starts with none
	assert.deepEqual(backlogs.of('acme.shop', ALICE_OTHER), { console: [], errors: [] });
});
