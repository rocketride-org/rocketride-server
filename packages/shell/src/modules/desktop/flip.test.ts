// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's glide (flip.ts). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { flipDelta, isStill, lookChanged, type FlipState } from './flip';

const BASE: FlipState = { composed: true, style: 'cards', planOpen: true };

test('the Day 1 look, the tile style or the plan box changing glides; nothing else does', () => {
	assert.equal(lookChanged(BASE, { ...BASE, composed: false }), true);
	assert.equal(lookChanged(BASE, { ...BASE, style: 'icons' }), true);
	assert.equal(lookChanged(BASE, { ...BASE, planOpen: false }), true);
	assert.equal(lookChanged(BASE, { ...BASE }), false);
});

test('a box glides from its old top left, scaled by its width', () => {
	const d = flipDelta({ left: 10, top: 20, width: 200, height: 80 }, { left: 110, top: 70, width: 400, height: 120 }, 'box');
	assert.deepEqual(d, { dx: -100, dy: -50, s: 0.5 });
});

test('a middle glides centre to centre and never scales', () => {
	const d = flipDelta({ left: 0, top: 0, width: 100, height: 40 }, { left: 50, top: 10, width: 300, height: 60 }, 'mid');
	assert.deepEqual(d, { dx: -150, dy: -20, s: 1 });
});

test('under half a pixel and half a percent is still', () => {
	assert.equal(isStill({ dx: 0.49, dy: -0.49, s: 1.004 }), true);
	assert.equal(isStill({ dx: 0.5, dy: 0, s: 1 }), false);
	assert.equal(isStill({ dx: 0, dy: 0, s: 0.995 }), false);
});
