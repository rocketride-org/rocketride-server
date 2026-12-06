// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The Tokens pane's rows: everything the server's total holds is shown.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { customRows, resourceRows } from './tokenRows';
import type { TokenData } from './tokenRows';

/** A GPU run's tokens, as a status body carries them: the total is the sum of every member. */
const GPU_RUN: TokenData = { cpu_utilization: 12.5, cpu_memory: 3, gpu_inference: 168218, gpu_memory: 40.5, custom: { pages: 6, calls: 0 }, total: 168280 };

test('resourceRows: GPU inference is one of the four resources, between CPU memory and GPU memory', () => {
	assert.deepEqual(
		resourceRows(GPU_RUN).map((row) => [row.label, row.value]),
		[
			['CPU Usage', 12.5],
			['CPU Memory', 3],
			['GPU Inference', 168218],
			['GPU Memory', 40.5],
		]
	);
});

test('what the pane shows adds up to the total it shows', () => {
	const shown = [...resourceRows(GPU_RUN), ...customRows(GPU_RUN)].reduce((sum, row) => sum + (row.value ?? 0), 0);
	assert.equal(shown, GPU_RUN.total);
});

test('customRows: only a counter that holds tokens is shown, by name', () => {
	assert.deepEqual(customRows({ custom: { zebra: 2, pages: 6, calls: 0 } }), [
		{ id: 'custom:pages', label: 'pages', value: 6 },
		{ id: 'custom:zebra', label: 'zebra', value: 2 },
	]);
});

test('customRows: a status with no custom counters, or an older server that sends none, has no rows', () => {
	assert.deepEqual(customRows({ cpu_utilization: 1, total: 1 }), []);
	assert.deepEqual(customRows({ custom: {} }), []);
});

test('resourceRows: a figure the server did not send stays undefined, so its bar is not drawn', () => {
	const rows = resourceRows({ cpu_utilization: 1, total: 1 });
	assert.equal(rows.find((row) => row.id === 'gpu_inference')?.value, undefined);
});
