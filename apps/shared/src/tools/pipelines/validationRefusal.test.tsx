// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for a refused validate call in the editor. Each path that
 * validates for the canvas resolves, never rejects, and a refusal's sentence
 * becomes a pipeline-level error, which the node panel shows as text through
 * the shell's error banner. The paths: the editor frame (the only validate
 * path rocket-ui and the VS Code extension have: both host this editor), the
 * project view's callback to the canvas, and the deployment view's readonly
 * canvas. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Banner, validationProblemFromResponse } from 'shell';

import { validateOnClient, validatedOrRefusal, validationRefusal } from './validationRefusal';

/** A refusal sentence, carrying markup that must stay text. */
const SENTENCE = 'This pipeline has no "schema": 2 marker; open it in a current editor <b>and save it</b>.';

/**
 * What the node panel shows for a validate reply: the shell's reading of it,
 * drawn in the shell's error banner, as static markup.
 *
 * @param reply - The validate reply the canvas got.
 * @returns The problem text and the banner's markup.
 */
function shown(reply: unknown): { problem: string | null; markup: string } {
	const problem = validationProblemFromResponse(reply);
	return { problem, markup: renderToStaticMarkup(<Banner variant="error">{problem}</Banner>) };
}

/**
 * Asserts a reply carries SENTENCE where validation errors are shown, as text.
 *
 * @param reply - The validate reply the canvas got.
 */
function assertSentenceShown(reply: unknown): void {
	assert.deepEqual(reply, { errors: [{ message: SENTENCE }], warnings: [] });
	const { problem, markup } = shown(reply);
	assert.equal(problem, `Validation error: ${SENTENCE}`);
	// Text, never markup: the tags arrive escaped
	assert.match(markup, /&lt;b&gt;and save it&lt;\/b&gt;/);
	assert.doesNotMatch(markup, /<b>/);
}

test('the editor frame (rocket-ui and the extension): a refused validate resolves with its sentence as a pipeline-level error', async () => {
	const client = { validate: () => Promise.reject(new Error(SENTENCE)) };
	const reply = await validateOnClient(client, { components: [] });
	assertSentenceShown(reply);
});

test('the editor frame: no client answers a clean result, and a reply passes through as given', async () => {
	assert.deepEqual(await validateOnClient(null, {}), { errors: [], warnings: [] });
	assert.deepEqual(await validateOnClient(undefined, {}), { errors: [], warnings: [] });
	const answer = { errors: [{ id: 'llm_1', message: 'no answer route' }], warnings: [] };
	const sent: unknown[] = [];
	const client = {
		validate: (args: { pipeline: unknown }) => {
			sent.push(args);
			return Promise.resolve(answer);
		},
	};
	assert.equal(await validateOnClient(client, { name: 'p' }), answer);
	assert.deepEqual(sent, [{ pipeline: { name: 'p' } }]);
});

test("the project view's canvas callback: a rejected host validate resolves with its sentence", async () => {
	const reply = await validatedOrRefusal(() => Promise.reject(new Error(SENTENCE)));
	assertSentenceShown(reply);
});

test("the deployment view's readonly canvas: a call that throws before it returns a promise resolves too", async () => {
	const reply = await validatedOrRefusal(() => {
		throw new Error(SENTENCE);
	});
	assertSentenceShown(reply);
});

test('a refusal with no text adds no error; a string rejection is its own sentence', () => {
	assert.deepEqual(validationRefusal(new Error('   ')), { errors: [], warnings: [] });
	assert.deepEqual(validationRefusal(undefined), { errors: [], warnings: [] });
	assert.deepEqual(validationRefusal({ message: 'not an Error' }), { errors: [], warnings: [] });
	assert.deepEqual(validationRefusal(SENTENCE), { errors: [{ message: SENTENCE }], warnings: [] });
	assert.equal(shown(validationRefusal(undefined)).problem, null);
});
