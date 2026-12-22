// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for a node's warning badge on the canvas: a node whose
 * settings hold a deprecated choice shows the badge, its title the
 * settings form's sentence; a source node's run warnings add to the count.
 * The shell's real form validator is served by the test stub. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { configWarningsOf, warningBadgeOf } from './nodeWarnings';

/** An Anthropic node's model list: one choice deprecated. */
const SERVICE = {
	title: 'Anthropic',
	properties: [
		{
			name: 'model',
			type: 'string',
			title: 'Model',
			path: 'model',
			default: 'claude-sonnet-4-6',
			enum: [
				['claude-sonnet-4-6', 'Claude Sonnet 4.6'],
				['claude-opus-4-1', 'Anthropic: Claude Opus 4.1', { deprecated: true }],
			],
		},
	],
};

describe('a node whose settings hold something deprecated', () => {
	it("gives the settings form's sentence", () => {
		assert.deepEqual(configWarningsOf(SERVICE as never, { model: 'claude-opus-4-1' }, 'llm_anthropic'), ['Model: "Anthropic: Claude Opus 4.1" is deprecated.']);
	});

	it('gives none while it holds nothing deprecated, or before the full definition is read', () => {
		assert.deepEqual(configWarningsOf(SERVICE as never, { model: 'claude-sonnet-4-6' }, 'llm_anthropic'), []);
		assert.deepEqual(configWarningsOf({} as never, { model: 'claude-opus-4-1' }, 'llm_anthropic'), []);
		assert.deepEqual(configWarningsOf(undefined, { model: 'claude-opus-4-1' }), []);
	});
});

describe('warningBadgeOf', () => {
	it('counts the settings warnings, with their sentences as the title', () => {
		assert.deepEqual(warningBadgeOf(0, ['Model: "Claude Opus 4.1" is deprecated.']), { count: 1, title: 'Model: "Claude Opus 4.1" is deprecated.' });
	});

	it("adds a source node's run warnings to the count", () => {
		assert.deepEqual(warningBadgeOf(2, ['A.', 'B.']), { count: 4, title: 'A.\nB.' });
		assert.deepEqual(warningBadgeOf(3, []), { count: 3 });
		assert.deepEqual(warningBadgeOf(0, []), { count: 0 });
	});
});
