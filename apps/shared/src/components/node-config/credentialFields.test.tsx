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
 * fields occupy, keeping them out of the node's properties and parameters,
 * out of validation, and out of the rendered node form; and a value left
 * under one of them, which a save passes over and conversion still sees. Run
 * via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import { unknownConfigKeyNodes } from '../../tools/pipelines/convertOnOpen';
import { credentialFieldPaths, credentialFieldSchema, credentialsDeclOf, withoutCredentialFields } from './credentialFields';
import type { ICredentialsDecl } from './credentialFields';
import { flattenLeaves } from './model';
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
// A VALUE LEFT UNDER A CREDENTIAL'S FIELD
// =============================================================================

test("a value left under a credential's field does not keep the node's own fields from saving", () => {
	const schema = { properties: NODE_PROPERTIES, credentials: QDRANT };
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

test("a value left under a credential's field still starts the conversion", () => {
	const schema = { properties: NODE_PROPERTIES, credentials: QDRANT };
	const nodes = [
		{ id: 'stale_1', provider: 'store_qdrant', config: { collection: 'renamed', url: 'http://qdrant:6333' } },
		{ id: 'clean_1', provider: 'store_qdrant', config: { collection: 'renamed' } },
	];
	assert.deepEqual(unknownConfigKeyNodes(nodes, { store_qdrant: schema }), ['stale_1']);
});

// =============================================================================
// THE NODE FORM
// =============================================================================

test("the node form renders none of the connection's fields, and no picker in their place", () => {
	const schema = { properties: [{ name: 'collection', type: 'string', title: 'Collection', path: 'collection' }, ...QDRANT_FIELDS], credentials: QDRANT };
	const markup = renderToStaticMarkup(<NodeConfigForm schema={schema} config={{}} onChange={() => undefined} onSubmit={() => undefined} nodeId="qdrant_1" />);
	// The node's own field is there; the server and key belong to the connection
	assert.match(markup, /id="rr-cfg-qdrant_1-collection"/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-url/);
	assert.doesNotMatch(markup, /rr-cfg-qdrant_1-apikey/);
	assert.doesNotMatch(markup, />Credential</);
});

test('a node without a credentials block renders every field as its own', () => {
	const markup = renderToStaticMarkup(<NodeConfigForm schema={{ properties: QDRANT_FIELDS }} config={{}} onChange={() => undefined} onSubmit={() => undefined} nodeId="qdrant_1" />);
	assert.match(markup, /id="rr-cfg-qdrant_1-apikey"/);
});
