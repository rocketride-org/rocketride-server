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
 * the Agent Connections group at order 25, between Environment Variables and
 * Integrations, and a Settings link for an agent (the server's
 * TASK_AUTH_REQUIRED `authUrl`) names that agent's section of the group,
 * whose page is the agent's. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { CONNECTIONS_LANDING_SECTION, agentConnectionsSection } from 'rocketride';

import { buildSettingsNav } from '../components/workspace/settingsNav';
import { getRegisteredSettingsSections, onRegisteredSettingsSectionsChanged, registerSettingsSections } from '../components/workspace/settingsSections';
import { AGENT_CONNECTIONS_SOURCE_ID, agentConnectionsSource } from '../modules/agent-connections/AgentConnectionsSettings';
import { createMemoryAgentConnectionsApi } from '../modules/agent-connections/memoryApi';
import { AGENT_CONNECTIONS_GROUP, AGENT_CONNECTIONS_ORDER, createAgentConnectionsStore } from '../modules/agent-connections/store';
import { seedFor } from '../modules/agent-connections/testSeed';
import { splitSettingsLink } from '../util/settingsLink';
import './settingsBuiltins';

// =============================================================================
// FIXTURES
// =============================================================================

/** The group as the nav names it. */
const GROUP = { id: 'agent-connections', label: 'Agent Connections' };

/** The agent the server's link names, as its connections are kept. */
const DOC_BRAIN = 'dev:docBrain';

/** What a server's TASK_AUTH_REQUIRED `authUrl` carries for it (types.connections_url). */
const AUTH_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagent%3Adev%253AdocBrain';

/** The same link when the refusal names no agent. */
const LANDING_QUERY = '?appid=rocketride.pipeBuilder&settings=agent-connections%3Aagents';

// =============================================================================
// THE BUILT-IN GROUP
// =============================================================================

test('with only the shell loaded, Settings lists the Agent Connections group at order 25', () => {
	// The shell registered the group as its built-ins loaded: no app module, no connection
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, title: section.title, group: section.group, order: section.order })),
		[{ id: CONNECTIONS_LANDING_SECTION, title: 'Connections', group: GROUP, order: 25 }],
	);
	assert.deepEqual(AGENT_CONNECTIONS_GROUP, GROUP);
	assert.equal(AGENT_CONNECTIONS_ORDER, 25);

	// In the page's nav: after Environment Variables (20), before Integrations (30)
	const nav = buildSettingsNav([{ id: 'environment', title: 'Environment Variables', order: 20 }, { id: 'integrations', title: 'Integrations', order: 30 }, ...sections]);
	assert.deepEqual(
		nav.entries.map((entry) => entry.label),
		['Environment Variables', 'Agent Connections', 'Integrations'],
	);
	assert.deepEqual(
		nav.entries[1].children?.map((entry) => entry.id),
		[CONNECTIONS_LANDING_SECTION],
	);

	// A settings page listening loads it over the realm's own client: none yet, so its landing says so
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

test('a Settings link for an agent opens the agent’s page of the group; one naming no agent, its landing', async () => {
	// The link names the section the group gives the agent; without an agent, the landing it always lists
	const { section } = splitSettingsLink(AUTH_QUERY);
	assert.equal(section, agentConnectionsSection(DOC_BRAIN));
	assert.equal(splitSettingsLink(LANDING_QUERY).section, CONNECTIONS_LANDING_SECTION);
	assert.ok(getRegisteredSettingsSections().some((candidate) => candidate.id === CONNECTIONS_LANDING_SECTION));

	// The group over a server that keeps the agent ("My Rag", kept as dev:docBrain). One group per
	// realm: its source has the built-in's id, so it replaces it while the test runs
	const seed = seedFor('admin');
	const agents = seed.agents?.map((agent) => (agent.name === 'My Rag' ? { ...agent, key: DOC_BRAIN } : agent));
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi({ ...seed, agents }) });
	await store.reload();
	const source = agentConnectionsSource(store);
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);
	const unregister = registerSettingsSections(source);
	try {
		// The link's section is the group's entry for the agent, and the only group listed
		const sections = getRegisteredSettingsSections();
		assert.equal(sections.length, store.entries().length);
		const opened = sections.find((candidate) => candidate.id === section);
		assert.ok(opened);
		assert.equal(opened.title, 'My Rag');
		assert.deepEqual(opened.group, GROUP);
		assert.equal(opened.order, 25);

		// Opened, it draws the agent's page: its node and the connection it uses
		const page = renderToStaticMarkup(<>{opened.render()}</>);
		assert.match(page, /My Rag/);
		assert.match(page, /Knowledge base/);
		assert.match(page, /team-vectors/);
	} finally {
		unregister();
	}
});
