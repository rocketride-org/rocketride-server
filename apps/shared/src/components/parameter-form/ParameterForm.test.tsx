// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The parameter form as it renders: a required text row says it is required
 * to assistive technology and names the missing value at the field, and a
 * public name an object already carries renders as an ordinary row. Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { ParameterForm } from './ParameterForm';
import type { IFormParameter } from './parameterRules';

/** A required recipient and an optional topic. */
const PARAMETERS: IFormParameter[] = [
	{ name: 'notifyEmail', type: 'string', title: 'Deliver to', required: true },
	{ name: 'topic', type: 'string', title: 'Topic' },
];

/**
 * The form's markup for the given texts.
 *
 * @param parameters - The rows.
 * @param texts - The text per public name.
 * @returns The rendered HTML.
 */
function render(parameters: IFormParameter[], texts: Record<string, string>): string {
	return renderToStaticMarkup(<ParameterForm parameters={parameters} texts={texts} onChange={() => undefined} idPrefix="t" />);
}

/** One element of a rendered tree, as the form builds it. */
type Element = React.ReactElement<Record<string, unknown> & { children?: React.ReactNode }>;

/**
 * Every element of a tree the form returned, unrendered, depth first.
 *
 * @param node - The tree.
 * @returns Its elements.
 */
function elements(node: React.ReactNode): Element[] {
	if (Array.isArray(node)) return node.flatMap(elements);
	if (!React.isValidElement(node)) return [];
	const element = node as Element;
	return [element, ...elements(element.props.children)];
}

describe('ParameterForm', () => {
	it('marks a required text row required, and ties the missing-value note to the field', () => {
		const html = render(PARAMETERS, { notifyEmail: '', topic: '' });

		assert.match(html, /<input[^>]*id="t-notifyEmail"[^>]*aria-required="true"[^>]*aria-describedby="t-notifyEmail-hint"/);
		assert.match(html, /<div id="t-notifyEmail-hint"[^>]*>Required: a run must be given this value<\/div>/);
	});

	it('keeps an optional row unmarked, and points it at no note it does not render', () => {
		const html = render(PARAMETERS, { notifyEmail: '', topic: '' });
		const topic = /<input[^>]*id="t-topic"[^>]*>/.exec(html)?.[0] ?? '';

		assert.ok(topic, 'the topic row renders');
		assert.doesNotMatch(topic, /aria-required/);
		assert.doesNotMatch(topic, /aria-invalid/);
		assert.doesNotMatch(topic, /aria-describedby/, 'a row with no note references none');
	});

	it('drops the missing-value note once the required row is given', () => {
		const html = render(PARAMETERS, { notifyEmail: 'me@example.com', topic: '' });

		assert.doesNotMatch(html, /Required: a run must be given this value/);
		assert.match(html, /<input[^>]*id="t-notifyEmail"[^>]*aria-required="true"/);
	});

	it('names a picked row’s group of options by the row’s label, and points that label at no field', () => {
		const detail: IFormParameter = { name: 'detail', type: 'boolean', title: 'Detailed' };
		// The test runner's shell stand-in draws a ToggleGroup without its
		// props, so the form's own element tree is read for what it hands it
		const tree = ParameterForm({ parameters: [detail], texts: {}, onChange: () => undefined, idPrefix: 't' });
		const group = elements(tree).find((one) => Array.isArray(one.props.options));
		const label = elements(tree).find((one) => one.type === 'label');

		assert.ok(group && label, 'the row renders a label and a group of options');
		assert.equal(label.props.id, 't-detail-label');
		assert.equal(group.props['aria-labelledby'], 't-detail-label');
		assert.equal(label.props.htmlFor, undefined, 'no field carries the row’s id');
	});

	it('renders rows named __proto__, constructor and toString as empty rows', () => {
		const names = ['__proto__', 'constructor', 'toString'];
		const html = render(
			names.map((name) => ({ name, type: 'string' })),
			{}
		);

		for (const name of names) assert.match(html, new RegExp(`<input[^>]*id="t-${name}"[^>]*value=""`));
	});
});
