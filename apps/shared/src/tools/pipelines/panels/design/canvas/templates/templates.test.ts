// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the canvas templates: every template wires only its
 * own components and fills only its own slots, and the first one a new
 * person sees is "Chat with a model": a chat source, the model they choose,
 * and the answers returned. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { templates } from './index';
import type { ITemplate } from './types';

/** The catalog, in the order the empty canvas lists it. */
const LIST = Object.entries(templates as Record<string, ITemplate>);

describe('the canvas templates', () => {
	it('each wires only its own components and fills only its own slots', () => {
		for (const [slug, template] of LIST) {
			const ids = new Set(template.components.map((component) => component.id));
			assert.equal(ids.size, template.components.length, `${slug}: a component id is used twice`);
			for (const component of template.components) {
				assert.ok(Boolean(component.provider) !== Boolean(component.ref), `${slug} ${component.id}: names a provider or a slot, not both`);
				if (component.ref) assert.ok(template.requires[component.ref], `${slug} ${component.id}: no slot ${component.ref}`);
				for (const { from } of [...component.input, ...component.control]) assert.ok(ids.has(from), `${slug} ${component.id}: wired from ${from}, which it does not hold`);
			}
		}
	});

	it('the first is "Chat with a model": chat, then the chosen model on its questions, then its answers returned', () => {
		const [slug, template] = LIST[0] ?? [];
		assert.equal(slug, 'chat-with-model');
		assert.equal(template?.title, 'Chat with a model');
		assert.deepEqual(template?.requires, { llm: { classType: 'llm', label: 'Model provider' } });
		assert.deepEqual(
			template?.components.map(({ id, provider, ref, input, control }) => ({ id, provider, ref, input, control })),
			[
				{ id: 'chat_1', provider: 'rocketride.chat', ref: undefined, input: [], control: [] },
				{ id: 'llm_1', provider: undefined, ref: 'llm', input: [{ lane: 'questions', from: 'chat_1' }], control: [] },
				{ id: 'response_answers_1', provider: 'rocketride.response_answers', ref: undefined, input: [{ lane: 'answers', from: 'llm_1' }], control: [] },
			]
		);
	});
});
