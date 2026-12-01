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
 * node:test suite for the credential picker's model: reading the block, the
 * line's state machine (satisfied / missing / scope upgrade), the one-
 * credential auto-pick, the dropdown's grouping order, keeping a credential's
 * fields out of the node's schema and its validation, the Add form's input
 * built from the credential's property definitions, the keyring's name rule,
 * and the origin a credential's fields name. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { ServiceProperty } from 'rocketride';

import { flattenLeaves } from '../model';
import { validateConfig } from '../validate';
import type { CredentialSummary, NodeCredentialState } from './api';
import { autoPickCandidate, buildCreateInput, credentialFieldPaths, credentialFieldSchema, credentialLineView, credentialNameProblem, credentialOriginOf, credentialTestOutcome, credentialsDeclOf, groupCredentials, scopeLabel, signInRequired, withoutCredentialFields } from './model';
import type { ICredentialsDecl } from './model';

// =============================================================================
// FIXTURES
// =============================================================================

/** A Qdrant credential's fields, resolved as the engine resolves `properties`. */
const QDRANT_FIELDS: ServiceProperty[] = [
	{ name: 'url', type: 'string', title: 'Server', required: true, path: 'url' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, path: 'apikey' },
];

/** A Google credential's fields: a selector between a service account and a user sign-in. */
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

/**
 * A node schema that still lists the credential's fields (spec §2 rule 2
 * forbids it; the form keeps them out regardless): `url` in a nameless
 * group, `apikey` hoisted into both branches of the node's own selector.
 */
const NODE_PROPERTIES: ServiceProperty[] = [
	{ name: 'type', type: 'constant', default: 'store_qdrant', path: 'type' },
	{ name: 'collection', type: 'string', required: true, path: 'collection' },
	{ title: 'Connection', properties: [{ name: 'url', type: 'string', required: true, path: 'url' }] } as unknown as ServiceProperty,
	{
		name: 'profile',
		type: 'string',
		default: 'cloud',
		path: 'profile',
		enum: {
			cloud: {
				title: 'Cloud',
				properties: [
					{ name: 'apikey', type: 'string', secret: true, required: true, path: 'apikey' },
					{ name: 'region', type: 'string', path: 'cloud.region' },
				],
			},
			local: { title: 'Local', properties: [{ name: 'apikey', type: 'string', secret: true, required: true, path: 'apikey' }] },
		},
	},
];

const QDRANT: ICredentialsDecl = { type: 'qdrant', properties: QDRANT_FIELDS };

/**
 * Builds a credential summary.
 *
 * @param id - The row id.
 * @param scope - Whose it is.
 * @param scopeName - The owner's name.
 * @param name - The credential's name.
 * @param status - Its status (active by default).
 * @returns The summary.
 */
function credential(id: string, scope: CredentialSummary['scope'], scopeName: string, name: string, status: CredentialSummary['status'] = 'active'): CredentialSummary {
	return { id, scope, scopeName, type: 'qdrant', name, origin: `https://${name}.example.com`, status };
}

/**
 * Builds a node's credential state.
 *
 * @param state - The state.
 * @param pickId - The picked credential, when there is one.
 * @param scopes - The node's scopes.
 * @returns The state.
 */
function nodeState(state: NodeCredentialState['state'], pickId?: string, scopes: string[] = []): NodeCredentialState {
	return { nodeId: 'qdrant_1', type: 'qdrant', ...(pickId ? { pickId } : {}), scopes, state };
}

const MINE = credential('c1', 'user', 'Rod', 'local-qdrant');
const TEAM = credential('c2', 'team', 'Platform', 'prod-vectors');
const ORG = credential('c3', 'org', 'acme', 'cold-vectors');
const DISABLED = credential('c4', 'team', 'Platform', 'old-vectors', 'disabled');

// =============================================================================
// THE BLOCK
// =============================================================================

test('credentialsDeclOf reads a well-formed block and refuses any other shape', () => {
	assert.deepEqual(credentialsDeclOf({ credentials: { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'], scopes: [{ field: 'collection' }] } }), { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] });
	assert.deepEqual(credentialsDeclOf({ credentials: { type: 'qdrant', properties: QDRANT_FIELDS } })?.properties, QDRANT_FIELDS);
	// No block, a list of blocks (two credentials is not a thing yet), no type, a stray entry
	assert.equal(credentialsDeclOf({ title: 'Qdrant' }), undefined);
	assert.equal(credentialsDeclOf({ credentials: [{ type: 'qdrant', properties: [] }] }), undefined);
	assert.equal(credentialsDeclOf({ credentials: { properties: [] } }), undefined);
	assert.equal(credentialsDeclOf({ credentials: { type: 'qdrant', properties: ['qdrant.url', 7] } }), undefined);
	assert.equal(credentialsDeclOf(undefined), undefined);
});

test('the Add form renders only fields the engine resolved', () => {
	assert.deepEqual(credentialFieldSchema(QDRANT), QDRANT_FIELDS);
	assert.equal(credentialFieldSchema({ type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] }), null);
	// A bare definition name still names its root path: the part after the last dot
	assert.deepEqual([...credentialFieldPaths({ type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] })], ['url', 'apikey']);
	// A resolved selector names every leaf under it
	assert.deepEqual([...credentialFieldPaths({ type: 'google', properties: GOOGLE_FIELDS })], ['authType', 'service.adminEmail', 'service.serviceKey', 'service.kind', 'user.userAuth']);
});

// =============================================================================
// SKIPPING THE CREDENTIAL'S FIELDS
// =============================================================================

test("a credential's fields are kept out of the node's properties and parameters", () => {
	const schema = { properties: NODE_PROPERTIES, params: [{ field: 'collection', type: 'string', title: null, description: null, default: null }, { field: 'url', type: 'string', title: null, description: null, default: null }], credentials: QDRANT };
	const own = withoutCredentialFields(schema);

	// The group that held only `url` goes; `apikey` leaves both branches; the node's own fields stay
	assert.deepEqual(
		flattenLeaves(own.properties).map((leaf) => leaf.path),
		['type', 'collection', 'profile', 'cloud.region']
	);
	const profile = own.properties.find((property) => property.name === 'profile') as ServiceProperty & { enum: Record<string, { properties: ServiceProperty[] }> };
	assert.deepEqual(profile.enum.local.properties, []);
	assert.deepEqual(own.params?.map((descriptor) => descriptor.field), ['collection']);

	// The input schema is untouched
	assert.equal(flattenLeaves(schema.properties).some((leaf) => leaf.path === 'apikey'), true);
});

test('bare definition names are skipped by their short name; no block strips nothing', () => {
	const own = withoutCredentialFields({ properties: NODE_PROPERTIES, credentials: { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] } });
	assert.deepEqual(
		flattenLeaves(own.properties).map((leaf) => leaf.path),
		['type', 'collection', 'profile', 'cloud.region']
	);
	const plain = { properties: NODE_PROPERTIES };
	assert.equal(withoutCredentialFields(plain), plain);
});

test("the validator leaves a credential's fields out, for the form and for a raw service alike", () => {
	// Without a block, the required `url` and `apikey` are the node's to fill
	const unaware = validateConfig({ properties: NODE_PROPERTIES }, { collection: 'tickets' }).map((problem) => problem.path);
	assert.deepEqual(unaware.sort(), ['apikey', 'url']);

	// With one, they are the credential's: nothing to report
	assert.deepEqual(validateConfig({ properties: NODE_PROPERTIES, credentials: QDRANT }, { collection: 'tickets' }), []);

	// A full service definition carrying the block as the engine would send it reads the same
	const service = { title: 'Qdrant', properties: NODE_PROPERTIES, credentials: { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'], scopes: [{ field: 'collection' }] } };
	assert.deepEqual(validateConfig(service, { collection: 'tickets' }), []);

	// A value still stored under a credential field is not the node's: an unknown key, as the server sees it
	const stale = validateConfig({ properties: NODE_PROPERTIES, credentials: QDRANT }, { collection: 'tickets', apikey: 'k' });
	assert.deepEqual(stale.map((problem) => [problem.path, problem.unknownKey]), [['apikey', true]]);
});

// =============================================================================
// THE LINE'S STATE MACHINE
// =============================================================================

test('satisfied shows the pick, and offers a choice only once a second credential exists', () => {
	assert.deepEqual(credentialLineView(nodeState('satisfied', 'c2'), [TEAM]), { kind: 'satisfied', credential: TEAM, canChoose: false });
	assert.deepEqual(credentialLineView(nodeState('satisfied', 'c2'), [MINE, TEAM]), { kind: 'satisfied', credential: TEAM, canChoose: true });
	// A disabled credential is no second choice
	assert.deepEqual(credentialLineView(nodeState('satisfied', 'c2'), [TEAM, DISABLED]), { kind: 'satisfied', credential: TEAM, canChoose: false });
	// A pick the list does not hold (another person's team, since left) is still satisfied
	assert.deepEqual(credentialLineView(nodeState('satisfied', 'gone'), [TEAM]), { kind: 'satisfied', credential: undefined, canChoose: false });
});

test('missing goes to Add with none, auto-picks with one, and asks with more', () => {
	assert.deepEqual(credentialLineView(nodeState('missing'), []), { kind: 'add' });
	assert.deepEqual(credentialLineView(nodeState('missing'), [DISABLED]), { kind: 'add' });
	assert.deepEqual(credentialLineView(nodeState('missing'), [ORG]), { kind: 'auto_pick', credential: ORG });
	assert.deepEqual(credentialLineView(nodeState('missing'), [MINE, ORG]), { kind: 'choose' });
});

test('scope upgrade names the scopes the node now asks for', () => {
	assert.deepEqual(credentialLineView(nodeState('scope_upgrade', 'c1', ['gmail_send']), [MINE]), { kind: 'scope_upgrade', credential: MINE, scopes: ['gmail_send'], canChoose: false });
	assert.deepEqual(credentialLineView(nodeState('scope_upgrade', 'c1', ['tickets', 'faq']), [MINE, TEAM]), { kind: 'scope_upgrade', credential: MINE, scopes: ['tickets', 'faq'], canChoose: true });
});

test('auto-pick: only when nothing is picked and exactly one usable credential exists', () => {
	assert.equal(autoPickCandidate(nodeState('missing'), [TEAM]), TEAM);
	// A disabled one does not count either way
	assert.equal(autoPickCandidate(nodeState('missing'), [TEAM, DISABLED]), TEAM);
	assert.equal(autoPickCandidate(nodeState('missing'), [DISABLED]), undefined);
	assert.equal(autoPickCandidate(nodeState('missing'), [MINE, TEAM]), undefined);
	assert.equal(autoPickCandidate(nodeState('missing'), []), undefined);
	// A pick already made is never replaced, even by the only credential
	assert.equal(autoPickCandidate(nodeState('satisfied', 'c9'), [TEAM]), undefined);
	assert.equal(autoPickCandidate(nodeState('scope_upgrade', 'c9'), [TEAM]), undefined);
});

// =============================================================================
// THE DROPDOWN
// =============================================================================

test('the dropdown groups Yours, then each team, then the org, whatever order the keyring used', () => {
	const second = credential('c5', 'user', 'Rod', 'scratch-qdrant');
	const data = credential('c6', 'team', 'Data', 'warehouse-vectors');
	const groups = groupCredentials([ORG, TEAM, MINE, data, second]);
	assert.deepEqual(
		groups.map((group) => group.label),
		['Yours', 'Team Platform', 'Team Data', 'Org acme']
	);
	// Within a group the keyring's order is kept
	assert.deepEqual(
		groups[0].items.map((item) => item.id),
		['c1', 'c5']
	);
	assert.deepEqual(groupCredentials([]), []);
});

test('owner headings read Yours, Team <name>, Org <name>', () => {
	assert.equal(scopeLabel(MINE), 'Yours');
	assert.equal(scopeLabel(TEAM), 'Team Platform');
	assert.equal(scopeLabel(ORG), 'Org acme');
	assert.equal(scopeLabel({ scope: 'team', scopeName: '' }), 'Team');
});

// =============================================================================
// THE ADD FORM'S INPUT
// =============================================================================

test('the Add form puts secret fields apart, keys every field by its path, and sends the server it names as the origin', () => {
	const input = buildCreateInput({ type: 'qdrant', scope: 'team', name: '  prod-vectors ', properties: QDRANT_FIELDS, config: { url: 'https://qdrant.acme.io:6333', apikey: 's3cret' } });
	assert.deepEqual(input, { type: 'qdrant', scope: 'team', name: 'prod-vectors', fields: { url: 'https://qdrant.acme.io:6333' }, secretFields: { apikey: 's3cret' }, origin: 'https://qdrant.acme.io:6333' });
	// An empty field is left out, not stored empty
	assert.deepEqual(buildCreateInput({ type: 'qdrant', scope: 'user', name: 'local', properties: QDRANT_FIELDS, config: { url: 'http://localhost:6333' } }).secretFields, {});
	// No field names a server: no origin at all, so the provider's fixed one applies
	assert.equal('origin' in buildCreateInput({ type: 'qdrant', scope: 'user', name: 'local', properties: QDRANT_FIELDS, config: { apikey: 's3cret' } }), false);
});

test('the Add form refuses a branch that holds a sign-in, which the dialog cannot finish', () => {
	// The default branch (service account) has no sign-in; the user branch is one
	assert.equal(signInRequired(GOOGLE_FIELDS, {}), false);
	assert.equal(signInRequired(GOOGLE_FIELDS, { authType: 'service' }), false);
	assert.equal(signInRequired(GOOGLE_FIELDS, { authType: 'user' }), true);
	assert.equal(signInRequired(QDRANT_FIELDS, {}), false);
});

test('the Add form follows the chosen branch, writes defaults, and leaves constants out', () => {
	// Nothing chosen: the default branch (service), its selector value written as typed-or-default
	const service = buildCreateInput({ type: 'google', scope: 'org', name: 'acme-workspace', properties: GOOGLE_FIELDS, config: { service: { adminEmail: 'admin@acme.io', serviceKey: { client_email: 'svc@acme.io' } } } });
	assert.deepEqual(service.fields, { authType: 'service', 'service.adminEmail': 'admin@acme.io' });
	// A secret that is not text is sealed as JSON
	assert.deepEqual(service.secretFields, { 'service.serviceKey': '{"client_email":"svc@acme.io"}' });

	// The user branch: the other branch's values stay behind, and an OAuth grant is sealed
	const user = buildCreateInput({ type: 'google', scope: 'user', name: 'mine', properties: GOOGLE_FIELDS, config: { authType: 'user', service: { adminEmail: 'admin@acme.io' }, user: { userAuth: 'grant-token' } } });
	assert.deepEqual(user.fields, { authType: 'user' });
	assert.deepEqual(user.secretFields, { 'user.userAuth': 'grant-token' });
});

// =============================================================================
// THE NAME RULE AND THE ORIGIN
// =============================================================================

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

test('the origin is the first of url, host, server that holds text, by the last segment of its path', () => {
	// Each name on its own, trimmed; a nested path counts by its own name
	assert.equal(credentialOriginOf({ url: ' https://qdrant.acme.io:6333 ' }), 'https://qdrant.acme.io:6333');
	assert.equal(credentialOriginOf({ 'cloud.host': 'https://xyz.qdrant.io' }), 'https://xyz.qdrant.io');
	assert.equal(credentialOriginOf({ server: 'https://llm.acme.io/v1' }), 'https://llm.acme.io/v1');

	// url before host before server, whatever order the fields arrived in
	assert.equal(credentialOriginOf({ server: 'https://c.example', host: 'https://b.example', url: 'https://a.example' }), 'https://a.example');
	assert.equal(credentialOriginOf({ server: 'https://c.example', host: 'https://b.example' }), 'https://b.example');

	// An empty one is passed over for the next; none, a non-text value, or a name that only ends alike names nothing
	assert.equal(credentialOriginOf({ url: '  ', host: 'https://b.example' }), 'https://b.example');
	assert.equal(credentialOriginOf({}), undefined);
	assert.equal(credentialOriginOf({ port: 6333, url: 6333 }), undefined);
	assert.equal(credentialOriginOf({ baseurl: 'https://a.example', hostname: 'https://b.example' }), undefined);
});

test('a host and a port typed apart make one origin the proxy can use', () => {
	// A bare host gets https:// and its sibling port
	assert.equal(credentialOriginOf({ host: 'vectors.example', port: 6333 }), 'https://vectors.example:6333');
	assert.equal(credentialOriginOf({ 'cloud.host': 'xyz.qdrant.io', 'cloud.port': '6334' }), 'https://xyz.qdrant.io:6334');
	assert.equal(credentialOriginOf({ host: '[::1]', port: 6333 }), 'https://[::1]:6333');

	// A port already in the text, a path, or a port field elsewhere is left alone
	assert.equal(credentialOriginOf({ host: 'vectors.example:7000', port: 6333 }), 'https://vectors.example:7000');
	assert.equal(credentialOriginOf({ url: 'https://llm.acme.io/v1', port: 443 }), 'https://llm.acme.io/v1');
	assert.equal(credentialOriginOf({ 'cloud.host': 'xyz.qdrant.io', port: 6333 }), 'https://xyz.qdrant.io');

	// A port that is not a port number is ignored; a scheme typed by the person is kept
	assert.equal(credentialOriginOf({ host: 'vectors.example', port: 'abc' }), 'https://vectors.example');
	assert.equal(credentialOriginOf({ host: 'http://127.0.0.1', port: 6333 }), 'http://127.0.0.1:6333');
});

// =============================================================================
// THE TEST'S OUTCOME
// =============================================================================

test("a test's outcome: passed, failed, or unavailable when the type has no test (never a failure)", () => {
	assert.equal(credentialTestOutcome({ ok: true, available: true }), 'passed');
	assert.equal(credentialTestOutcome({ ok: false, available: true, message: 'Unauthorized' }), 'failed');
	assert.equal(credentialTestOutcome({ ok: false, available: false, message: 'Testing is not available for qdrant yet' }), 'unavailable');
	// A server that predates `available` is taken at its ok
	assert.equal(credentialTestOutcome({ ok: true }), 'passed');
	assert.equal(credentialTestOutcome({ ok: false }), 'failed');
});
