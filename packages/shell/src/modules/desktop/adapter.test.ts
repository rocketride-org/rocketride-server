// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the shell's desktop adapter writes (R356): a failed
 * `desktop_add` reaches the caller instead of being swallowed, so the
 * first-use answer can name the app; `removeApp` returns its promise, and a
 * failed removal is logged and settles (the tile's Remove ignores the
 * result). Run via `./builder shell:test`.
 *
 * The connected client is the ConnectionManager's, stood in for here.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import { ConnectionManager } from '../../connection/connection';
import { createShellDesktopAdapter } from './adapter';

// =============================================================================
// HELPERS
// =============================================================================

/** One call the stand-in client received. */
interface ICall {
	command: string;
	args: Record<string, unknown>;
}

/**
 * Stands a client in for the ConnectionManager's, answering every call with
 * `reply`.
 *
 * @param reply - What a call returns.
 * @returns The calls it received.
 */
function standInClient(reply: () => Promise<unknown>): ICall[] {
	const calls: ICall[] = [];
	const client = {
		call: (command: string, args: Record<string, unknown>) => {
			calls.push({ command, args });
			return reply();
		},
	};
	mock.method(ConnectionManager.getInstance(), 'getClient', () => client as unknown as ReturnType<ConnectionManager['getClient']>);
	return calls;
}

afterEach(() => mock.restoreAll());

// =============================================================================
// TESTS
// =============================================================================

test('addApp rethrows a failed desktop_add', async () => {
	// Before R356 addApp returned nothing and ended in .catch(() => {}): the
	// refusal never left the adapter, and assert.rejects had no promise to see
	const calls = standInClient(() => Promise.reject(new Error('refused')));
	const adapter = createShellDesktopAdapter();
	await assert.rejects(Promise.resolve(adapter.addApp!('rocketride.monitor')), /refused/);
	assert.deepEqual(calls, [{ command: 'rrext_app', args: { subcommand: 'desktop_add', appId: 'rocketride.monitor' } }]);
});

test('addApp resolves once desktop_add is done', async () => {
	let release!: () => void;
	standInClient(() => new Promise<void>((resolve) => (release = resolve)));
	const adapter = createShellDesktopAdapter();
	const add = adapter.addApp!('rocketride.monitor');
	assert.ok(add instanceof Promise, 'addApp does not return its promise');
	let settled = false;
	void add.then(() => {
		settled = true;
	});
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(settled, false);
	release();
	await add;
	assert.equal(settled, true);
});

test('removeApp returns its promise; a failed removal is logged and settles', async () => {
	// Before R356 removeApp returned nothing, so there was no promise to wait on
	const log = mock.method(console, 'log', () => {});
	standInClient(() => Promise.reject(new Error('busy')));
	const adapter = createShellDesktopAdapter();
	const remove = adapter.removeApp!('rocketride.pipeBuilder');
	assert.ok(remove instanceof Promise, 'removeApp does not return its promise');
	await remove;
	assert.equal(log.mock.callCount(), 1);
	assert.match(String(log.mock.calls[0].arguments[0]), /desktop_remove rocketride\.pipeBuilder failed/);
});

test('with no client, an add rejects: it was never sent, so the starter app did not land', async () => {
	// Status's review of PR 4 (R-e): addApp resolved with no client, so the
	// first-use answer reported every add as landed and the banner never showed
	mock.method(ConnectionManager.getInstance(), 'getClient', () => null);
	const adapter = createShellDesktopAdapter();
	await assert.rejects(Promise.resolve(adapter.addApp!('rocketride.monitor')), /desktop_add rocketride\.monitor: not connected/);
});

test('with no client, a removal resolves and sends nothing', async () => {
	// the tile's Remove ignores the result; a sign-up tile left in place is the person's to remove
	mock.method(ConnectionManager.getInstance(), 'getClient', () => null);
	const adapter = createShellDesktopAdapter();
	await adapter.removeApp!('rocketride.pipeBuilder');
});
