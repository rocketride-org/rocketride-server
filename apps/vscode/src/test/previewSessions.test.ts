// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PREVIEW SESSIONS — the host answers the preview's credentials for who it is NOW
// =============================================================================
//
// host.preview.session (ops/previewOps.ts) answers previewSessionOf over the
// host's identity and its connection's credential, with the preview tokens
// the host keeps (PreviewTokens, following the host through followHost).
// These are the sequences the review named: a panel opened under one
// account, a sign-out, another account; a panel opened while disconnected;
// a sign-out; an organization switch within one user; and the preview
// token's life.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { PreviewTokens, followHost, keepsPreviewLogin, mayBeginPreviewLogin, previewSessionOf, sessionIdentityOf } from '../appdev/previewSessions';
import type { IPreviewSessionSource } from '../appdev/previewSessions';
import { PresentedCredential } from '../connection/presentedCredential';

const ALICE_ACME = sessionIdentityOf({ userId: 'alice', organization: { id: 'acme' } });
const ALICE_OTHER = sessionIdentityOf({ userId: 'alice', organization: { id: 'other' } });
const BOB_ACME = sessionIdentityOf({ userId: 'bob', organization: { id: 'acme' } });

/** A fake host: who it is signed in as, the credential its store holds, and its two event streams. */
function fakeHost() {
	const state = { identity: '', credential: '' };
	const identityListeners = new Set<() => void>();
	const signOutListeners = new Set<() => void>();
	const source: IPreviewSessionSource = {
		identity: () => state.identity,
		windowCredential: async () => {
			if (!state.credential) throw new Error('Please sign in to RocketRide Cloud to connect.');
			return state.credential;
		},
	};
	const tokens = new PreviewTokens();
	const stop = followHost(tokens, {
		identity: () => state.identity,
		onIdentityEvent: (listener) => {
			identityListeners.add(listener);
			return () => identityListeners.delete(listener);
		},
		onSignOut: (listener) => {
			signOutListeners.add(listener);
			return () => signOutListeners.delete(listener);
		},
	});
	return {
		state,
		source,
		tokens,
		stop,
		/** The host signs in (or switches): the connection events fire. */
		signIn(identity: string, credential: string): void {
			state.identity = identity;
			state.credential = credential;
			for (const listener of identityListeners) listener();
		},
		/** The host signs out: the credential goes, the connection drops, the edge fires. */
		signOut(): void {
			state.identity = '';
			state.credential = '';
			for (const listener of identityListeners) listener();
			for (const listener of signOutListeners) listener();
		},
		/** The connection drops without a sign-out: the stored credential stays. */
		disconnect(): void {
			state.identity = '';
			for (const listener of identityListeners) listener();
		},
	};
}

test('identity: the user and the organization; none when no account is known', () => {
	assert.equal(ALICE_ACME, 'alice/acme');
	assert.equal(sessionIdentityOf(undefined), '');
	assert.equal(sessionIdentityOf({ organization: { id: 'acme' } }), '');
});

test("A's panel with the gate up, A signs out, B signs in: B gets B's credential, never A's", async () => {
	const host = fakeHost();
	host.signIn(ALICE_ACME, 'alice-token');
	host.tokens.set('acme.shop', ALICE_ACME, 'alice-preview');
	// The panel is open behind the gate: nothing has asked, nothing was pushed
	host.signOut();
	host.signIn(BOB_ACME, 'bob-token');
	// The builder mounts as B and asks
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: BOB_ACME, authToken: 'bob-token', previewToken: '' });
});

test("opened while disconnected, B signs in first: B's credential, not the stored one of A", async () => {
	const host = fakeHost();
	host.signIn(ALICE_ACME, 'alice-token');
	host.disconnect();
	// The connection's store still holds A's credential, but the host holds no identity: nothing is answered
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: '', authToken: '', previewToken: '' });
	host.signIn(BOB_ACME, 'bob-token');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: BOB_ACME, authToken: 'bob-token', previewToken: '' });
});

test('a sign-out clears: no credential answered, and every preview token dropped', async () => {
	const host = fakeHost();
	host.signIn(ALICE_ACME, 'alice-token');
	host.tokens.set('acme.shop', ALICE_ACME, 'alice-preview');
	host.tokens.set('acme.blog', ALICE_ACME, 'alice-preview-2');
	host.signOut();
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: '', authToken: '', previewToken: '' });
	// The same user signing back in gets no token from before the sign-out
	host.signIn(ALICE_ACME, 'alice-token-2');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: ALICE_ACME, authToken: 'alice-token-2', previewToken: '' });
	assert.equal(host.tokens.of('acme.blog', ALICE_ACME), '');
});

test('an organization switch within one user gets a working window credential without reopening the panel', async () => {
	const host = fakeHost();
	host.signIn(ALICE_ACME, 'alice-token');
	assert.equal((await previewSessionOf(host.source, host.tokens, 'acme.shop')).authToken, 'alice-token');
	// The switch: same user, same stored credential, another organization
	host.signIn(ALICE_OTHER, 'alice-token');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: ALICE_OTHER, authToken: 'alice-token', previewToken: '' });
});

test('the preview token is per app and identity, never adopted by another identity', () => {
	const tokens = new PreviewTokens();
	tokens.set('acme.shop', ALICE_ACME, 'alice-preview');
	assert.equal(tokens.of('acme.shop', ALICE_ACME), 'alice-preview');
	assert.equal(tokens.of('acme.blog', ALICE_ACME), '');
	assert.equal(tokens.of('acme.shop', BOB_ACME), '');
	assert.equal(tokens.of('acme.shop', ''), '');
	// A token minted with no identity is kept for no one
	tokens.set('acme.blog', '', 'orphan');
	assert.equal(tokens.of('acme.blog', ''), '');
});

test("the preview token is dropped on the preview's own sign-out and on the panel's dispose (dropApp)", () => {
	const tokens = new PreviewTokens();
	tokens.set('acme.shop', ALICE_ACME, 'alice-preview');
	tokens.set('acme.blog', ALICE_ACME, 'alice-preview-2');
	tokens.dropApp('acme.shop');
	assert.equal(tokens.of('acme.shop', ALICE_ACME), '');
	assert.equal(tokens.of('acme.blog', ALICE_ACME), 'alice-preview-2', 'another app keeps its own');
});

test("the preview token is dropped when the host's account changes; a dropped connection keeps it for its own identity", () => {
	const host = fakeHost();
	host.signIn(ALICE_ACME, 'alice-token');
	host.tokens.set('acme.shop', ALICE_ACME, 'alice-preview');
	host.disconnect();
	host.signIn(ALICE_ACME, 'alice-token');
	assert.equal(host.tokens.of('acme.shop', ALICE_ACME), 'alice-preview', 'a reconnect as the same identity keeps it');
	host.signIn(ALICE_OTHER, 'alice-token');
	assert.equal(host.tokens.of('acme.shop', ALICE_ACME), '', 'another organization drops it');
	host.stop();
});

test('the identity moving while the credential is read answers nothing (the account event asks again)', async () => {
	const state = { identity: ALICE_ACME };
	const source: IPreviewSessionSource = {
		identity: () => state.identity,
		windowCredential: async () => {
			state.identity = BOB_ACME;
			return 'alice-token';
		},
	};
	assert.deepEqual(await previewSessionOf(source, new PreviewTokens(), 'acme.shop'), { identity: '', authToken: '', previewToken: '' });
});

test('a preview login is refused while the host has no identity: the browser never opens for a token kept for no one', () => {
	assert.equal(mayBeginPreviewLogin({ identity: '', signOuts: 0 }), false);
	assert.equal(mayBeginPreviewLogin({ identity: 'alice/acme', signOuts: 0 }), true);
});

test("a preview login's token is kept only when the identity is unchanged and no sign-out happened during the browser flow", () => {
	const started = { identity: 'alice/acme', signOuts: 3 };
	assert.equal(keepsPreviewLogin(started, { identity: 'alice/acme', signOuts: 3 }, 'preview-token'), true);
	// A sign-out (and a sign-in back as the same account) during the flow: kept for no one
	assert.equal(keepsPreviewLogin(started, { identity: 'alice/acme', signOuts: 4 }, 'preview-token'), false);
	// Another identity, or none, when it lands
	assert.equal(keepsPreviewLogin(started, { identity: 'bob/acme', signOuts: 3 }, 'preview-token'), false);
	assert.equal(keepsPreviewLogin(started, { identity: '', signOuts: 3 }, 'preview-token'), false);
	// Nothing minted
	assert.equal(keepsPreviewLogin(started, { identity: 'alice/acme', signOuts: 3 }, ''), false);
});

// =============================================================================
// R495: THE IDENTITY AND THE CREDENTIAL COME FROM THE SAME LIVE CONNECTION
// =============================================================================

/**
 * A host wired the way ConnectionManager is: the stored sign-in (the
 * CloudAuthProvider slot) is read only when a connection attempt connects,
 * and presented with that attempt; the identity is the live connection's
 * account; the window credential is resolveAuthCredential, answered from the
 * credential the live attempt presented.
 */
function switchingHost() {
	const store = { token: '' };
	const presented = new PresentedCredential();
	const live: { attempt: number | undefined; connected: boolean; account?: { userId: string; organization: { id: string } } } = { attempt: undefined, connected: false };
	let attempts = 0;
	const source: IPreviewSessionSource = {
		identity: () => (live.connected ? sessionIdentityOf(live.account) : ''),
		windowCredential: async () => {
			const credential = presented.of({ attempt: live.attempt, connected: live.connected });
			if (!credential) throw new Error('Not connected to RocketRide: there is no live connection credential.');
			return credential;
		},
	};
	return {
		source,
		tokens: new PreviewTokens(),
		/** A sign-in stores its token; the live connection is not touched yet. */
		store(token: string): void {
			store.token = token;
		},
		/** A connection attempt: reads the store, presents it, and the server signs it in as `userId`. */
		connect(userId: string): void {
			const attempt = ++attempts;
			live.attempt = attempt;
			presented.present(attempt, store.token);
			live.connected = true;
			live.account = { userId, organization: { id: 'acme' } };
		},
		/** The connection is retired (disconnect, config change): every attempt with it. */
		disconnect(): void {
			presented.clear();
			live.attempt = undefined;
			live.connected = false;
			live.account = undefined;
		},
	};
}

test("R495: during a switch (B's token already stored, still connected as A) the answer pairs A's identity with A's credential, never B's", async () => {
	const host = switchingHost();
	host.store('alice-token');
	host.connect('alice');
	// The switch has stored B's token; the reconnect has not happened yet
	host.store('bob-token');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: ALICE_ACME, authToken: 'alice-token', previewToken: '' });
});

test("R495: after the reconnect the answer is B's identity with B's credential", async () => {
	const host = switchingHost();
	host.store('alice-token');
	host.connect('alice');
	host.store('bob-token');
	host.disconnect();
	host.connect('bob');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: BOB_ACME, authToken: 'bob-token', previewToken: '' });
	// The next switch stores another token: still B with B until its reconnect
	host.store('carol-token');
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: BOB_ACME, authToken: 'bob-token', previewToken: '' });
});

test('R495: with no live connection the credential is none, not the stored token', async () => {
	const host = switchingHost();
	host.store('alice-token');
	// Never connected: the stored token is not answered
	await assert.rejects(host.source.windowCredential());
	host.connect('alice');
	host.disconnect();
	// Disconnected with the token still stored: none
	await assert.rejects(host.source.windowCredential());
	assert.deepEqual(await previewSessionOf(host.source, host.tokens, 'acme.shop'), { identity: '', authToken: '', previewToken: '' });
});
