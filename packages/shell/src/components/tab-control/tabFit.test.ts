// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { fitTabs } from './tabFit';

// Five 50px tabs: all five need 258px (four 2px gaps); the chevron takes 24px.
const widths = [50, 50, 50, 50, 50];

test('every tab shows when the strip is wide enough', () => {
	assert.deepEqual(fitTabs(widths, 258, 4), [0, 1, 2, 3, 4]);
});

test('an overflowing strip shows the leading tabs that fit beside the chevron', () => {
	assert.deepEqual(fitTabs(widths, 180, 1), [0, 1, 2]);
	assert.deepEqual(fitTabs(widths, 180, -1), [0, 1, 2]);
});

test('an active tab past the fit stays visible in place of a leading tab', () => {
	assert.deepEqual(fitTabs(widths, 180, 4), [0, 1, 4]);
	assert.deepEqual(fitTabs([50, 50, 120], 180, 2), [2]);
});

test('one tab always shows, even when nothing fits', () => {
	assert.deepEqual(fitTabs(widths, 30, -1), [0]);
	assert.deepEqual(fitTabs(widths, 30, 3), [3]);
});
