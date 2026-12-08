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
 * node:test suite for the node-config form's "saved securely" state: only the
 * host's `heldSecrets` marks a secret as held, so a pipeline node whose config
 * still carries a retired `secureParameters` block shows nothing masked and
 * saves without it (with a notice naming the settings the block listed that
 * have no plain value, until a save passes), while the Agent Connections form (which hands its
 * connection's secret paths) still masks a held secret, keeps it through a
 * Replace until a new value is typed, and drops a removed one from its held
 * list so the field reads as empty. Run via
 * `./builder shell:test`.
 *
 * The runner has no DOM, so the form is drawn by the shallow render
 * (util/testShallow) as the container would hold it: the config lives here and
 * every `onChange` draws the form again with it.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import type { ServiceProperty } from 'rocketride';

import { find, shallow } from '../../util/testShallow';
import { Banner } from '../banner/Banner';
import type { IConfigTree } from './model';
import NodeConfigForm from './NodeConfigForm';
import type { INodeConfigFormHandle, INodeConfigFormProps } from './NodeConfigForm';
import type { IConfigProblem } from './validate';
import OAuthWidget from './widgets/OAuthWidget';
import TextWidget from './widgets/TextWidget';
import UploadWidget from './widgets/UploadWidget';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the form wired). */
type AnyProps = Record<string, any>;

/** The form's render function: a forwardRef component is drawn by calling it with its ref. */
const renderForm = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: React.Ref<INodeConfigFormHandle>) => React.ReactElement }).render;

/**
 * The form held as its container holds it: the config kept here, every edit
 * drawn again, and what a submit or a failed submit hands back recorded.
 *
 * @param schema - The schema's properties.
 * @param initial - The config the container opens with.
 * @param heldSecrets - The host's held list, when it passes one.
 * @returns The handles the tests drive.
 */
function holdForm(schema: ServiceProperty[], initial: IConfigTree, heldSecrets?: readonly string[]) {
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const changes: IConfigTree[] = [];
	const submitted: IConfigTree[] = [];
	const failures: IConfigProblem[][] = [];
	const heldChanges: Array<readonly string[]> = [];
	let config = initial;
	const props: INodeConfigFormProps = {
		schema: { properties: schema },
		config,
		nodeId: 'n1',
		heldSecrets,
		onChange: (next) => {
			changes.push(next);
			config = next;
		},
		onSubmit: (values) => submitted.push(values),
		onError: (problems) => failures.push(problems),
		onHeldSecretsChange: (held) => heldChanges.push(held),
	};
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), props);

	/** Draws the form with the container's config now. */
	const draw = (): React.ReactElement => form.render({ config });

	/**
	 * A widget's props, by its element id.
	 *
	 * @param type - The widget component.
	 * @param path - The field's path.
	 * @returns Its props.
	 */
	const widget = (type: unknown, path: string): AnyProps => {
		const element = find(draw(), (candidate) => candidate.type === type && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`);
		assert.ok(element, `no widget at ${path}`);
		return element.props as AnyProps;
	};

	/** The OAuth widget's props (it takes no element id). */
	const oauth = (): AnyProps => {
		const element = find(draw(), (candidate) => candidate.type === OAuthWidget);
		assert.ok(element, 'no sign-in widget');
		return element.props as AnyProps;
	};

	/** Submits as the container's Save does. */
	const submit = (): boolean => {
		draw();
		assert.ok(handle.current, 'no submit handle');
		return handle.current.submit();
	};

	return { draw, widget, oauth, submit, changes, submitted, failures, heldChanges };
}

// =============================================================================
// A PIPELINE NODE: NOTHING IS HELD
// =============================================================================

/** A pipeline node's fields: a secret key, a plain host, a secret file and a sign-in. */
const NODE_FIELDS: ServiceProperty[] = [
	{ name: 'host', type: 'string', title: 'Host', path: 'host' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, path: 'apikey' },
	{ name: 'serviceKey', type: 'upload', title: 'Service key', secret: true, path: 'serviceKey' },
	{ name: 'userAuth', type: 'oauth2', title: 'Google', path: 'userAuth' },
];

test('a pipeline node whose config carries a secureParameters block shows nothing as saved securely, and saves without it', () => {
	// An old pipe: the retired block lists every secret, and nothing passes heldSecrets
	const stale = { host: 'db.acme.io', secureParameters: { secure: ['apikey', 'serviceKey', 'userAuth'], token: 'sealed' } };
	const form = holdForm(NODE_FIELDS, stale);

	// Nothing masked: the key, the file and the sign-in all read as empty
	assert.equal(form.widget(TextWidget, 'apikey').storedSecurely, false);
	assert.equal(form.widget(UploadWidget, 'serviceKey').storedSecurely, false);
	assert.equal(form.oauth().authenticated, false);
	assert.equal('secureParameters' in form.oauth().config, false);

	// Saved untouched: the submit hands back the config without the block
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted, [{ host: 'db.acme.io' }]);

	// An edit hands back the config without it too
	form.widget(TextWidget, 'host').onChange('db2.acme.io');
	assert.deepEqual(form.changes.at(-1), { host: 'db2.acme.io' });
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted.at(-1), { host: 'db2.acme.io' });
});

/**
 * The sealed-settings notice the form draws now, as its text, or undefined when it draws none.
 *
 * @param form - The held form.
 * @returns The notice's variant and text.
 */
function sealedNoticeOf(form: ReturnType<typeof holdForm>): { variant: unknown; text: string } | undefined {
	const element = find(form.draw(), (candidate) => candidate.type === Banner);
	if (!element) return undefined;
	const props = element.props as AnyProps;
	return { variant: props.variant, text: String(props.children) };
}

test('a sealed block whose listed setting has no plain value shows a notice naming it, until a save passes', () => {
	// The block lists the host (which has a plain value) and the key (which has none)
	const stale = { host: 'db.acme.io', secureParameters: { secure: ['host', 'apikey'], token: 'tok-9f3a' } };
	const form = holdForm(NODE_FIELDS, stale);

	// A warning, in the converter's words, naming only the key: no value, no token
	const notice = sealedNoticeOf(form);
	assert.ok(notice, 'no notice');
	assert.equal(notice.variant, 'warning');
	assert.match(notice.text, /had sealed settings from an earlier version; they are no longer read: enter them again in the node, or choose a connection that holds them/);
	assert.match(notice.text, /apikey/);
	assert.doesNotMatch(notice.text, /host/);
	assert.doesNotMatch(notice.text, /db\.acme\.io/);
	assert.doesNotMatch(notice.text, /tok-9f3a/);

	// An edit hands back the config without the block; the notice stays until saved
	form.widget(TextWidget, 'host').onChange('db2.acme.io');
	assert.ok(sealedNoticeOf(form), 'the notice left before the save');
	assert.equal(form.submit(), true);
	assert.equal(sealedNoticeOf(form), undefined);
});

test('a sealed block whose listed settings all have plain values, or no block at all, shows no notice', () => {
	// Every listed setting is set beside the block: nothing was lost
	const covered = holdForm(NODE_FIELDS, { host: 'db.acme.io', apikey: 'k-1', secureParameters: { secure: ['host', 'apikey'], token: 'tok-9f3a' } });
	assert.equal(sealedNoticeOf(covered), undefined);

	// No block
	const current = holdForm(NODE_FIELDS, { host: 'db.acme.io' });
	assert.equal(sealedNoticeOf(current), undefined);
});

// =============================================================================
// AN AGENT CONNECTION: ITS SECRETS ARE HELD
// =============================================================================

/** A connection's fields: a required server and key, and a secret file. */
const CONNECTION_FIELDS: ServiceProperty[] = [
	{ name: 'url', type: 'string', title: 'Server', required: true, path: 'url' },
	{ name: 'apikey', type: 'string', title: 'API key', secret: true, required: true, path: 'apikey' },
	{ name: 'serviceKey', type: 'upload', title: 'Service key', secret: true, required: true, path: 'serviceKey' },
];

test('the connection form masks a held secret; Replace keeps it held until typed, and a removed one leaves the held list', () => {
	// The connection holds its key and its file: neither is in the config
	const form = holdForm(CONNECTION_FIELDS, { url: 'https://qdrant.acme.io:6333' }, ['apikey', 'serviceKey']);

	// Masked, and their requirement met without a value: the untouched form saves
	assert.equal(form.widget(TextWidget, 'apikey').storedSecurely, true);
	assert.equal(form.widget(UploadWidget, 'serviceKey').storedSecurely, true);
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted.at(-1), { url: 'https://qdrant.acme.io:6333' });

	// Replace (the widget clears its value and opens for typing): still held, so a save with nothing typed keeps the key
	form.widget(TextWidget, 'apikey').onChange(undefined);
	assert.equal(form.widget(TextWidget, 'apikey').storedSecurely, true);
	assert.equal(form.submit(), true);
	// The new key typed: the save hands it back as text, which the connection's update sends as the replaced secret
	form.widget(TextWidget, 'apikey').onChange('new-key-0001');
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted.at(-1), { url: 'https://qdrant.acme.io:6333', apikey: 'new-key-0001' });

	// The held file removed: it leaves the held list and reads as empty (the widget offers Choose file); the key stays held
	form.widget(UploadWidget, 'serviceKey').onChange(undefined);
	assert.equal(form.widget(UploadWidget, 'serviceKey').storedSecurely, false);
	assert.equal(form.widget(TextWidget, 'apikey').storedSecurely, true);
	// A new file picked is handed back as the value to send
	form.widget(UploadWidget, 'serviceKey').onChange('{"type":"service_account"}');
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted.at(-1), { url: 'https://qdrant.acme.io:6333', apikey: 'new-key-0001', serviceKey: '{"type":"service_account"}' });
	// No secureParameters in anything the form handed back
	assert.equal([...form.changes, ...form.submitted].some((config) => 'secureParameters' in config), false);
});

test('removing a held upload secret reports the held list without it; Replace on a held key and an untouched form report nothing', () => {
	const form = holdForm(CONNECTION_FIELDS, { url: 'https://qdrant.acme.io:6333' }, ['apikey', 'serviceKey']);
	form.draw();
	assert.deepEqual(form.heldChanges, []);

	// Replace on the key clears its value but keeps it held: the held list did not change
	form.widget(TextWidget, 'apikey').onChange(undefined);
	assert.equal(form.heldChanges.length, 0);

	// The held file removed: the form reports the list without it
	form.widget(UploadWidget, 'serviceKey').onChange(undefined);
	assert.deepEqual(form.heldChanges, [['apikey']]);
});

test('a sign-in the connection holds shows as signed in, and Disconnect takes it off the held list', () => {
	const fields: ServiceProperty[] = [{ name: 'userAuth', type: 'oauth2', title: 'Google', path: 'userAuth' }];
	const form = holdForm(fields, {}, ['userAuth']);

	// Held by the connection, not in the config: signed in
	assert.equal(form.oauth().authenticated, true);

	// Disconnect: off the held list, so signed out
	form.oauth().onDisconnect();
	assert.equal(form.oauth().authenticated, false);
});
