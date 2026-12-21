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
import { flipDelta } from './flip';

test('a middle glides centre to centre and never scales', () => {
	const d = flipDelta({ left: 0, top: 0, width: 100, height: 40 }, { left: 50, top: 10, width: 300, height: 60 }, 'mid');
	assert.deepEqual(d, { dx: -150, dy: -20, s: 1 });
});
