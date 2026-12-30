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
// TOOL SETTINGS CONTRIBUTIONS — the builtin tools' settings sections
// =============================================================================
//
// Split from toolSettings.ts because it needs a VALUE from 'shell' (the pin
// prefix): toolSettings.ts is imported by the VS Code extension host, whose
// bundle cannot take the shell barrel; this module is imported only by
// realms that already load the shell (the VS Code settings webview).
// =============================================================================

import { BUILTIN_PIN_PREFIX, type SettingsContribution } from 'shell';
import { AGENT_TOOL_SETTINGS, APPS_TOOL_SETTINGS, PIPELINES_TOOL_SETTINGS, TOOL_SETTINGS_GROUP, TOOL_SETTINGS_OWNER } from './toolSettings';

/**
 * The builtin tools' settings CONTRIBUTIONS — the exact rows the cloud's
 * `registerBuiltinTool()` derives from the manifests, spelled once so a realm
 * that does not mount the tools (the VS Code settings webview) registers the
 * SAME sections: same appIds (`builtin.<tool>` — the pin spelling), same
 * shells, same RocketRide group, same product storage partition. Registration
 * order here matches builtins.tsx registration order (Assistant, then Apps,
 * then Pipelines). The Assistant row serves the cloud shells only, as the
 * Agent tool's manifest does, so the VS Code page registers it and draws
 * nothing for it.
 */
export const TOOL_SETTINGS_CONTRIBUTIONS: readonly SettingsContribution[] = [
	{
		appId: `${BUILTIN_PIN_PREFIX}agent`,
		name: 'Agent',
		shells: ['saas', 'oss'],
		group: TOOL_SETTINGS_GROUP,
		storageAppId: TOOL_SETTINGS_OWNER,
		configuration: AGENT_TOOL_SETTINGS,
	},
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
