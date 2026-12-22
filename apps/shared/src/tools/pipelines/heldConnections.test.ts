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
	heldConnectionTypes?: (connections: readonly IConnection[] | null) => ReadonlySet<string>;
	heldFirst?: <T extends { key: string; service: unknown }>(items: readonly T[], held: ReadonlySet<string>) => Array<T & { held: boolean }>;
	onlyHeld?: (items: ReadonlyArray<{ key: string; held: boolean }>) => string | undefined;
}

/** Loads the module, or answers none. */
async function load(): Promise<IHeld> {
	return (await import('./heldConnections').catch(() => ({}))) as IHeld;
}

/** A model service by its credential type. */
const service = (type: string) => ({ credentials: { type } });

/** The template's model providers, alphabetical as the dialog sorts them. */
const ITEMS = [
	{ key: 'rocketride.llm_anthropic', service: service('anthropic') },
	{ key: 'rocketride.llm_gemini', service: service('gemini') },
	{ key: 'rocketride.llm_mistral', service: service('mistral') },
	{ key: 'rocketride.llm_openai', service: service('openai') },
];

describe('the providers a person holds a connection for', () => {
	it('a type counts when its connection is active and is the one the person’s lookup finds', async () => {
		const { heldConnectionTypes } = await load();
		const connections = [connectionOf({ id: '1', name: 'Mistral AI', type: 'mistral' }), connectionOf({ id: '2', name: 'Old', type: 'openai', status: 'disabled' }), connectionOf({ id: '3', name: 'Theirs', type: 'gemini', used: false })];
		assert.deepEqual([...(heldConnectionTypes?.(connections) ?? [])], ['mistral']);
		assert.deepEqual([...(heldConnectionTypes?.(null) ?? ['unset'])], []);
	});

	it('the held providers come first, marked, each group in the order it was given', async () => {
		const { heldFirst } = await load();
		const ordered = heldFirst?.(ITEMS, new Set(['openai', 'mistral']));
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
		const one = heldFirst?.(ITEMS, new Set(['mistral'])) ?? [];
		assert.equal(onlyHeld?.(one), 'rocketride.llm_mistral');
		assert.equal(onlyHeld?.(heldFirst?.(ITEMS, new Set(['mistral', 'openai'])) ?? []), undefined);
		assert.equal(onlyHeld?.(heldFirst?.(ITEMS, new Set()) ?? []), undefined);
	});
});
