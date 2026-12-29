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
// MODEL KEY TESTS — the key card's providers come from the engine's catalogue
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { readModelOffers } from '../../modules/agent/modelEngine';
import { keyProviders, startingProvider } from './modelKey';

/** A provider's chat node: its title, the connection type it takes (and the credential modes of it, when only some), and one model. */
function node(title: string, credentials: string, credentialModes?: string[]): Record<string, unknown> {
	return { title, classType: ['llm'], lanes: { questions: ['answers'] }, properties: [{ name: 'model', path: 'model', type: 'string', default: 'm1', enum: { m1: { title: 'M1', properties: [] } } }], credentials: { type: credentials, scopes: [], ...(credentialModes ? { credentialModes } : {}) } };
}

/** A Gemini node: it runs on a Google connection in its API key mode alone. */
const gemini = (title: string): Record<string, unknown> => node(title, 'google', ['apiKey']);

/** Google's credential modes: a person's sign-in, and a Gemini API key. */
const GOOGLE_MODES = {
	user: { title: 'Sign in as a user', properties: [{ name: 'grant', path: 'user.grant', type: 'oauth2' }] },
	apiKey: { title: 'API key', properties: [{ name: 'apikey', path: 'apiKey.apikey', type: 'string', secret: true }] },
};

/** The connection types, with their display names. */
const TYPES = [
	{ type: 'anthropic', label: 'Anthropic', standardName: 'Anthropic', fields: [] },
	{ type: 'google', label: 'Google', standardName: 'Google', fields: [{ name: 'credentialMode', path: 'credentialMode', type: 'string', default: 'user', enum: GOOGLE_MODES }] },
	{ type: 'mistral', label: 'Mistral AI', standardName: 'Mistral AI', fields: [] },
	{ type: 'openai', label: 'OpenAI', standardName: 'OpenAI', fields: [] },
];

/**
 * The offers an engine with these nodes gives a person with no connection.
 *
 * @param services - The engine's nodes, by name.
 */
async function offersOf(services: Record<string, Record<string, unknown>>) {
	const client = {
		getServices: async () => ({ services }),
		getService: async (name: string) => services[name],
		credentials: { types: async () => TYPES, list: async () => [] },
	};
	return (await readModelOffers(() => client as never)) ?? [];
}

test("the key card offers one button per model connection type the engine's nodes take, named as the type is, Anthropic first and the rest in the menu's order", async () => {
	const offers = await offersOf({
		'rocketride.llm_openai': node('OpenAI', 'openai'),
		'rocketride.llm_mistral': node('Mistral AI', 'mistral'),
		'rocketride.llm_gemini': gemini('Gemini'),
		// a second node of the Google type, in the same mode, is the same key
		'rocketride.llm_gemini_flash': gemini('Gemini Flash'),
		'rocketride.llm_anthropic': node('Anthropic', 'anthropic'),
	});
	assert.deepEqual(
		keyProviders(offers).map((offer) => offer.typeLabel),
		['Anthropic', 'Google', 'Mistral AI', 'OpenAI']
	);
	// another engine, other buttons: nothing is listed by hand
	assert.deepEqual(
		keyProviders(await offersOf({ 'rocketride.llm_mistral': node('Mistral AI', 'mistral') })).map((offer) => offer.typeLabel),
		['Mistral AI']
	);
});

test('the key card starts on the provider the conversation asked, else on Anthropic, else on the first', async () => {
	const offers = keyProviders(await offersOf({ 'rocketride.llm_openai': node('OpenAI', 'openai'), 'rocketride.llm_anthropic': node('Anthropic', 'anthropic') }));
	assert.equal(startingProvider(offers, 'rocketride.llm_openai')?.id, 'openai');
	assert.equal(startingProvider(offers)?.id, 'anthropic');
	assert.equal(startingProvider(offers.filter((offer) => offer.id !== 'anthropic'))?.id, 'openai');
	assert.equal(startingProvider([]), undefined);
});

test('the provider the conversation asked stands for its connection type, so the card starts on it', async () => {
	const offers = await offersOf({
		'rocketride.llm_anthropic': node('Anthropic', 'anthropic'),
		'rocketride.llm_gemini': gemini('Gemini'),
		'rocketride.llm_gemini_flash': gemini('Gemini Flash'),
	});
	const providers = keyProviders(offers, 'rocketride.llm_gemini_flash');
	assert.deepEqual(
		providers.map((offer) => offer.typeLabel),
		['Anthropic', 'Google']
	);
	assert.equal(startingProvider(providers, 'rocketride.llm_gemini_flash')?.service, 'rocketride.llm_gemini_flash');
});
