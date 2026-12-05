// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * A Play in an organization with no developer id is an offer to register,
 * and starts nothing.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { developerOffer, developerOfferOf, developerStateOf, isDeveloperRequiredRefusal, lacksDeveloperId, REGISTER_DEVELOPER_ID } from './developerRequired';

test('developerStateOf: an organization without an id has NONE, and its admin may register; no organization is unknown', () => {
	assert.deepEqual(developerStateOf({ organization: { permissions: ['org.admin'] } }), { developerId: '', canRegister: true });
	assert.deepEqual(developerStateOf({ organization: { developerId: null, permissions: ['task.run'] } }), { developerId: '', canRegister: false });
	assert.deepEqual(developerStateOf({ organization: { developerId: 'acme', permissions: [] } }), { developerId: 'acme', canRegister: false });
	assert.deepEqual(developerStateOf({}), { developerId: undefined, canRegister: undefined });
	assert.deepEqual(developerStateOf(undefined), { developerId: undefined, canRegister: undefined });
});

/** The server's refusal as the SDK throws it: the code and the field it names as own fields. */
const REFUSAL = Object.assign(new Error('Running a pipeline requires a registered developer id, and your organization has none.'), { code: 'TASK_INVALID_ARGUMENT', field: 'developerId' });

test('lacksDeveloperId: only a KNOWN empty id is none; an id the host cannot tell is left to the server', () => {
	assert.equal(lacksDeveloperId(''), true);
	assert.equal(lacksDeveloperId('acme'), false);
	assert.equal(lacksDeveloperId(undefined), false);
	assert.equal(lacksDeveloperId(null), false);
});

test('isDeveloperRequiredRefusal: the code and the field decide, never the words', () => {
	assert.equal(isDeveloperRequiredRefusal(REFUSAL), true);
	// An SDK that predates the typed field still carries the server's packet
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_INVALID_ARGUMENT', dapResult: { field: 'developerId' } }), true);
	// The same words under another code, or the same code about another argument, are other refusals
	assert.equal(isDeveloperRequiredRefusal(new Error(REFUSAL.message)), false);
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_INVALID_ARGUMENT', field: 'source' }), false);
	assert.equal(isDeveloperRequiredRefusal({ code: 'TASK_ENV_CHANGED', field: 'developerId' }), false);
	assert.equal(isDeveloperRequiredRefusal('developerId'), false);
	assert.equal(isDeveloperRequiredRefusal(null), false);
});

test('developerOffer: an admin, or a viewer the host cannot place, is offered the registration itself', () => {
	for (const canRegister of [true, undefined]) {
		const offer = developerOffer('My Pipe', canRegister);
		assert.equal(offer.title, 'Register a developer id');
		assert.equal(offer.confirmLabel, REGISTER_DEVELOPER_ID);
		assert.match(offer.message, /^My Pipe cannot run yet: your organization has no developer id\./);
		assert.match(offer.message, /cannot be changed afterwards/);
	}
});

test('developerOffer: a member is told who registers it, and is offered no form', () => {
	const offer = developerOffer('My Pipe', false);
	assert.equal(offer.canRegister, false);
	assert.equal(offer.confirmLabel, 'OK');
	assert.match(offer.message, /An organization admin registers it once; ask yours/);
});

test('developerOffer: a pipeline with no name is "This pipeline"', () => {
	assert.match(developerOffer('  ', true).message, /^This pipeline cannot run yet/);
});

test('developerOfferOf: the refusal becomes the offer; any other failure stays the usual error', () => {
	assert.equal(developerOfferOf(REFUSAL, 'My Pipe', true)?.title, 'Register a developer id');
	assert.equal(developerOfferOf(new Error('boom'), 'My Pipe', true), null);
});
