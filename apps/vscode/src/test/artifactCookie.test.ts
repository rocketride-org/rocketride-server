// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The webview's artifact-cookie request: sent to the engine's cookie route
 * with the connection's credential and with credentials included, only to
 * the engine the credential belongs to, never past its limit, and never a
 * reason for the tool load to fail.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { primeArtifactCookie } from '../providers/views/devtool/artifactCookie';
import type { ArtifactSessionDeadline, ArtifactSessionPost, IArtifactCredential } from '../providers/views/devtool/artifactCookie';

const ENGINE = 'http://localhost:5565';

/** The credential of a connection to `engineHttpUrl`. */
const credentialOf = (credential: string, engineHttpUrl = ENGINE) => async (): Promise<IArtifactCredential> => ({ credential, engineHttpUrl });

/** A limit that never runs out. */
const noLimit: ArtifactSessionDeadline = () => () => undefined;

/** A stand-in for fetch that records each call and answers `ok`. */
function recorder(ok: boolean): { calls: Array<{ url: string; method: string; headers: Record<string, string>; credentials: string }>; post: ArtifactSessionPost } {
	const calls: Array<{ url: string; method: string; headers: Record<string, string>; credentials: string }> = [];
	return {
		calls,
		post: async (url, init) => {
			calls.push({ url, method: init.method, headers: init.headers, credentials: init.credentials });
			return { ok };
		},
	};
}

test('asks the engine for the cookie with the credential, credentials included', async () => {
	const { calls, post } = recorder(true);

	assert.equal(await primeArtifactCookie(ENGINE, credentialOf('tok-1'), post, noLimit), true);

	assert.deepEqual(calls, [{ url: 'http://localhost:5565/artifacts/session', method: 'POST', headers: { Authorization: 'Bearer tok-1' }, credentials: 'include' }]);
});

test('sends nothing when there is no credential or no engine', async () => {
	const { calls, post } = recorder(true);

	assert.equal(await primeArtifactCookie(ENGINE, async () => null, post, noLimit), false);
	assert.equal(await primeArtifactCookie(ENGINE, credentialOf(''), post, noLimit), false);
	assert.equal(await primeArtifactCookie('', credentialOf('tok-1'), post, noLimit), false);

	assert.equal(calls.length, 0);
});

test('the credential of another engine is never sent to the engine the tool loads from', async () => {
	const { calls, post } = recorder(true);

	// The connection moved to engine B while the credential was being asked for: the answer is B's
	assert.equal(await primeArtifactCookie('http://engine-a.example.test', credentialOf('tok-of-b', 'http://engine-b.example.test'), post, noLimit), false);

	assert.equal(calls.length, 0);
});

test('a refusal or a failure answers false and never rejects', async () => {
	assert.equal(await primeArtifactCookie(ENGINE, credentialOf('bad'), recorder(false).post, noLimit), false);
	assert.equal(
		await primeArtifactCookie(
			ENGINE,
			credentialOf('tok-1'),
			async () => {
				throw new Error('network');
			},
			noLimit
		),
		false
	);
	assert.equal(
		await primeArtifactCookie(
			ENGINE,
			async () => {
				throw new Error('bus closed');
			},
			recorder(true).post,
			noLimit
		),
		false
	);
});

test('a request the engine never answers ends at the limit, and the request is ended with it', async () => {
	let expire: () => void = () => undefined;
	let cancelled = 0;
	const limit: ArtifactSessionDeadline = (fire) => {
		expire = fire;
		return () => {
			cancelled += 1;
		};
	};
	let signal: AbortSignal | undefined;
	let sent: () => void = () => undefined;
	const requestOut = new Promise<void>((resolve) => {
		sent = resolve;
	});
	// The engine takes the request and answers nothing
	const post: ArtifactSessionPost = (_url, init) => {
		signal = init.signal;
		sent();
		return new Promise(() => undefined);
	};

	const primed = primeArtifactCookie(ENGINE, credentialOf('tok-1'), post, limit);
	await requestOut;
	assert.equal(signal?.aborted, false);
	expire();

	assert.equal(await primed, false);
	assert.equal(signal?.aborted, true);
	assert.equal(cancelled, 1);
});

test('a credential that is never answered ends at the limit, and nothing is sent after it', async () => {
	let expire: () => void = () => undefined;
	const limit: ArtifactSessionDeadline = (fire) => {
		expire = fire;
		return () => undefined;
	};
	const { calls, post } = recorder(true);
	let answer: (value: IArtifactCredential) => void = () => undefined;
	const late = new Promise<IArtifactCredential>((resolve) => {
		answer = resolve;
	});

	const primed = primeArtifactCookie(ENGINE, () => late, post, limit);
	expire();
	assert.equal(await primed, false);

	// The credential arrives after the limit: it is not sent
	answer({ credential: 'tok-1', engineHttpUrl: ENGINE });
	await late;
	await Promise.resolve();
	assert.equal(calls.length, 0);
});

test('the limit is given back when the engine answers in time', async () => {
	let cancelled = 0;
	const limit: ArtifactSessionDeadline = () => () => {
		cancelled += 1;
	};

	assert.equal(await primeArtifactCookie(ENGINE, credentialOf('tok-1'), recorder(true).post, limit), true);

	assert.equal(cancelled, 1);
});
