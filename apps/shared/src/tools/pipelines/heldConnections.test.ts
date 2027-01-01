// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the providers a person already holds a connection for:
 * the template dialog lists them first, marked, and picks the only one by
 * itself; the Add Node list marks them. The module is loaded tolerantly, so
 * each case runs where it does not exist yet and fails on what it checks.
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import type { IConnection } from 'shell';

import { connectionOf } from './connectionStandIns.testkit';

/** The module's functions, or none where the module is missing. */
interface IHeld {
	heldConnections?: (connections: readonly IConnection[] | null) => readonly IConnection[];
	holdsConnection?: (service: unknown, held: readonly IConnection[]) => boolean;
	heldFirst?: <T extends { key: string; service: unknown }>(items: readonly T[], held: readonly IConnection[]) => Array<T & { held: boolean }>;
	onlyHeld?: (items: ReadonlyArray<{ key: string; held: boolean }>) => string | undefined;
}

/** Loads the module, or answers none. */
async function load(): Promise<IHeld> {
	return (await import('./heldConnections').catch(() => ({}))) as IHeld;
}

/** A model service by its credential type, and the credential modes of it its node takes when only some. */
const service = (type: string, credentialModes?: string[]) => ({ credentials: { type, ...(credentialModes ? { credentialModes } : {}) } });

/** The template's model providers, alphabetical as the dialog sorts them; Gemini takes Google's API key mode alone. */
const ITEMS = [
	{ key: 'rocketride.llm_anthropic', service: service('anthropic') },
	{ key: 'rocketride.llm_gemini', service: service('google', ['apiKey']) },
	{ key: 'rocketride.llm_mistral', service: service('mistral') },
	{ key: 'rocketride.llm_openai', service: service('openai') },
];

/** Held connections of these types, each the person's own and active. */
const heldOf = (...types: string[]): IConnection[] => types.map((type, index) => connectionOf({ id: String(index), name: type, type }));

describe('the providers a person holds a connection for', () => {
	it('a connection counts when it is active and is the one the person’s lookup finds', async () => {
		const { heldConnections } = await load();
		const connections = [connectionOf({ id: '1', name: 'Mistral AI', type: 'mistral' }), connectionOf({ id: '2', name: 'Old', type: 'openai', status: 'disabled' }), connectionOf({ id: '3', name: 'Theirs', type: 'google', used: false })];
		assert.deepEqual(
			heldConnections?.(connections).map((connection) => connection.type),
			['mistral']
		);
		assert.deepEqual(heldConnections?.(null) ?? ['unset'], []);
	});

	it('a provider whose node takes only some credential modes holds a connection in one of them alone: a Google sign-in is not Gemini’s', async () => {
		const { holdsConnection } = await load();
		const gemini = ITEMS[1].service;
		const signIn = connectionOf({ id: '1', name: 'Google', type: 'google', fields: { credentialMode: 'user' } });
		const apiKey = connectionOf({ id: '2', name: 'Google API key', type: 'google', fields: { credentialMode: 'apiKey' } });
		assert.equal(holdsConnection?.(gemini, [signIn]), false);
		assert.equal(holdsConnection?.(gemini, [signIn, apiKey]), true);
		// a node that names no modes takes every one
		assert.equal(holdsConnection?.(service('google'), [signIn]), true);
	});

	it('the held providers come first, marked, each group in the order it was given', async () => {
		const { heldFirst } = await load();
		const ordered = heldFirst?.(ITEMS, heldOf('openai', 'mistral'));
		assert.deepEqual(
			ordered?.map(({ key, held }) => [key, held]),
			[
				['rocketride.llm_mistral', true],
				['rocketride.llm_openai', true],
				['rocketride.llm_anthropic', false],
				['rocketride.llm_gemini', false],
			]
		);
	});

	it('exactly one held provider is chosen by itself; none or two leave the choice to the person', async () => {
		const { heldFirst, onlyHeld } = await load();
		const one = heldFirst?.(ITEMS, heldOf('mistral')) ?? [];
		assert.equal(onlyHeld?.(one), 'rocketride.llm_mistral');
		assert.equal(onlyHeld?.(heldFirst?.(ITEMS, heldOf('mistral', 'openai')) ?? []), undefined);
		assert.equal(onlyHeld?.(heldFirst?.(ITEMS, []) ?? []), undefined);
	});
});
