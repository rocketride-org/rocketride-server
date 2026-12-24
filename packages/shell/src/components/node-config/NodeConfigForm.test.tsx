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
 * saves without it, drawing no notice about it, while the Agent Connections form (which hands its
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

import { find, findAll, shallow } from '../../util/testShallow';
import { Banner } from '../banner/Banner';
import { Disclosure } from '../disclosure/Disclosure';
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
 * @param options - `onError: false` holds the form as a container that passes
 *   no error callback, which is how the SQL app's connection editor holds it.
 * @returns The handles the tests drive.
 */
function holdForm(schema: ServiceProperty[], initial: IConfigTree, heldSecrets?: readonly string[], options?: { onError?: boolean }) {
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
		onHeldSecretsChange: (held) => heldChanges.push(held),
	};
	if (options?.onError !== false) props.onError = (problems) => failures.push(problems);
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

	/**
	 * Draws the form again with a config the container replaced wholesale,
	 * which is the only way to clear a value no field renders for.
	 *
	 * @param next - The config the container now holds.
	 * @returns The element drawn.
	 */
	const redraw = (next: IConfigTree): React.ReactElement => {
		config = next;
		return draw();
	};

	return { draw, redraw, widget, oauth, submit, changes, submitted, failures, heldChanges };
}

/**
 * The banner the form draws for problems no field can carry, as one string.
 *
 * @param element - The drawn form.
 * @returns Its text, or null when no banner is drawn.
 */
function bannerText(element: React.ReactElement): string | null {
	const banner = find(element, (candidate) => candidate.type === Banner);
	if (!banner) return null;
	const parts: string[] = [];
	const walk = (node: unknown): void => {
		if (node === null || node === undefined || typeof node === 'boolean') return;
		if (typeof node === 'string' || typeof node === 'number') {
			parts.push(String(node));
			return;
		}
		if (Array.isArray(node)) {
			node.forEach(walk);
			return;
		}
		const child = (node as { props?: { children?: unknown } }).props?.children;
		if (child !== undefined) walk(child);
	};
	walk((banner.props as AnyProps).children);
	return parts.join(' ');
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

	// Saved untouched: the submit hands back the config without the block
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted, [{ host: 'db.acme.io' }]);

	// An edit hands back the config without it too
	form.widget(TextWidget, 'host').onChange('db2.acme.io');
	assert.deepEqual(form.changes.at(-1), { host: 'db2.acme.io' });
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted.at(-1), { host: 'db2.acme.io' });
});

test('a config carrying a secureParameters block draws no notice about it, before or after a save', () => {
	// The block lists a setting with no plain value: nothing is said of it
	const stale = { host: 'db.acme.io', secureParameters: { secure: ['host', 'apikey'], token: 'tok-9f3a' } };
	const form = holdForm(NODE_FIELDS, stale);
	assert.equal(find(form.draw(), (candidate) => candidate.type === Banner), undefined);
	assert.equal(form.submit(), true);
	assert.equal(find(form.draw(), (candidate) => candidate.type === Banner), undefined);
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

test('a sign-in field is handed only its state: the provider, whether a grant is held, Disconnect and disabled', () => {
	const fields: ServiceProperty[] = [{ name: 'grant', type: 'oauth2', title: 'Microsoft', path: 'grant' }];
	const form = holdForm(fields, {}, ['grant']);

	// Nothing of the node: no config, no node id or name, no node type
	assert.deepEqual(Object.keys(form.oauth()).sort(), ['authenticated', 'disabled', 'onDisconnect', 'provider']);
	assert.equal(form.oauth().provider, 'microsoft');
});

// =============================================================================
// A PROBLEM NO FIELD CAN CARRY: THE FORM SAYS IT ITSELF
// =============================================================================

/** A node with one plain field, and nothing else to render. */
const ONE_FIELD: ServiceProperty[] = [{ name: 'host', type: 'string', title: 'Host', path: 'host' }];

test('an unknown stored key blocks the save and the form says so, with no error callback to say it for us', () => {
	// A container that passes no onError: the SQL app's connection editor. Before this the user
	// pressed Save and nothing happened at all
	const form = holdForm(ONE_FIELD, { host: 'db.acme.io', timeuot: 30 }, undefined, { onError: false });

	// Said on open, as a field with such a problem already says it
	const text = bannerText(form.draw());
	assert.ok(text, 'no banner for a problem with no field');
	assert.match(text, /timeuot/);
	assert.match(text, /unknown config key/);
	assert.match(text, /no such setting; remove it from the pipeline file/);

	// And the save is still refused, with nothing handed to onSubmit
	assert.equal(form.submit(), false);
	assert.deepEqual(form.submitted, []);
});

test('a problem at a path that has a field is shown at the field, and not in the banner as well', () => {
	// `url` is required and empty: the field carries it, so the banner must stay away
	const form = holdForm(CONNECTION_FIELDS, {}, ['apikey', 'serviceKey']);

	assert.equal(form.submit(), false);
	assert.equal(bannerText(form.draw()), null);
	assert.equal(form.widget(TextWidget, 'url').invalid, true);
});

test('a clean form saves and draws no banner', () => {
	const form = holdForm(ONE_FIELD, { host: 'db.acme.io' });

	assert.equal(bannerText(form.draw()), null);
	assert.equal(form.submit(), true);
	assert.deepEqual(form.submitted, [{ host: 'db.acme.io' }]);
});

test('the banner goes when the unknown key does, because the set behind it is built fresh each render', () => {
	const form = holdForm(ONE_FIELD, { host: 'db.acme.io', timeuot: 30 }, undefined, { onError: false });
	assert.ok(bannerText(form.draw()), 'no banner to begin with');

	// The container clears the key the form has no field for
	assert.equal(bannerText(form.redraw({ host: 'db.acme.io' })), null);
	assert.equal(form.submit(), true);
});

test('a field path from a form drawn before does not hide an unknown key in the next one', () => {
	// The failure a kept set would cause, rather than the one it would not: `timeout` has a field in
	// the first schema and none in the second, so a set carried between renders would hold the path
	// and the banner would be missing where it is needed
	const withField: ServiceProperty[] = [...ONE_FIELD, { name: 'timeout', type: 'number', title: 'Timeout', path: 'timeout' }];
	const first = holdForm(withField, { host: 'db.acme.io', timeout: 30 }, undefined, { onError: false });
	assert.equal(bannerText(first.draw()), null);

	const second = holdForm(ONE_FIELD, { host: 'db.acme.io', timeout: 30 }, undefined, { onError: false });
	const text = bannerText(second.draw());
	assert.ok(text, 'the banner is missing for a key the previous form had a field for');
	assert.match(text, /timeout/);
});

test('a setting the schema declares but the form does not draw gets the sentence that is true of it', () => {
	// A hidden leaf: render skips it, the validator does not, so its problem has nowhere to go. No
	// shipped node has one today; the wording must be right before one does, because such a setting
	// IS one the node offers
	const hidden: ServiceProperty[] = [...ONE_FIELD, { name: 'region', type: 'string', title: 'Region', path: 'region', hidden: true, required: true } as ServiceProperty];
	const form = holdForm(hidden, { host: 'db.acme.io' }, undefined, { onError: false });

	// Held back until a save is attempted, exactly as a field holds back "is required"
	assert.equal(bannerText(form.draw()), null);

	assert.equal(form.submit(), false);
	const text = bannerText(form.draw());
	assert.ok(text, 'no banner after the save was refused');
	assert.match(text, /region/);
	assert.match(text, /this form does not show that setting/);
});

test('a declared branch whose stored value is not a block is told to nest it, not to remove it', () => {
	// `gpt-4` IS a branch this node declares, so "this node has no such setting; remove it from the
	// pipeline file" was wrong twice: it names a setting the node offers, and it asks for the value to
	// be deleted rather than written as the block it belongs in. The cause is that `declaredPaths`
	// holds LEAVES, so no group or branch is ever in it; the problem's own `unknownKey` is what that
	// sentence belongs to
	const selector: ServiceProperty[] = [
		{
			name: 'model',
			type: 'string',
			default: 'gpt-5.2',
			path: 'model',
			enum: {
				'gpt-5.2': { properties: [{ name: 'temperature', type: 'number', path: 'gpt-5.2.temperature' }] },
				'gpt-4': { properties: [{ name: 'penalty', type: 'number', path: 'gpt-4.penalty' }] },
			},
		} as ServiceProperty,
	];
	const form = holdForm(selector, { model: 'gpt-5.2', 'gpt-4': 2 }, undefined, { onError: false });

	const text = bannerText(form.draw());
	assert.ok(text, 'no banner for a stored value that cannot be saved');
	assert.match(text, /gpt-4/);
	assert.match(text, /must be a group of settings/);
	assert.match(text, /write them nested under it/);
	assert.doesNotMatch(text, /no such setting/);
	assert.equal(form.submit(), false);

	// THE PAIR, so the unknown-key sentence is not lost with it: a key the
	// node declares nowhere still says that, and still says to remove it
	const unknown = holdForm(selector, { model: 'gpt-5.2', tempreature: 1 }, undefined, { onError: false });
	const said = bannerText(unknown.draw());
	assert.ok(said, 'no banner for an unknown key');
	assert.match(said, /tempreature/);
	assert.match(said, /no such setting; remove it from the pipeline file/);
});

test('a value under a selector branch that is not chosen is no problem at all, so there is no banner', () => {
	// Why the class is absent rather than hidden: validateConfig skips unreachable leaves in both of
	// its value steps, and walkStored skips every path the schema declares. If someone later makes
	// it walk unreachable leaves, this fails and the form needs a way to show them
	const selector: ServiceProperty[] = [
		{
			name: 'model',
			type: 'string',
			default: 'gpt-5.2',
			path: 'model',
			enum: {
				'gpt-5.2': { properties: [{ name: 'temperature', type: 'number', path: 'gpt-5.2.temperature' }] },
				'gpt-4': { properties: [{ name: 'penalty', type: 'number', path: 'gpt-4.penalty' }] },
			},
		} as ServiceProperty,
	];
	const form = holdForm(selector, { model: 'gpt-5.2', 'gpt-4': { penalty: 2 } }, undefined, { onError: false });

	assert.equal(bannerText(form.draw()), null);
	assert.equal(form.submit(), true);
});

// =============================================================================
// FIELDS ANOTHER FORM DRAWS
// =============================================================================

test('a field another form over the same config draws gets no field and no banner here, and still blocks a submit', () => {
	const schema: ServiceProperty[] = [
		{ name: 'host', path: 'host', type: 'string', required: true } as ServiceProperty,
		{ name: 'port', path: 'port', type: 'integer', minimum: 1 } as ServiceProperty,
	];
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const failures: IConfigProblem[][] = [];
	const submitted: IConfigTree[] = [];
	const props: INodeConfigFormProps = {
		schema: { properties: schema },
		config: { host: 'db.local', port: 0 },
		nodeId: 'n1',
		onChange: () => undefined,
		onSubmit: (values) => submitted.push(values),
		onError: (problems) => failures.push(problems),
		drawnElsewhere: new Set(['port']),
	};
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), props);
	const drawn = form.render({});
	assert.equal(find(drawn, (candidate) => (candidate.props as AnyProps).id === 'rr-cfg-n1-port'), undefined, 'no field for port');
	assert.ok(find(drawn, (candidate) => (candidate.props as AnyProps).id === 'rr-cfg-n1-host'), 'host is drawn');
	assert.equal(bannerText(drawn), null, 'the other form says what is wrong with port');
	assert.equal(handle.current?.submit(), false);
	assert.deepEqual([submitted.length, failures.map((problems) => problems.map((problem) => problem.path))], [0, [['port']]]);
});

// =============================================================================
// SETTINGS FEW PEOPLE CHANGE: "MORE OPTIONS"
// =============================================================================

/** A node's settings: a host everyone sets, and a timeout and a retry count few people change. */
const ADVANCED_FIELDS: ServiceProperty[] = [
	{ name: 'host', path: 'host', type: 'string', title: 'Host' } as ServiceProperty,
	{ name: 'timeout', path: 'timeout', type: 'integer', title: 'Timeout', default: 30, minimum: 1, advanced: true } as ServiceProperty,
	{ name: 'retries', path: 'retries', type: 'integer', title: 'Retries', default: 3, advanced: true } as ServiceProperty,
];

/**
 * The "More options" line's props, if the form draws one.
 *
 * @param drawn - The drawn form.
 * @returns Its props.
 */
function moreOf(drawn: React.ReactElement): AnyProps | undefined {
	return find(drawn, (candidate) => candidate.type === Disclosure)?.props as AnyProps | undefined;
}

/**
 * Where a setting's field is drawn: above the "More options" line, under it, or nowhere.
 *
 * @param drawn - The drawn form.
 * @param path - The setting's path.
 * @returns The place.
 */
function placeOf(drawn: React.ReactElement, path: string): 'top' | 'more' | 'none' {
	const id = `rr-cfg-n1-${path.replace(/[^A-Za-z0-9_-]/g, '-')}`;
	const has = (node: React.ReactNode): boolean => findAll(node, (candidate) => (candidate.props as AnyProps).id === id).length > 0;
	if (has(moreOf(drawn)?.children as React.ReactNode)) return 'more';
	return has(drawn) ? 'top' : 'none';
}

test('settings flagged advanced are drawn under one closed "More options"; the others stay above it, and a form with none draws no line', () => {
	const form = holdForm(ADVANCED_FIELDS, {});
	const drawn = form.draw();
	assert.deepEqual([moreOf(drawn)?.summary, moreOf(drawn)?.open], ['More options', false]);
	assert.deepEqual([placeOf(drawn, 'host'), placeOf(drawn, 'timeout'), placeOf(drawn, 'retries')], ['top', 'more', 'more']);

	// Clicked, it opens; a value typed under it is an edit like any other
	moreOf(drawn)?.onToggle(true);
	assert.equal(moreOf(form.draw())?.open, true);
	form.widget(TextWidget, 'timeout').onChange(60);
	assert.deepEqual(form.changes.at(-1), { timeout: 60 });
	assert.equal(form.submit(), true);

	// No flagged setting: no line
	assert.equal(moreOf(holdForm(NODE_FIELDS, {}).draw()), undefined);
});

test('"More options" starts open when a setting under it holds a value, and stays open while that value is cleared', () => {
	const form = holdForm(ADVANCED_FIELDS, { timeout: 60 });
	assert.equal(moreOf(form.draw())?.open, true);
	form.widget(TextWidget, 'timeout').onChange(undefined);
	assert.deepEqual(form.changes.at(-1), {});
	assert.equal(moreOf(form.draw())?.open, true);
});

test('"More options" stays closed over settings that hold only their declared defaults (a saved connection stores each field at its default)', () => {
	// A MySQL connection as saved: its port and retries at their defaults, nothing the person chose
	const form = holdForm(ADVANCED_FIELDS, { host: 'db.local', timeout: 30, retries: 3 });
	assert.equal(moreOf(form.draw())?.open, false);
	// A value other than the default is one the person set: shown
	assert.equal(moreOf(holdForm(ADVANCED_FIELDS, { host: 'db.local', timeout: 30, retries: 5 }).draw())?.open, true);
});

test('a flagged setting that is required with no default stays above "More options"', () => {
	const schema: ServiceProperty[] = [...ADVANCED_FIELDS, { name: 'region', path: 'region', type: 'string', title: 'Region', required: true, advanced: true } as ServiceProperty];
	const drawn = holdForm(schema, {}).draw();
	assert.deepEqual([placeOf(drawn, 'region'), placeOf(drawn, 'timeout'), moreOf(drawn)?.open], ['top', 'more', false]);
});

test('a refused submit opens a "More options" the person closed over a problem', () => {
	// The stored timeout is under its minimum: the line is open on the problem
	const form = holdForm(ADVANCED_FIELDS, { timeout: 0 });
	assert.equal(moreOf(form.draw())?.open, true);
	// Closed by the person, it stays closed until a save is refused
	moreOf(form.draw())?.onToggle(false);
	assert.equal(moreOf(form.draw())?.open, false);
	assert.equal(form.submit(), false);
	assert.deepEqual(form.failures.at(-1)?.map((problem) => problem.path), ['timeout']);
	assert.equal(moreOf(form.draw())?.open, true);
	// A problem under the line has its field, so the banner does not repeat it
	assert.equal(bannerText(form.draw()), null);
});

test('a flagged selector goes under "More options" with its chosen branch, and a flagged group with its children', () => {
	const schema: ServiceProperty[] = [
		{ name: 'host', path: 'host', type: 'string', title: 'Host' } as ServiceProperty,
		{
			name: 'watermark',
			path: 'watermark',
			type: 'string',
			title: 'Watermark',
			default: 'no',
			advanced: true,
			enum: { no: { title: 'No' }, yes: { title: 'Yes', properties: [{ name: 'position', path: 'yes.position', type: 'string', title: 'Position' }] } },
		} as ServiceProperty,
		{ name: 'tuning', title: 'Tuning', advanced: true, properties: [{ name: 'beam', path: 'tuning.beam', type: 'integer', title: 'Beam size', default: 5 }] } as ServiceProperty,
	];
	// Nothing stored: closed, the selector and the group's child under it, the branch not drawn
	const closed = holdForm(schema, {}).draw();
	assert.deepEqual([moreOf(closed)?.open, placeOf(closed, 'host'), placeOf(closed, 'watermark'), placeOf(closed, 'tuning.beam'), placeOf(closed, 'yes.position')], [false, 'top', 'more', 'more', 'none']);
	// The branch chosen: open, and the branch's field is under the line with its selector
	const open = holdForm(schema, { watermark: 'yes' }).draw();
	assert.deepEqual([moreOf(open)?.open, placeOf(open, 'watermark'), placeOf(open, 'yes.position')], [true, 'more', 'more']);
});
