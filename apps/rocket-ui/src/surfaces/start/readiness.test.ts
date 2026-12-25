// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's readiness: ready only when the model the turn will ask belongs to a provider whose
// connection can serve now (else the card, on that provider); a read that could not check is never ready;
// and the providers a key alone connects, by the shell's rule over the connection types.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnectionType } from 'shell';
import { modelAmong, type ModelChoice, type OfferConnection, type ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { keyFieldsOf, readinessOf } from './readiness';
import { shortModels } from './shortModels';

const offer = (id: string, connection: OfferConnection | null = null): ProviderOffer => ({
	id,
	service: `rocketride.llm_${id}`,
	title: id,
	credentialType: id,
	models: { kind: 'listed', offers: [{ model: `m-${id}`, title: id }], retired: [], default: `m-${id}` },
	connectionName: id,
	connection,
	connectionText: connection ? `${id} · yours` : `No ${id} connection`,
	typeLabel: id,
});
const serving = (id: string): OfferConnection => ({ id: `c-${id}`, name: id, whose: 'yours', ready: true });
const ANTHROPIC = offer('anthropic', serving('anthropic'));
const OPENAI = offer('openai');

/** The turn's rule over `wanted` (AgentSession.modelAmong, as AgentStartModel.pick calls it). */
const turnOver =
	(...wanted: [ModelChoice | undefined, ModelChoice | undefined]) =>
	(setup: ModelSetup): ModelChoice | undefined =>
		modelAmong(setup.providers, wanted, setup.ready);

const SETUP: ModelSetup = { providers: [ANTHROPIC, OPENAI], ready: [ANTHROPIC], unread: [] };

test("ready only when the turn's model is a ready provider's: a last pick on a provider whose connection cannot serve shows the card on that provider", () => {
	const keyFields = new Map([['openai', 'apikey']]);
	assert.deepEqual(readinessOf({ setup: SETUP, keyFields }, turnOver(undefined, undefined)), { kind: 'ready' });
	const card = readinessOf({ setup: SETUP, keyFields }, turnOver(undefined, { provider: 'openai', model: 'm-openai' }));
	assert.equal(card.kind === 'connect' && card.provider, 'openai');
});

test('a read that could not check is never ready: failed, or connection types that could not be read', () => {
	const none: ModelSetup = { providers: [OPENAI], ready: [], unread: [] };
	assert.deepEqual(readinessOf('failed', turnOver(undefined, undefined)), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: none, keyFields: null }, turnOver(undefined, undefined)), { kind: 'failed' });
	assert.equal(readinessOf({ setup: none, keyFields: new Map() }, turnOver(undefined, undefined)).kind, 'connect');
});

test("the turn's model on a provider whose node could not be read cannot be checked: failed, never the card or ready", () => {
	const unread: ModelSetup = { providers: [ANTHROPIC], ready: [ANTHROPIC], unread: ['openai'] };
	const keepsOwn = (): ModelChoice => ({ provider: 'openai', model: 'm-openai' });
	assert.deepEqual(readinessOf({ setup: unread, keyFields: new Map([['openai', 'apikey']]) }, keepsOwn), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: unread, keyFields: new Map() }, turnOver(undefined, undefined)), { kind: 'ready' }, 'a model on a provider that was read is told as before');
});

test('a key alone connects a provider that lists its models and whose type is nothing but a key under a standard name', () => {
	const keyOnly = (type: string, standardName: string | null): IConnectionType => ({ type, label: type, standardName, description: '', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] }) as unknown as IConnectionType;
	const typed: ProviderOffer = { ...offer('openai_api'), models: { kind: 'typed' } };
	const fields = keyFieldsOf([ANTHROPIC, OPENAI, typed], [keyOnly('anthropic', 'anthropic'), keyOnly('openai', null), keyOnly('openai_api', 'openai_api')]);
	assert.deepEqual([...fields], [['anthropic', 'apikey']], 'no standard name: no name to add it under; a typed-name provider has no default model to start on');
});

test("the short model list is each ready provider's default, plus the model asked when it is another one", () => {
	const names = (ready: ProviderOffer[], asked?: ModelChoice) => shortModels({ ready }, asked).map((row) => `${row.choice.model}${row.current ? '*' : ''}`);
	const openai = offer('openai', serving('openai'));
	const typed: ProviderOffer = { ...offer('compatible', serving('compatible')), models: { kind: 'typed' } };
	assert.deepEqual(names([ANTHROPIC, openai], { provider: 'openai', model: 'm-openai' }), ['m-anthropic', 'm-openai*']);
	assert.deepEqual(names([ANTHROPIC, openai], { provider: 'openai', model: 'other' }), ['m-anthropic', 'other*', 'm-openai']);
	assert.deepEqual(names([ANTHROPIC, typed]), ['m-anthropic']);
	assert.deepEqual(names([ANTHROPIC, typed], { provider: 'compatible', model: 'mine' }), ['m-anthropic', 'mine*']);
});

test("a key alone connects a provider whose type has credential modes when its node takes one mode that is a key, under that mode's path", () => {
	const google = {
		type: 'google',
		label: 'Google',
		standardName: 'Google',
		fields: [
			{
				name: 'credentialMode',
				path: 'credentialMode',
				type: 'string',
				default: 'user',
				enum: {
					user: { title: 'Google account', properties: [{ name: 'grant', path: 'user.grant', type: 'oauth2', secret: true, required: true }] },
					apiKey: { title: 'API key', properties: [{ name: 'apikey', path: 'apiKey.apikey', type: 'string', secret: true, required: true }] },
				},
			},
		],
	} as unknown as IConnectionType;
	const gemini: ProviderOffer = { ...offer('gemini'), credentialType: 'google', credentialModes: ['apiKey'] };
	const workspace: ProviderOffer = { ...offer('workspace'), credentialType: 'google' };
	assert.deepEqual([...keyFieldsOf([gemini, workspace], [google])], [['gemini', 'apiKey.apikey']], 'a node that takes every mode needs the connection screen');
});
