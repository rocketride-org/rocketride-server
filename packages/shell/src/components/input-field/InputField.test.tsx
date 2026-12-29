// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for InputField: `invalid` draws the error border and sets
 * aria-invalid; the injected sheet holds the keyboard focus ring (in
 * `--rr-border-focus`, only under `data-rr-kbd`) for InputField and for the
 * field-ring class SelectMenu's trigger wears, and the 16px text on a narrow
 * screen; a mounted InputField starts keyboard-mode tracking; and a field
 * given none of this renders as before. Run via `./builder shell:test`.
 *
 * The stand-in document (util/testDom) is installed before InputField loads,
 * so the sheet it injects at load is there to read.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { after, describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { installFakeDom } from '../../util/testDom';

const load = createRequire(__filename);
const page = installFakeDom();
const doc = page.document;
const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
const { InputField, FIELD_RING_CLASS } = load('./InputField') as typeof import('./InputField');
const act = (fn: () => unknown): Promise<void> => React.act(async () => void fn());

after(() => page.uninstall());

/** The text of the sheet InputField injects. */
function sheet(): string {
	const style = doc.getElementById('rr-input-field-placeholder-style');
	assert.ok(style, 'the sheet is injected');
	return style.textContent;
}

describe('InputField', () => {
	it('invalid draws the border in the error colour and sets aria-invalid', () => {
		const html = renderToStaticMarkup(<InputField invalid value="x" readOnly />);
		assert.match(html, /aria-invalid="true"/);
		assert.match(html, /border-color:var\(--rr-color-error\)/);
	});

	it('a valid field has no aria-invalid and no error border; a caller aria-invalid still passes', () => {
		const valid = renderToStaticMarkup(<InputField value="x" readOnly />);
		assert.doesNotMatch(valid, /aria-invalid|--rr-color-error/);
		assert.match(renderToStaticMarkup(<InputField aria-invalid value="x" readOnly />), /aria-invalid="true"/);
	});

	it('the sheet draws a keyboard focus ring in the focus token, for InputField and the field-ring class', () => {
		const rules = sheet();
		assert.ok(rules.includes(`[data-rr-kbd] .rr-input-field:focus,[data-rr-kbd] .${FIELD_RING_CLASS}:focus{outline:2px solid var(--rr-border-focus)!important`), rules);
	});

	it('the sheet keeps the text at 16px on a narrow screen, so iOS does not zoom', () => {
		assert.ok(sheet().includes('@media (max-width:600px){.rr-input-field{font-size:16px!important}}'), sheet());
	});

	it('a mounted field starts telling keyboard use from pointer use', async () => {
		const root = createRoot(doc.body.appendChild(doc.createElement('div')) as never);
		await act(() => root.render(<InputField aria-label="Name" />));
		doc.dispatchEvent({ type: 'keydown', key: 'Tab' } as never);
		assert.notEqual(doc.documentElement.getAttribute('data-rr-kbd'), null, 'Tab sets keyboard mode');
		await act(() => root.unmount());
	});
});
