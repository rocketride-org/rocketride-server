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
import type { PIPELINE_RESULT, SUBMIT_RESULT, SubmitOptions } from 'rocketride';
import { AppClientScope, appClientView, stampableAppId, useAppClient, withAppScope } from './appClient';

// =============================================================================
// FIXTURES
// =============================================================================

type UseOptions = Parameters<RocketRideClient['use']>[0];
type RestartOptions = Parameters<RocketRideClient['restart']>[0];

/** A client that records the options its run calls receive, and never connects. */
class RecordingClient extends RocketRideClient {
	readonly calls: Array<{ method: 'use' | 'submit'; options: UseOptions | SubmitOptions }> = [];
	readonly restarts: RestartOptions[] = [];

	override async use(options: UseOptions = {}): ReturnType<RocketRideClient['use']> {
		this.calls.push({ method: 'use', options });
		return { token: 'control' };
	}

	override submit(options: SubmitOptions & { token: string }): Promise<PIPELINE_RESULT | undefined>;
	override submit(options?: SubmitOptions & { token?: undefined }): Promise<SUBMIT_RESULT>;
	override async submit(options: SubmitOptions = {}): Promise<SUBMIT_RESULT | PIPELINE_RESULT | undefined> {
		this.calls.push({ method: 'submit', options });
		return { token: 'control', resolved: '@me', engineKey: 'engine', converged: 'started', ignored: [] };
	}

	override async restart(options: RestartOptions): Promise<void> {
		this.restarts.push(options);
	}

	/** Answers with `this`, to show which object a method runs on. */
	self(): RocketRideClient {
		return this;
	}
}

const PIPELINE = { schema: 2, project_id: 'p', source: 's', components: [] };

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
		{ method: 'use', options: { pipeline: PIPELINE, useExisting: true, appId: 'acme.brandy', sentFrom: 'acme.brandy' } },
		{ method: 'submit', options: { pipeline: PIPELINE, data: 'hi', appId: 'acme.brandy', sentFrom: 'acme.brandy' } },
	]);
});

// =============================================================================
// WHERE A RUN WAS SENT FROM
// =============================================================================

test('every call that starts or restarts a run says which app sent it', async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy', 4);

	await view.use({ pipeline: PIPELINE });
	await view.submit({ pipeline: PIPELINE, data: 'hi' });
	await view.use({ app: { pipe: 'p.pipe' } });
	await view.submit({ app: { pipe: 'p.pipe' }, data: 'hi' });
	await view.restart({ token: 'control', projectId: 'p', source: 's', pipeline: PIPELINE });

	assert.deepEqual(
		client.calls.map((call) => (call.options as { sentFrom?: string }).sentFrom),
		['acme.brandy', 'acme.brandy', 'acme.brandy', 'acme.brandy'],
	);
	assert.deepEqual(client.restarts, [{ token: 'control', projectId: 'p', source: 's', pipeline: PIPELINE, sentFrom: 'acme.brandy' }]);
});

test("a call's own sentFrom can neither change nor remove the mark", async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy');
	const options = { pipeline: PIPELINE, sentFrom: 'other.app' };

	await view.use(options);
	await view.use({ pipeline: PIPELINE, sentFrom: undefined });
	await view.submit({ pipeline: PIPELINE, sentFrom: 'rocketride.builder', data: 'hi' });
	await view.restart({ token: 'control', projectId: 'p', source: 's', pipeline: PIPELINE, sentFrom: 'other.app' });
	// A call that labels its run for another app is still sent from this one
	await view.use({ pipeline: PIPELINE, appId: 'other.app' });

	assert.deepEqual(
		client.calls.map((call) => (call.options as { sentFrom?: string }).sentFrom),
		['acme.brandy', 'acme.brandy', 'acme.brandy', 'acme.brandy'],
	);
	assert.equal(client.restarts[0].sentFrom, 'acme.brandy');
	assert.equal(client.calls[3].options?.appId, 'other.app');
	// The caller's object is not changed
	assert.equal(options.sentFrom, 'other.app');
});

test('a name call and a validation carry no mark: neither sends a pipeline to run', async () => {
	const client = new RecordingClient({});
	const validated: unknown[] = [];
	client.validate = async (options) => {
		validated.push(options);
		return { errors: [], warnings: [] } as unknown as Awaited<ReturnType<RocketRideClient['validate']>>;
	};
	const view = appClientView(client, 'acme.brandy', 4);

	await view.submit({ name: 'acme.summarize', data: 'hi' });
	await view.validate({ pipeline: PIPELINE });
	await view.validate({ app: { pipe: 'p.pipe' } });

	assert.equal('sentFrom' in (client.calls[0].options ?? {}), false);
	assert.deepEqual(validated, [{ pipeline: PIPELINE }, { app: { pipe: 'p.pipe', appId: 'acme.brandy', version: 4 } }]);
});

test("the shared client outside every scope marks nothing: the builder's, the CLI's and an SDK's runs have no app", async () => {
	const client = new RecordingClient({});
	const seen = clientSeenIn((probe) => probe, client);

	await seen!.use({ pipeline: PIPELINE });
	await seen!.restart({ token: 'control', projectId: 'p', source: 's', pipeline: PIPELINE });

	assert.deepEqual(client.calls, [{ method: 'use', options: { pipeline: PIPELINE } }]);
	assert.deepEqual(client.restarts, [{ token: 'control', projectId: 'p', source: 's', pipeline: PIPELINE }]);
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
	assert.equal(clientSeenIn((probe) => withAppScope(probe, { appId: 'acme.brandy' }), client), appClientView(client, 'acme.brandy'));
	assert.equal(clientSeenIn((probe) => withAppScope(probe, { appId: 'acme.brandy', version: 4 }), client), appClientView(client, 'acme.brandy', 4));
	assert.equal(clientSeenIn((probe) => withAppScope(probe, null), client), client);
});

// =============================================================================
// THE APP'S OWN PIPE, BY REFERENCE
// =============================================================================

test("a call naming the app's own pipe gets the app's id and the version the shell loaded", async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy', 4);

	await view.use({ app: { pipe: 'pipelines/doc.pipe' }, useExisting: true });
	await view.submit({ app: { pipe: 'pipelines/doc.pipe' }, data: 'hi' });

	const app = { pipe: 'pipelines/doc.pipe', appId: 'acme.brandy', version: 4 };
	assert.deepEqual(client.calls, [
		{ method: 'use', options: { app, useExisting: true, sentFrom: 'acme.brandy' } },
		{ method: 'submit', options: { app, data: 'hi', sentFrom: 'acme.brandy' } },
	]);
});

test("validate() of the app's own pipe is stamped too; a body validation is left alone", async () => {
	const client = new RecordingClient({});
	const seen: unknown[] = [];
	client.validate = async (options) => {
		seen.push(options);
		return { errors: [], warnings: [] } as unknown as Awaited<ReturnType<RocketRideClient['validate']>>;
	};
	const view = appClientView(client, 'acme.brandy', 4);

	await view.validate({ app: { pipe: 'pipelines/doc.pipe' } });
	await view.validate({ pipeline: PIPELINE });

	assert.deepEqual(seen, [{ app: { pipe: 'pipelines/doc.pipe', appId: 'acme.brandy', version: 4 } }, { pipeline: PIPELINE }]);
});

test("an app pipe's own members win", async () => {
	const client = new RecordingClient({});

	await appClientView(client, 'acme.brandy', 4).use({ app: { pipe: 'p.pipe', appId: 'acme.other', version: 2 } });
	// No version in the scope, but the call names one: it goes as named
	await appClientView(client, 'acme.brandy').use({ app: { pipe: 'p.pipe', version: 6 } });

	assert.deepEqual(client.calls[0].options, { app: { pipe: 'p.pipe', appId: 'acme.other', version: 2 }, sentFrom: 'acme.brandy' });
	assert.deepEqual(client.calls[1].options, { app: { pipe: 'p.pipe', appId: 'acme.brandy', version: 6 }, sentFrom: 'acme.brandy' });
});

test("a call naming another app's pipe never takes this scope's version", async () => {
	const client = new RecordingClient({});
	const view = appClientView(client, 'acme.brandy', 4);

	// Unversioned: refused before any request, whatever the scope's own version
	await assert.rejects(() => view.use({ app: { appId: 'acme.other', pipe: 'p.pipe' } }), /acme\.other's pipe p\.pipe from acme\.brandy names no version/);
	// (a length check: deepEqual against [] would narrow the calls' type for the checks below)
	assert.equal(client.calls.length, 0);

	// With its own version it goes as named; the scope's own app, named or not, takes the scope's version
	await view.use({ app: { appId: 'acme.other', pipe: 'p.pipe', version: 9 } });
	await view.use({ app: { appId: 'acme.brandy', pipe: 'p.pipe' } });
	await view.use({ app: { pipe: 'p.pipe' } });
	assert.deepEqual(
		client.calls.map((call) => (call.options as { app: unknown }).app),
		[
			{ appId: 'acme.other', pipe: 'p.pipe', version: 9 },
			{ appId: 'acme.brandy', pipe: 'p.pipe', version: 4 },
			{ appId: 'acme.brandy', pipe: 'p.pipe', version: 4 },
		],
	);
});

test('code loaded from no registry version refuses a by-reference call before any request, never sending a body', async () => {
	const client = new RecordingClient({});
	const validated: unknown[] = [];
	client.validate = async (options) => {
		validated.push(options);
		return { errors: [], warnings: [] } as unknown as Awaited<ReturnType<RocketRideClient['validate']>>;
	};
	const view = appClientView(client, 'acme.brandy');

	for (const call of [
		() => view.use({ app: { pipe: 'p.pipe' } }),
		() => view.submit({ app: { pipe: 'p.pipe' }, data: 'hi' }),
		() => view.validate({ app: { pipe: 'p.pipe' } }),
	]) {
		await assert.rejects(call, /came from no registry version .* cannot run its own pipe p\.pipe by reference/);
	}
	assert.deepEqual(client.calls, []);
	assert.deepEqual(validated, []);
	// A body-sent spec run of the same unversioned app still goes, as before
	await view.use({ pipeline: PIPELINE });
	assert.deepEqual(client.calls, [{ method: 'use', options: { pipeline: PIPELINE, appId: 'acme.brandy', sentFrom: 'acme.brandy' } }]);
});

test('the scope hands each app version its own view', () => {
	const client = new RecordingClient({});

	const seen = clientSeenIn((probe) => <AppClientScope appId="acme.brandy" version={4}>{probe}</AppClientScope>, client);
	assert.equal(seen, appClientView(client, 'acme.brandy', 4));
	assert.notEqual(appClientView(client, 'acme.brandy', 4), appClientView(client, 'acme.brandy', 5));
});
