// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TAKEN SESSIONS — a preview credential outlives the App Builder's unmount behind the gate
// =============================================================================
//
// The host retracts the app's :session topic once the builder takes a
// credential and never sends it again; the builder unmounts behind the
// developer-id gate. The webview's memory hands the credential back to the
// next mount, under the same identity only.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { createTakenSessions, sessionIdentityOf } from '../providers/views/app/takenSessions';

const ALICE_ACME = sessionIdentityOf({ userId: 'alice', organization: { id: 'acme' } });

test('a credential taken before the gate is handed to the next mount under the same identity', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	sessions.take('acme.shop', ALICE_ACME, 'preview', 'preview-token');
	// The builder unmounted behind the gate; the gate opened; it mounts again
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: 'preview-token' });
	// Another app's builder has none
	assert.deepEqual(sessions.of('acme.other', ALICE_ACME), { authToken: '', previewToken: '' });
});

test('another sign-in or another organization starts with none, and the old credentials are dropped', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	assert.deepEqual(sessions.of('acme.shop', sessionIdentityOf({ userId: 'alice', organization: { id: 'other' } })), { authToken: '', previewToken: '' });
	// Dropped, not merely hidden: back under the first identity there is nothing either
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: '', previewToken: '' });
	assert.deepEqual(sessions.of('acme.shop', sessionIdentityOf({ userId: 'bob', organization: { id: 'acme' } })), { authToken: '', previewToken: '' });
});

test("the preview's sign-out drops its own session and keeps the window's", () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', 'window-token');
	sessions.take('acme.shop', ALICE_ACME, 'preview', 'preview-token');
	sessions.dropPreview('acme.shop', ALICE_ACME);
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: 'window-token', previewToken: '' });
});

test('an empty credential is not recorded, and an unknown account has no identity', () => {
	const sessions = createTakenSessions();
	sessions.take('acme.shop', ALICE_ACME, 'window', '');
	assert.deepEqual(sessions.of('acme.shop', ALICE_ACME), { authToken: '', previewToken: '' });
	assert.equal(sessionIdentityOf(undefined), '');
	assert.equal(sessionIdentityOf({ organization: { id: 'acme' } }), '');
	assert.equal(ALICE_ACME, 'alice/acme');
});
