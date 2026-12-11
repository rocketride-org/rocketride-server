// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The GPU utilization series: a reading draws, an absent reading gaps.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { gpuPercentSeries } from './gpuSeries';
import type { StatusDataPoint } from './types';

/** A window point at a moment, with a GPU reading or (undefined) without one. */
const point = (gpuPercent?: number): StatusDataPoint => ({ timestamp: 0, totalDelta: 0, failedDelta: 0, gpuPercent });

test('gpuPercentSeries: a point with no reading gaps, beside points that have one', () => {
	assert.deepEqual(gpuPercentSeries([point(50), point(undefined), point(70)]), [50, null, 70]);
});

test('gpuPercentSeries: a reading of zero is the zero it measured, not a gap', () => {
	assert.deepEqual(gpuPercentSeries([point(0)]), [0]);
});

test('gpuPercentSeries: a window where nothing was ever read is every point a gap', () => {
	assert.deepEqual(gpuPercentSeries([point(undefined), point(undefined)]), [null, null]);
});
