// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { registerBuiltinTools } from './builtins';
import { BUILTIN_TOOL_IDS } from './builtinIds';
import { getBuiltinTools, getBuiltinTool, isBuiltinTool } from './core/registry';
import { AGENT_TOOL_SETTINGS, TOOL_SETTINGS_GROUP, TOOL_SETTINGS_OWNER } from './toolSettings';
import { TOOL_SETTINGS_CONTRIBUTIONS } from './toolSettingsContributions';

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
});

test('the Agent tool carries the Assistant settings, for the cloud shells only', () => {
	registerBuiltinTools();
	const agent = getBuiltinTool('agent');
	assert.ok(agent, 'the Agent is registered');
	assert.equal(agent.manifest.configuration, AGENT_TOOL_SETTINGS);
	assert.deepEqual(agent.manifest.shells, ['saas', 'oss']);
});

test("the VS Code page's settings rows are the rows registering the tools derives, in registration order", () => {
	registerBuiltinTools();
	// step: what registerBuiltinTool registers for each builtin that declares a configuration (core/registry.ts)
	const derived = getBuiltinTools()
		.filter((tool) => tool.manifest.configuration)
		.map(({ manifest }) => ({
			appId: manifest.id,
			name: manifest.name,
			...(manifest.shells ? { shells: manifest.shells } : {}),
			group: TOOL_SETTINGS_GROUP,
			storageAppId: TOOL_SETTINGS_OWNER,
			configuration: manifest.configuration,
		}));
	assert.deepEqual(TOOL_SETTINGS_CONTRIBUTIONS, derived);
	assert.deepEqual(
		TOOL_SETTINGS_CONTRIBUTIONS.map((row) => row.configuration.title),
		['Assistant', 'Apps', 'Pipelines']
	);
});
