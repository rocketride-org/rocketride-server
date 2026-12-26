// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { validateConfig } from 'shell';
import { withConstantMarkers } from './constantMarkers';
import type { IService } from '../types';

/** A tool node whose root constant `serverName` was "http" and is now "http2". */
const TOOL = {
	properties: [
		{ name: 'serverName', type: 'constant', default: 'http2', path: 'serverName' },
		{ name: 'mode', type: 'constant', default: 'Source', path: 'mode' },
		{ name: 'url', type: 'string', path: 'url' },
	],
} as unknown as IService;

test('a stored constant the node has since changed takes the node value, and the resolver accepts it', () => {
	// Saved by the canvas while the node's constant was "http": the resolver refuses it, and the panel has no field to remove it
	const stored = { serverName: 'http', mode: 'Source', url: 'https://example.com' };
	assert.deepEqual(
		validateConfig(TOOL, stored).map((problem) => problem.path),
		['serverName']
	);

	const config = withConstantMarkers(TOOL, stored);
	assert.deepEqual(config, { serverName: 'http2', mode: 'Source', url: 'https://example.com' });
	assert.deepEqual(validateConfig(TOOL, config), []);
	// The stored config itself is not changed
	assert.equal(stored.serverName, 'http');
});

test('a marker the config lacks is added, and every other stored key stays', () => {
	assert.deepEqual(withConstantMarkers(TOOL, { url: 'https://example.com', extra: 1 }), { url: 'https://example.com', extra: 1, serverName: 'http2', mode: 'Source' });
	assert.deepEqual(withConstantMarkers(TOOL, {}), { serverName: 'http2', mode: 'Source' });
	assert.deepEqual(withConstantMarkers(undefined, { url: 'x' }), { url: 'x' });
});

test('a stored root type stays as stored: the engine key, left to the pipeline checks', () => {
	const typed = { properties: [{ name: 'type', type: 'constant', default: 'webhook', path: 'type' }] } as unknown as IService;
	assert.deepEqual(withConstantMarkers(typed, { type: 'rocketride.webhook' }), { type: 'rocketride.webhook' });
	assert.deepEqual(withConstantMarkers(typed, { type: null }), { type: null });
	// Missing, it is backfilled like any marker
	assert.deepEqual(withConstantMarkers(typed, {}), { type: 'webhook' });
});
