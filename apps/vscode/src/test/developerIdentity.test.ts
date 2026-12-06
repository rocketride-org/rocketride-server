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

import test from 'node:test';
import assert from 'node:assert/strict';

import { DeveloperIdentity, IdentityFeed, STATUS_TIMEOUT_MS, toWizardIdentity } from '../appdev/developerIdentity';
import type { IDeveloperClient, IDeveloperConnection } from '../appdev/developerIdentity';
import type { NewAppIdentity } from 'shared/tools/appdev/types';

/** Knobs for a fake connected client. */
interface IFake {
	connected?: boolean;
	loginId?: string;
	status?: string | null | Error | Promise<string | null>;
}

/**
 * The status reply, bounded the way the real client bounds a request with a
 * `timeout` option: past the limit it rejects and ignores any later reply.
 */
function statusReply(status: IFake['status'], timeoutMs: number | undefined): Promise<{ developerId: string | null }> {
	if (status instanceof Error) return Promise.reject(status);
	if (!(status instanceof Promise)) return Promise.resolve({ developerId: status ?? null });
	const reply = status.then((developerId) => ({ developerId }));
	if (timeoutMs === undefined) return reply;
	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => reject(new Error(`Request timed out after ${timeoutMs}ms`)), timeoutMs);
		void reply.then((value) => {
			clearTimeout(timer);
			resolve(value);
		});
	});
}

/** A fake connection plus a log of the server calls (and status time limits) it received. */
function fake(opts: IFake): { connection: IDeveloperConnection; calls: string[]; timeouts: (number | undefined)[] } {
	const calls: string[] = [];
	const timeouts: (number | undefined)[] = [];
	const client: IDeveloperClient = {
		getAccountInfo: () => ({ organization: opts.loginId ? { developerId: opts.loginId } : {} }),
		developerStatus: async (options?: { timeout?: number }) => {
			calls.push('status');
			timeouts.push(options?.timeout);
			return statusReply(opts.status, options?.timeout);
		},
	};
	const connection: IDeveloperConnection = {
		getClient: () => (opts.connected === false ? undefined : client),
		isConnected: () => opts.connected !== false,
	};
	return { connection, calls, timeouts };
}

// ── resolve() ────────────────────────────────────────────────────────────────

test('resolve: login-time id wins without a server lookup', async () => {
	const { connection, calls } = fake({ loginId: 'acme', status: 'other' });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: 'acme', source: 'organization', developerIdMissing: false, lookupFailed: false });
	assert.deepEqual(calls, []);
});

test("resolve: an OSS login's id ('rocketride') is used without a lookup, so OSS never reads as missing", async () => {
	const { connection, calls } = fake({ loginId: 'rocketride', status: null });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: 'rocketride', source: 'organization', developerIdMissing: false, lookupFailed: false });
	assert.deepEqual(calls, []);
});

test('resolve: status returns an id', async () => {
	const { connection } = fake({ status: 'acme' });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: 'acme', source: 'organization', developerIdMissing: false, lookupFailed: false });
});

test('resolve: status returns null, so the org is known to have no id', async () => {
	const { connection } = fake({ status: null });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: '', source: 'default', developerIdMissing: true, lookupFailed: false });
});

test('resolve: status throws, so no id is shown and nothing is said missing', async () => {
	const { connection } = fake({ status: new Error('timeout') });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: '', source: 'default', developerIdMissing: false, lookupFailed: true });
});

test('resolve: disconnected shows no id, without a lookup', async () => {
	const { connection, calls } = fake({ connected: false });
	const r = await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(r, { developerId: '', source: 'default', developerIdMissing: false, lookupFailed: false });
	assert.deepEqual(calls, []);
});

test('resolve: the status lookup passes its time limit to the client', async () => {
	const { connection, timeouts } = fake({ status: 'acme' });
	await new DeveloperIdentity(connection).resolve();
	assert.deepEqual(timeouts, [STATUS_TIMEOUT_MS]);
	assert.ok(STATUS_TIMEOUT_MS < 120_000, 'shorter than the bus request timeout');
});

test('resolve: status hangs, so the lookup times out', async () => {
	const { connection } = fake({ status: new Promise<string | null>(() => {}) });
	const lines: string[] = [];
	const started = Date.now();
	const r = await new DeveloperIdentity(connection, 20, (line) => {
		lines.push(line);
	}).resolve();
	assert.deepEqual(r, { developerId: '', source: 'default', developerIdMissing: false, lookupFailed: true });
	assert.equal(lines.length, 1);
	assert.match(lines[0], /timed out/);
	assert.ok(Date.now() - started < 1000);
});

test('resolve: a late status reply does not change a lookup that timed out', async () => {
	let reply!: (id: string) => void;
	const late = new Promise<string | null>((resolve) => (reply = resolve));
	const { connection } = fake({ status: late });
	const resolved = new DeveloperIdentity(connection, 20).resolve();
	assert.equal((await resolved).lookupFailed, true);
	reply('acme'); // the server answers after the limit
	assert.equal((await resolved).lookupFailed, true);
});

// ── P18: the newest identity always wins ───────────────────────────────────

test('identity feed: a slower older refresh never overwrites a newer one', async () => {
	const builds: ((i: NewAppIdentity) => void)[] = [];
	const broadcasts: NewAppIdentity[] = [];
	const feed = new IdentityFeed(
		() => new Promise<NewAppIdentity>((resolve) => builds.push(resolve)),
		(_op, p) => {
			broadcasts.push(p as NewAppIdentity);
		}
	);
	const older = feed.refresh(true); // slow lookup starts first
	const newer = feed.refresh(true); // e.g. a disconnect, answered at once
	builds[1]({ developerId: '', source: 'default', workspaceOpen: true, existingFolders: [] });
	const n = await newer;
	builds[0]({ developerId: '', source: 'default', workspaceOpen: true, existingFolders: [], lookupFailed: true });
	const o = await older;
	assert.deepEqual(broadcasts, [n], 'only the newest build is pushed');
	assert.ok((o.revision ?? 0) < (n.revision ?? 0), 'the older build carries the older revision');
});

test('identity feed: a pull does not suppress an in-flight push', async () => {
	const builds: ((i: NewAppIdentity) => void)[] = [];
	const broadcasts: NewAppIdentity[] = [];
	const feed = new IdentityFeed(
		() => new Promise<NewAppIdentity>((resolve) => builds.push(resolve)),
		(_op, p) => {
			broadcasts.push(p as NewAppIdentity);
		}
	);
	const push = feed.refresh(true); // the account changed: every wizard must hear it
	const pull = feed.refresh(false); // meanwhile another wizard opens and pulls
	builds[1]({ developerId: 'acme', source: 'organization', workspaceOpen: true, existingFolders: [] });
	const pulled = await pull;
	builds[0]({ developerId: 'acme', source: 'organization', workspaceOpen: true, existingFolders: [] });
	const pushed = await push;
	assert.deepEqual(broadcasts, [pushed], 'the push still reaches every wizard');
	assert.ok((pulled.revision ?? 0) > (pushed.revision ?? 0), 'the pulling wizard keeps its newer revision');
});

// ── What the wizard shows: the organization's id or none, and why a lookup failed ─

/** Every lookup outcome, each with a fresh identity in that state, and the id and source it shows. */
async function outcomes(): Promise<[string, DeveloperIdentity, string, NewAppIdentity['source']][]> {
	return [
		['login id', new DeveloperIdentity(fake({ loginId: 'acme' }).connection), 'acme', 'organization'],
		['status id', new DeveloperIdentity(fake({ status: 'acme' }).connection), 'acme', 'organization'],
		['no id', new DeveloperIdentity(fake({ status: null }).connection), '', 'default'],
		['disconnected', new DeveloperIdentity(fake({ connected: false }).connection), '', 'default'],
		['lookup failed', new DeveloperIdentity(fake({ status: new Error('500') }).connection), '', 'default'],
	];
}

test('shown: every lookup outcome shows the organization id or none, never a default id', async () => {
	// An app's files carry the slug; the id is attached at deploy, so there is nothing to default to.
	const workspace = { workspaceOpen: true, existingFolders: [] };
	for (const [name, identity, developerId, source] of await outcomes()) {
		const shown = toWizardIdentity(await identity.resolve(), workspace);
		assert.deepEqual([shown.developerId, shown.source], [developerId, source], name);
		assert.equal(shown.developerIdMissing, name === 'no id', `${name}: only an organization known to have no id is said to have none`);
		assert.equal(shown.lookupFailed, name === 'lookup failed', name);
	}
});

test('shown: the wizard identity says when the lookup failed', async () => {
	const failed = await new DeveloperIdentity(fake({ status: new Error('500') }).connection).resolve();
	const ok = await new DeveloperIdentity(fake({ status: 'acme' }).connection).resolve();
	assert.equal(toWizardIdentity(failed, { workspaceOpen: true, existingFolders: [] }).lookupFailed, true);
	assert.equal(toWizardIdentity(ok, { workspaceOpen: true, existingFolders: [] }).lookupFailed, false);
});

test('resolve: a failed lookup is logged', async () => {
	const lines: string[] = [];
	const identity = new DeveloperIdentity(fake({ status: new Error('500 internal error') }).connection, STATUS_TIMEOUT_MS, (line) => {
		lines.push(line);
	});
	await identity.resolve();
	assert.equal(lines.length, 1);
	assert.match(lines[0], /500 internal error/);
});
