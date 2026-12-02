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
 * node:test smoke suite for the Agent Connections screens over the stand-in
 * and the sample workspace: the agent page's rows, the service page's cards
 * per caller, the node panel's sections, captions and level filtering, the
 * connection panel in add and edit, the pill bar and landing states, and the
 * section source the hosts register. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import type { IConnection } from './api';
import { AgentConnectionsPage, agentConnectionsSource, onIdentityEvents } from './AgentConnectionsSettings';
import type { IIdentityEvents } from './AgentConnectionsSettings';
import { AgentPageView } from './AgentPage';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { NodePanel } from './NodePanel';
import type { INodePanelActions } from './NodePanel';
import { ServicePageView } from './ServicePage';
import { createAgentConnectionsStore } from './store';
import { AGENTS, CALLERS, DEV, TYPES, seedFor } from './testSeed';

// =============================================================================
// HELPERS
// =============================================================================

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
		.replace(/&quot;/g, '"')
		.replace(/&lt;/g, '<')
		.replace(/&gt;/g, '>')
		.replace(/&amp;/g, '&')
		.replace(/\s+/g, ' ');
}

/**
 * How many times a phrase occurs.
 *
 * @param haystack - The text.
 * @param needle - The phrase.
 * @returns The count.
 */
function occurrences(haystack: string, needle: string): number {
	return haystack.split(needle).length - 1;
}

/**
 * The sample workspace's connections, as a caller sees them (with used counts).
 *
 * @param caller - Who is looking.
 * @returns The connections.
 */
async function connectionsFor(caller: keyof typeof CALLERS): Promise<IConnection[]> {
	return createMemoryAgentConnectionsApi(seedFor(caller)).listConnections();
}

/** Operations that do nothing (the smoke tests only draw). */
const NO_ACTIONS: INodePanelActions & IConnectionActions = {
	saveChoices: async () => undefined,
	allow: async () => undefined,
	create: async () => {
		throw new Error('not in a smoke test');
	},
	update: async () => {
		throw new Error('not in a smoke test');
	},
	remove: async () => undefined,
	test: async () => ({ ok: true }),
};

/**
 * An agent of the sample workspace.
 *
 * @param name - Its name.
 * @returns The agent.
 */
function agent(name: string) {
	const found = AGENTS.find((candidate) => candidate.name === name);
	assert.ok(found);
	return found;
}

// =============================================================================
// THE AGENT PAGE
// =============================================================================

test('an agent page lists each node, its service and the connection the person will use', async () => {
	const connections = await connectionsFor('admin');
	const email = text(renderToStaticMarkup(<AgentPageView agent={agent('Email pipeline')} ctx={CALLERS.admin} connections={connections} types={TYPES} onEdit={() => undefined} />));
	assert.match(email, /Email pipeline/);
	assert.match(email, /1 node needs attention/);
	assert.match(email, /Send mail Google rod-gmail · yours/);
	assert.match(email, /rod-gmail: needs access \(Sheets: edit\)/);
	assert.match(email, /Archive search Qdrant prod-vectors · yours/);

	const rag = text(renderToStaticMarkup(<AgentPageView agent={agent('My Rag')} ctx={CALLERS.admin} connections={connections} types={TYPES} onEdit={() => undefined} />));
	assert.match(rag, /Ready to run/);
	assert.match(rag, /Knowledge base Qdrant team-vectors · the Development team's default/);

	const sales = text(renderToStaticMarkup(<AgentPageView agent={agent('Sales report')} ctx={CALLERS.admin} connections={connections} types={TYPES} onEdit={() => undefined} />));
	assert.match(sales, /Orders PostgreSQL Not set/);
});

// =============================================================================
// THE SERVICE PAGE
// =============================================================================

test('a service page has a card per level the caller manages', async () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const draw = async (caller: keyof typeof CALLERS): Promise<string> => text(renderToStaticMarkup(<ServicePageView type={qdrant} ctx={CALLERS[caller]} connections={await connectionsFor(caller)} onAdd={() => undefined} onEdit={() => undefined} />));

	// A workspace admin of both teams: four cards, compact rows
	const admin = await draw('admin');
	for (const heading of ['My connections', 'Team Development connections', 'Team Data Science connections', 'Workspace connections']) assert.match(admin, new RegExp(heading));
	assert.match(admin, /prod-vectors qdrant\.acme\.io:6333 used by 1/);
	assert.match(admin, /ds-vectors qdrant\.ds\.io:6333 used by 1/);
	assert.equal(occurrences(admin, '+ Add Connection'), 4);
	assert.doesNotMatch(admin, /managed by their admins/);

	// A team admin: no workspace card
	const teamAdmin = await draw('teamAdmin');
	assert.doesNotMatch(teamAdmin, /Workspace connections/);
	assert.doesNotMatch(teamAdmin, /Team Data Science connections/);

	// A member: their own card and the note
	const member = await draw('member');
	assert.match(member, /My connections/);
	assert.doesNotMatch(member, /Team Development connections/);
	assert.match(member, /Team and workspace connections are managed by their admins\./);

	// An empty level says so
	const postgres = TYPES.find((type) => type.type === 'postgres')!;
	assert.match(text(renderToStaticMarkup(<ServicePageView type={postgres} ctx={CALLERS.member} connections={[]} onAdd={() => undefined} onEdit={() => undefined} />)), /No PostgreSQL connections at this level\./);
});

// =============================================================================
// THE NODE PANEL
// =============================================================================

test('the node panel: a section per level, only its own connections, live captions', async () => {
	const connections = await connectionsFor('admin');
	const rag = agent('My Rag');
	const markup = text(renderToStaticMarkup(<NodePanel agent={rag} node={rag.nodes[0]} ctx={CALLERS.admin} connections={connections} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />));

	// Header and the four sections, in the accepted words
	assert.match(markup, /Knowledge base Qdrant · in My Rag/);
	assert.match(markup, /Me Used when you run this agent\./);
	assert.match(markup, /Team Development Used by everyone in the Development team who hasn't chosen their own connection\./);
	assert.match(markup, /Team Data Science Used by everyone/);
	assert.match(markup, /Workspace acme Used by everyone in the workspace when neither they nor their team has chosen a connection\./);

	// Each dropdown: its default, ONLY its level's connections, then Add
	assert.match(markup, /<Use the default team or workspace connection> prod-vectors · qdrant\.acme\.io:6333 \+ Add a connection…/);
	assert.equal(occurrences(markup, 'team-vectors · '), 1);
	assert.equal(occurrences(markup, 'archive-vectors · '), 1);
	assert.equal(occurrences(markup, '+ Add a connection…'), 4);

	// Captions: Me falls to the team's choice; the workspace has none
	assert.match(markup, /That is team-vectors, the Development team's connection\./);
	assert.match(markup, /No workspace connection is set for this node\./);

	// Clean: Cancel only
	assert.match(markup, /Cancel/);
	assert.doesNotMatch(markup, /Save/);
});

test('the node panel: nothing resolves, in red; missing access with Allow', async () => {
	// A member whose team and workspace have nothing for the node
	const sales = agent('Sales report');
	const member = text(renderToStaticMarkup(<NodePanel agent={sales} node={sales.nodes[0]} ctx={CALLERS.member} connections={await connectionsFor('member')} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />));
	assert.match(member, /Neither your team nor the workspace has a connection, so this agent can't be run for you\./);
	assert.doesNotMatch(member, /Team Development/);

	// A sign-in without the node's scope
	const email = agent('Email pipeline');
	const sheet = text(renderToStaticMarkup(<NodePanel agent={email} node={email.nodes[1]} ctx={CALLERS.admin} connections={await connectionsFor('admin')} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />));
	assert.match(sheet, /rod-gmail has not allowed Sheets: edit\. Allow/);
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('the connection panel adds from a node section: fields generated, no Delete, clean footer', () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const markup = text(renderToStaticMarkup(<ConnectionPanel type={qdrant} level={{ kind: 'team', teamId: DEV.id }} ctx={CALLERS.admin} forNode={{ agentName: 'My Rag', nodeTitle: 'Knowledge base' }} actions={NO_ACTIONS} onClose={() => undefined} />));
	assert.match(markup, /New Qdrant connection Qdrant · for Team Development/);
	assert.match(markup, /When you add it, My Rag › Knowledge base will use it for Team Development\./);
	assert.match(markup, /Name/);
	assert.match(markup, /Server/);
	assert.match(markup, /API key/);
	assert.match(markup, /Test connection/);
	assert.doesNotMatch(markup, /Delete/);
	assert.doesNotMatch(markup, /Add connection/);
});

test('the connection panel edits: secrets saved securely with Replace, Delete on the left', async () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const prod = (await connectionsFor('admin')).find((connection) => connection.id === 'c3')!;
	const markup = text(renderToStaticMarkup(<ConnectionPanel type={qdrant} level={prod.level} connection={prod} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />));
	assert.match(markup, /prod-vectors Qdrant · for Me/);
	assert.match(markup, /Saved securely/);
	assert.match(markup, /Replace/);
	assert.match(markup, /Used by 1 node choice\(s\)\./);
	assert.match(markup, /Delete/);
	assert.doesNotMatch(markup, / Save /);
});

test('the connection panel of a type with scopes edits what the connection allows', async () => {
	// Qdrant as the server answers it: its collections are a field of the form
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const scoped = { ...qdrant, fields: [...qdrant.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', description: 'The collections this connection may reach.', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] }] };
	const prod = (await connectionsFor('admin')).find((connection) => connection.id === 'c3')!;
	const allowing = { ...prod, fields: { ...prod.fields, scopes: ['docs', 'invoices'] }, grants: ['docs', 'invoices'] };
	const markup = renderToStaticMarkup(<ConnectionPanel type={scoped} level={allowing.level} connection={allowing} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />);
	assert.match(text(markup), /Collections/);
	// Each collection it allows is a value of the form, to change or remove
	assert.match(markup, /value="docs"/);
	assert.match(markup, /value="invoices"/);
	// A new one offers the field too, empty
	const adding = text(renderToStaticMarkup(<ConnectionPanel type={scoped} level={{ kind: 'user' }} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />));
	assert.match(adding, /Collections/);
});

test('an agent page says when a chosen connection can no longer be used, and when one allows too little', async () => {
	const rag = agent('My Rag');
	const connections = (await connectionsFor('admin')).map((connection) => {
		// The team's Qdrant is disabled; the team's OpenAI key allows nothing the node needs
		if (connection.id === 'c4') return { ...connection, status: 'disabled' as const };
		return connection.id === 'c7' ? { ...connection, grants: [] } : connection;
	});
	const needy = { ...rag, nodes: rag.nodes.map((node) => (node.nodeId === 'r6' ? { ...node, scopes: ['chat'] } : node)) };
	const markup = text(renderToStaticMarkup(<AgentPageView agent={needy} ctx={CALLERS.admin} connections={connections} types={TYPES} onEdit={() => undefined} />));
	assert.match(markup, /Not set: the connection Team Development chose can no longer be used/);
	assert.match(markup, /team-key: needs access \(chat\)/);
	assert.match(markup, /2 nodes need attention/);
});

test('an agent page does not count a choice of another type as ready', async () => {
	// The node now declares Qdrant; the person's choice is still their OpenAI key
	const rag = agent('My Rag');
	const retyped = { ...rag, nodes: rag.nodes.map((node) => (node.nodeId === 'r6' ? { ...node, type: 'qdrant', choices: { user: 'c6', teams: {} } } : node)) };
	const markup = text(renderToStaticMarkup(<AgentPageView agent={retyped} ctx={CALLERS.admin} connections={await connectionsFor('admin')} types={TYPES} onEdit={() => undefined} />));
	assert.match(markup, /Not set: the connection you chose can no longer be used/);
	assert.match(markup, /1 node needs attention/);
	assert.doesNotMatch(markup, /Ready to run/);
});

// =============================================================================
// THE GROUP: PILLS, LANDING STATES, THE SOURCE
// =============================================================================

test('a page carries the pill bar, then the agent page or the landing state', async () => {
	// Loaded: the pill bar with Agents pressed, then the agent's page
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(seedFor('admin')) });
	await store.reload();
	const entry = store.entries().find((candidate) => candidate.title === 'My Rag')!;
	const page = renderToStaticMarkup(<AgentConnectionsPage store={store} entry={entry} />);
	assert.match(page, /aria-pressed="true"[^>]*>Agents/);
	assert.match(page, /aria-pressed="false"[^>]*>Connections/);
	assert.match(text(page), /Knowledge base Qdrant team-vectors/);

	// Nothing to list, and no server
	const empty = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi() });
	await empty.reload();
	assert.match(text(renderToStaticMarkup(<AgentConnectionsPage store={empty} entry={empty.entries()[0]} />)), /No agent connects to a service yet/);
	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.match(text(renderToStaticMarkup(<AgentConnectionsPage store={offline} entry={offline.entries()[0]} />)), /Not connected/);
});

test('the source gives the group at order 25, with counts, stable between changes', async () => {
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(seedFor('admin')) });
	await store.reload();
	const source = agentConnectionsSource(store);
	const sections = source.getSections();
	assert.equal(source.getSections(), sections);
	assert.deepEqual(
		sections.map((section) => [section.title, section.group?.label, section.order, section.count, section.severity]),
		[
			['Docs search', 'Agent Connections', 25, 1, 'error'],
			['Email pipeline', 'Agent Connections', 25, 1, 'error'],
			['My Rag', 'Agent Connections', 25, undefined, undefined],
			['Sales report', 'Agent Connections', 25, 1, 'error'],
		],
	);
	assert.ok(sections.every((section) => section.icon !== undefined));
});

test('the group reloads on a connect as well as on an account update, and stops listening to both', () => {
	// A connection manager that records its listeners
	const handlers = new Map<string, Set<() => void>>();
	const manager: IIdentityEvents = {
		on(event, handler) {
			if (!handlers.has(event)) handlers.set(event, new Set());
			handlers.get(event)!.add(handler);
			return () => handlers.get(event)?.delete(handler);
		},
	};
	const emit = (event: string): void => handlers.get(event)?.forEach((handler) => handler());
	let calls = 0;
	const off = onIdentityEvents(manager, () => calls++);

	// A connect with no account update still reloads; so does an account update
	emit('shell:connected');
	emit('shell:accountUpdate');
	assert.equal(calls, 2);

	// Unsubscribed: neither reaches it
	off();
	emit('shell:connected');
	emit('shell:accountUpdate');
	assert.equal(calls, 2);
});
