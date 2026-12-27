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
 * node:test suite for what a node's fields offer under its connection: the
 * form's `allowed` prop, the entry the node's connection holds for each
 * setting it narrows. One rule for every kind of setting, read from how the
 * setting is declared: a choice offers only what is allowed and not
 * deprecated, a stored value that is not offered stays and is marked; a
 * number is held to the allowed range; text becomes a dropdown of the listed
 * values, or stays a text box checked as typed when a listed value is a
 * pattern; exactly one allowed value is shown, fixed by the connection;
 * nothing stored where the declared default is not allowed asks the person to
 * choose; a branch that takes a
 * value typed by hand is offered while the connection allows some value, and
 * what is typed is checked as typed. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { CredentialScopeValue, ServiceProperty } from 'rocketride';

import { find } from '../../util/testShallow';
import { shallow } from '../../util/testShallow';
import type { IAllowance, IAllowedValues, IConfigTree } from './model';
import { choicesFor, defaultOf, enumChoices, isOffered, withAllowedDefaults } from './model';
import NodeConfigForm from './NodeConfigForm';
import type { INodeConfigFormHandle, INodeConfigFormProps } from './NodeConfigForm';
import ArrayWidget from './widgets/ArrayWidget';
import EnumWidget from './widgets/EnumWidget';
import PropertyField from './widgets/PropertyField';
import TextWidget from './widgets/TextWidget';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/** The form's render function: a forwardRef component is drawn by calling it with its ref. */
const renderForm = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: React.Ref<INodeConfigFormHandle>) => React.ReactElement }).render;

/**
 * What a connection named `connection` allows for one setting.
 *
 * @param entry - The map's entry.
 * @param connection - The connection's name.
 * @returns The allowance.
 */
function allowing(entry: CredentialScopeValue | undefined, connection = 'Claude'): IAllowance {
	return { entry, connection };
}

/**
 * Draws the form once, shallow, as the node panel holds it.
 *
 * @param properties - The schema's properties.
 * @param config - The node's config.
 * @param allowed - What the node's connection allows, by path.
 * @returns The element tree.
 */
function draw(properties: ServiceProperty[], config: IConfigTree, allowed?: IAllowedValues): React.ReactElement {
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), { schema: { properties }, config, nodeId: 'n1', onChange: () => undefined, onSubmit: () => undefined, allowed } as INodeConfigFormProps);
	return form.render();
}

/**
 * The field frame drawn for a path, if any.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The frame's props, or undefined when no field is drawn.
 */
function frameAt(tree: React.ReactElement, path: string): AnyProps | undefined {
	return find(tree, (candidate) => candidate.type === PropertyField && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`)?.props as AnyProps | undefined;
}

/**
 * The select drawn at a path, if any.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The select's props.
 */
function selectAt(tree: React.ReactElement, path: string): AnyProps | undefined {
	return find(tree, (candidate) => candidate.type === EnumWidget && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`)?.props as AnyProps | undefined;
}

/**
 * The text box drawn at a path, if any.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The text box's props.
 */
function textAt(tree: React.ReactElement, path: string): AnyProps | undefined {
	return find(tree, (candidate) => candidate.type === TextWidget && (candidate.props as AnyProps).id === `rr-cfg-n1-${path}`)?.props as AnyProps | undefined;
}

/**
 * The values a select at a path lists.
 *
 * @param tree - The drawn form.
 * @param path - The field's path.
 * @returns The values, in order.
 */
function valuesAt(tree: React.ReactElement, path: string): unknown[] {
	const select = selectAt(tree, path);
	assert.ok(select, `the form draws a dropdown at ${path}`);
	return (select.options as Array<[unknown, string]>).map(([value]) => value);
}

// =============================================================================
// FIXTURES
// =============================================================================

/** A selector of choices: the default first, one deprecated, and a branch that takes a value typed by hand. */
const MODEL: ServiceProperty = {
	name: 'model',
	type: 'string',
	title: 'Model',
	default: 'sonnet-4-6',
	path: 'model',
	enum: {
		'sonnet-4-6': { title: 'Sonnet 4.6', properties: [] },
		'opus-4-6': { title: 'Opus 4.6', properties: [] },
		'haiku-4-5': { title: 'Haiku 4.5', properties: [] },
		'opus-4-1': { title: 'Opus 4.1', deprecated: true, properties: [] },
		custom: { title: 'Custom', properties: [{ name: 'customModel', type: 'string', title: 'Model id', path: 'custom.customModel', required: true }] },
	},
} as ServiceProperty;

/** A text setting with no default. */
const DATABASE: ServiceProperty = { name: 'database', type: 'string', title: 'Database name', path: 'database' } as ServiceProperty;

/** A number with a declared range and a default inside it. */
const SIZE: ServiceProperty = { name: 'size', type: 'integer', title: 'Size', minimum: 1, maximum: 16, default: 12, path: 'size' } as ServiceProperty;

/** An array of choices. */
const TAGS: ServiceProperty = {
	name: 'tags',
	type: 'array',
	title: 'Tags',
	path: 'tags',
	item: { type: 'string', enum: [['red', 'Red'], ['green', 'Green'], ['blue', 'Blue']] },
} as ServiceProperty;

/** An array of text. */
const BUCKETS: ServiceProperty = { name: 'buckets', type: 'array', title: 'Buckets', path: 'buckets', item: { type: 'string' } } as ServiceProperty;

// =============================================================================
// A CHOICE
// =============================================================================

test('a branch whose text field is not required takes no typed value: it is a choice like the others', () => {
	const loose = { ...MODEL, enum: { ...(MODEL.enum as object), custom: { title: 'Custom', properties: [{ name: 'customModel', type: 'string', title: 'Model id', path: 'customModel' }] } } } as ServiceProperty;
	const tree = draw([loose], {}, { model: allowing(['haiku-4-5', 'opus-4-6']) });
	assert.deepEqual(valuesAt(tree, 'model'), ['opus-4-6', 'haiku-4-5']);
});

test('a choice offers only what the connection allows and is not deprecated', () => {
	const tree = draw([MODEL], {}, { model: allowing(['haiku-4-5', 'opus-4-6', 'opus-4-1']) });
	assert.deepEqual(valuesAt(tree, 'model'), ['opus-4-6', 'haiku-4-5', 'custom']);
	// The one rule: offered is allowed and not deprecated; a typed branch is checked as typed
	const choices = enumChoices(MODEL);
	assert.deepEqual(
		choices.filter((choice) => isOffered(choice, allowing(['haiku-4-5', 'opus-4-1']))).map((choice) => choice.value),
		['haiku-4-5', 'custom'],
	);
});

test('a choice’s default is the declared default when allowed, otherwise the first allowed choice', () => {
	assert.equal(defaultOf(MODEL, allowing('*')), 'sonnet-4-6');
	assert.equal(defaultOf(MODEL, allowing(['haiku-4-5', 'opus-4-6'])), 'opus-4-6');
	// The form shows the declared default while nothing is stored, when the connection allows it
	const select = selectAt(draw([MODEL], {}, { model: allowing('*') }), 'model');
	assert.deepEqual([select?.value, select?.ghost], ['sonnet-4-6', true]);
	assert.equal(frameAt(draw([MODEL], {}, { model: allowing('*') }), 'model')?.error, null);
});

test('nothing stored and a declared default the connection does not allow: the field asks the person to choose, and a submit passes, as the node checks the value it uses', () => {
	// A choice: no value shown, not required, and the field says what to do
	const tree = draw([MODEL], {}, { model: allowing(['haiku-4-5', 'opus-4-6']) });
	const select = selectAt(tree, 'model');
	assert.deepEqual([select?.value, select?.ghost, select?.required], [undefined, false, false]);
	assert.equal(frameAt(tree, 'model')?.error, 'Choose a model: Claude allows more than one.');
	assert.equal(frameAt(tree, 'model')?.ghost, false);
	// Text with no default: the dropdown of listed values, or the text box, asks the same, worded from the setting's own title
	assert.equal(selectAt(draw([DATABASE], {}, { database: allowing(['sales', 'inventory'], 'Corp MySQL') }), 'database')?.value, undefined);
	assert.equal(frameAt(draw([DATABASE], {}, { database: allowing(['sales', 'inventory'], 'Corp MySQL') }), 'database')?.error, 'Choose a database name: Corp MySQL allows more than one.');
	const box = textAt(draw([DATABASE], {}, { database: allowing(['*'], 'My MySQL') }), 'database');
	assert.deepEqual([box?.defaultValue, box?.placeholder], [undefined, 'Choose a database name']);
	// A number whose declared default is outside the allowed range
	assert.equal(textAt(draw([SIZE], {}, { size: allowing({ min: 2, max: 8 }, 'Pool') }), 'size')?.defaultValue, undefined);
	assert.equal(frameAt(draw([SIZE], {}, { size: allowing({ min: 2, max: 8 }, 'Pool') }), 'size')?.error, 'Choose a size: Pool allows more than one.');
	// A submit passes: a start does not judge a value the node does not store
	const seen: string[] = [];
	const handle: { current: INodeConfigFormHandle | null } = { current: null };
	const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), { schema: { properties: [MODEL] }, config: {}, nodeId: 'n1', onChange: () => undefined, onSubmit: () => seen.push('submitted'), onError: (problems) => seen.push(...problems.map((problem) => problem.message)), allowed: { model: allowing(['haiku-4-5', 'opus-4-6']) } } as INodeConfigFormProps);
	form.render();
	handle.current?.submit();
	assert.deepEqual(seen, ['submitted']);
	// Chosen: the value is the person's, and nothing more is asked
	assert.equal(frameAt(draw([MODEL], { model: 'haiku-4-5' }, { model: allowing(['haiku-4-5', 'opus-4-6']) }), 'model')?.error, null);
});

test('nothing stored and no declared default: the field asks the person to choose, and a submit passes, as each call may name the value; a connection that allows nothing there refuses it', () => {
	const submit = (allowed: IAllowedValues): string[] => {
		const seen: string[] = [];
		const handle: { current: INodeConfigFormHandle | null } = { current: null };
		const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), { schema: { properties: [DATABASE] }, config: {}, nodeId: 'n1', onChange: () => undefined, onSubmit: () => seen.push('submitted'), onError: (problems) => seen.push(...problems.map((problem) => problem.message)), allowed } as INodeConfigFormProps);
		const tree = form.render();
		seen.push(String(frameAt(tree, 'database')?.error), String(selectAt(tree, 'database')?.required));
		handle.current?.submit();
		return seen;
	};
	// More than one allowed: asked, not required, and saved
	assert.deepEqual(submit({ database: allowing(['sales', 'inventory'], 'Corp MySQL') }), ['Choose a database name: Corp MySQL allows more than one.', 'false', 'submitted']);
	// Nothing allowed: the start would refuse it, so the submit is refused
	assert.deepEqual(submit({ database: allowing([], 'Corp MySQL') }).slice(2), ['Choose a database name: Corp MySQL allows more than one.']);
});

test('a stored value that is not allowed stays, marked; a deprecated one that is allowed stays, marked deprecated', () => {
	const notAllowed = choicesFor(MODEL, ['sonnet-4-6'], allowing(['haiku-4-5', 'opus-4-6']));
	assert.deepEqual(notAllowed, [
		['sonnet-4-6', 'Sonnet 4.6 (not allowed by Claude)'],
		['opus-4-6', 'Opus 4.6'],
		['haiku-4-5', 'Haiku 4.5'],
		['custom', 'Custom'],
	]);
	const deprecated = choicesFor(MODEL, ['opus-4-1'], allowing(['haiku-4-5', 'opus-4-1']));
	assert.deepEqual(deprecated, [
		['haiku-4-5', 'Haiku 4.5'],
		['opus-4-1', 'Opus 4.1 (deprecated)'],
		['custom', 'Custom'],
	]);
	// Drawn: the stored value is the select's value, listed with its mark
	const select = selectAt(draw([MODEL], { model: 'sonnet-4-6' }, { model: allowing(['haiku-4-5', 'opus-4-6']) }), 'model');
	assert.equal(select?.value, 'sonnet-4-6');
	assert.deepEqual(select?.options[0], ['sonnet-4-6', 'Sonnet 4.6 (not allowed by Claude)']);
});

test('a branch that takes a value typed by hand is offered while the connection allows some value: what is typed is checked as typed', () => {
	assert.ok(valuesAt(draw([MODEL], {}, { model: allowing('*') }), 'model').includes('custom'));
	// A connection that lists values or a pattern: a typed value it lists is allowed, so the branch is offered
	assert.ok(valuesAt(draw([MODEL], {}, { model: allowing(['haiku-4-5', 'opus-4-6']) }), 'model').includes('custom'));
	assert.ok(valuesAt(draw([MODEL], {}, { model: allowing(['claude-*']) }), 'model').includes('custom'));
	// Stored, it is not marked
	assert.deepEqual(choicesFor(MODEL, ['custom'], allowing(['haiku-4-5'])).find(([value]) => value === 'custom'), ['custom', 'Custom']);
	// A connection that allows nothing does not offer it
	assert.ok(!isOffered({ value: 'custom', title: 'Custom', deprecated: false, typed: true }, allowing([])));
});

test('an array of choices lists only the allowed ones, and keeps a stored one marked', () => {
	const markup = renderToStaticMarkup(<ArrayWidget id="tags" property={TAGS} stored={['green']} value={['green']} onChange={() => undefined} allowance={allowing(['red', 'blue'], 'Palette')} />);
	assert.deepEqual(
		[...markup.matchAll(/<span>([^<]*)<\/span>/g)].map((match) => match[1]),
		['Red', 'Green (not allowed by Palette)', 'Blue'],
	);
});

// =============================================================================
// A NUMBER
// =============================================================================

test('a number is held to the allowed range, and its default moves into it', () => {
	const tree = draw([SIZE], {}, { size: allowing({ min: 2, max: 8 }) });
	const box = textAt(tree, 'size');
	assert.ok(box, 'the form draws a text box at size');
	assert.deepEqual([box.minimum, box.maximum], [2, 8]);
	assert.equal(defaultOf(SIZE, allowing({ min: 2, max: 8 })), 2);
	assert.equal(defaultOf(SIZE, allowing({ min: 4, max: 16 })), 12);
	// A stored number outside the range says so at the field
	assert.equal(frameAt(draw([SIZE], { size: 10 }, { size: allowing({ min: 2, max: 8 }, 'Pool') }), 'size')?.error, 'not allowed by Pool');
});

// =============================================================================
// TEXT
// =============================================================================

test('text whose connection lists only exact values becomes a dropdown of them', () => {
	const tree = draw([DATABASE], {}, { database: allowing(['sales', 'inventory'], 'Corp MySQL') });
	assert.deepEqual(valuesAt(tree, 'database'), ['sales', 'inventory']);
	assert.equal(textAt(tree, 'database'), undefined);
	// A stored value not listed stays, marked
	const stored = selectAt(draw([DATABASE], { database: 'hr' }, { database: allowing(['sales', 'inventory'], 'Corp MySQL') }), 'database');
	assert.deepEqual(stored?.options[0], ['hr', 'hr (not allowed by Corp MySQL)']);
});

test('text whose connection lists a pattern stays a text box, and what is typed is checked as typed', () => {
	const allowed = { database: allowing(['sales', 'logs-*'], 'Corp MySQL') };
	assert.ok(textAt(draw([DATABASE], {}, allowed), 'database'), 'the form draws a text box at database');
	assert.equal(selectAt(draw([DATABASE], {}, allowed), 'database'), undefined);
	assert.equal(frameAt(draw([DATABASE], { database: 'logs-2026' }, allowed), 'database')?.error, null);
	assert.equal(frameAt(draw([DATABASE], { database: 'hr' }, allowed), 'database')?.error, 'not allowed by Corp MySQL');
});

test('text whose connection allows every value stays a text box with nothing to offer, and any name typed is allowed', () => {
	const allowed = { database: allowing(['*'], 'My MySQL') };
	assert.ok(textAt(draw([DATABASE], {}, allowed), 'database'), 'the form draws a text box at database');
	assert.equal(selectAt(draw([DATABASE], {}, allowed), 'database'), undefined);
	assert.equal(frameAt(draw([DATABASE], { database: 'sales' }, allowed), 'database')?.error, null);
	// A name the text rule refuses is not allowed
	assert.equal(frameAt(draw([DATABASE], { database: 'a/b' }, allowed), 'database')?.error, 'not allowed by My MySQL');
	// No value is written for the person: the field starts empty
	assert.deepEqual(withAllowedDefaults([DATABASE], {}, allowed), {});
	// An array of text stays rows typed by hand
	const markup = renderToStaticMarkup(<ArrayWidget id="buckets" property={BUCKETS} stored={undefined} value={['raw']} onChange={() => undefined} allowance={allowing(['*'], 'Lake')} />);
	assert.doesNotMatch(markup, /type="checkbox"/);
});

test('an array of text whose connection lists only exact values becomes a checkbox list of them', () => {
	const markup = renderToStaticMarkup(<ArrayWidget id="buckets" property={BUCKETS} stored={undefined} value={[]} onChange={() => undefined} allowance={allowing(['raw', 'clean'], 'Lake')} />);
	assert.deepEqual(
		[...markup.matchAll(/<span>([^<]*)<\/span>/g)].map((match) => match[1]),
		['raw', 'clean'],
	);
	assert.match(markup, /type="checkbox"/);
});

// =============================================================================
// EXACTLY ONE VALUE
// =============================================================================

test('exactly one allowed value: the field shows it, fixed by the connection, for every kind', () => {
	/** The fixed field at a path: its frame and its one-value dropdown, which cannot be changed. */
	const fixedAt = (tree: React.ReactElement, path: string): { description: unknown; options: unknown; value: unknown; disabled: unknown; error: unknown } => {
		const frame = frameAt(tree, path);
		const select = selectAt(tree, path);
		assert.ok(frame && select, `the form draws a fixed field at ${path}`);
		return { description: frame.description, options: select.options, value: select.value, disabled: select.disabled, error: frame.error };
	};
	assert.deepEqual(fixedAt(draw([DATABASE], {}, { database: allowing(['sales'], 'Sales DB') }), 'database'), { description: 'Set by Sales DB, the only database name it allows.', options: [['sales', 'sales']], value: 'sales', disabled: true, error: null });
	assert.deepEqual(fixedAt(draw([MODEL], {}, { model: allowing(['haiku-4-5']) }), 'model'), { description: 'Set by Claude, the only model it allows.', options: [['haiku-4-5', 'Haiku 4.5']], value: 'haiku-4-5', disabled: true, error: null });
	assert.deepEqual(fixedAt(draw([SIZE], {}, { size: allowing({ min: 4, max: 4 }, 'Pool') }), 'size'), { description: 'Set by Pool, the only size it allows.', options: [[4, '4']], value: 4, disabled: true, error: null });
	// A stored value that is the one value: the same fixed field
	assert.equal(fixedAt(draw([DATABASE], { database: 'sales' }, { database: allowing(['sales'], 'Sales DB') }), 'database').disabled, true);
	// A stored value that is not: an open field, so the person sees it is not allowed
	assert.notEqual(selectAt(draw([DATABASE], { database: 'hr' }, { database: allowing(['sales'], 'Sales DB') }), 'database')?.disabled, true);
	// One pattern is no one value
	assert.ok(textAt(draw([DATABASE], {}, { database: allowing(['logs-*'], 'Sales DB') }), 'database'));
});

test('exactly one allowed value: a save writes it into the config, and the form checks the branch it draws', () => {
	/** Submits the form once: what it saved, or the messages it refused with. */
	const submit = (properties: ServiceProperty[], config: IConfigTree, allowed: IAllowedValues): unknown[] => {
		const seen: unknown[] = [];
		const handle: { current: INodeConfigFormHandle | null } = { current: null };
		const form = shallow((given: INodeConfigFormProps) => renderForm(given, handle), { schema: { properties }, config, nodeId: 'n1', onChange: () => undefined, onSubmit: (saved) => seen.push(saved), onError: (problems) => seen.push(...problems.map((problem) => `${problem.path} ${problem.message}`)), allowed } as INodeConfigFormProps);
		form.render();
		handle.current?.submit();
		return seen;
	};
	// Text, a choice and a number: the one value is saved, whatever the declared default
	assert.deepEqual(submit([DATABASE], {}, { database: allowing(['sales'], 'Sales DB') }), [{ database: 'sales' }]);
	assert.deepEqual(submit([MODEL], {}, { model: allowing(['haiku-4-5']) }), [{ model: 'haiku-4-5' }]);
	assert.deepEqual(submit([SIZE], {}, { size: allowing({ min: 4, max: 4 }, 'Pool') }), [{ size: 4 }]);
	// A selector: the branch of the one value is the one checked, not the declared default's
	const pick = { name: 'pick', type: 'string', title: 'Pick', default: 'plain', path: 'pick', enum: { plain: { title: 'Plain', properties: [] }, keyed: { title: 'Keyed', properties: [{ name: 'key', type: 'string', title: 'Key', path: 'key', required: true }] } } } as ServiceProperty;
	assert.deepEqual(submit([pick], {}, { pick: allowing(['keyed'], 'Vault') }), ['key is required']);
	assert.deepEqual(submit([pick], { key: 'k1' }, { pick: allowing(['keyed'], 'Vault') }), [{ pick: 'keyed', key: 'k1' }]);
	// Once stored, the value is the node's own: a connection that allows more later keeps it
	assert.deepEqual(submit([DATABASE], { database: 'sales' }, { database: allowing(['sales', 'hr'], 'Sales DB') }), [{ database: 'sales' }]);
});

test('a setting the connection does not narrow is drawn as before', () => {
	const tree = draw([MODEL, DATABASE], {}, { database: allowing(['sales', 'hr'], 'Corp MySQL') });
	assert.deepEqual(valuesAt(tree, 'model'), ['sonnet-4-6', 'opus-4-6', 'haiku-4-5', 'custom']);
	// No allowance at all: as before
	assert.ok(textAt(draw([DATABASE], {}), 'database'));
});

// =============================================================================
// AN UNTOUCHED DEFAULT, MOVED
// =============================================================================

test('an untouched default the connection does not allow moves to the allowed default; a chosen value never does (new)', () => {
	const properties = [MODEL, DATABASE, SIZE];
	// Nothing stored: each setting whose declared default is not allowed takes the form's default
	assert.deepEqual(withAllowedDefaults(properties, {}, { model: allowing(['haiku-4-5']), size: allowing({ min: 2, max: 8 }) }), { model: 'haiku-4-5', size: 2 });
	// A declared default that is allowed stays unwritten
	assert.deepEqual(withAllowedDefaults(properties, {}, { model: allowing('*'), size: allowing({ min: 1, max: 16 }) }), {});
	// Text with no default: several exact values give the first; one value or a pattern leave it to the connection
	assert.deepEqual(withAllowedDefaults(properties, {}, { database: allowing(['sales', 'hr']) }), { database: 'sales' });
	assert.deepEqual(withAllowedDefaults(properties, {}, { database: allowing(['sales']) }), {});
	assert.deepEqual(withAllowedDefaults(properties, {}, { database: allowing(['logs-*']) }), {});
	// A value the person chose is never changed, allowed or not
	assert.deepEqual(withAllowedDefaults(properties, { model: 'sonnet-4-6' }, { model: allowing(['haiku-4-5']) }), { model: 'sonnet-4-6' });
});

test('without the node’s schema, only the connection’s one value is written, at the setting’s own name', () => {
	assert.deepEqual(withAllowedDefaults(undefined, {}, { model: allowing(['haiku-4-5']), size: allowing({ min: 2, max: 8 }) }), { model: 'haiku-4-5' });
	assert.deepEqual(withAllowedDefaults(undefined, { model: 'opus-4-6' }, { model: allowing(['haiku-4-5']) }), { model: 'opus-4-6' });
});
