// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for a request to open a node from outside its canvas: heard
 * as it is made, taken once by its own pipeline's canvas, waiting for a canvas
 * not yet drawn. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { requestOpenNode, takeOpenNode, watchOpenNode } from './openNodeRequest';

test('a request is heard as it is made, and taken once, by its own pipeline only', () => {
	const heard: string[] = [];
	const stop = watchOpenNode((request) => heard.push(`${request.projectId}/${request.nodeId}`));
	requestOpenNode({ projectId: 'docs', nodeId: 'db_2' });
	stop();
	requestOpenNode({ projectId: 'docs', nodeId: 'db_3' });
	assert.deepEqual(heard, ['docs/db_2'], 'heard while watched only');
	// The newer request replaced the older; another pipeline cannot take it
	assert.equal(takeOpenNode('other'), undefined);
	assert.equal(takeOpenNode(undefined), undefined);
	assert.equal(takeOpenNode('docs'), 'db_3');
	assert.equal(takeOpenNode('docs'), undefined, 'answered once');
});
