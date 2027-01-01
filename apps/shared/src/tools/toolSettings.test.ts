// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// TOOL SETTINGS — which section holds which setting
// =============================================================================
//
// The keys are spelled out, not read back from the constants: a stored value
// is found by its key, so a renamed key is a lost setting, and this suite is
// where a rename shows.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AppConfiguration } from 'shell/core';
import { AGENT_MEDIA_KEYS, AGENT_MODEL_KEY, AGENT_TOOL_SETTINGS, APPROVAL_SETTING_KEYS, APPS_TOOL_SETTINGS, PIPELINES_TOOL_SETTINGS } from './toolSettings';

/** The agent's settings, in the order the Assistant section shows them. */
const ASSISTANT_KEYS = [
	'rocketride.pipeBuilder.agentApproval',
	'rocketride.pipeBuilder.agentAllowScheduleChanges',
	'rocketride.pipeBuilder.agentAllowDeploymentToggles',
	'rocketride.pipeBuilder.agentAllowAppUse',
	'rocketride.pipeBuilder.agentAllowFileDeletes',
	'rocketride.pipeBuilder.agentAllowAppDeploys',
	'rocketride.pipeBuilder.agentAllowRunStops',
	'rocketride.pipeBuilder.agentAllowRunRestarts',
	'rocketride.pipeBuilder.agentAllowProfilingStarts',
	'rocketride.pipeBuilder.agentAllowProfilingStops',
	'rocketride.pipeBuilder.agentAllowTemplateSaves',
	'rocketride.pipeBuilder.agentAllowTemplateDeletes',
	'rocketride.pipeBuilder.agentAllowLogSaves',
	'rocketride.pipeBuilder.agentAllowSqlQueries',
	'rocketride.pipeBuilder.agentAllowMediaGenerations',
	'rocketride.pipeBuilder.agentDefaultModel',
	'rocketride.pipeBuilder.agentImageModel',
	'rocketride.pipeBuilder.agentAudioModel',
	'rocketride.pipeBuilder.agentVideoModel',
];

/** The pipeline settings, in the order the Pipelines section shows them. */
const PIPELINES_KEYS = [
	'rocketride.pipeBuilder.pipelineRestartBehavior',
	'rocketride.pipeBuilder.pipelineTTL',
	'rocketride.pipeBuilder.pipelineTraceLevel',
	'rocketride.pipeBuilder.taskArguments',
	'rocketride.pipeBuilder.pipelineDebugOutput',
	'rocketride.pipeBuilder.defaultPipelinePath',
	'rocketride.pipeBuilder.autoCommit',
];

/**
 * A section's keys in the order the settings page draws them: by `order`, then as declared (the registry's sort).
 *
 * @param configuration - The section's settings.
 * @returns Its keys, as drawn.
 */
function drawnKeys(configuration: AppConfiguration): string[] {
	return Object.entries(configuration.properties)
		.sort(([, a], [, b]) => (a.order ?? Number.MAX_SAFE_INTEGER) - (b.order ?? Number.MAX_SAFE_INTEGER))
		.map(([key]) => key);
}

test('the Assistant section holds exactly the agent settings, in their order, under their stored keys', () => {
	assert.equal(AGENT_TOOL_SETTINGS.title, 'Assistant');
	assert.deepEqual(drawnKeys(AGENT_TOOL_SETTINGS), ASSISTANT_KEYS);
});

test('the Pipelines section holds exactly the seven pipeline settings, in their order', () => {
	assert.equal(PIPELINES_TOOL_SETTINGS.title, 'Pipelines');
	assert.deepEqual(drawnKeys(PIPELINES_TOOL_SETTINGS), PIPELINES_KEYS);
});

test('no setting is in two sections', () => {
	const sections = [AGENT_TOOL_SETTINGS, PIPELINES_TOOL_SETTINGS, APPS_TOOL_SETTINGS];
	const keys = sections.flatMap((section) => Object.keys(section.properties));
	assert.equal(new Set(keys).size, keys.length);
});

test('every key rocket-ui reads the agent settings by is a row of the Assistant section', () => {
	const read = [...Object.values(APPROVAL_SETTING_KEYS), AGENT_MODEL_KEY, ...Object.values(AGENT_MEDIA_KEYS)];
	assert.deepEqual([...read].sort(), Object.keys(AGENT_TOOL_SETTINGS.properties).sort());
});

test('every Assistant row serves the cloud shells only, so VS Code draws no Assistant section', () => {
	for (const [key, schema] of Object.entries(AGENT_TOOL_SETTINGS.properties)) {
		assert.deepEqual(schema.shells, ['saas', 'oss'], key);
	}
});
