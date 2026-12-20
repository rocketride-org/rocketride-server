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
 * node:test suite for a node's `credentials` block: reading it, the paths its
 * fields occupy, and that the node form draws none of them; a setting of the
 * node's own with the name of one of them, which is drawn, validated and saved
 * like any other; and a value left under a field the node does not declare,
 * which a save passes over. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import { credentialFieldPaths, credentialFieldSchema, credentialsDeclOf, withoutCredentialFields } from './credentialFields';
import type { ICredentialsDecl } from './credentialFields';
import { hasConfigurableSchema } from './model';
import type { IConfigTree, INodeSchema } from './model';
import NodeConfigForm from './NodeConfigForm';
import { isStaleCredentialValue, validateConfig, withoutStaleCredentialValues } from './validate';


// =============================================================================
// FIXTURES
// =============================================================================

/** A Qdrant credential's fields, resolved as the engine resolves `properties`. */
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

/**
 * A node that signs in with its own settings or with a connection, and names
 * its settings as the connection's fields are named (as Redis, ClickHouse and
 * FalkorDB do): `url` in a nameless group, `apikey` in both branches of a
 * selector and beside it.
 */
const NODE_PROPERTIES: ServiceProperty[] = [
	{ name: 'type', type: 'constant', default: 'store_qdrant', path: 'type' },
	{ name: 'collection', type: 'string', required: true, path: 'collection' },
	{ title: 'Connection', properties: [{ name: 'url', type: 'string', title: 'Address', required: true, path: 'url' }] } as unknown as ServiceProperty,
	{
		name: 'profile',
		type: 'string',
		default: 'cloud',
		path: 'profile',
		enum: {
			cloud: {
				title: 'Cloud',
				properties: [
					{ name: 'apikey', type: 'string', title: 'Cloud key', secret: true, required: true, path: 'cloud.apikey' },
					{ name: 'region', type: 'string', path: 'cloud.region' },
				],
			},
			local: { title: 'Local', properties: [{ name: 'apikey', type: 'string', secret: true, path: 'local.apikey' }] },
		},
	},
	{ name: 'apikey', type: 'string', title: 'Key', secret: true, path: 'apikey' },
];

/** A node that declares none of its connection's fields, as most do. */
const COLLECTION_ONLY: ServiceProperty[] = [{ name: 'collection', type: 'string', title: 'Collection', required: true, path: 'collection' }];

const QDRANT: ICredentialsDecl = { type: 'qdrant', properties: QDRANT_FIELDS };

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

test('only fields the engine resolved can be rendered; every field names its path', () => {
	assert.deepEqual(credentialFieldSchema(QDRANT), QDRANT_FIELDS);
	assert.equal(credentialFieldSchema({ type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] }), null);
	// A bare definition name still names its root path: the part after the last dot
	assert.deepEqual([...credentialFieldPaths({ type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] })], ['url', 'apikey']);
	// A resolved selector names every leaf under it
	assert.deepEqual([...credentialFieldPaths({ type: 'google', properties: GOOGLE_FIELDS })], ['authType', 'service.adminEmail', 'service.serviceKey', 'service.kind', 'user.userAuth']);
});

// =============================================================================
// A NODE'S OWN SETTING WITH A CONNECTION FIELD'S NAME
// =============================================================================

test('the frozen withoutCredentialFields leaves every setting a node declares in its schema', () => {
	// An app built against an earlier shell still calls it before it decides whether the node has a form
	for (const credentials of [QDRANT, { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] }, undefined]) {
		const schema = { properties: NODE_PROPERTIES, params: [{ field: 'url', type: 'string', title: null, description: null, default: null }], credentials };
		assert.equal(withoutCredentialFields(schema), schema);
	}
});

test("the validator holds a node's own setting to its rules, whatever its connection's fields are called", () => {
	// The fields of the block resolved, and as the bare names an engine may send
	for (const credentials of [QDRANT, { type: 'qdrant', properties: ['qdrant.url', 'qdrant.apikey'] }]) {
		const service = { title: 'Qdrant', properties: NODE_PROPERTIES, credentials };

		// The required ones are missing, as without a block
		const missing = validateConfig(service, { collection: 'tickets' });
		assert.deepEqual(missing.map((problem) => [problem.path, problem.unknownKey]), [['url', undefined], ['cloud.apikey', undefined]]);
		assert.deepEqual(validateConfig({ properties: NODE_PROPERTIES }, { collection: 'tickets' }), missing);

		// Filled in, they are settings of the node, not unknown keys, and the server is asked about them
		const filled = { collection: 'tickets', url: 'http://qdrant:6333', apikey: 'k', cloud: { apikey: 'c' } };
		assert.deepEqual(validateConfig(service, filled), []);
		assert.equal(withoutStaleCredentialValues(service, filled), filled);

		// A wrong value in one is a mistake like any other: it blocks, and it reaches the server
		const wrong = { ...filled, url: 7 };
		const problems = validateConfig(service, wrong);
		assert.deepEqual(problems.map((problem) => problem.path), ['url']);
		assert.equal(isStaleCredentialValue(service, problems[0]), false);
		assert.equal(withoutStaleCredentialValues(service, wrong), wrong);
	}
});

// =============================================================================
// A VALUE LEFT UNDER A CREDENTIAL'S FIELD
// =============================================================================

test("a value left under a credential's field does not keep the node's own fields from saving", () => {
	const schema = { properties: COLLECTION_ONLY, credentials: QDRANT };
	const config = { collection: 'renamed', url: 'http://qdrant:6333' };

	// The form's submit gate: the only problem is the leftover, which it passes over
	const problems = validateConfig(schema, config);
	assert.deepEqual(problems.map((problem) => [problem.path, problem.unknownKey]), [['url', true]]);
	assert.deepEqual(problems.filter((problem) => !isStaleCredentialValue(schema, problem)), []);

	// The server is asked about the config without it, which resolves; the node keeps it
	const checked = withoutStaleCredentialValues(schema, config);
	assert.deepEqual(checked, { collection: 'renamed' });
	assert.deepEqual(validateConfig(schema, checked), []);
	assert.deepEqual(config, { collection: 'renamed', url: 'http://qdrant:6333' });

	// A real mistake beside it still blocks, and still reaches the server
	const mistake = { collection: 'renamed', url: 'http://qdrant:6333', bogus: 1 };
	const blocking = validateConfig(schema, mistake).filter((problem) => !isStaleCredentialValue(schema, problem));
	assert.deepEqual(blocking.map((problem) => problem.path), ['bogus']);
	assert.deepEqual(withoutStaleCredentialValues(schema, mistake), { collection: 'renamed', bogus: 1 });

	// Without a credentials block the same key is just unknown: it blocks, and the server sees it
	const plain = { properties: [{ name: 'collection', type: 'string', path: 'collection' }] as ServiceProperty[] };
	const unknown = validateConfig(plain, { collection: 'renamed', url: 'x' });
	assert.deepEqual(unknown.map((problem) => problem.path), ['url']);
	assert.equal(isStaleCredentialValue(plain, unknown[0]), false);
	assert.deepEqual(withoutStaleCredentialValues(plain, { collection: 'renamed', url: 'x' }), { collection: 'renamed', url: 'x' });

	// A config with nothing left over is returned as is
	const untouched = { collection: 'renamed' };
	assert.equal(withoutStaleCredentialValues(schema, untouched), untouched);
});

// =============================================================================
// THE NODE FORM
// =============================================================================

/**
 * The node form's markup for a schema.
 *
 * @param schema - The node's schema.
 * @param config - Its stored config.
 * @returns The markup.
 */
function formMarkup(schema: INodeSchema, config: IConfigTree = {}): string {
	return renderToStaticMarkup(<NodeConfigForm schema={schema} config={config} onChange={() => undefined} onSubmit={() => undefined} nodeId="qdrant_1" />);
}

test("the node form renders none of the connection's fields, and no picker in their place", () => {
	const markup = formMarkup({ properties: COLLECTION_ONLY, credentials: QDRANT });
	// The node's own field is there; the server and key belong to the connection
	assert.match(markup, /id="rr-cfg-qdrant_1-collection"/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-url/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-apikey/);
	assert.doesNotMatch(markup, />Credential</);
});

test("the node form renders a node's own settings that share a name with its connection's fields", () => {
	const markup = formMarkup({ properties: NODE_PROPERTIES, credentials: QDRANT }, { url: 'http://qdrant:6333' });
	// In a group, in the chosen branch and at the root, with the node's own titles, not the connection's
	assert.match(markup, /id="rr-cfg-qdrant_1-url"[^>]*value="http:\/\/qdrant:6333"/);
	assert.match(markup, /id="rr-cfg-qdrant_1-cloud-apikey"/);
	assert.match(markup, /id="rr-cfg-qdrant_1-apikey"/);
	assert.match(markup, />Address</);
	assert.doesNotMatch(markup, />Server</);

	// A node whose only setting is one of them (Oura's token) has a form to open
	const only: INodeSchema = { properties: [NODE_PROPERTIES[4]], credentials: QDRANT };
	assert.equal(hasConfigurableSchema(only), true);
	assert.match(formMarkup(only), /id="rr-cfg-qdrant_1-apikey"/);
});

test('a node without a credentials block renders every field as its own', () => {
	const markup = renderToStaticMarkup(<NodeConfigForm schema={{ properties: QDRANT_FIELDS }} config={{}} onChange={() => undefined} onSubmit={() => undefined} nodeId="qdrant_1" />);
	assert.match(markup, /id="rr-cfg-qdrant_1-apikey"/);
});
