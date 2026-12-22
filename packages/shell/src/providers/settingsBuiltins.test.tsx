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
 * Integrations, in no group and with no count (the Workspace and Requests
 * sources the shell registers beside it list nothing with no cloud account
 * signed in); its page is the Agent
 * Connections list over the realm's connections; and a Settings link to the
 * landing section (the server's TASK_AUTH_REQUIRED `authUrl`) opens it on the
 * settings page. The stylesheets the settings page's imports pull in load as
 * nothing here, as a bundler would load them as CSS. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import type { ConsentListing } from 'rocketride';

import { SidebarMenu } from '../components/sidebar-menu/SidebarMenu';
import { buildSettingsNav } from '../components/workspace/settingsNav';
import { getRegisteredSettingsSections } from '../components/workspace/settingsSections';
import { AgentConnections } from '../modules/agent-connections/AgentConnections';
import { AGENT_CONNECTIONS_SOURCE_ID, agentConnectionsSource } from '../modules/agent-connections/AgentConnectionsSettings';
import { AGENT_CONNECTIONS_ORDER, AGENT_CONNECTIONS_TITLE } from '../modules/agent-connections/store';
import { realmConnectionsStore } from '../modules/agent-connections/useConnections';
import type { IConsentApi } from '../modules/connection-consent/api';
import { createConsentStore } from '../modules/connection-consent/store';
import { splitSettingsLink } from '../util/settingsLink';
import { find, shallow } from '../util/testShallow';
import type { SettingsPageProps } from './SettingsProvider';
import './settingsBuiltins';

// =============================================================================
// FIXTURES
// =============================================================================

/** A server's TASK_AUTH_REQUIRED `authUrl` (types.connections_url): the landing section. */
const LANDING_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents';

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE BUILT-IN SECTION
// =============================================================================

test('with only the shell loaded, Settings lists the one Agent Connections section at order 25, in no group, with no count', () => {
	// The shell registered it as its built-ins loaded: no app module, no connection.
	// Workspace and Requests are registered too, and list nothing with no cloud account signed in
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, title: section.title, group: section.group, order: section.order, count: section.count, severity: section.severity })),
		[{ id: CONNECTIONS_LANDING_SECTION, title: 'Agent Connections', group: undefined, order: 25, count: undefined, severity: undefined }],
	);
	assert.equal(CONNECTIONS_LANDING_SECTION, 'agent-connections:agents');
	assert.equal(AGENT_CONNECTIONS_TITLE, 'Agent Connections');
	assert.equal(AGENT_CONNECTIONS_ORDER, 25);
	// No icon: the entry is its title alone
	assert.equal(sections[0].icon, undefined);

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
});

test('the source is the shell’s one section, the same between reads; its page is the Agent Connections list', async () => {
	const source = agentConnectionsSource();
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);
	assert.equal(AGENT_CONNECTIONS_SOURCE_ID, 'agent-connections');
	const sections = source.getSections();
	assert.equal(source.getSections(), sections);
	assert.deepEqual(
		sections.map((section) => [section.id, section.title, section.order, section.count]),
		[[CONNECTIONS_LANDING_SECTION, 'Agent Connections', 25, undefined]],
	);

	// The page is the list
	const page = sections[0].render();
	assert.ok(React.isValidElement(page));
	assert.equal(page.type, AgentConnections);

	// Drawn over the realm's connections with no client connected: the list says so
	await realmConnectionsStore().reload();
	assert.equal(realmConnectionsStore().getState().phase, 'offline');
	assert.match(renderToStaticMarkup(<>{getRegisteredSettingsSections()[0].render()}</>), /Agent Connections.*Not connected/);
});

test('the section counts the consent requests waiting for the person, and the page hears the count change', async () => {
	// One member's request waits for this admin
	const listing = { grants: [], requests: [{ id: 'r-1', state: 'waiting', owner: { kind: 'team', id: 't-1', name: 'Analysts' }, subject: { kind: 'pipeline', publisherOrgId: 'org-b', publisher: 'connlive_b', publisherName: 'Conn Live B', name: 'connlive_b.steak_info', title: 'Steak company info', version: 1 }, uses: [], requestedBy: 'u-mia', requestedByName: 'Mia', answeredBy: null, createdAt: null, updatedAt: null }] } as unknown as ConsentListing;
	const consent = createConsentStore({ getApi: () => ({ list: async () => listing }) as unknown as IConsentApi });
	const source = agentConnectionsSource(consent);
	let heard = 0;
	const stop = source.subscribe(() => (heard += 1));
	await consent.reload();

	assert.equal(source.getSections()[0].count, 1);
	assert.equal(source.getSections(), source.getSections());
	assert.ok(heard > 0, 'the page was not told');
	stop();
});

// =============================================================================
// THE SETTINGS LINK
// =============================================================================

test('a Settings link to the landing section opens Agent Connections on the settings page', async () => {
	// The link names the section the shell always lists
	const { section } = splitSettingsLink(LANDING_QUERY);
	assert.equal(section, CONNECTIONS_LANDING_SECTION);
	assert.ok(getRegisteredSettingsSections().some((candidate) => candidate.id === section));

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

	// The nav marks Agent Connections, and its page is the one drawn
	assert.equal((find(tree, (element) => element.type === SidebarMenu)?.props as { activeId: string }).activeId, CONNECTIONS_LANDING_SECTION);
	assert.ok(find(tree, (element) => element.type === AgentConnections), 'the Agent Connections page is not drawn');
});
