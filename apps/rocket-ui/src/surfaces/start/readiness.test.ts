// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The start screen's readiness: ready only when the model the turn will ask belongs to a provider whose
// connection can serve now (else the card, on that provider); a read that could not check is never ready;
// and the providers a key alone connects (the shared keyTypeOf the tray's panel asks), by the shell's real
// rule over the connection types, which this package's tests run against.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { IConnection, IConnectionType } from 'shell';
import { keyTypeOf } from 'shared/modules/agent/connectModel';
import { modelAmong, type ModelChoice, type OfferConnection, type ProviderOffer } from 'shared/modules/agent/model';
import type { ModelSetup } from 'shared/modules/agent/modelEngine';
import { allowedSetup, modelAllowedBy, readinessOf } from './readiness';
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

const SETUP: ModelSetup = { providers: [ANTHROPIC, OPENAI], ready: [ANTHROPIC], unread: [], media: [] };

test("ready only when the turn's model is a ready provider's: a last pick on a provider whose connection cannot serve shows the card on that provider", () => {
	assert.deepEqual(readinessOf({ setup: SETUP, typesRead: true }, turnOver(undefined, undefined)), { kind: 'ready' });
	const card = readinessOf({ setup: SETUP, typesRead: true }, turnOver(undefined, { provider: 'openai', model: 'm-openai' }));
	assert.equal(card.kind === 'connect' && card.provider, 'openai');
});

test('a read that could not check is never ready: failed, or connection types that could not be read', () => {
	const none: ModelSetup = { providers: [OPENAI], ready: [], unread: [], media: [] };
	assert.deepEqual(readinessOf('failed', turnOver(undefined, undefined)), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: none, typesRead: false }, turnOver(undefined, undefined)), { kind: 'failed' });
	assert.equal(readinessOf({ setup: none, typesRead: true }, turnOver(undefined, undefined)).kind, 'connect');
});

test("the turn's model on a provider whose node could not be read cannot be checked: failed, never the card or ready", () => {
	const unread: ModelSetup = { providers: [ANTHROPIC], ready: [ANTHROPIC], unread: ['openai'], media: [] };
	const keepsOwn = (): ModelChoice => ({ provider: 'openai', model: 'm-openai' });
	assert.deepEqual(readinessOf({ setup: unread, typesRead: true }, keepsOwn), { kind: 'failed' });
	assert.deepEqual(readinessOf({ setup: unread, typesRead: true }, turnOver(undefined, undefined)), { kind: 'ready' }, 'a model on a provider that was read is told as before');
});

test('a model its connection does not allow moves to the next allowed one, or shows the card when none is; an entry that is missing never blocks', () => {
	const provider: ProviderOffer = { ...ANTHROPIC, models: { kind: 'listed', offers: ['a', 'b', 'c'].map((model) => ({ model, title: model })), retired: [], default: 'a' } };
	const setup: ModelSetup = { providers: [provider], ready: [provider], unread: [], media: [] };
	const read = { setup, typesRead: true };
	const narrowing = [{ type: 'anthropic', scopes: [{ field: 'model', kind: 'choice', title: 'Model' }] }] as unknown as IConnectionType[];
	const allowedOver = (types: IConnectionType[], scopes: Record<string, unknown>) => modelAllowedBy([{ type: 'anthropic', name: 'anthropic', used: true, scopes }] as unknown as IConnection[], types);
	const over = (types: IConnectionType[], scopes: Record<string, unknown>) => readinessOf(read, turnOver(undefined, undefined), allowedOver(types, scopes));
	assert.deepEqual(over([{ type: 'anthropic' }] as unknown as IConnectionType[], { model: [] }), { kind: 'ready' }, 'the type narrows no model');
	assert.deepEqual(over(narrowing, {}), { kind: 'ready' }, 'the connection says nothing of models');
	assert.deepEqual(over(narrowing, { model: ['c', 'b'] }), { kind: 'ready', use: { provider: 'anthropic', model: 'b' } });
	const none = over(narrowing, { model: [] });
	assert.ok(none.kind === 'connect' && none.reason === 'no-models' && none.provider === 'anthropic');
	assert.deepEqual(none.setup.ready, [], 'the tray opens the connection, and does not offer to use it');
	assert.equal(none.setup.providers[0].connection?.ready, false, "the tray's panel reads the providers: the connection is one to open");
	// the chip and the tray are drawn over the allowed models only
	assert.equal(allowedSetup(setup, allowedOver(narrowing, {})), setup, 'nothing refused: the setup as read');
	const some = allowedSetup(setup, allowedOver(narrowing, { model: ['c', 'b'] }));
	assert.deepEqual(some.providers[0].models, { kind: 'listed', offers: ['b', 'c'].map((model) => ({ model, title: model })), retired: [], default: 'b' });
	assert.equal(some.ready[0], some.providers[0]);
});

test("the short model list is each ready provider's default, plus the model asked when it is another one", () => {
	const names = (ready: ProviderOffer[], asked?: ModelChoice) => shortModels({ ready }, asked).map((row) => `${row.choice.model}${row.current ? '*' : ''}`);
	const openai = offer('openai', serving('openai'));
	const typed: ProviderOffer = { ...offer('compatible', serving('compatible')), models: { kind: 'typed' } };
	assert.deepEqual(names([ANTHROPIC, openai], { provider: 'openai', model: 'm-openai' }), ['m-anthropic', 'm-openai*']);
	assert.deepEqual(names([ANTHROPIC, openai], { provider: 'openai', model: 'other' }), ['m-anthropic', 'other*', 'm-openai']);
	assert.deepEqual(names([ANTHROPIC, offer('mistral', serving('mistral'))]), ['m-anthropic'], 'a provider Builder does not offer');
	assert.deepEqual(names([ANTHROPIC, typed]), ['m-anthropic']);
	assert.deepEqual(names([ANTHROPIC, typed], { provider: 'compatible', model: 'mine' }), ['m-anthropic', 'mine*']);
});

test('a key alone connects a provider that lists its models and whose type is nothing but a key under a standard name', () => {
	const keyOnly = (type: string, standardName: string | null): IConnectionType => ({ type, label: type, standardName, description: '', fields: [{ name: 'apikey', path: 'apikey', type: 'string', secret: true }] }) as unknown as IConnectionType;
	const typed: ProviderOffer = { ...offer('openai_api'), models: { kind: 'typed' } };
	const types = [keyOnly('anthropic', 'anthropic'), keyOnly('openai', null), keyOnly('openai_api', 'openai_api')];
	assert.deepEqual(
		[ANTHROPIC, OPENAI, typed].map((provider) => keyTypeOf(provider, types)?.type),
		['anthropic', undefined, undefined],
		'no standard name: no name to add it under; a typed-name provider has no default model to start on'
	);
});

test('a key alone connects a provider whose type has credential modes when its node takes one mode that is a key', () => {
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
	assert.deepEqual(
		[gemini, workspace].map((provider) => keyTypeOf(provider, [google])?.type),
		['google', undefined],
		'a node that takes every mode needs the connection screen'
	);
});
