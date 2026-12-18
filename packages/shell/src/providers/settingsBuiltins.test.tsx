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
 * node:test suite for the shell's built-in settings sources: with only the
 * shell's built-ins loaded (no app module, no connection) the realm lists
 * the one Agent Connections section at order 25, between Account and
 * Integrations, in no group; a Settings link naming no agent (the server's
 * TASK_AUTH_REQUIRED `authUrl`) names that section, whose page is the Agent
 * Connections content with its count; and one naming an agent, a section no
 * longer listed, opens that same page on the settings page. The stylesheets
 * the settings page's imports pull in load as nothing here, as a bundler
 * would load them as CSS. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

import { SidebarMenu } from '../components/sidebar-menu/SidebarMenu';
import { buildSettingsNav } from '../components/workspace/settingsNav';
import { getRegisteredSettingsSections, onRegisteredSettingsSectionsChanged, registerSettingsSections } from '../components/workspace/settingsSections';
import { AGENT_CONNECTIONS_SOURCE_ID, AgentConnectionsPage, agentConnectionsSource } from '../modules/agent-connections/AgentConnectionsSettings';
import { createMemoryAgentConnectionsApi } from '../modules/agent-connections/memoryApi';
import { sampleFor } from '../modules/agent-connections/sampleWorkspace';
import { AGENT_CONNECTIONS_ORDER, AGENT_CONNECTIONS_TITLE, createAgentConnectionsStore } from '../modules/agent-connections/store';
import { splitSettingsLink } from '../util/settingsLink';
import { find, shallow } from '../util/testShallow';
import type { SettingsPageProps } from './SettingsProvider';
import './settingsBuiltins';

// =============================================================================
// FIXTURES
// =============================================================================

/** A server's TASK_AUTH_REQUIRED `authUrl` when the refusal names no agent (types.connections_url). */
const LANDING_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents';

/** The same link when the refusal names the agent `dev:docBrain`. */
const AGENT_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain';

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE BUILT-IN SECTION
// =============================================================================

test('with only the shell loaded, Settings lists the one Agent Connections section at order 25, in no group', () => {
	// The shell registered it as its built-ins loaded: no app module, no connection, so nothing counted yet
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, title: section.title, group: section.group, order: section.order, count: section.count })),
		[{ id: CONNECTIONS_LANDING_SECTION, title: 'Agent Connections', group: undefined, order: 25, count: undefined }],
	);
	assert.equal(AGENT_CONNECTIONS_TITLE, 'Agent Connections');
	assert.equal(AGENT_CONNECTIONS_ORDER, 25);

	// In the page's nav: a top-level entry of its own, after Account (10), before Integrations (30)
	const nav = buildSettingsNav([{ id: 'account:profile', title: 'Profile', group: { id: 'account', label: 'Account' }, order: 10 }, { id: 'integrations', title: 'Integrations', order: 30 }, ...sections]);
	assert.deepEqual(
		nav.entries.map((entry) => [entry.id, entry.label, entry.children]),
		[
			['group:account', 'Account', [{ id: 'account:profile', label: 'Profile' }]],
			[CONNECTIONS_LANDING_SECTION, 'Agent Connections', undefined],
			['integrations', 'Integrations', undefined],
		],
	);

	// A settings page listening loads it over the realm's own client: none yet, so its page says so
	const stopListening = onRegisteredSettingsSectionsChanged(() => undefined);
	try {
		assert.match(renderToStaticMarkup(<>{getRegisteredSettingsSections()[0].render()}</>), /Not connected/);
	} finally {
		stopListening();
	}
});

// =============================================================================
// THE SETTINGS LINK
// =============================================================================

test('a Settings link naming no agent opens the Agent Connections section, its count the uses needing the person', async () => {
	// The link names the section the shell always lists
	assert.equal(splitSettingsLink(LANDING_QUERY).section, CONNECTIONS_LANDING_SECTION);
	assert.equal(CONNECTIONS_LANDING_SECTION, 'agent-connections:agents');
	assert.ok(getRegisteredSettingsSections().some((candidate) => candidate.id === CONNECTIONS_LANDING_SECTION));

	// The group over the sample workspace. One group per realm: its source has the built-in's id, so it replaces
	// it while the test runs
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')) });
	await store.reload();
	const source = agentConnectionsSource(store);
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);
	const unregister = registerSettingsSections(source);
	try {
		// The link's section is the group's one section, and the only one listed
		const sections = getRegisteredSettingsSections();
		assert.equal(sections.length, 1);
		const opened = sections.find((candidate) => candidate.id === splitSettingsLink(LANDING_QUERY).section);
		assert.ok(opened);
		assert.equal(opened.title, 'Agent Connections');
		assert.equal(opened.group, undefined);
		assert.equal(opened.order, 25);
		// Embed needs Setup and Write sheet needs Allow: two, in the error tone
		assert.equal(opened.count, 2);
		assert.equal(opened.severity, 'error');

		// Opened, it draws the content: what needs the person, then every service
		const page = renderToStaticMarkup(<>{opened.render()}</>);
		assert.match(page, /Needs your attention/);
		assert.match(page, /Write sheet/);
		assert.match(page, /Embed/);
		assert.match(page, /Qdrant/);
	} finally {
		unregister();
	}
});

test('a Settings link naming an agent opens the Agent Connections page, though no section of its own is listed', async () => {
	// The link names the agent's section, which the shell no longer lists
	const { section } = splitSettingsLink(AGENT_QUERY);
	assert.equal(section, agentConnectionsSection('dev:docBrain'));
	assert.equal(section, 'agent-connections:agent:dev%3AdocBrain');

	// The group over the sample workspace, in place of the built-in while the test runs
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')) });
	await store.reload();
	const unregister = registerSettingsSections(agentConnectionsSource(store));
	try {
		assert.equal(getRegisteredSettingsSections().some((candidate) => candidate.id === section), false);

		// The settings page opened at the link, with another section before it (a host's General)
		const { SettingsPage } = await import('./SettingsProvider');
		const page = shallow(SettingsPage as (props: SettingsPageProps) => React.ReactElement, {
			registry: { sections: [], schemas: new Map(), defaults: {} },
			overrides: {},
			updateSetting: () => undefined,
			extraSections: [{ id: 'general', title: 'General', order: 5, render: () => React.createElement('span', null, 'General') }],
			initialSectionId: section!,
		});
		const tree = page.render();

		// The nav marks Agent Connections, and its page is the one drawn: the content over this store
		assert.equal((find(tree, (element) => element.type === SidebarMenu)?.props as { activeId: string }).activeId, CONNECTIONS_LANDING_SECTION);
		const drawn = find(tree, (element) => element.type === AgentConnectionsPage);
		assert.ok(drawn, 'the Agent Connections page is not drawn');
		assert.equal((drawn.props as { store: unknown }).store, store);
		assert.match(renderToStaticMarkup(drawn), /Needs your attention/);
	} finally {
		unregister();
	}
});
