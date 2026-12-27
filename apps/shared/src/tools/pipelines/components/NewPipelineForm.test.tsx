// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the New Pipeline form: it asks for one name, and the
 * pipeline's id is made from it (lower case, spaces as underscores, only the
 * id's letters kept). The id, the developer id, the address and the location
 * sit under a closed "Details". Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import * as form from './NewPipelineForm';

/** The form as a new person first sees it. */
function drawn(): string {
	return renderToStaticMarkup(<form.NewPipelineForm identity={{ developerId: 'acme', workspaceOpen: true, existingNames: [] }} creating={false} onCreate={() => undefined} onCancel={() => undefined} />);
}

describe('the New Pipeline form', () => {
	it('asks for one name, with the identity under a closed Details', () => {
		const markup = drawn();
		assert.equal((markup.match(/<input/g) ?? []).length, 1, 'one field');
		assert.match(markup, />Name</);
		assert.match(markup, /aria-expanded="false"[^>]*>Details</);
		assert.doesNotMatch(markup, /Developer ID|Display name/);
	});

	it('the id is made from the name: lower case, spaces as underscores, other marks dropped', () => {
		const idOf = (form as { pipelineIdOf?: (name: string) => string }).pipelineIdOf;
		assert.equal(idOf?.('My Chat'), 'my_chat');
		assert.equal(idOf?.('  Support   bot v2 '), 'support_bot_v2');
		assert.equal(idOf?.('Q&A: sales-desk!'), 'qa_sales-desk');
		assert.equal(idOf?.('???'), '');
	});
});
