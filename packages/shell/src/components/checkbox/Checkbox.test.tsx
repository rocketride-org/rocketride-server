// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the Checkbox control: ticked and unticked, its words,
 * disabled, its accessible name and states, and the state it hands back on a
 * change. Drawn by a static render (what a person and a screen reader get)
 * and by calling the component (its change handler). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { Checkbox } from './Checkbox';

/**
 * The input's opening tag in rendered markup.
 *
 * @param html - The markup.
 * @returns The `<input ...>` tag.
 */
function inputTag(html: string): string {
	const tag = /<input[^>]*>/.exec(html)?.[0];
	assert.ok(tag, 'the box renders');
	return tag;
}

describe('Checkbox', () => {
	it('draws a native checkbox, ticked or not, with its words beside it', () => {
		const ticked = renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="Read only" />);
		assert.match(inputTag(ticked), /type="checkbox"/);
		assert.match(inputTag(ticked), /checked=""/);
		assert.match(ticked, /^<label[^>]*><input[^>]*\/?><span>Read only<\/span><\/label>$/);
		const unticked = renderToStaticMarkup(<Checkbox checked={false} onChange={() => undefined} label="Read only" />);
		assert.doesNotMatch(inputTag(unticked), /checked/);
	});

	it('takes the theme accent colour and theme text colour, no fixed colour', () => {
		const html = renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="x" />);
		assert.match(html, /accent-color:var\(--rr-accent\)/);
		assert.match(html, /color:var\(--rr-text-primary\)/);
		assert.doesNotMatch(html, /#[0-9a-f]{3,6}\b/i);
	});

	it('disabled: the box cannot be changed and the row dims', () => {
		const html = renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="x" disabled />);
		assert.match(inputTag(html), /disabled=""/);
		assert.match(html, /^<label style="[^"]*opacity:0.6/);
		assert.match(html, /^<label style="[^"]*cursor:default/);
		assert.doesNotMatch(renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="x" />), /opacity/);
	});

	it('without words it is named by aria-label; its id, description, required and invalid states reach the box', () => {
		const html = renderToStaticMarkup(<Checkbox id="rr-flag" checked={false} onChange={() => undefined} aria-label="Flag 1" aria-describedby="rr-flag-help" aria-required aria-invalid />);
		const tag = inputTag(html);
		assert.match(tag, /id="rr-flag"/);
		assert.match(tag, /aria-label="Flag 1"/);
		assert.match(tag, /aria-describedby="rr-flag-help"/);
		assert.match(tag, /aria-required="true"/);
		assert.match(tag, /aria-invalid="true"/);
		assert.doesNotMatch(html, /<span>/);
		// Neither state given: neither attribute drawn
		assert.doesNotMatch(inputTag(renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="x" />)), /aria-(required|invalid)/);
	});

	it('hands back the new state on a change', () => {
		const seen: boolean[] = [];
		const row = Checkbox({ checked: false, onChange: (next) => seen.push(next), label: 'x' });
		const input = React.Children.toArray((row.props as { children: React.ReactNode }).children)[0] as React.ReactElement<{ onChange: (event: { target: { checked: boolean } }) => void }>;
		input.props.onChange({ target: { checked: true } });
		input.props.onChange({ target: { checked: false } });
		assert.deepEqual(seen, [true, false]);
	});

	it('a row style lays the row out and keeps the box as it is', () => {
		const html = renderToStaticMarkup(<Checkbox checked onChange={() => undefined} label="x" style={{ paddingLeft: 22 }} />);
		assert.match(html, /^<label style="[^"]*padding-left:22px/);
		assert.match(inputTag(html), /accent-color:var\(--rr-accent\)/);
	});
});
