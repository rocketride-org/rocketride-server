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

import * as openNode from './openNodeRequest';
import { requestOpenNode, takeOpenNode, watchOpenNode } from './openNodeRequest';

test('whether the pipeline open now has a node: by its id among the components; nothing to read is no node', () => {
	const has = (project: unknown, nodeId: string): unknown => (openNode as { pipelineHasNode?: (project: unknown, nodeId: string) => boolean }).pipelineHasNode?.(project, nodeId);
	const project = {
		project_id: 'docs',
		components: [
			{ id: 'db_1', provider: 'mysql' },
			{ id: 'llm_1', provider: 'llm_anthropic' },
		],
	};
	assert.equal(has(project, 'db_1'), true);
	assert.equal(has(project, 'db_2'), false, 'a node only a published version has');
	assert.equal(has({ project_id: 'docs' }, 'db_1'), false);
	// A node moved into a group: the group's own pipeline holds it
	const grouped = { project_id: 'docs', components: [{ id: 'group_1', provider: 'group', config: { pipeline: { components: [{ id: 'db_1', provider: 'mysql' }] } } }] };
	assert.equal(has(grouped, 'db_1'), true, 'a node inside a group');
	assert.equal(has(null, 'db_1'), false);
});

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
