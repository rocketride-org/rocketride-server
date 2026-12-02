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

/**
 * node:test suite for the connection form's rules: the create input (secret
 * fields apart, the chosen branch, no origin), the keyring's name rule, a
 * test's outcome and its view, and the words of a failed call. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import type { LevelRef } from './api';
import { buildCreateInput, connectionTestOutcome, credentialNamePlaceholder, credentialNameProblem, credentialTypeLabel, errorMessage, seamError, signInRequired } from './connectionForm';
import { ConnectionTestView } from './ConnectionTestView';

// =============================================================================
// FIXTURES
// =============================================================================


/** A Qdrant connection's fields, resolved as the engine resolves `properties`. */
const QDRANT_FIELDS: ServiceProperty[] = [
	{ name: 'url', type: 'string', title: 'Server', required: true, path: 'url' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, path: 'apikey' },
];

/** A Google connection's fields: a selector between a service account and a user sign-in. */
const GOOGLE_FIELDS: ServiceProperty[] = [
	{
		name: 'authType',
		type: 'string',
		default: 'service',
		path: 'authType',
		enum: {
			service: {
				title: 'Service',
				properties: [
					{ name: 'adminEmail', type: 'string', path: 'service.adminEmail' },
					{ name: 'serviceKey', type: 'upload', secret: true, path: 'service.serviceKey' },
					{ name: 'kind', type: 'constant', default: 'service_account', path: 'service.kind' },
				],
			},
			user: { title: 'User', properties: [{ name: 'userAuth', type: 'oauth2', path: 'user.userAuth' }] },
		},
	},
];

/** The three levels a connection may be added to. */
const ME: LevelRef = { kind: 'user' };
const TEAM: LevelRef = { kind: 'team', teamId: 'team-dev' };
const WORKSPACE: LevelRef = { kind: 'org' };

// =============================================================================
// THE CREATE INPUT
// =============================================================================


test('a create puts secret fields apart and keys every field by its path; the server is a field, never an origin', () => {
	// The server stays the type's field (Qdrant's `url`): where requests go is the type's to say
	const input = buildCreateInput({ type: 'qdrant', level: TEAM, name: '  prod-vectors ', properties: QDRANT_FIELDS, config: { url: 'https://qdrant.acme.io:6333', apikey: 's3cret' } });
	assert.deepEqual(input, { type: 'qdrant', level: TEAM, name: 'prod-vectors', fields: { url: 'https://qdrant.acme.io:6333' }, secretFields: { apikey: 's3cret' } });
	// An empty field is left out, not stored empty
	assert.deepEqual(buildCreateInput({ type: 'qdrant', level: ME, name: 'local', properties: QDRANT_FIELDS, config: { url: 'http://localhost:6333' } }).secretFields, {});
});

test('a branch that holds a sign-in is recognised, which the panel cannot finish', () => {
	// The default branch (service account) has no sign-in; the user branch is one
	assert.equal(signInRequired(GOOGLE_FIELDS, {}), false);
	assert.equal(signInRequired(GOOGLE_FIELDS, { authType: 'service' }), false);
	assert.equal(signInRequired(GOOGLE_FIELDS, { authType: 'user' }), true);
	assert.equal(signInRequired(QDRANT_FIELDS, {}), false);
});

test('a create follows the chosen branch, writes defaults, and leaves constants out', () => {
	// Nothing chosen: the default branch (service), its selector value written as typed-or-default
	const service = buildCreateInput({ type: 'google', level: WORKSPACE, name: 'acme-workspace', properties: GOOGLE_FIELDS, config: { service: { adminEmail: 'admin@acme.io', serviceKey: { client_email: 'svc@acme.io' } } } });
	assert.deepEqual(service.fields, { authType: 'service', 'service.adminEmail': 'admin@acme.io' });
	// A secret that is not text is sealed as JSON
	assert.deepEqual(service.secretFields, { 'service.serviceKey': '{"client_email":"svc@acme.io"}' });

	// The user branch: the other branch's values stay behind, and an OAuth grant is sealed
	const user = buildCreateInput({ type: 'google', level: ME, name: 'mine', properties: GOOGLE_FIELDS, config: { authType: 'user', service: { adminEmail: 'admin@acme.io' }, user: { userAuth: 'grant-token' } } });
	assert.deepEqual(user.fields, { authType: 'user' });
	assert.deepEqual(user.secretFields, { 'user.userAuth': 'grant-token' });
});

// =============================================================================
// THE NAME RULE


test("the name rule is the keyring's: 1 to 64 letters, digits, - or _, judged trimmed", () => {
	// Accepted: the rule's whole alphabet, exactly 64 characters, and spaces that trimming removes
	assert.equal(credentialNameProblem('Prod_vectors-2'), null);
	assert.equal(credentialNameProblem('a'.repeat(64)), null);
	assert.equal(credentialNameProblem('  prod-vectors '), null);

	// Refused, each with the words the form shows under the field
	assert.equal(credentialNameProblem(''), 'is required');
	assert.equal(credentialNameProblem('   '), 'is required');
	assert.equal(credentialNameProblem('a'.repeat(65)), 'must be at most 64 characters');
	assert.equal(credentialNameProblem('prod vectors'), 'may use only letters, digits, - and _');
	assert.equal(credentialNameProblem('prod.vectors'), 'may use only letters, digits, - and _');
	assert.equal(credentialNameProblem('prod/vectors'), 'may use only letters, digits, - and _');
	assert.equal(credentialNameProblem('vectorés'), 'may use only letters, digits, - and _');
});

test('the name field’s placeholder is an example the name rule accepts', () => {
	assert.equal(credentialNamePlaceholder('qdrant'), 'work-qdrant');
	assert.equal(credentialNameProblem(credentialNamePlaceholder('qdrant')), null);
	// A type id the rule would refuse still gives an accepted example
	assert.equal(credentialNamePlaceholder('openai compatible.v2'), 'work-openai-compatible-v2');
	assert.equal(credentialNameProblem(credentialNamePlaceholder('x'.repeat(80))), null);
});

// =============================================================================
// THE TEST'S OUTCOME
// =============================================================================

test("a test's outcome: passed, failed, or unavailable when the type has no test (never a failure)", () => {
	assert.equal(connectionTestOutcome({ ok: true, available: true }), 'passed');
	assert.equal(connectionTestOutcome({ ok: false, available: true, message: 'Unauthorized' }), 'failed');
	assert.equal(connectionTestOutcome({ ok: false, available: false, message: 'Testing is not available for qdrant yet' }), 'unavailable');
	// A server that predates `available` is taken at its ok
	assert.equal(connectionTestOutcome({ ok: true }), 'passed');
	assert.equal(connectionTestOutcome({ ok: false }), 'failed');
});


// =============================================================================
// WORDS
// =============================================================================

test('a type reads capitalised; a failed call reads as its words, never as an object', () => {
	assert.equal(credentialTypeLabel('qdrant'), 'Qdrant');
	assert.equal(errorMessage(new Error('refused')), 'refused');
	// An Error passes through as it is; anything else becomes one with readable words
	const refused = new Error('refused');
	assert.equal(seamError(refused), refused);
	assert.equal(seamError('timed out').message, 'timed out');
	assert.equal(seamError({ message: 'no such credential' }).message, 'no such credential');
	assert.equal(seamError({ code: 7 }).message, 'The keyring did not say why');
	assert.equal(seamError(undefined).message, 'The keyring did not say why');
});

test("a test's view: passed, failed as an error, or a neutral note when there is no test", () => {
	// No test: the server's reason, or the default words; never the error banner
	const unavailable = renderToStaticMarkup(<ConnectionTestView typeLabel="Qdrant" result={{ ok: false, available: false }} />);
	assert.match(unavailable, /role="status"[^>]*>Testing is not available for Qdrant yet\.</);
	assert.doesNotMatch(unavailable, /role="alert"|var\(--rr-color-error\)|The test failed/);
	assert.match(renderToStaticMarkup(<ConnectionTestView typeLabel="Qdrant" result={{ ok: false, available: false, message: 'A connection can be tested once it is added.' }} />), /A connection can be tested once it is added\./);

	// A pass with the provider's words (the success dot); a failure as an error banner with them
	assert.match(renderToStaticMarkup(<ConnectionTestView typeLabel="Qdrant" result={{ ok: true, available: true, message: 'Reached it' }} />), /background:var\(--rr-color-success\).*Reached it/);
	const failed = renderToStaticMarkup(<ConnectionTestView typeLabel="Qdrant" result={{ ok: false, available: true, message: 'Unauthorized' }} />);
	assert.match(failed, /role="alert"[^>]*border-color:var\(--rr-color-error\)[^>]*>The test failed: Unauthorized</);
});
