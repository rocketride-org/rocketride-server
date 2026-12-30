// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The refused-credential notice: every connection mode has wording that names
 * what was refused and gives the next step in that mode's panel.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { refusedCredentialText } from '../providers/views/components/panels/refusedCredential';
import type { RefusedCredentialMode } from '../providers/views/components/panels/refusedCredential';

test('cloud: names the saved sign-in and offers a fresh one only when the server takes a sign-in', () => {
	assert.equal(refusedCredentialText({ mode: 'cloud', userName: 'Ada Lovelace', canSignIn: true }), 'The saved sign-in for Ada Lovelace was not accepted by this server. Sign in again to replace it.');
	assert.equal(refusedCredentialText({ mode: 'cloud', userName: '', canSignIn: true }), 'The saved sign-in was not accepted by this server. Sign in again to replace it.');
	assert.equal(refusedCredentialText({ mode: 'cloud', userName: 'Ada Lovelace', canSignIn: false }), 'The saved sign-in for Ada Lovelace was not accepted by this server.');
	assert.equal(refusedCredentialText({ mode: 'cloud' }), 'The saved sign-in was not accepted by this server.');
});

test('direct connect: names the API key and says to enter a valid one', () => {
	assert.equal(refusedCredentialText({ mode: 'onprem' }), 'The server did not accept this API key. Enter a valid key, then save.');
});

test('local, service and docker: name the key the connection presents and where the other key comes from', () => {
	assert.match(refusedCredentialText({ mode: 'local' }), /^The local server did not accept the key this connection presents\. .*RR_APIKEY in the environment this editor was started from\.$/);
	assert.match(refusedCredentialText({ mode: 'service' }), /^The service did not accept the key this connection presents\. .*RR_APIKEY in the service's environment\.$/);
	assert.match(refusedCredentialText({ mode: 'docker' }), /^The container did not accept the key this extension starts it with\. Remove the container and install it again from this panel\.$/);
});

test('only the cloud wording speaks of a sign-in; the others speak of a key', () => {
	const others: RefusedCredentialMode[] = ['onprem', 'local', 'service', 'docker'];
	for (const mode of others) {
		const text = refusedCredentialText({ mode, userName: 'Ada Lovelace', canSignIn: true });
		assert.doesNotMatch(text, /sign-in|Sign in|Ada Lovelace/, mode);
		assert.match(text, /key/, mode);
	}
});
