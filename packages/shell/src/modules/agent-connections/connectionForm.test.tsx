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
 * fields apart, the chosen credential mode, no origin), a type's credential
 * modes (its selector, their titles, the ones a node takes), the keyring's
 * name rule, a test's outcome and its view, and the words of a failed call. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import type { LevelRef } from './api';
import { buildCreateInput, connectionNameFor, connectionTestOutcome, credentialNameProblem, credentialTypeLabel, errorMessage, modeSelectorOf, modeTitle, seamError, withModes } from './connectionForm';
import { ConnectionTestView } from './ConnectionTestView';

// =============================================================================
// FIXTURES
// =============================================================================


/** A Qdrant connection's fields, resolved as the engine resolves `properties`. */
const QDRANT_FIELDS: ServiceProperty[] = [
	{ name: 'url', type: 'string', title: 'Server', required: true, path: 'url' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, path: 'apikey' },
];

/**
 * A Google connection's fields: its `credentialMode` selector, one branch per
 * way it signs in (a service account's key, a user's sign-in, an API key),
 * each mode's fields at `<mode>.<name>`.
 */
const GOOGLE_FIELDS: ServiceProperty[] = [
	{
		name: 'credentialMode',
		type: 'string',
		title: 'Sign in with',
		default: 'serviceAccount',
		path: 'credentialMode',
		enum: {
			serviceAccount: {
				title: 'Service account',
				properties: [
					{ name: 'projectId', type: 'string', path: 'serviceAccount.projectId' },
					{ name: 'serviceKey', type: 'upload', secret: true, required: true, path: 'serviceAccount.serviceKey' },
					{ name: 'kind', type: 'constant', default: 'service_account', path: 'serviceAccount.kind' },
				],
			},
			user: { title: 'Google account', properties: [{ name: 'grant', type: 'oauth2', secret: true, required: true, path: 'user.grant' }] },
			apiKey: { title: 'API key', properties: [{ name: 'apikey', type: 'string', secret: true, required: true, path: 'apiKey.apikey' }] },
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

test('a create follows the chosen credential mode, writes the mode and defaults, and leaves constants out', () => {
	// Nothing chosen: the default mode (serviceAccount), the mode written as typed-or-default
	const service = buildCreateInput({ type: 'google', level: WORKSPACE, name: 'acme-workspace', properties: GOOGLE_FIELDS, config: { serviceAccount: { projectId: 'acme-prod', serviceKey: { client_email: 'svc@acme.io' } } } });
	assert.deepEqual(service.fields, { credentialMode: 'serviceAccount', 'serviceAccount.projectId': 'acme-prod' });
	// A secret that is not text is sealed as JSON
	assert.deepEqual(service.secretFields, { 'serviceAccount.serviceKey': '{"client_email":"svc@acme.io"}' });

	// The user mode: the other modes' values stay behind, and its OAuth grant is sealed under its path
	const user = buildCreateInput({ type: 'google', level: ME, name: 'mine', properties: GOOGLE_FIELDS, config: { credentialMode: 'user', serviceAccount: { projectId: 'acme-prod' }, apiKey: { apikey: 'AIza-left-behind' }, user: { grant: 'grant-token' } } });
	assert.deepEqual(user.fields, { credentialMode: 'user' });
	assert.deepEqual(user.secretFields, { 'user.grant': 'grant-token' });

	// The API key mode: its key alone
	const key = buildCreateInput({ type: 'google', level: ME, name: 'Gemini', properties: GOOGLE_FIELDS, config: { credentialMode: 'apiKey', apiKey: { apikey: 'AIza-0123' } } });
	assert.deepEqual([key.fields, key.secretFields], [{ credentialMode: 'apiKey' }, { 'apiKey.apikey': 'AIza-0123' }]);
});

// =============================================================================
// CREDENTIAL MODES
// =============================================================================

test("a type's credential modes: its credentialMode selector, each mode by its title", () => {
	assert.equal(modeSelectorOf(GOOGLE_FIELDS), GOOGLE_FIELDS[0]);
	// A type without modes, or none known
	assert.equal(modeSelectorOf(QDRANT_FIELDS), undefined);
	assert.equal(modeSelectorOf(null), undefined);
	// A selector of another name is no credential-mode selector
	assert.equal(modeSelectorOf([{ ...GOOGLE_FIELDS[0], name: 'authType', path: 'authType' }]), undefined);

	assert.equal(modeTitle(GOOGLE_FIELDS, 'serviceAccount'), 'Service account');
	assert.equal(modeTitle(GOOGLE_FIELDS, 'apiKey'), 'API key');
	// A mode the type does not have, no mode, or a type without modes: none
	assert.equal(modeTitle(GOOGLE_FIELDS, 'retired'), null);
	assert.equal(modeTitle(GOOGLE_FIELDS, undefined), null);
	assert.equal(modeTitle(QDRANT_FIELDS, 'apiKey'), null);
});

test('a node that takes some modes offers only those, starting on the default when it is one, else the first', () => {
	const modesOf = (fields: ServiceProperty[] | null): string[] => Object.keys((fields?.[0]?.enum ?? {}) as object);
	// One mode: that one alone, preselected
	const gemini = withModes(GOOGLE_FIELDS, ['apiKey']);
	assert.deepEqual([modesOf(gemini), gemini?.[0]?.default], [['apiKey'], 'apiKey']);
	// Two: in the type's order, the type's default kept when it is among them
	const workspace = withModes(GOOGLE_FIELDS, ['user', 'serviceAccount']);
	assert.deepEqual([modesOf(workspace), workspace?.[0]?.default], [['serviceAccount', 'user'], 'serviceAccount']);
	assert.equal(withModes(GOOGLE_FIELDS, ['user', 'apiKey'])?.[0]?.default, 'user');
	// The type's own fields are never changed
	assert.deepEqual(modesOf(GOOGLE_FIELDS), ['serviceAccount', 'user', 'apiKey']);

	// Every mode, a type without modes, or a list naming none of the type's modes: the fields as they are
	assert.equal(withModes(GOOGLE_FIELDS, undefined), GOOGLE_FIELDS);
	assert.equal(withModes(GOOGLE_FIELDS, []), GOOGLE_FIELDS);
	assert.deepEqual(withModes(QDRANT_FIELDS, ['apiKey']), QDRANT_FIELDS);
	assert.deepEqual(withModes(GOOGLE_FIELDS, ['retired']), GOOGLE_FIELDS);
	assert.equal(withModes(null, ['apiKey']), null);
});

// =============================================================================
// THE NAME RULE


test("the name rule is the keyring's: 1 to 64 letters, digits, spaces, -, _ or ., judged as stored", () => {
	// Accepted: the rule's whole alphabet, spaces and dots included, exactly 64 characters, and spaces the keyring removes
	assert.equal(credentialNameProblem('Prod_vectors-2'), null);
	assert.equal(credentialNameProblem('Sales DB'), null);
	assert.equal(credentialNameProblem('prod.vectors v2'), null);
	assert.equal(credentialNameProblem('a'.repeat(64)), null);
	assert.equal(credentialNameProblem('  prod-vectors '), null);
	// A run of spaces is one as stored, so it counts once towards the length
	assert.equal(credentialNameProblem(`${'a'.repeat(32)}   ${'b'.repeat(31)}`), null);

	// Refused, each with the words the form shows under the field
	assert.equal(credentialNameProblem(''), 'is required');
	assert.equal(credentialNameProblem('   '), 'is required');
	assert.equal(credentialNameProblem('a'.repeat(65)), 'must be at most 64 characters');
	assert.equal(credentialNameProblem('prod/vectors'), 'may use only letters, digits, spaces, -, _ and .');
	assert.equal(credentialNameProblem('vectorés'), 'may use only letters, digits, spaces, -, _ and .');
	assert.equal(credentialNameProblem('SharePoint (app)'), 'may use only letters, digits, spaces, -, _ and .');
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

test("a node's connection is named by the type's standard name; for one mode of a type with modes, with that mode's title", () => {
	const google = { standardName: 'Google', fields: GOOGLE_FIELDS };
	// One mode: the standard name and the mode's title, so it never takes the name of another mode's connection
	assert.equal(connectionNameFor(google, ['apiKey']), 'Google API key');
	// The fixture's default mode is the service account: the type's default mode keeps the bare name, so one
	// connection of it serves a node that takes it alone and the nodes that take every mode
	assert.equal(connectionNameFor(google, ['serviceAccount']), 'Google');
	assert.equal(connectionNameFor(google, ['user']), 'Google Google account');
	// Every mode, several, or a mode the type does not have: the standard name
	assert.equal(connectionNameFor(google), 'Google');
	assert.equal(connectionNameFor(google, ['user', 'apiKey']), 'Google');
	assert.equal(connectionNameFor(google, ['retired']), 'Google');
	// A type without modes, whatever the node lists; no standard name: none
	assert.equal(connectionNameFor({ standardName: 'Qdrant', fields: QDRANT_FIELDS }, ['apiKey']), 'Qdrant');
	assert.equal(connectionNameFor({ standardName: null, fields: GOOGLE_FIELDS }, ['apiKey']), null);

	// Made a name as the server makes the standard name: a character a name may not hold is a space, spaces collapsed
	const titled = (title: string) => ({ standardName: 'SharePoint app', fields: [{ ...GOOGLE_FIELDS[0], enum: { cert: { title, properties: [] } } }] });
	assert.equal(connectionNameFor(titled('Certificate (PEM)'), ['cert']), 'SharePoint app Certificate PEM');
	// Too long for a name: none, rather than a name the keyring refuses
	assert.equal(connectionNameFor(titled('x'.repeat(60)), ['cert']), null);
});
