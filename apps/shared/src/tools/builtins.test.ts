// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { registerBuiltinTools } from './builtins';
import { AGENT_PIN_ID, BUILTIN_TOOL_IDS } from './builtinIds';
import { getBuiltinTools, isBuiltinTool } from './core/registry';

test('the builtin catalog is the four built-ins, the Agent first', () => {
	registerBuiltinTools();
	const ids = getBuiltinTools().map((tool) => tool.descriptor.id);

	assert.equal(isBuiltinTool('agent'), true);
	assert.equal(isBuiltinTool('builtin.agent'), true);
	assert.deepEqual(ids, ['agent', 'apps', 'nodes', 'pipelines']);
});

test('every registered builtin is named by the pure id leaf, in registration order, its manifest id its module-list entry', () => {
	registerBuiltinTools();
	assert.deepEqual(
		getBuiltinTools().map((tool) => tool.manifest.id),
		Object.values(BUILTIN_TOOL_IDS).map((id) => `builtin.${id}`)
	);
	assert.equal(AGENT_PIN_ID, 'builtin.agent');
});
