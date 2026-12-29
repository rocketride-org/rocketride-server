// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The webview's artifact-cookie request: sent to the engine's cookie route
 * with the connection's credential and with credentials included, and never
 * a reason for the tool load to fail.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { primeArtifactCookie } from '../providers/views/devtool/artifactCookie';
import type { ArtifactSessionPost } from '../providers/views/devtool/artifactCookie';

/** A stand-in for fetch that records each call and answers `ok`. */
function recorder(ok: boolean): { calls: Array<{ url: string; init: Parameters<ArtifactSessionPost>[1] }>; post: ArtifactSessionPost } {
	const calls: Array<{ url: string; init: Parameters<ArtifactSessionPost>[1] }> = [];
	return {
		calls,
		post: async (url, init) => {
			calls.push({ url, init });
			return { ok };
		},
	};
}

test('asks the engine for the cookie with the credential, credentials included', async () => {
	const { calls, post } = recorder(true);

	assert.equal(await primeArtifactCookie('http://localhost:5565', async () => 'tok-1', post), true);

	assert.deepEqual(calls, [{ url: 'http://localhost:5565/artifacts/session', init: { method: 'POST', headers: { Authorization: 'Bearer tok-1' }, credentials: 'include' } }]);
});

test('sends nothing when there is no credential or no engine', async () => {
	const { calls, post } = recorder(true);

	assert.equal(await primeArtifactCookie('http://localhost:5565', async () => null, post), false);
	assert.equal(await primeArtifactCookie('http://localhost:5565', async () => '', post), false);
	assert.equal(await primeArtifactCookie('', async () => 'tok-1', post), false);

	assert.equal(calls.length, 0);
});

test('a refusal or a failure answers false and never rejects', async () => {
	assert.equal(await primeArtifactCookie('http://localhost:5565', async () => 'bad', recorder(false).post), false);
	assert.equal(
		await primeArtifactCookie('http://localhost:5565', async () => 'tok-1', async () => {
			throw new Error('network');
		}),
		false
	);
	assert.equal(
		await primeArtifactCookie(
			'http://localhost:5565',
			async () => {
				throw new Error('bus closed');
			},
			recorder(true).post
		),
		false
	);
});
