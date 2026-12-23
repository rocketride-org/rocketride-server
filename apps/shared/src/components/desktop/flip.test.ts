// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's glide (flip.ts). Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { flipDelta, planMorph } from './flip';

test('a middle glides centre to centre and never scales', () => {
	const d = flipDelta({ left: 0, top: 0, width: 100, height: 40 }, { left: 50, top: 10, width: 300, height: 60 }, 'mid');
	assert.deepEqual(d, { dx: -150, dy: -20, s: 1 });
});

test('a new piece rides with the piece before it, scaled by the tile scale', () => {
	// The 6th icon moves from (100, 50) at 94px to (10, 20) at 64px; the 7th is new, 80px right of it
	const first = new Map([['icon:f', { box: { left: 100, top: 50, width: 94, height: 94 }, kind: 'box' as const }]]);
	const last = new Map([
		['icon:f', { box: { left: 10, top: 20, width: 64, height: 64 }, kind: 'box' as const }],
		['icon:g', { box: { left: 90, top: 20, width: 64, height: 64 }, kind: 'box' as const }],
	]);
	const g = planMorph(first, last, 'main').steps.find((s) => s.key === 'icon:g');
	// Starts where it would have sat beside the 6th in the old layout (80 * 94/64 right of x100, so x217.5), at the old size
	assert.equal(g?.frames[0].transform, 'translate(127.5px, 30px) scale(1.4688)');
	assert.equal(g?.frames[0].opacity, 0);
	assert.equal(g?.frames[1].offset, 0.55);
});
