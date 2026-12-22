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
 * node:test suite for the `connection` key: the name of the connection a node
 * runs on, stored at the root of its config. It is no schema property, so the
 * form draws no field for it, the validator never reports it as an unknown
 * key, and no edit, save or helper of the form drops it. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import { find, shallow } from '../../util/testShallow';
import { Banner } from '../banner/Banner';
import type { ICredentialsDecl } from './credentialFields';
import { withoutCredentialFields } from './credentialFields';
import type { IConfigTree, INodeSchema } from './model';
import { withoutRetiredKeys } from './model';
import NodeConfigForm from './NodeConfigForm';
import type { INodeConfigFormHandle, INodeConfigFormProps } from './NodeConfigForm';
import { validateConfig, withoutStaleCredentialValues } from './validate';
import TextWidget from './widgets/TextWidget';

// =============================================================================
// FIXTURES
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/** The form's render function: a forwardRef component is drawn by calling it with its ref. */
const renderForm = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: React.Ref<INodeConfigFormHandle>) => React.ReactElement }).render;

/** A MySQL connection's fields: a host and a login. */
const MYSQL: ICredentialsDecl = {
	type: 'mysql',
	properties: [
		{ name: 'host', type: 'string', title: 'Host', path: 'host' },
		{ name: 'password', type: 'string', title: 'Password', secret: true, path: 'password' },
	],
};

/**
 * A connection type with a field of its own called `connection` (a
 * connection string). A value stored under one of a connection's fields is a
 * leftover the save check drops, so this is where the node's name is most at
 * risk.
 */
const WITH_STRING: ICredentialsDecl = { ...MYSQL, properties: [...MYSQL.properties, { name: 'connection', type: 'string', title: 'Connection string', path: 'connection' }] };

/** The node's own settings: a database and a timeout. */
const NODE: ServiceProperty[] = [
	{ name: 'database', type: 'string', title: 'Database', required: true, path: 'database' },
	{ name: 'timeout', type: 'integer', title: 'Timeout', default: 30, path: 'timeout' },
];

/** The node's schema, with its credentials block. */
const SCHEMA: INodeSchema = { properties: NODE, credentials: MYSQL };

/** A config that names its connection. */
const NAMED: IConfigTree = { connection: 'Sales DB', database: 'sales' };

// =============================================================================
// THE VALIDATOR
// =============================================================================

test('the connection name is not an unknown key', () => {
	assert.deepEqual(
		validateConfig(SCHEMA, NAMED).map((problem) => `${problem.path}: ${problem.message}`),
		[]
	);
});

test('the connection name is not read as a block where a choice of the same name declares one', () => {
	// A root selector with a choice called `connection` that holds no settings: the
	// server's resolver loads it and skips the root key before it looks for blocks
	const auth: ServiceProperty[] = [
		...NODE,
		{
			name: 'auth',
			type: 'string',
			title: 'Authentication',
			default: 'none',
			path: 'auth',
			enum: { none: { title: 'None', properties: [] }, connection: { title: 'A connection', properties: [] } },
		} as ServiceProperty,
	];
	assert.deepEqual(
		validateConfig({ properties: auth, credentials: MYSQL }, { ...NAMED, auth: 'connection' }).map((problem) => `${problem.path}: ${problem.message}`),
		[]
	);
});

test('the three helpers keep the connection name', () => {
	// A retired root key goes; the name stays
	assert.deepEqual(withoutRetiredKeys({ ...NAMED, secureParameters: { secure: [] } }), NAMED);

	// The connection's own `connection` field leaves the node's schema; the node's name does not leave its config
	const withString: INodeSchema = { properties: [...NODE, { name: 'connection', type: 'string', path: 'connection' }], credentials: WITH_STRING };
	assert.deepEqual(
		withoutCredentialFields(withString).properties.map((property) => property.path),
		['database', 'timeout']
	);
	assert.deepEqual(validateConfig(withString, NAMED), []);

	// What a save asks the server to check: the leftover connection field goes, the name stays
	assert.deepEqual(withoutStaleCredentialValues(withString, { ...NAMED, host: 'db.acme.io' }), NAMED);
	assert.deepEqual(withoutStaleCredentialValues(SCHEMA, { ...NAMED, host: 'db.acme.io' }), NAMED);
});

// =============================================================================
// THE FORM
// =============================================================================

test('the form draws no field and no notice for the connection name', () => {
	const markup = renderToStaticMarkup(<NodeConfigForm schema={SCHEMA} config={NAMED} onChange={() => undefined} onSubmit={() => undefined} nodeId="mysql_1" />);
	assert.match(markup, /id="rr-cfg-mysql_1-database"/);
	assert.doesNotMatch(markup, /rr-cfg-mysql_1-connection/);
	assert.doesNotMatch(markup, /Sales DB/);
	assert.doesNotMatch(markup, /unknown config key/);
});

test('the connection name survives every edit of the other fields, and the save hands it back', () => {
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const changes: IConfigTree[] = [];
	const submitted: IConfigTree[] = [];
	let config: IConfigTree = NAMED;
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), {
		schema: SCHEMA,
		config,
		nodeId: 'n1',
		onChange: (next) => {
			changes.push(next);
			config = next;
		},
		onSubmit: (values) => submitted.push(values),
	} as INodeConfigFormProps);
	const draw = (): React.ReactElement => form.render({ config });
	const widget = (path: string): AnyProps => {
		const element = find(draw(), (candidate) => candidate.type === TextWidget && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`);
		assert.ok(element, `no widget at ${path}`);
		return element.props as AnyProps;
	};

	// No banner on open
	assert.equal(
		find(draw(), (candidate) => candidate.type === Banner),
		undefined
	);

	// A set, a second set, and a reset of the other fields
	widget('database').onChange('inventory');
	widget('timeout').onChange(60);
	widget('timeout').onChange(undefined);
	assert.deepEqual(
		changes.map((change) => change.connection),
		['Sales DB', 'Sales DB', 'Sales DB']
	);

	// The save passes and hands the name back
	draw();
	assert.ok(handle.current, 'no submit handle');
	assert.equal(handle.current.submit(), true);
	assert.deepEqual(submitted, [{ connection: 'Sales DB', database: 'inventory' }]);
});
