// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * SettingsProvider's own import graph registers the Agent Connections group.
 *
 * Every Settings host (the cloud's overlay, VS Code's Settings tab) mounts
 * SettingsProvider, and the group is registered by a module it imports for
 * that alone (`settingsBuiltins`). This loads the provider itself, as a host
 * does, and finds the group registered: no app module loaded, nothing
 * registered by hand. The stylesheets its imports pull in (DataGrid's
 * Tabulator theme) load as nothing here, as a bundler would load them as CSS.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';

// =============================================================================
// FIXTURES
// =============================================================================

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE PROVIDER'S IMPORT
// =============================================================================

test('loading SettingsProvider, as every Settings host does, registers the Agent Connections group at order 25', async () => {
	// Step 1: nothing is registered before the provider loads
	const { getRegisteredSettingsSections } = await import('../components/workspace/settingsSections');
	assert.deepEqual(getRegisteredSettingsSections(), []);

	// Step 2: the provider's own imports register the group
	await import('./SettingsProvider');
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, group: section.group?.label, order: section.order })),
		[{ id: CONNECTIONS_LANDING_SECTION, group: 'Agent Connections', order: 25 }],
	);
});
