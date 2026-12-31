// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// MODEL KEY CARD TESTS — the paste field a person reaches without a click
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { readModelOffers } from '../../modules/agent/modelEngine';
import { installConnectionStandIns, store } from '../pipelines/connectionStandIns.testkit';
import { ModelKeyCard } from './ModelKeyCard';
import { KeyField, ProviderKeyRow, RowMenu } from './ProviderKeyRow';

installConnectionStandIns();
// eslint-disable-next-line @typescript-eslint/no-require-imports -- the runner's 'shell' stand-in module
const shell = require('shell');
shell.keyFieldOf = () => 'llm_anthropic.apikey';
store.types = [{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic' }];

/** The offers of an engine with one Anthropic chat node, for a person with no connection. */
async function anthropicOffers() {
	const services = { 'rocketride.llm_anthropic': { title: 'Anthropic', classType: ['llm'], lanes: { questions: ['answers'] }, properties: [{ name: 'model', path: 'model', type: 'string', default: 'm1', enum: { m1: { title: 'M1', properties: [] } } }], credentials: { type: 'anthropic', scopes: [] } } };
	const client = {
		getServices: async () => ({ services }),
		getService: async (name: string) => services[name as keyof typeof services],
		credentials: { types: async () => [{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: [] }], list: async () => [] },
	};
	return (await readModelOffers(() => client as never)) ?? [];
}

test('the key card a turn answers with takes the focus in its paste field, so the key is pasted without a click', async () => {
	const offers = await anthropicOffers();
	const html = renderToStaticMarkup(<ModelKeyCard title="To answer, I need a model key." offers={offers} focusKey onAdded={() => undefined} onOpenConnection={() => undefined} />);
	assert.match(html, /<input[^>]*autofocus=""[^>]*placeholder="Paste your Anthropic key"|<input[^>]*placeholder="Paste your Anthropic key"[^>]*autofocus=""/);
});

test('the key card draws the row the model panel draws: the provider menu, the key field and Connect', async () => {
	const offers = await anthropicOffers();
	const card = renderToStaticMarkup(<ModelKeyCard title="Add your model key to start" offers={offers} onAdded={() => undefined} onOpenConnection={() => undefined} />);
	const row = renderToStaticMarkup(
		<ProviderKeyRow menu={<RowMenu label="Your key's provider" entries={[{ id: offers[0].id, label: 'Anthropic' }]} value={offers[0].id} disabled={false} onChoose={() => undefined} />}>
			<KeyField id="k" provider="Anthropic" value="" busy={false} disabled={false} onChange={() => undefined} onConnect={() => undefined} />
		</ProviderKeyRow>
	);
	// The same markup but for the field's id, which each draw mints
	const sameId = (html: string): string => html.replace(/(id|for)="[^"]*"/g, '$1=""');
	assert.ok(sameId(card).includes(sameId(row)), 'the card holds the shared row as it is drawn on its own');
	assert.match(card, />Connect</);
	assert.doesNotMatch(card, /Add key/);
});

test("the first screen's key card leaves the focus where it is (the message box takes a pasted key too), and Enter in its paste field adds the key", async () => {
	const offers = await anthropicOffers();
	const html = renderToStaticMarkup(<ModelKeyCard title="Add your model key to start" offers={offers} onAdded={() => undefined} onOpenConnection={() => undefined} />);
	assert.doesNotMatch(html, /autofocus/);
	assert.match(html, /<form[^>]*>(?:(?!<\/form>).)*<input[^>]*type="password"/, 'the paste field sits in a form: Enter submits it');
});
