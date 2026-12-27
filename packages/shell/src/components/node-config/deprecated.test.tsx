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
 * node:test suite for `"deprecated": true` on a field, a group, a choice of a
 * list and a branch of a selector. One meaning for every kind: it still works
 * where it is in use, and it is no longer offered. The form draws a
 * deprecated field or group only while the config holds a value for it, and
 * marks it; a control lists a deprecated choice only while it is in use, and
 * marks it; a deprecated choice is never a default; validation accepts it and
 * warns. A schema with no `deprecated` anywhere is drawn as before. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';

import { find, findAll, shallow } from '../../util/testShallow';
import type { IConfigTree } from './model';
import { effectiveValue } from './model';
import NodeConfigForm from './NodeConfigForm';
import type { INodeConfigFormHandle, INodeConfigFormProps } from './NodeConfigForm';
import { validateConfig } from './validate';
import ArrayWidget from './widgets/ArrayWidget';
import EnumWidget from './widgets/EnumWidget';
import PropertyField from './widgets/PropertyField';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/** The form's render function: a forwardRef component is drawn by calling it with its ref. */
const renderForm = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: React.Ref<INodeConfigFormHandle>) => React.ReactElement }).render;

/**
 * Draws the form once, shallow, as a container holds it.
 *
 * @param properties - The schema's properties.
 * @param config - The node's config.
 * @returns The element tree and a submit that reports whether it passed.
 */
function draw(properties: ServiceProperty[], config: IConfigTree): { tree: React.ReactElement; submit: () => boolean } {
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), { schema: { properties }, config, nodeId: 'n1', onChange: () => undefined, onSubmit: () => undefined } as INodeConfigFormProps);
	const tree = form.render();
	return { tree, submit: () => handle.current?.submit() ?? false };
}

/**
 * The field frame drawn for a path, if any.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The frame's props, or undefined when no field is drawn.
 */
function frameAt(tree: React.ReactElement, path: string): AnyProps | undefined {
	// The form's element id spells every character outside [A-Za-z0-9_-] as '-'
	const id = `rr-cfg-n1-${path.replace(/[^A-Za-z0-9_-]/g, '-')}`;
	return find(tree, (candidate) => candidate.type === PropertyField && (candidate.props as AnyProps).id === id)?.props as AnyProps | undefined;
}

/**
 * The `[value, label]` options the select at a path lists.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The options.
 */
function optionsAt(tree: React.ReactElement, path: string): Array<[unknown, string]> {
	const select = find(tree, (candidate) => candidate.type === EnumWidget && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`);
	assert.ok(select, `no select at ${path}`);
	return (select.props as AnyProps).options;
}

/**
 * The labels of the checkboxes an array of choices draws.
 *
 * @param property - The array property.
 * @param stored - The stored list.
 * @returns The labels, in order.
 */
function checkboxLabels(property: ServiceProperty, stored: unknown[] | undefined): string[] {
	const markup = renderToStaticMarkup(<ArrayWidget id="tags" property={property} stored={stored} value={stored ?? (property.default as unknown[]) ?? []} onChange={() => undefined} />);
	return [...markup.matchAll(/<span>([^<]*)<\/span>/g)].map((match) => match[1]);
}

// =============================================================================
// FIXTURES
// =============================================================================

/** A model selector: three branches, the default one deprecated. */
const MODEL: ServiceProperty = {
	name: 'model',
	type: 'string',
	title: 'Model',
	default: 'opus-4-1',
	path: 'model',
	enum: {
		'opus-4-1': { title: 'Claude Opus 4.1', deprecated: true, properties: [{ name: 'budget', type: 'integer', title: 'Budget', path: 'opus-4-1.budget' }] },
		'sonnet-4-6': { title: 'Claude Sonnet 4.6', properties: [] },
		'haiku-4-5': { title: 'Claude Haiku 4.5', properties: [] },
	},
} as ServiceProperty;

/** A plain list: the middle choice deprecated, and the default. */
const VOICE: ServiceProperty = {
	name: 'voice',
	type: 'string',
	title: 'Voice',
	default: 'echo',
	path: 'voice',
	enum: [
		['alloy', 'Alloy'],
		['echo', 'Echo', { deprecated: true }],
		['nova', 'Nova'],
	],
} as ServiceProperty;

/** A deprecated field. */
const LEGACY: ServiceProperty = { name: 'legacyMode', type: 'string', title: 'Legacy mode', deprecated: true, path: 'legacyMode' } as ServiceProperty;

/** A deprecated group of two fields. */
const OLD_GROUP: ServiceProperty = {
	name: 'tuning',
	title: 'Tuning',
	deprecated: true,
	properties: [
		{ name: 'temperature', type: 'number', title: 'Temperature', path: 'tuning.temperature' },
		{ name: 'topP', type: 'number', title: 'Top P', path: 'tuning.topP' },
	],
} as unknown as ServiceProperty;

/** An array of choices, one deprecated. */
const TAGS: ServiceProperty = {
	name: 'tags',
	type: 'array',
	title: 'Tags',
	path: 'tags',
	item: {
		type: 'string',
		enum: [
			['red', 'Red'],
			['green', 'Green', { deprecated: true }],
			['blue', 'Blue'],
		],
	},
} as ServiceProperty;

/** A plain field the node always shows. */
const HOST: ServiceProperty = { name: 'host', type: 'string', title: 'Host', path: 'host' };

// =============================================================================
// A FIELD AND A GROUP
// =============================================================================

test('a deprecated field is not drawn while empty, and is drawn marked when it holds a value', () => {
	const empty = draw([HOST, LEGACY], {});
	assert.ok(frameAt(empty.tree, 'host'), 'the plain field is missing');
	assert.equal(frameAt(empty.tree, 'legacyMode'), undefined);

	const set = draw([HOST, LEGACY], { legacyMode: 'fast' });
	assert.equal(frameAt(set.tree, 'legacyMode')?.title, 'Legacy mode (deprecated)');
	assert.equal(set.submit(), true);
});

test('a deprecated group is not drawn while nothing under it is set, and is drawn marked when something is', () => {
	const empty = renderToStaticMarkup(<NodeConfigForm schema={{ properties: [HOST, OLD_GROUP] }} config={{}} onChange={() => undefined} onSubmit={() => undefined} nodeId="n1" />);
	assert.doesNotMatch(empty, /Tuning/);
	assert.doesNotMatch(empty, /rr-cfg-n1-tuning/);

	const set = renderToStaticMarkup(<NodeConfigForm schema={{ properties: [HOST, OLD_GROUP] }} config={{ tuning: { topP: 0.9 } }} onChange={() => undefined} onSubmit={() => undefined} nodeId="n1" />);
	assert.match(set, />Tuning \(deprecated\)</);
	assert.match(set, /id="rr-cfg-n1-tuning-temperature"/);
	assert.match(set, /id="rr-cfg-n1-tuning-topP"/);
});

test("a deprecated field of an array's item is drawn only in the items that hold a value for it, marked", () => {
	const headers: ServiceProperty = {
		name: 'headers',
		type: 'array',
		title: 'Headers',
		path: 'headers',
		item: {
			type: 'object',
			properties: [
				{ name: 'key', type: 'string', title: 'Key' },
				{ name: 'legacy', type: 'string', title: 'Legacy', deprecated: true },
			],
		},
	} as ServiceProperty;
	const list = [{ key: 'a' }, { key: 'b', legacy: 'x' }];
	const markup = renderToStaticMarkup(<ArrayWidget id="h" property={headers} stored={list} value={list} onChange={() => undefined} />);
	assert.match(markup, /for="h-0-key"/);
	assert.doesNotMatch(markup, /for="h-0-legacy"/);
	assert.match(markup, /for="h-1-legacy">Legacy \(deprecated\)</);
});

// =============================================================================
// A CHOICE OF A LIST, OF AN ARRAY AND OF A SELECTOR
// =============================================================================

test('a deprecated choice of a list is not offered, and is kept and marked while stored', () => {
	assert.deepEqual(optionsAt(draw([VOICE], { voice: 'nova' }).tree, 'voice'), [
		['alloy', 'Alloy'],
		['nova', 'Nova'],
	]);
	assert.deepEqual(optionsAt(draw([VOICE], { voice: 'echo' }).tree, 'voice'), [
		['alloy', 'Alloy'],
		['echo', 'Echo (deprecated)'],
		['nova', 'Nova'],
	]);
});

test('a deprecated choice of an array is not offered, and is kept and marked while among the stored values', () => {
	assert.deepEqual(checkboxLabels(TAGS, ['red']), ['Red', 'Blue']);
	assert.deepEqual(checkboxLabels(TAGS, ['red', 'green']), ['Red', 'Green (deprecated)', 'Blue']);
});

test('a deprecated branch of a selector is not offered, and is kept and marked while stored, with its own fields', () => {
	const current = draw([MODEL], { model: 'haiku-4-5' });
	assert.deepEqual(optionsAt(current.tree, 'model'), [
		['sonnet-4-6', 'Claude Sonnet 4.6'],
		['haiku-4-5', 'Claude Haiku 4.5'],
	]);

	const stored = draw([MODEL], { model: 'opus-4-1' });
	assert.deepEqual(optionsAt(stored.tree, 'model'), [
		['opus-4-1', 'Claude Opus 4.1 (deprecated)'],
		['sonnet-4-6', 'Claude Sonnet 4.6'],
		['haiku-4-5', 'Claude Haiku 4.5'],
	]);
	assert.ok(frameAt(stored.tree, 'opus-4-1.budget'), "the deprecated branch's field is missing");
	assert.equal(stored.submit(), true);
});

// =============================================================================
// THE DEFAULT
// =============================================================================

test('a deprecated default gives way to the first choice that is not deprecated', () => {
	// The model: wherever the form or the validator reads a value
	assert.equal(effectiveValue({}, MODEL), 'sonnet-4-6');
	assert.equal(effectiveValue({}, VOICE), 'alloy');
	// A stored value is the value, deprecated or not
	assert.equal(effectiveValue({ model: 'opus-4-1' }, MODEL), 'opus-4-1');

	// The form shows the replacement as the default, and offers nothing deprecated
	const tree = draw([MODEL, VOICE], {}).tree;
	const model = find(tree, (candidate) => candidate.type === EnumWidget && (candidate.props as AnyProps).id === 'rr-cfg-n1-model')?.props as AnyProps;
	assert.equal(model.value, 'sonnet-4-6');
	assert.equal(model.ghost, true);
	assert.deepEqual(optionsAt(tree, 'voice'), [
		['alloy', 'Alloy'],
		['nova', 'Nova'],
	]);
	// And the default branch's fields are the replacement's: none
	assert.equal(frameAt(tree, 'opus-4-1.budget'), undefined);

	// An array's default drops its deprecated choices
	assert.deepEqual(effectiveValue({}, { ...TAGS, default: ['green', 'blue'] } as ServiceProperty), ['blue']);
});

// =============================================================================
// VALIDATION
// =============================================================================

test('validation accepts a deprecated value with a warning and no problem', () => {
	const schema = { properties: [HOST, LEGACY, OLD_GROUP, MODEL, VOICE, TAGS] };
	const config = { legacyMode: 'fast', tuning: { topP: 0.9 }, model: 'opus-4-1', voice: 'echo', tags: ['green'] };

	const result = validateConfig(schema, config);
	assert.deepEqual([...result], []);
	assert.deepEqual(result.warnings, [
		{ path: 'legacyMode', message: 'Legacy mode is deprecated' },
		{ path: 'tuning', message: 'Tuning is deprecated' },
		{ path: 'model', message: 'Model: "Claude Opus 4.1" is deprecated' },
		{ path: 'voice', message: 'Voice: "Echo" is deprecated' },
		{ path: 'tags', message: 'Tags: "Green" is deprecated' },
	]);

	// Nothing in use: nothing to warn of
	assert.deepEqual(validateConfig(schema, {}).warnings, []);
});

// =============================================================================
// A GUARD: NO FLAG, NO CHANGE
// =============================================================================

test('a schema with no deprecated anywhere is drawn, defaulted and validated as before', () => {
	const plainModel = { ...MODEL, enum: { 'opus-4-1': { title: 'Claude Opus 4.1', properties: [] }, 'sonnet-4-6': { title: 'Claude Sonnet 4.6', properties: [] } } } as ServiceProperty;
	const plainVoice = { ...VOICE, enum: [['alloy', 'Alloy'], ['echo', 'Echo'], 'nova'] } as ServiceProperty;
	const plainTags = { ...TAGS, item: { type: 'string', enum: [['red', 'Red'], ['green', 'Green'], 'blue'] } } as ServiceProperty;
	const plainGroup = { ...OLD_GROUP, deprecated: undefined } as unknown as ServiceProperty;
	const plainField = { ...LEGACY, deprecated: undefined } as ServiceProperty;
	const properties = [HOST, plainField, plainGroup, plainModel, plainVoice, plainTags];

	// Every field drawn, every choice offered, the declared defaults used, no mark
	const tree = draw(properties, {}).tree;
	assert.deepEqual(
		findAll(tree, (candidate) => candidate.type === PropertyField).map((element) => (element.props as AnyProps).title),
		['Host', 'Legacy mode', 'Temperature', 'Top P', 'Model', 'Voice', 'Tags']
	);
	assert.deepEqual(optionsAt(tree, 'model'), [
		['opus-4-1', 'Claude Opus 4.1'],
		['sonnet-4-6', 'Claude Sonnet 4.6'],
	]);
	assert.deepEqual(optionsAt(tree, 'voice'), [
		['alloy', 'Alloy'],
		['echo', 'Echo'],
		['nova', 'nova'],
	]);
	assert.deepEqual(checkboxLabels(plainTags, undefined), ['Red', 'Green', 'blue']);
	assert.equal(effectiveValue({}, plainModel), 'opus-4-1');
	assert.equal(effectiveValue({}, plainVoice), 'echo');
	assert.deepEqual(effectiveValue({}, { ...plainTags, default: ['green'] } as ServiceProperty), ['green']);
	assert.doesNotMatch(renderToStaticMarkup(<NodeConfigForm schema={{ properties }} config={{ tuning: { topP: 1 } }} onChange={() => undefined} onSubmit={() => undefined} nodeId="n1" />), /deprecated/);

	// The same problems as before
	const config = { legacyMode: 'x', tuning: { topP: 1 }, model: 'opus-4-1', voice: 'echo', tags: ['green'], bogus: 1 };
	assert.deepEqual(
		validateConfig({ properties }, config).map((problem) => `${problem.path}: ${problem.message}`),
		['bogus: unknown config key "bogus"']
	);
});
