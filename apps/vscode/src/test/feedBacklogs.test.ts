// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// FEED BACKLOGS — the App Builder's rows outlive the gate, never the account
// =============================================================================
//
// The Events, Console and Errors feeds are never replayed, and the builder
// unmounts behind the developer-id gate; the webview keeps their backlogs
// for the next mount, under the identity the HOST reports
// (host.preview.session). A sign-out drops them all; another identity
// starts fresh; an answer with no identity changes nothing.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { createFeedBacklogs } from '../providers/views/app/feedBacklogs';

/** A memory of plain string rows. */
function memory() {
	return createFeedBacklogs<string, string, string>();
}

test('rows kept before the gate are handed to the next mount, for the same identity', () => {
	const backlogs = memory();
	// First mount: before the host answers, then its answer claims the rows
	const first = backlogs.current('acme.shop');
	first.console.push('pnpm install');
	assert.equal(backlogs.of('acme.shop', 'alice/acme'), first);
	first.errors.push('compile failed');
	first.events.push('apaevt_build');
	// The gate unmounts the builder; it mounts again and the host says the same identity
	const second = backlogs.current('acme.shop');
	assert.equal(second, first);
	assert.equal(backlogs.of('acme.shop', 'alice/acme'), first);
	assert.deepEqual(second, { events: ['apaevt_build'], console: ['pnpm install'], errors: ['compile failed'] });
});

test("another identity reported by the host gets fresh backlogs, and the old rows are dropped", () => {
	const backlogs = memory();
	backlogs.of('acme.shop', 'alice/acme').console.push("alice's row");
	const bob = backlogs.of('acme.shop', 'bob/acme');
	assert.deepEqual(bob, { events: [], console: [], errors: [] });
	// Alice coming back does not get her rows back: they were dropped
	assert.deepEqual(backlogs.of('acme.shop', 'alice/acme').console, []);
});

test('an organization switch within one user starts fresh too (the identity is user and organization)', () => {
	const backlogs = memory();
	backlogs.of('acme.shop', 'alice/acme').console.push('acme row');
	assert.deepEqual(backlogs.of('acme.shop', 'alice/other').console, []);
});

test('an answer with no identity (disconnected) changes nothing', () => {
	const backlogs = memory();
	const alice = backlogs.of('acme.shop', 'alice/acme');
	alice.console.push('row');
	assert.equal(backlogs.of('acme.shop', ''), alice);
	assert.equal(backlogs.of('acme.shop', 'alice/acme'), alice);
});

test('a mount answered with no identity keeps its rows for no one: the identity that signs in next starts fresh', () => {
	const backlogs = memory();
	const mounted = backlogs.current('acme.shop');
	mounted.console.push('row while disconnected');
	backlogs.of('acme.shop', '');
	assert.deepEqual(backlogs.of('acme.shop', 'bob/acme').console, []);
});

test('a sign-out drops every backlog, for every app', () => {
	const backlogs = memory();
	backlogs.of('acme.shop', 'alice/acme').console.push('row');
	backlogs.of('acme.blog', 'alice/acme').errors.push('error');
	backlogs.clear();
	assert.deepEqual(backlogs.current('acme.shop'), { events: [], console: [], errors: [] });
	assert.deepEqual(backlogs.current('acme.blog'), { events: [], console: [], errors: [] });
	// The rows a mount makes after the sign-out are claimed by the next answer
	const next = backlogs.current('acme.shop');
	next.console.push('after sign-out');
	assert.equal(backlogs.of('acme.shop', 'bob/acme'), next);
});

test('apps are kept apart', () => {
	const backlogs = memory();
	backlogs.of('acme.shop', 'alice/acme').console.push('shop');
	assert.deepEqual(backlogs.of('acme.blog', 'alice/acme').console, []);
});
