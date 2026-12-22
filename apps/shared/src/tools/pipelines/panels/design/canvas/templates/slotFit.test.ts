// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for which services a template's slot offers: a service of
 * the slot's class fits when it takes every lane wired into the slot and
 * gives every lane wired out of it, so no offered choice makes a pipeline
 * whose lanes do not join. The module is loaded tolerantly, so each case
 * runs where it does not exist yet and fails on what it checks. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { templates } from './index';
import type { ITemplate } from './types';

/** The module's function, or none where the module is missing. */
interface ISlotFit {
	fitsSlot?: (template: ITemplate, slot: string, service: unknown) => boolean;
}

/** Loads the module, or answers none. */
async function load(): Promise<ISlotFit> {
	return (await import('./slotFit').catch(() => ({}))) as ISlotFit;
}

const RAG = (templates as Record<string, ITemplate>)['rag-chat'];
const CHAT = (templates as Record<string, ITemplate>)['chat-with-model'];

describe('the services a template slot offers', () => {
	it('a vector store that takes documents and questions and gives questions fits the RAG store slot', async () => {
		const { fitsSlot } = await load();
		assert.equal(fitsSlot?.(RAG, 'store', { lanes: { documents: [], questions: ['questions', 'documents'] } }), true);
	});

	it('a file store (takes no questions) and a store that gives no questions do not', async () => {
		const { fitsSlot } = await load();
		assert.equal(fitsSlot?.(RAG, 'store', { lanes: { documents: [], text: [], table: [] } }), false);
		assert.equal(fitsSlot?.(RAG, 'store', { lanes: { documents: [], questions: [{ type: 'answers' }, 'documents', 'text'] } }), false);
	});

	it('every model that takes questions and gives answers fits the chat template’s model slot', async () => {
		const { fitsSlot } = await load();
		assert.equal(fitsSlot?.(CHAT, 'llm', { lanes: { questions: ['answers'] } }), true);
		assert.equal(fitsSlot?.(CHAT, 'llm', { lanes: { questions: ['text'] } }), false);
	});
});
