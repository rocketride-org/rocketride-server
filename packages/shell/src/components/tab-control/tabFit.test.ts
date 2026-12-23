// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createTabFocus, fitTabs } from './tabFit';

test('an active tab past the fit stays visible in place of a leading tab', () => {
	// Five 50px tabs need 258px (four 2px gaps); the chevron takes 24px.
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 1), [0, 1, 2]);
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 3), [0, 1, 3]);
	assert.deepEqual(fitTabs([50, 50, 50, 50, 50], 180, 4), [0, 1, 4]);
});

const doc: { activeElement: unknown; body: unknown } = { activeElement: null, body: {} };
const el = (): { focus: () => void } => {
	const node = { focus: () => (doc.activeElement = node) };
	return node;
};

test('an arrow onto a tab that only shows after the render gets focus then', () => {
	const [a, b] = [el(), el()];
	const focus = createTabFocus();
	a.focus();
	focus.focusTab(['a', 'b'], [a, null], 1);
	focus.afterRender(['a', 'b'], [a, b], doc);
	assert.equal(doc.activeElement, b);

	// The re-render hid the tab that had focus, so focus fell to the body.
	focus.focusTab(['a', 'b'], [a, null], 1);
	doc.activeElement = doc.body;
	focus.afterRender(['a', 'b'], [a, b], doc);
	assert.equal(doc.activeElement, b);
});
