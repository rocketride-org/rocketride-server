// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * The Tokens pane's rows: everything the server's total holds is shown.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';

import { breakableLabel, customRows, resourceRows, usageRows } from './tokenRows';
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

// =============================================================================
// USAGE (NOT CHARGED), R520
// =============================================================================

test('usageRows: a model is one row of its token counts, in a fixed order', () => {
	const rows = usageRows({
		'llm.output:openai:gpt-4o': 2210,
		'llm.input:openai:gpt-4o': 18234,
		'llm.cache_read:openai:gpt-4o': 900,
	});
	assert.deepEqual(rows, [
		{
			id: 'usage:llm:openai:gpt-4o',
			label: 'openai · gpt-4o',
			parts: [
				{ name: 'input', count: 18234 },
				{ name: 'output', count: 2210 },
				{ name: 'cache read', count: 900 },
			],
		},
	]);
});

test('usageRows: models sorted by label; a model name with colons stays whole', () => {
	const rows = usageRows({
		'llm.input:openai:ft:gpt-4o:acme': 5,
		'llm.input:anthropic:claude': 7,
		'llm.cache_write:anthropic:claude': 2,
	});
	assert.deepEqual(
		rows.map((row) => [row.label, row.parts.map((part) => part.name)]),
		[
			['anthropic · claude', ['input', 'cache write']],
			['openai · ft:gpt-4o:acme', ['input']],
		]
	);
});

test('usageRows: a name of another form is its own row, so nothing the server sends is hidden', () => {
	assert.deepEqual(usageRows({ 'llm.reasoning:openai:o3': 4, pages: 2 }), [
		{ id: 'usage:other:llm.reasoning:openai:o3', label: 'llm.reasoning:openai:o3', parts: [{ name: 'count', count: 4 }] },
		{ id: 'usage:other:pages', label: 'pages', parts: [{ name: 'count', count: 2 }] },
	]);
});

test('usageRows: nothing measured, a zero or bad figure, or an older server that sends no map, has no rows', () => {
	assert.deepEqual(usageRows(undefined), []);
	assert.deepEqual(usageRows({}), []);
	assert.deepEqual(usageRows({ 'llm.input:openai:gpt-4o': 0, 'llm.output:openai:gpt-4o': Number.NaN }), []);
});

test('usageRows: a caller who does not own the pipe gets provider rows, the model folded away', () => {
	assert.deepEqual(usageRows({ 'llm.input:deepseek': 120, 'llm.output:deepseek': 30, 'llm.input:openai': 5 }), [
		{
			id: 'usage:llm:deepseek',
			label: 'deepseek',
			parts: [
				{ name: 'input', count: 120 },
				{ name: 'output', count: 30 },
			],
		},
		{ id: 'usage:llm:openai', label: 'openai', parts: [{ name: 'input', count: 5 }] },
	]);
});

test('usageRows: a provider overflow is one row of its own', () => {
	assert.deepEqual(
		usageRows({ 'llm.input:openai:other': 9, 'llm.input:openai:gpt-4o': 1 }).map((row) => row.label),
		['openai · gpt-4o', 'openai · other']
	);
});

test('breakableLabel: a model id gets a break after each separator, so it wraps inside the label column', () => {
	assert.equal(breakableLabel('openai · ft:gpt-4o:acme'), 'openai · ft:\u200bgpt-\u200b4o:\u200bacme');
	assert.equal(breakableLabel('deepseek').includes('\u200b'), false);
	// An id with no separator at all still breaks, every 24 characters
	assert.equal(breakableLabel('x'.repeat(60)), 'x'.repeat(24) + '\u200b' + 'x'.repeat(24) + '\u200b' + 'x'.repeat(12));
});

test('usageRows: a raw name never shares a row id with a grouped row', () => {
	const ids = usageRows({ 'llm.input:openai:gpt-4o': 5, 'llm:openai:gpt-4o': 2 }).map((row) => row.id);
	assert.equal(new Set(ids).size, ids.length);
});

test('breakableLabel: a break never falls inside a surrogate pair (F81)', () => {
	// 23 letters and an emoji (two UTF-16 units): the 24th character is the emoji, kept whole
	const label = 'a'.repeat(23) + '\u{1F600}' + 'b'.repeat(5);
	const broken = breakableLabel(label);
	assert.equal(broken, 'a'.repeat(23) + '\u{1F600}' + '​' + 'b'.repeat(5));
	assert.equal(broken.replace(/\u200b/g, ''), label);
	assert.equal(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/.test(broken), false);
});
