// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for PopupRow: a row that does something is a button to a
 * screen reader and a stop for Tab; a row that does nothing is neither. Drawn
 * by a static render (what a screen reader gets). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { PopupRow } from './PopupRow';

describe('PopupRow', () => {
	it('a row with an action is a button and a stop for Tab', () => {
		const html = renderToStaticMarkup(<PopupRow onClick={() => undefined}>Rename</PopupRow>);
		assert.match(html, /^<div[^>]* role="button"/);
		assert.match(html, /^<div[^>]* tabindex="0"/);
	});

	it('a row with no action is neither', () => {
		const html = renderToStaticMarkup(<PopupRow>Rename</PopupRow>);
		assert.doesNotMatch(html, /role=/);
		assert.doesNotMatch(html, /tabindex=/);
	});
});
