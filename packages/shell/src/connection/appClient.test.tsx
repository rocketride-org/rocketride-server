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

// The shell tsconfig deliberately keeps the browser surface node-free
// ("types": []); this co-located node:test suite opts back in explicitly.
/// <reference types="node" />

import assert from 'node:assert/strict';
import test from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { RocketRideClient } from 'rocketride';
import { AppClientScope, appClientView, stampableAppId, useAppClient, withAppScope } from './appClient';

// =============================================================================
// FIXTURES
// =============================================================================

type UseOptions = Parameters<RocketRideClient['use']>[0];
type SubmitOptions = Parameters<RocketRideClient['submit']>[0];

/** A client that records the options its spec calls receive, and never connects. */
class RecordingClient extends RocketRideClient {
	readonly calls: Array<{ method: 'use' | 'submit'; options: UseOptions | SubmitOptions }> = [];

	override async use(options: UseOptions = {}): ReturnType<RocketRideClient['use']> {
		this.calls.push({ method: 'use', options });
		return { token: 'control' };
	}

	override async submit(options: SubmitOptions = {}): ReturnType<RocketRideClient['submit']> {
		this.calls.push({ method: 'submit', options });
		return { token: 'control' } as Awaited<ReturnType<RocketRideClient['submit']>>;
	}

	/** Answers with `this`, to show which object a method runs on. */
	self(): RocketRideClient {
		return this;
	}
}

const PIPELINE = { project_id: 'p', source: 's', components: [] };

/** Renders `node` and returns the client `useAppClient(client)` handed the probe inside it. */
function clientSeenIn(wrap: (probe: React.ReactElement) => React.ReactNode, client: RocketRideClient): RocketRideClient | null {
	let seen: RocketRideClient | null = null;
	const Probe = (): null => {
		seen = useAppClient(client);
		return null;
	};
	renderToStaticMarkup(<>{wrap(<Probe />)}</>);
	return seen;
}

// =============================================================================
// THE STAMPABLE ID
// =============================================================================

test('only a registry name outside the local namespace is stamped', () => {
	assert.equal(stampableAppId('acme.brandy'), 'acme.brandy');
	assert.equal(stampableAppId('acme.tools.viewer'), 'acme.tools.viewer');
	// First-party apps carry bare ids, which the server refuses as an appId
	assert.equal(stampableAppId('playground'), null);
	assert.equal(stampableAppId('pipeBuilder'), null);
	// A dev preview of an organization without a developer id
	assert.equal(stampableAppId('local.brandy'), null);
	assert.equal(stampableAppId('.brandy'), null);
	assert.equal(stampableAppId(''), null);
});

// =============================================================================
// THE STAMPED VIEW
// =============================================================================

test("a spec use() or submit() that sets no appId carries the app's", async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy');

	await view.use({ pipeline: PIPELINE, useExisting: true });
	await view.submit({ pipeline: PIPELINE, data: 'hi' });

	assert.deepEqual(client.calls, [
		{ method: 'use', options: { pipeline: PIPELINE, useExisting: true, appId: 'acme.brandy' } },
		{ method: 'submit', options: { pipeline: PIPELINE, data: 'hi', appId: 'acme.brandy' } },
	]);
});

test("a call's own appId wins, and the caller's options are not changed", async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy');
	const options = { pipeline: PIPELINE, appId: 'other.app' };

	await view.use(options);
	const plain = { pipeline: PIPELINE };
	await view.use(plain);

	assert.equal(client.calls[0].options?.appId, 'other.app');
	assert.equal(client.calls[1].options?.appId, 'acme.brandy');
	assert.equal('appId' in plain, false);
});

test('a name call is left alone: its usage is the named publication’s', async () => {
	const client = new RecordingClient({});
	await appClientView(client, 'acme.brandy').submit({ name: '@public/acme.summarize', data: 'hi' });

	assert.deepEqual(client.calls[0].options, { name: '@public/acme.summarize', data: 'hi' });
});

test("every other member is the shared client's own, bound to it", () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy');

	assert.equal((view as RecordingClient).self(), client);
	assert.equal((view as RecordingClient).calls, client.calls);
	assert.ok(view instanceof RocketRideClient);
	// A method keeps its identity, as it does on the client
	assert.equal(view.isConnected, view.isConnected);
});

test('the view is one per client and app, so it is stable across renders', () => {
	const client = new RecordingClient({});

	assert.equal(appClientView(client, 'acme.brandy'), appClientView(client, 'acme.brandy'));
	assert.notEqual(appClientView(client, 'acme.brandy'), appClientView(client, 'acme.other'));
	assert.notEqual(appClientView(new RecordingClient({}), 'acme.brandy'), appClientView(client, 'acme.brandy'));
});

// =============================================================================
// THE SCOPE
// =============================================================================

test("inside a store app's scope the client is the app's view", () => {
	const client = new RecordingClient({});
	const seen = clientSeenIn((probe) => <AppClientScope appId="acme.brandy">{probe}</AppClientScope>, client);

	assert.equal(seen, appClientView(client, 'acme.brandy'));
});

test("outside every scope, and in an unstamped app's, the client is unchanged", () => {
	const client = new RecordingClient({});

	// The shell's own screens: Home, Settings, the account modal
	assert.equal(clientSeenIn((probe) => probe, client), client);
	assert.equal(clientSeenIn((probe) => <AppClientScope appId="playground">{probe}</AppClientScope>, client), client);
	assert.equal(clientSeenIn((probe) => <AppClientScope appId="local.brandy">{probe}</AppClientScope>, client), client);
});

test("a node carried out of the app's subtree keeps the app's scope", () => {
	const client = new RecordingClient({});

	// AppLayout's sidebar and status nodes render in the shell chrome, outside every scope
	assert.equal(clientSeenIn((probe) => withAppScope(probe, 'acme.brandy'), client), appClientView(client, 'acme.brandy'));
	assert.equal(clientSeenIn((probe) => withAppScope(probe, null), client), client);
});
