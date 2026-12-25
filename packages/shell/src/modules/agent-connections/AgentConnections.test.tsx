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
 * node:test suite for Settings › Agent Connections (AgentConnections): its
 * two tabs (the connections, and the allowed agents and publishers with the
 * count of requests waiting), the
 * list of the connections the person can see, grouped by type, each row with
 * who provides it, what it allows, "you use this" or "overridden by yours",
 * and View or Edit;
 * its own "Add connection…" type picker; what it says while nothing is
 * loaded; and each type's tile and the logo lookup behind it. Drawn by a static render (the words a person reads) and a shallow
 * render (util/testShallow, the verbs). Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Button } from '../../components/button/Button';
import { PopupRow } from '../../components/PopupRow';
import { TabControl } from '../../components/tab-control/TabControl';
import { find, findAll, shallow } from '../../util/testShallow';

import type { AgentConnectionsApi, IConnection, IConnectionType } from './api';
import { OAUTH_ROOT_URL } from '../../auth/oauth';

import { AgentConnectionsOver, OVERRIDDEN_BY_TEAM, OVERRIDDEN_BY_YOURS, groupsOf, overriddenWords, rowSummary, settingsOAuthEnv } from './AgentConnections';
import { ConnectionPaneOver } from './ConnectionPane';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { CONNECTIONS, GOOGLE_MODES, TYPES, sampleFor, sampleWithModes } from './sampleWorkspace';
import { logosByType } from './serviceLogos';
import { createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';
import { TypeTile } from './TypeTile';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/**
 * Markup as the text a person reads: tags dropped, entities decoded.
 *
 * @param markup - Static markup.
 * @returns Its text, whitespace collapsed.
 */
function text(markup: string): string {
	return markup
		.replace(/<[^>]+>/g, ' ')
		.replace(/&#x27;/g, "'")
		.replace(/&amp;/g, '&')
		.replace(/\s+/g, ' ')
		.trim();
}

/**
 * A store over a seam, loaded.
 *
 * @param api - The seam, or null for no server.
 * @returns The store.
 */
async function storeOver(api: AgentConnectionsApi | null): Promise<AgentConnectionsStore> {
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return store;
}

/** The consent half of the page where a test is about the connections: nothing waits, nothing drawn. */
const NO_CONSENT = { waiting: 0, allowedAgents: null };

/** The sample connections as the member sees them. */
async function memberConnections(): Promise<IConnection[]> {
	return createMemoryAgentConnectionsApi(sampleFor('member')).listConnections();
}

// =============================================================================
// THE ROWS
// =============================================================================

test('the rows: grouped by type, each with who provides it, you use this, or overridden by yours', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} {...NO_CONSENT} />));
	// Anthropic: the person's own Claude is used; the team's and the workspace's are overridden by it; each says what it allows
	assert.match(page, /Anthropic Claude All mine you use this Edit Claude 2 of 4 · overridden by yours Development View Claude 1 of 4 · overridden by yours acme View/);
	// Names the person gets from above: used, viewed; a type that narrows nothing says nothing of it
	assert.match(page, /Qdrant team-vectors https:\/\/qdrant\.dev\.acme\.io:6333 Development you use this View/);
	assert.match(page, /MySQL Sales DB db\.corp\.com · sales acme you use this View/);
	// A signed-out connection says so
	assert.match(page, /Google Google Signed out: sign in again mine you use this Edit/);
	// No uses, defaults, attention or counts
	assert.doesNotMatch(page, /default|Needs your attention|Setup|\bAllow\b/i);
});

test('overridden words name whose is used instead: yours, or your team', async () => {
	const connections = await memberConnections();
	const byId = (id: string): IConnection => connections.find((connection) => connection.id === id)!;
	assert.equal(overriddenWords(byId('c1'), connections), null);
	assert.equal(overriddenWords(byId('c2'), connections), OVERRIDDEN_BY_YOURS);
	// Without the person's own, the workspace's Claude is overridden by the team's
	const withoutOwn = connections.filter((connection) => connection.id !== 'c1').map((connection) => (connection.id === 'c2' ? { ...connection, used: true } : connection));
	assert.equal(overriddenWords(withoutOwn.find((connection) => connection.id === 'c3')!, withoutOwn), OVERRIDDEN_BY_TEAM);
});

test('a row summary: its plain text fields and what it allows by its type, or why it cannot be used', async () => {
	const connections = await memberConnections();
	const typeOf = (type: string): IConnectionType => TYPES.find((candidate) => candidate.type === type)!;
	// One setting: what it allows, without the setting's title
	assert.deepEqual(rowSummary(connections.find((connection) => connection.id === 'c7')!, typeOf('mysql')), { text: 'db.corp.com · sales', bad: false });
	assert.deepEqual(rowSummary(connections.find((connection) => connection.id === 'c2')!, typeOf('anthropic')), { text: '2 of 4', bad: false });
	// A type that narrows nothing: the plain fields alone
	assert.deepEqual(rowSummary(connections.find((connection) => connection.id === 'c5')!, typeOf('qdrant')), { text: 'https://qdrant.dev.acme.io:6333', bad: false });
	assert.deepEqual(rowSummary({ ...connections[0], status: 'disabled' }, typeOf('anthropic')), { text: 'Disabled', bad: true });
});

test('a row summary of a type with credential modes names the mode by its title', async () => {
	const connections = await createMemoryAgentConnectionsApi(sampleWithModes('member')).listConnections();
	const gemini = connections.find((connection) => connection.id === 'g3')!;
	// What it allows left aside (a type that narrows nothing): the mode's title alone
	const unscoped: IConnectionType = { ...GOOGLE_MODES, scopes: [] };
	assert.deepEqual(rowSummary(gemini, unscoped), { text: 'API key', bad: false });
	assert.deepEqual(rowSummary({ ...gemini, fields: { credentialMode: 'serviceAccount', 'serviceAccount.projectId': 'acme-prod' }, scopes: { driveAccess: '*' } }, GOOGLE_MODES), { text: 'Service account · acme-prod · Google Drive access: All · Gmail access: allows no Gmail access yet', bad: false });
	// A mode the type no longer has, or the type unknown: the mode as stored
	assert.deepEqual(rowSummary({ ...gemini, fields: { credentialMode: 'retired' } }, unscoped), { text: 'retired', bad: false });
	assert.deepEqual(rowSummary(gemini, undefined), { text: 'apiKey', bad: false });
});

test('a row summary of a type that narrows more than one setting: each setting titled, in the type’s order', async () => {
	const type: IConnectionType = {
		...TYPES.find((candidate) => candidate.type === 'mysql')!,
		scopes: [
			{ field: 'database', kind: 'text', title: 'Database' },
			{ field: 'size', kind: 'number', title: 'Size', min: 1, max: 16 },
			{ field: 'tenant', kind: 'text', title: 'Tenant' },
		],
	};
	const connection: IConnection = { ...(await memberConnections()).find((candidate) => candidate.id === 'c7')!, scopes: { size: { min: 1, max: 8 }, database: ['sales', 'inventory', 'hr', 'logs-*'] } };
	assert.deepEqual(rowSummary(connection, type), { text: 'db.corp.com · Database: sales, inventory +2 · Size: 1 to 8 · Tenant: allows no tenant yet', bad: false });
});

test('groups are ordered by type label, rows by name then whose (the person first)', async () => {
	const groups = groupsOf(await memberConnections(), TYPES);
	assert.deepEqual(
		groups.map((group) => group.label),
		['Anthropic', 'Google', 'MySQL', 'Qdrant', 'Tavily'],
	);
	assert.deepEqual(
		groups[0].rows.map((row) => row.id),
		['c1', 'c2', 'c3'],
	);
});

test('a workspace admin may change the team and workspace rows: Edit, not View', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} {...NO_CONSENT} />));
	assert.match(page, /team-vectors .* Development you use this Edit/);
	assert.doesNotMatch(page, /View/);
});

// =============================================================================
// THE VERBS
// =============================================================================

test('View and Edit open the connection pane over the page', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = shallow(AgentConnectionsOver, { store, ...NO_CONSENT });
	const pane = (): AnyProps => find(page.render(), (element) => element.type === ConnectionPaneOver)!.props as AnyProps;
	assert.equal(pane().request, null);
	(find(page.render(), (element) => element.type === Button && (element.props as AnyProps).children === 'View')!.props as AnyProps).onClick();
	assert.equal(pane().request.mode, 'view');
	pane().onClose();
	(find(page.render(), (element) => element.type === Button && (element.props as AnyProps).children === 'Edit')!.props as AnyProps).onClick();
	assert.deepEqual(pane().request, { mode: 'edit', connectionId: 'c1', full: true });
});

test('Add connection… opens a type picker; a type chosen opens the pane to add one of it', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = shallow(AgentConnectionsOver, { store, ...NO_CONSENT });
	// The header's actions hold the verb and its picker
	const header = (): AnyProps => (page.render().props as { children: React.ReactElement[] }).children[0].props as AnyProps;
	const actions = (): React.ReactElement => header().actions as React.ReactElement;
	(find(actions(), (element) => element.type === Button)!.props as AnyProps).onClick();
	const rows = (): React.ReactElement[] => {
		const popup = (actions().props as { children: React.ReactElement[] }).children[1];
		return React.Children.toArray((popup.props as { children: React.ReactNode }).children).flat().filter((child): child is React.ReactElement => React.isValidElement(child) && child.type === PopupRow);
	};
	assert.deepEqual(
		rows().map((row) => (row.props as AnyProps).children),
		['Anthropic', 'Google', 'MySQL', 'OpenAI', 'Qdrant', 'Tavily'],
	);
	(rows().find((row) => (row.props as AnyProps).children === 'OpenAI')!.props as AnyProps).onClick();
	// Settings manages connections: the whole screen, every part at once
	assert.deepEqual((find(page.render(), (element) => element.type === ConnectionPaneOver)!.props as AnyProps).request, { mode: 'add', type: 'openai', full: true });
});

// =============================================================================
// THE TWO TABS
// =============================================================================

test('the page has two tabs: Connections and Allowed agents and publishers, Connections first', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} waiting={0} allowedAgents={<span>the allowed agents</span>} />));
	assert.match(page, /Connections Allowed agents and publishers/);
	// The first tab shows the list, not the allowed agents
	assert.match(page, /Claude All mine you use this/);
	assert.doesNotMatch(page, /the allowed agents/);
	// No count while nothing waits
	assert.doesNotMatch(page, /publishers \d/);
});

test('the second tab’s label shows how many requests wait, when any do', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} waiting={2} allowedAgents={<span>the allowed agents</span>} />));
	assert.match(page, /Allowed agents and publishers 2/);
});

test('with requests waiting the page opens on them; the person can still go to the list', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = shallow(AgentConnectionsOver, { store, waiting: 1, allowedAgents: <span>the allowed agents</span> });
	const strip = (): AnyProps => find(page.render(), (element) => element.type === TabControl)!.props as AnyProps;
	assert.equal(strip().activeId, 'allowed');
	assert.match(text(renderToStaticMarkup(page.render())), /the allowed agents/);
	strip().onSelect('connections');
	assert.equal(strip().activeId, 'connections');
});

test('the second tab mounts the allowed agents and publishers, without the list or its Add', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = shallow(AgentConnectionsOver, { store, waiting: 0, allowedAgents: <span>the allowed agents</span> });
	const strip = (): AnyProps => find(page.render(), (element) => element.type === TabControl)!.props as AnyProps;
	assert.ok(find(page.render(), (element) => element.type === TabControl), 'the page draws a tab strip');
	assert.equal(strip().activeId, 'connections');
	strip().onSelect('allowed');
	assert.equal(strip().activeId, 'allowed');
	const shown = text(renderToStaticMarkup(page.render()));
	assert.match(shown, /the allowed agents/);
	assert.doesNotMatch(shown, /Claude|Add connection…/);
});

// =============================================================================
// NOTHING LOADED
// =============================================================================

test('while nothing is loaded the page says why: loading, not connected, or the failure with Retry', async () => {
	const loading = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(sampleFor('member')) });
	assert.match(text(renderToStaticMarkup(<AgentConnectionsOver store={loading} {...NO_CONSENT} />)), /Loading…/);
	const offline = await storeOver(null);
	assert.match(text(renderToStaticMarkup(<AgentConnectionsOver store={offline} {...NO_CONSENT} />)), /Not connected/);
	const failing: AgentConnectionsApi = {
		...createMemoryAgentConnectionsApi(sampleFor('member')),
		listConnections: async () => {
			throw new Error('Session expired');
		},
	};
	assert.match(text(renderToStaticMarkup(<AgentConnectionsOver store={await storeOver(failing)} {...NO_CONSENT} />)), /Could not load the connections: Session expired Retry/);
});

test('with no connection at all the page says so, and still offers Add', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi({ ...sampleFor('member'), connections: [] }));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} {...NO_CONSENT} />));
	assert.match(page, /Add connection… .*No connections yet/);
	assert.equal(CONNECTIONS.length > 0, true);
});

test('the pane signs in through the OAuth environment the host gives (VS Code Settings tab), else through the broker in a window of its own', () => {
	const host = { oauth2RootUrl: 'https://broker.example', oauthReturnUrl: 'https://bounce.example/auth/vscode/google?scheme=vscode', onOpenExternal: (_url: string) => undefined };
	assert.deepEqual(settingsOAuthEnv(host), host);
	// No environment from the host: the broker, the return read from the sign-in window (the web)
	assert.deepEqual(settingsOAuthEnv({ oauth2RootUrl: '', oauthReturnUrl: '' }), { oauth2RootUrl: OAUTH_ROOT_URL, oauthReturnUrl: '' });
});

// =============================================================================
// THE OPEN-SOURCE SERVER
// =============================================================================

test('Edit and View open the whole screen from Settings', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const page = shallow(AgentConnectionsOver, { store, ...NO_CONSENT });
	const edit = find(page.render(), (element) => element.type === Button && (element.props as AnyProps).children === 'Edit')!;
	(edit.props as AnyProps).onClick();
	assert.equal((find(page.render(), (element) => element.type === ConnectionPaneOver)!.props as AnyProps).request.full, true);
});

test('on the open-source server the page has no tabs, says nothing of who provides a connection, and shows no owner', async () => {
	const seeded = sampleFor('member');
	const store = await storeOver(createMemoryAgentConnectionsApi({ ...seeded, context: { ...seeded.context!, openSource: true } }));
	const page = text(renderToStaticMarkup(<AgentConnectionsOver store={store} waiting={0} allowedAgents={<span>the allowed agents</span>} />));
	assert.doesNotMatch(page, /Allowed agents and publishers/);
	assert.doesNotMatch(page, /who provides each/);
	assert.match(page, /Anthropic Claude All you use this Edit/);
});

// =============================================================================
// THE TYPE'S LOGO
// =============================================================================

test('each type heading draws its tile with the type id, so the tile can find the type’s logo', async () => {
	const store = await storeOver(createMemoryAgentConnectionsApi(sampleFor('member')));
	const tree = shallow(AgentConnectionsOver, { store, ...NO_CONSENT }).render();
	const tiles = findAll(tree, (element) => element.type === TypeTile).map((element) => [(element.props as AnyProps).type, (element.props as AnyProps).label]);
	const data = store.getState().data!;
	assert.ok(tiles.length > 0);
	assert.deepEqual(tiles, groupsOf(data.connections, data.types).map((group) => [group.type, group.label]));
});

test('a type takes the shell mark, else the icon most of its services carry, and none when that icon is not one colour', () => {
	// anthropic: two services carry i2, one i1; postgres's own icon is multi-colour, so no other service's icon stands in; slack's mark wins over its icon
	const services = { llm_c: { icon: 'i2', credentials: { type: 'anthropic' } }, llm_b: { icon: 'i1', credentials: { type: 'anthropic' } }, llm_d: { icon: 'i2', credentials: { type: 'anthropic' } }, db_a: { icon: 'i3', credentials: { type: 'postgres' } }, db_a_hosted: { icon: 'i1', credentials: { type: 'postgres' } }, db_b: { icon: 'i3', credentials: { type: 'postgres' } }, tool_x: { icon: 'i1' }, tool_slack: { icon: 'i1', credentials: { type: 'slack' } } };
	const logos = logosByType(services, { i1: 'one', i2: 'two', i3: 'multi' }, (svg) => (svg === 'multi' ? null : `<${svg}>`), { slack: 'mark' });
	assert.deepEqual(logos, { slack: '<mark>', anthropic: '<two>' });
});

test('a type that serves several products shows letters, not one product’s icon', () => {
	// every icon is one colour, so only the type rule keeps them off; anthropic shows the rule leaves other types alone
	const services = { tool_calendar: { icon: 'i1', credentials: { type: 'google' } }, tool_gmail: { icon: 'i2', credentials: { type: 'google' } }, db_firestore: { icon: 'i1', credentials: { type: 'google' } }, tool_gcs: { icon: 'i2', credentials: { type: 'google' } }, llm_a: { icon: 'i1', credentials: { type: 'anthropic' } } };
	const logos = logosByType(services, { i1: 'one', i2: 'two' }, (svg) => `<${svg}>`, {});
	assert.deepEqual(logos, { anthropic: '<one>' });
});
