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
 * SettingsProvider's own import graph registers the Agent Connections
 * section, and the settings page opens the section a link names: itself
 * when listed, else its family's section (`agent-connections:agent:<key>`
 * opens Agent Connections), else the first section.
 *
 * Every Settings host (the cloud's overlay, VS Code's Settings tab) mounts
 * SettingsProvider, and the group is registered by a module it imports for
 * that alone (`settingsBuiltins`). This loads the provider itself, as a host
 * does, and finds the group registered: no app module loaded, nothing
 * registered by hand. The stylesheets its imports pull in (DataGrid's
 * Tabulator theme) load as nothing here, as a bundler would load them as CSS.
 * The page is drawn by a shallow render (util/testShallow). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

import { SidebarMenu } from '../components/sidebar-menu/SidebarMenu';
import { find, shallow } from '../util/testShallow';
import type { SettingsPageProps } from './SettingsProvider';

// =============================================================================
// FIXTURES
// =============================================================================

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE PROVIDER'S IMPORT
// =============================================================================

test('loading SettingsProvider, as every Settings host does, registers the Agent Connections section at order 25', async () => {
	// Step 1: nothing is registered before the provider loads
	const { getRegisteredSettingsSections } = await import('../components/workspace/settingsSections');
	assert.deepEqual(getRegisteredSettingsSections(), []);

	// Step 2: the provider's own imports register it: one section, in no group
	await import('./SettingsProvider');
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, title: section.title, group: section.group, order: section.order })),
		[{ id: CONNECTIONS_LANDING_SECTION, title: 'Agent Connections', group: undefined, order: 25 }],
	);
});

// =============================================================================
// THE SECTION A LINK OPENS
// =============================================================================

/**
 * The section the settings page opens for a linked id, as its nav marks it
 * active: the page drawn with no schema sections, the host's own rich
 * sections first (General, Billing), then the registered Agent Connections.
 *
 * @param initialSectionId - The id the link names.
 * @returns The active nav id.
 */
async function opened(initialSectionId: string): Promise<string> {
	const { SettingsPage } = await import('./SettingsProvider');
	/** A host's rich section that draws only its name. */
	const rich = (id: string, title: string) => ({ id, title, order: 5, render: () => React.createElement('span', null, title) });
	const page = shallow(SettingsPage as (props: SettingsPageProps) => React.ReactElement, {
		registry: { sections: [], schemas: new Map(), defaults: {} },
		overrides: {},
		updateSetting: () => undefined,
		extraSections: [rich('general', 'General'), rich('billing', 'Billing')],
		initialSectionId,
	});
	const nav = find(page.render(), (element) => element.type === SidebarMenu);
	assert.ok(nav, 'no nav');
	return (nav.props as { activeId: string }).activeId;
}

test('a linked section that is listed opens as it is', async () => {
	assert.equal(await opened(CONNECTIONS_LANDING_SECTION), CONNECTIONS_LANDING_SECTION);
	assert.equal(await opened('billing'), 'billing');
});

test('a linked id no section has opens its family’s section: the id up to its first ":" is a section, or begins one', async () => {
	// The server's link for one agent: the Agent Connections section (`agent-connections:agents`)
	assert.equal(await opened(agentConnectionsSection('dev:docBrain')), CONNECTIONS_LANDING_SECTION);
	assert.equal(await opened('agent-connections:anything'), CONNECTIONS_LANDING_SECTION);
	// A family whose section id is the family itself
	assert.equal(await opened('billing:invoice:7'), 'billing');
});

test('a linked id with no kin falls back to the first section, as before', async () => {
	assert.equal(await opened('nothing:here'), 'general');
	assert.equal(await opened('nothing'), 'general');
	// A family name that only begins a section id, with no ":" after it, is no kin
	assert.equal(await opened('agent:x'), 'general');
});
