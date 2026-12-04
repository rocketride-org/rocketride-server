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
// TOOL SETTINGS — the builtin tools' setting declarations (PURE LEAF)
// =============================================================================
//
// The ONE source of truth for the tools' settings schemas, consumed by:
//   - builtins.tsx (stamps each manifest's `configuration`)
//   - the ext host's ConfigManager bridge (defaults; Phase 6)
//   - the VS Code settings webview (registry input; Phase 5)
//
// A pure .ts data leaf ON PURPOSE: the extension host compiles this module
// too, so nothing here may import React, components, or assets (builtins.tsx
// carries `.svg?url` imports the ext-host bundle cannot resolve — settings
// code must NEVER import it; it imports THIS).
//
// Key spelling stays `rocketride.pipeBuilder.*` (the historical cloud keys)
// so existing override values keep applying — nav labels are not keys: the
// section renders as "Pipelines" under the "Rocket Builder" group.
//
// Path settings are VIRTUAL-workspace-relative, shared by both hosts: the
// cloud maps `apps/` → its physical `.appdev` tree in its mount translation;
// VS Code resolves against the workspace folder.
// =============================================================================

import type { AppConfiguration, SettingSchema } from 'shell/src/components/workspace/types';
import type { SettingsContribution } from 'shell/src/components/workspace/settingsContributions';
import { BUILTIN_PIN_PREFIX } from 'shell/src/workspace/devToolPins';
import type { Grant } from '../modules/agent/grants';
import { DEFAULT_LIMITS, DEFAULT_MODEL_SETTING, type AgentLimits } from '../modules/agent/model';

/** The settings-nav group every DEV TOOL's section folds under. */
export const TOOL_SETTINGS_GROUP = { id: 'rocket-builder', label: 'Rocket Builder' } as const;

/**
 * The PRODUCT partition builtin tool settings store into
 * (`rocketride.pipeBuilder.workspace.json`). Builtins are host-resident —
 * they deliberately mint no partition files of their own; the same partition
 * already holds the product's prefs on both hosts (devToolPins et al.).
 */
export const TOOL_SETTINGS_OWNER = 'rocketride.pipeBuilder';

/**
 * The setting behind each "Always allow" grant: its key, its place on the settings page, and what it
 * says. Typed by Grant, so a new grant doesn't compile until it has a row, and the rows and the keys
 * rocket-ui reads (APPROVAL_SETTING_KEYS) both come from here.
 */
const GRANT_SETTINGS: Readonly<Record<Grant, { readonly key: string; readonly order: number; readonly description: string }>> = {
	schedules: {
		key: 'rocketride.pipeBuilder.agentAllowScheduleChanges',
		order: 11,
		description: 'Let the agent set, pause and resume deployment schedules without asking. Always allow on a card turns this on.',
	},
	deploymentToggles: {
		key: 'rocketride.pipeBuilder.agentAllowDeploymentToggles',
		order: 12,
		description: 'Let the agent turn deployments on and off without asking. Always allow on a card turns this on. Removing a deployment always asks.',
	},
	appUse: {
		key: 'rocketride.pipeBuilder.agentAllowAppUse',
		order: 13,
		description: 'Let the agent click and type in its own copy of your apps without asking. Always allow on a card turns this on.',
	},
	fileDeletes: {
		key: 'rocketride.pipeBuilder.agentAllowFileDeletes',
		order: 14,
		description: 'Let the agent delete files in your workspace without asking. Always allow on a card turns this on. Deleting a folder always asks.',
	},
	appDeploys: {
		key: 'rocketride.pipeBuilder.agentAllowAppDeploys',
		order: 15,
		description: 'Let the agent upload and build new versions of your apps without asking. Always allow on a card turns this on. Publishing an app always asks.',
	},
	runStops: {
		key: 'rocketride.pipeBuilder.agentAllowRunStops',
		order: 16,
		description: 'Let the agent stop pipeline runs its chat started without asking. Always allow on a card turns this on. Stopping any other run always asks.',
	},
	runRestarts: {
		key: 'rocketride.pipeBuilder.agentAllowRunRestarts',
		order: 17,
		description: 'Let the agent restart pipeline runs its chat started without asking. Always allow on a card turns this on. Restarting any other run always asks.',
	},
	profilingStarts: {
		key: 'rocketride.pipeBuilder.agentAllowProfilingStarts',
		order: 18,
		description: 'Let the agent start profiling the server without asking. Always allow on a card turns this on.',
	},
	profilingStops: {
		key: 'rocketride.pipeBuilder.agentAllowProfilingStops',
		order: 19,
		description: 'Let the agent stop profiling the server without asking. Always allow on a card turns this on.',
	},
	templateSaves: {
		key: 'rocketride.pipeBuilder.agentAllowTemplateSaves',
		order: 20,
		description: 'Let the agent save pipeline templates without asking, replacing any with the same id. Always allow on a card turns this on.',
	},
	templateDeletes: {
		key: 'rocketride.pipeBuilder.agentAllowTemplateDeletes',
		order: 21,
		description: 'Let the agent delete pipeline templates without asking. Always allow on a card turns this on.',
	},
	logSaves: {
		key: 'rocketride.pipeBuilder.agentAllowLogSaves',
		order: 22,
		description: 'Let the agent save run logs to your store without asking. Always allow on a card turns this on. Deleting a saved log always asks.',
	},
	sqlQueries: {
		key: 'rocketride.pipeBuilder.agentAllowSqlQueries',
		order: 23,
		description: 'Let the agent run SQL on the databases of pipelines it runs without asking, including SQL that changes data. Always allow on a card turns this on.',
	},
};

/** The keys of the agent's approval settings: the mode, and each grant's. rocket-ui's settings feed reads them by these. */
export const APPROVAL_SETTING_KEYS: Readonly<Record<'mode' | Grant, string>> = {
	mode: 'rocketride.pipeBuilder.agentApproval',
	...(Object.fromEntries(Object.entries(GRANT_SETTINGS).map(([grant, row]) => [grant, row.key])) as Record<Grant, string>),
};

/** The keys of the agent's turn limits. rocket-ui's settings feed reads them by these. */
export const AGENT_LIMIT_KEYS: Readonly<Record<keyof AgentLimits, string>> = {
	steps: 'rocketride.pipeBuilder.agentStepLimit',
	costUsd: 'rocketride.pipeBuilder.agentCostLimit',
};

/** The key of the model a new agent chat starts with. rocket-ui's settings feed reads it by this. */
export const AGENT_MODEL_KEY = 'rocketride.pipeBuilder.agentDefaultModel';

/** What each approval mode does, as the settings row and the chat's mode switch explain it. */
export const APPROVAL_MODE_TEXT: Readonly<Record<'ask' | 'auto', string>> = {
	ask: "Ask first: the agent waits for your OK before it publishes or deploys, submits for review, changes a deployment or a schedule, stops or restarts a pipeline run, sends data to a pipeline run its chat didn't start, saves or deletes a template or a run log, runs SQL, profiles the server, changes your dev team, deletes a file, or clicks or types in your app.",
	auto: "Don't ask: the agent does those without asking, except that it won't stop, restart or send data to a pipeline run its chat didn't start. Nothing judges the risk for you in this mode; it simply doesn't ask. Account, team and billing changes stay blocked.",
};

/** The pipelines tool's settings (section "Pipelines" under Rocket Builder). */
export const PIPELINES_TOOL_SETTINGS: AppConfiguration = {
	title: 'Pipelines',
	properties: {
		'rocketride.pipeBuilder.pipelineRestartBehavior': {
			type: 'string',
			enum: ['auto', 'manual', 'prompt'],
			enumDescriptions: [
				'Automatically restart when the .pipe changes',
				'Do not automatically restart',
				'Prompt to restart when .pipe changes',
			],
			default: 'prompt',
			order: 1,
			description: 'Behavior when a .pipe file changes while the pipeline is running.',
		},
		'rocketride.pipeBuilder.pipelineTTL': {
			type: 'integer',
			enum: [900, 1800, 3600, 14400, 28800, 0],
			enumDescriptions: ['15 minutes', '30 minutes', '1 hour', '4 hours', '8 hours', 'Run forever or until you stop it'],
			default: 900,
			order: 2,
			description: 'Default idle timeout before a running pipeline is shut down.',
		},
		'rocketride.pipeBuilder.pipelineTraceLevel': {
			type: 'string',
			enum: ['none', 'metadata', 'summary', 'full'],
			default: 'full',
			order: 3,
			description: 'Controls tracing verbosity for pipeline execution.',
		},
		'rocketride.pipeBuilder.taskArguments': {
			type: 'string',
			default: '',
			order: 4,
			description: 'Additional command-line arguments passed to each pipeline task.',
		},
		'rocketride.pipeBuilder.pipelineDebugOutput': {
			type: 'boolean',
			default: false,
			order: 5,
			description: 'Enable full debug output for pipeline tasks (--trace=debugOut).',
		},
		'rocketride.pipeBuilder.defaultPipelinePath': {
			type: 'string',
			default: 'pipelines',
			order: 6,
			description: 'Workspace-relative directory for new pipeline files.',
		},
		'rocketride.pipeBuilder.autoCommit': {
			type: 'boolean',
			default: true,
			order: 7,
			// Staging is the cloud workspace's mechanism — VS Code files are native.
			shells: ['saas', 'oss'],
			description: 'Write saved changes straight to your workspace on the server. Turn this off to review, diff, and commit changes yourself - saves (yours and the agent\'s) stay local until you commit them. Cloud workspaces only.',
		},
		// The agent's settings: it runs in the cloud builder only (its tool's manifest `shells`).
		[APPROVAL_SETTING_KEYS.mode]: {
			type: 'string',
			enum: ['ask', 'auto'],
			enumDescriptions: [APPROVAL_MODE_TEXT.ask, APPROVAL_MODE_TEXT.auto],
			default: 'ask',
			order: 8,
			shells: ['saas', 'oss'],
			description: 'Whether the agent asks before outward actions, deletes, and clicks or types in your apps, in every agent chat. In Ask first, each Always allow switch below turns off one kind of card. Account, team, member and billing changes are refused in both modes.',
		},
		[AGENT_LIMIT_KEYS.steps]: {
			type: 'number',
			default: DEFAULT_LIMITS.steps,
			order: 9,
			shells: ['saas', 'oss'],
			description: 'The most steps the agent takes in one turn. At the limit it pauses and asks; Continue starts a new turn with a fresh budget. 0 means no limit.',
		},
		[AGENT_LIMIT_KEYS.costUsd]: {
			type: 'number',
			default: DEFAULT_LIMITS.costUsd,
			order: 10,
			shells: ['saas', 'oss'],
			description: "The most one agent turn's model cost may reach, in US dollars, from the provider's token counts. At the limit it pauses and asks; Continue starts a new turn with a fresh budget. A request that comes back without counts is held at its likely size, so a turn can pass the limit by at most part of one request. 0 means no limit, and a model with no known price is counted at an assumed rate. Pipeline runs the agent starts use your credits separately and don't count toward this limit.",
		},
		...Object.fromEntries(Object.values(GRANT_SETTINGS).map(({ key, order, description }): [string, SettingSchema] => [key, { type: 'boolean', default: false, order, shells: ['saas', 'oss'], description }])),
		[AGENT_MODEL_KEY]: {
			type: 'string',
			default: DEFAULT_MODEL_SETTING,
			order: 24,
			shells: ['saas', 'oss'],
			description: 'The model a new agent chat starts with, as provider/model. The picker beside the chat box sets it for that chat and updates this. Existing chats keep their own model.',
		},
	},
};

/** The apps tool's settings (section "Apps" under Rocket Builder). */
export const APPS_TOOL_SETTINGS: AppConfiguration = {
	title: 'Apps',
	properties: {
		'rocketride.appdev.defaultAppPath': {
			type: 'string',
			default: 'apps',
			order: 1,
			description: 'Workspace-relative directory new apps are scaffolded into.',
		},
	},
};

/**
 * The builtin tools' settings CONTRIBUTIONS — the exact rows the cloud's
 * `registerBuiltinTool()` derives from the manifests, spelled once so a realm
 * that does not mount the tools (the VS Code settings webview) registers the
 * SAME sections: same appIds (`builtin.<tool>` — the pin spelling), same
 * Rocket Builder group, same product storage partition. Registration order
 * here matches builtins.tsx registration order (Apps before Pipelines).
 */
export const TOOL_SETTINGS_CONTRIBUTIONS: readonly SettingsContribution[] = [
	{
		appId: `${BUILTIN_PIN_PREFIX}apps`,
		name: 'Apps',
		group: TOOL_SETTINGS_GROUP,
		storageAppId: TOOL_SETTINGS_OWNER,
		configuration: APPS_TOOL_SETTINGS,
	},
	{
		appId: `${BUILTIN_PIN_PREFIX}pipelines`,
		name: 'Pipelines',
		group: TOOL_SETTINGS_GROUP,
		storageAppId: TOOL_SETTINGS_OWNER,
		configuration: PIPELINES_TOOL_SETTINGS,
	},
];
