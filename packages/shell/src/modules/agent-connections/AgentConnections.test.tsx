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
 * connection panel in add and edit, the pill bar and landing states (its
 * Services and Other services), and the section source the shell registers.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';

import { AcLead } from './acParts';
import type { IConnection } from './api';
import { AgentConnectionsPage, agentConnectionsSource, identityKey, onIdentityEvents, onSignOutEvent } from './AgentConnectionsSettings';
import type { IIdentityAccount, IIdentityEvents } from './AgentConnectionsSettings';
import { AgentPageView } from './AgentPage';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { ADD_CONNECTION, LandingPageView, OTHER_SERVICES, connectionCountWords } from './LandingPage';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import { NodePanel } from './NodePanel';
import type { INodePanelActions } from './NodePanel';
import { OpenableRow } from './OpenableRow';
import type { IOpenableRowProps } from './OpenableRow';
import { ServicePageView } from './ServicePage';
import { logosByType, oneColourLogo } from './serviceLogos';
import { createAgentConnectionsStore, otherServiceRows, serviceRows } from './store';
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
 * A tree with each open record drawer drawn in place: its title, subtitle,
 * body and footer in a dialog. The shell's DetailPanel portals a contained
 * drawer into the surface that owns it once it has found that surface, which
 * a static render never reaches, so it would draw nothing here.
 *
 * @param node - What a panel returned.
 * @returns The same tree, its open drawers in place.
 */
function drawersInPlace(node: React.ReactNode): React.ReactNode {
	// Step 1: text and nothing stay as they are
	if (!React.isValidElement(node)) return node;
	const props = node.props as { open?: boolean; title?: React.ReactNode; subtitle?: React.ReactNode; footer?: React.ReactNode; children?: React.ReactNode };

	// Step 2: an open drawer is drawn in place; a closed one draws nothing, as the shell's does
	if (node.type === DetailPanel) {
		if (!props.open) return null;
		return (
			<div role="dialog">
				<h2>{props.title}</h2>
				{props.subtitle != null && <p>{props.subtitle}</p>}
				{props.children}
				{props.footer != null && <footer>{props.footer}</footer>}
			</div>
		);
	}

	// Step 3: a fragment's members each; any other element renders as it is
	if (node.type === React.Fragment) return <>{React.Children.map(props.children, drawersInPlace)}</>;
	return node;
}

/**
 * Renders a panel with its drawer in place (see {@link drawersInPlace}). The
 * panel's function runs inside this component's render, so its hooks are
 * this component's.
 *
 * @param props - `panel`: the panel element (NodePanel, ConnectionPanel).
 * @returns The panel, drawn.
 */
function InPlace({ panel }: { panel: React.ReactElement }): React.ReactElement {
	const draw = panel.type as (props: unknown) => React.ReactNode;
	return <>{drawersInPlace(draw(panel.props))}</>;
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
	refresh: async () => undefined,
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
	const markup = text(renderToStaticMarkup(<InPlace panel={<NodePanel agent={rag} node={rag.nodes[0]} ctx={CALLERS.admin} connections={connections} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />} />));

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
	const member = text(renderToStaticMarkup(<InPlace panel={<NodePanel agent={sales} node={sales.nodes[0]} ctx={CALLERS.member} connections={await connectionsFor('member')} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(member, /Neither your team nor the workspace has a connection, so this agent can't be run for you\./);
	assert.doesNotMatch(member, /Team Development/);

	// A sign-in without the node's scope
	const email = agent('Email pipeline');
	const sheet = text(renderToStaticMarkup(<InPlace panel={<NodePanel agent={email} node={email.nodes[1]} ctx={CALLERS.admin} connections={await connectionsFor('admin')} types={TYPES} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(sheet, /rod-gmail has not allowed Sheets: edit\. Allow/);
});

// =============================================================================
// THE CONNECTION PANEL
// =============================================================================

test('the connection panel adds from a node section: fields generated, no Delete, clean footer', () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const markup = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={qdrant} level={{ kind: 'team', teamId: DEV.id }} ctx={CALLERS.admin} forNode={{ agentName: 'My Rag', nodeTitle: 'Knowledge base' }} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(markup, /New Qdrant connection Qdrant · for Team Development/);
	assert.match(markup, /When you add it, My Rag › Knowledge base will use it for Team Development\./);
	assert.match(markup, /Name/);
	assert.match(markup, /Server/);
	assert.match(markup, /API key/);
	assert.match(markup, /Test connection/);
	assert.doesNotMatch(markup, /Delete/);
	assert.doesNotMatch(markup, /Add connection/);
});

test('the name field gives the rule in words and an example it accepts', () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const markup = renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={qdrant} level={{ kind: 'user' }} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />} />);
	assert.match(markup, /placeholder="work-qdrant"/);
	assert.match(text(markup), /Letters, digits, - and _ only, up to 64 characters\./);
	// The input names the hint, so a screen reader reads the rule with the field
	assert.match(markup, /id="rr-connection-name"[^>]*aria-describedby="rr-connection-name-help"|aria-describedby="rr-connection-name-help"[^>]*id="rr-connection-name"/);
	assert.match(markup, /id="rr-connection-name-help"/);
});

test('the connection panel edits: secrets saved securely with Replace, Delete on the left', async () => {
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const prod = (await connectionsFor('admin')).find((connection) => connection.id === 'c3')!;
	const raw = renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={qdrant} level={prod.level} connection={prod} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />} />);
	const markup = text(raw);
	assert.match(markup, /prod-vectors Qdrant · for you/);
	assert.match(markup, /Saved securely/);
	assert.match(markup, /Replace/);
	assert.match(markup, /Used by 1 node choice\(s\)\./);
	assert.match(markup, /Delete/);
	assert.doesNotMatch(markup, / Save /);
	// Unchanged, the saved connection can be tested: Test is enabled, with no hint beside it
	assert.match(raw, /<button type="button" style="[^"]*">Test connection<\/button>/);
	assert.doesNotMatch(markup, /Save your changes first/);
});

test('the connection panel of a type with scopes edits what the connection allows', async () => {
	// Qdrant as the server answers it: its collections are a field of the form
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const scoped = { ...qdrant, fields: [...qdrant.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', description: 'The collections this connection may reach.', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] }] };
	const prod = (await connectionsFor('admin')).find((connection) => connection.id === 'c3')!;
	const allowing = { ...prod, fields: { ...prod.fields, scopes: ['docs', 'invoices'] }, grants: ['docs', 'invoices'] };
	const markup = renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={scoped} level={allowing.level} connection={allowing} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />} />);
	assert.match(text(markup), /Collections/);
	// Each collection it allows is a value of the form, to change or remove
	assert.match(markup, /value="docs"/);
	assert.match(markup, /value="invoices"/);
	// A new one offers the field too, empty
	const adding = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={scoped} level={{ kind: 'user' }} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />} />));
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

test('a connection the server says cannot be used shows why on its card and in its panel, and its nodes need attention', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const connections = (await connectionsFor('admin')).map((connection) => (connection.id === 'c4' ? { ...connection, problem } : connection));
	const broken = connections.find((connection) => connection.id === 'c4')!;
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;

	// Its card: a warning banner under its own row, nowhere else, and its dot warns with the same words
	const card = renderToStaticMarkup(<ServicePageView type={qdrant} ctx={CALLERS.admin} connections={connections} onAdd={() => undefined} onEdit={() => undefined} />);
	assert.equal(card.match(/role="status"[^>]*border-color:var\(--rr-color-warning\)/g)?.length ?? 0, 1);
	assert.equal(occurrences(card, `title="${problem}"`), 1);
	assert.match(text(card), new RegExp(`team-vectors qdrant\\.dev\\.io:6333 used by 1 [^]*?${problem.slice(0, 30)}`));

	// Its panel: the same warning above its fields, and Delete in the footer as for any other
	const panel = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={qdrant} level={broken.level} connection={broken} ctx={CALLERS.admin} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(panel, new RegExp(`team-vectors Qdrant · for Team Development ${problem.slice(0, 30)}`));
	assert.match(panel, /Delete/);

	// The agent whose node the team chose it for: the row says so, the header counts it
	const rag = text(renderToStaticMarkup(<AgentPageView agent={agent('My Rag')} ctx={CALLERS.admin} connections={connections} types={TYPES} onEdit={() => undefined} />));
	assert.match(rag, /Knowledge base Qdrant Not set: the connection Team Development chose can no longer be used/);
	assert.match(rag, /1 node needs attention/);
	assert.doesNotMatch(rag, /Ready to run/);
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
// THE GROUP: THE LANDING, THE PAGES, THE SOURCE
// =============================================================================

test('the landing has Add Connection in its lead line, a row per service the person has, with how many, then Other services', async () => {
	const connections = await connectionsFor('admin');
	const opened: string[] = [];
	const element = LandingPageView({ rows: serviceRows(TYPES, connections), others: otherServiceRows(TYPES, connections), onAdd: () => undefined, onOpen: (type) => opened.push(type.type) });
	const markup = renderToStaticMarkup(element);
	// The lead line, its primary action, then the services: by label, each with its count and Open
	assert.match(text(markup), /^ The services your apps and agents connect to\..* Add Connection Services /);
	assert.match(text(markup), /SERVICES|Services/);
	assert.match(text(markup), /Google 2 connections Open .*OpenAI 3 connections Open .*Qdrant 4 connections Open/);
	// The service the person has no connection to is under Other services, after them, with Open and no count
	assert.match(text(markup), /Qdrant 4 connections Open Other services PS PostgreSQL Open $/);
	assert.equal(occurrences(markup, 'role="button"'), 4);
	assert.equal(connectionCountWords(1), '1 connection');
	// Its row opens its service, as a Services row does
	const other = findElement(element.props.children, (candidate) => candidate.type === OpenableRow && findElement((candidate.props as IOpenableRowProps).children, (cell) => (cell.props as { children?: unknown }).children === 'PostgreSQL') !== undefined);
	assert.ok(other);
	(other.props as { onOpen: () => void }).onOpen();
	assert.deepEqual(opened, ['postgres']);
});

test('with no connections the landing says so, under its one Add Connection, over every service in Other services', () => {
	const added: string[] = [];
	const element = LandingPageView({ rows: [], others: otherServiceRows(TYPES, []), onAdd: () => added.push('add'), onOpen: () => undefined });
	const markup = text(renderToStaticMarkup(element));
	assert.doesNotMatch(markup, /connections Open/);
	// Every served type, by label, under Other services below the calm card; Add Connection once, in the lead line
	assert.match(markup, /Add Connection No connections yet .* Other services G Google Open OA OpenAI Open PS PostgreSQL Open Q Qdrant Open $/);
	assert.equal(occurrences(renderToStaticMarkup(element), ADD_CONNECTION), 1);
	const lead = findElement(element.props.children, (candidate) => candidate.type === AcLead);
	const action = (lead?.props as { right?: React.ReactElement } | undefined)?.right;
	assert.ok(action);
	(action.props as { onClick: () => void }).onClick();
	assert.deepEqual(added, ['add']);
});

test('with a connection to every service the landing draws no Other services', async () => {
	const login = { ...(await connectionsFor('admin'))[0], id: 'p1', name: 'warehouse', type: 'postgres' };
	const connections = [...(await connectionsFor('admin')), login];
	const markup = text(renderToStaticMarkup(<LandingPageView rows={serviceRows(TYPES, connections)} others={otherServiceRows(TYPES, connections)} onAdd={() => undefined} onOpen={() => undefined} />));
	assert.match(markup, /PostgreSQL 1 connection Open/);
	assert.doesNotMatch(markup, new RegExp(OTHER_SERVICES));
});

test('a page is the landing or an agent’s page, with no pill bar; the states while there is neither', async () => {
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(seedFor('admin')) });
	await store.reload();
	// The landing: no pill bar (no pressed-state buttons), its lead line and rows
	const landing = renderToStaticMarkup(<AgentConnectionsPage store={store} entry={store.entries()[0]} />);
	assert.doesNotMatch(landing, /aria-pressed/);
	// Each service says how many apps use it; one an app uses is under Services with no connection yet
	assert.match(text(landing), /Add Connection Services .* PostgreSQL 1 app Open Q Qdrant 3 apps 4 connections Open $/);
	// An agent's page
	const entry = store.entries().find((candidate) => candidate.title === 'My Rag')!;
	const page = renderToStaticMarkup(<AgentConnectionsPage store={store} entry={entry} />);
	assert.doesNotMatch(page, /aria-pressed/);
	assert.match(text(page), /Knowledge base Qdrant team-vectors/);

	// No connections at all, and no server
	const empty = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi() });
	await empty.reload();
	assert.match(text(renderToStaticMarkup(<AgentConnectionsPage store={empty} entry={empty.entries()[0]} />)), /No connections yet/);
	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.match(text(renderToStaticMarkup(<AgentConnectionsPage store={offline} entry={offline.entries()[0]} />)), /Not connected/);
});

test('the source gives the group at order 25: Connections first, then the agents with their counts, stable between changes', async () => {
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(seedFor('admin')) });
	await store.reload();
	const source = agentConnectionsSource(store);
	const sections = source.getSections();
	assert.equal(source.getSections(), sections);
	assert.deepEqual(
		sections.map((section) => [section.title, section.group?.label, section.order, section.count, section.severity]),
		[
			['Connections', 'Agent Connections', 25, undefined, undefined],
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

test('a sign-out reaches the group through the shell’s logout event, until it stops listening', () => {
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
	let signedOut = 0;
	const off = onSignOutEvent(manager, () => signedOut++);

	// Only the logout event signs out; a connect or an account update does not
	emit('shell:connected');
	emit('shell:accountUpdate');
	emit('shell:logout');
	assert.equal(signedOut, 1);
	off();
	emit('shell:logout');
	assert.equal(signedOut, 1);
});

test('the identity key is the signed-in person in their workspace', () => {
	// The same person and workspace, however the rest of the account changed, is the same key
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'acme' } }), 'u1/acme');
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'acme' }, displayName: 'Rod' } as IIdentityAccount), 'u1/acme');
	// Another workspace, or none, is another key
	assert.equal(identityKey({ userId: 'u1', organization: { id: 'globex' } }), 'u1/globex');
	assert.equal(identityKey({ userId: 'u1', organization: null }), 'u1/');
	// No one signed in
	assert.equal(identityKey(undefined), null);
	assert.equal(identityKey({ organization: { id: 'acme' } }), null);
});

// =============================================================================
// THE ROWS
// =============================================================================

/**
 * The first element in a tree (not rendered: walked through `children`) that matches.
 *
 * @param node - The tree.
 * @param match - The test.
 * @returns The element, or undefined.
 */
function findElement(node: React.ReactNode, match: (element: React.ReactElement) => boolean): React.ReactElement | undefined {
	for (const child of React.Children.toArray(node)) {
		if (!React.isValidElement(child)) continue;
		if (match(child)) return child;
		const found = findElement((child.props as { children?: React.ReactNode }).children, match);
		if (found) return found;
	}
	return undefined;
}

/**
 * A click as the DOM delivers it: the target's own handler, then each
 * ancestor's, out to the root, until one stops propagation.
 *
 * @param path - The elements from the root to the target.
 */
function click(path: React.ReactElement[]): void {
	let stopped = false;
	const event = {
		stopPropagation: () => {
			stopped = true;
		},
	};
	for (const element of [...path].reverse()) {
		(element.props as { onClick?: (event: unknown) => void }).onClick?.(event);
		if (stopped) return;
	}
}

test('a row opens its record once: from its Edit button, the row, or its keys', () => {
	let opened = 0;
	const row = OpenableRow({ onOpen: () => opened++, children: <span>prod-vectors</span> });
	const edit = findElement(row.props.children, (element) => (element.props as { children?: unknown }).children === 'Edit');
	assert.ok(edit);

	// The Edit button's click bubbles to the row: one open, not two
	click([row, edit]);
	assert.equal(opened, 1);
	click([row]);
	assert.equal(opened, 2);

	// Enter or Space on the focused row opens it; a key on the Edit button is the button's own
	const self = {};
	const key = (pressed: string, target: object): void => row.props.onKeyDown({ key: pressed, target, currentTarget: self, preventDefault: () => undefined });
	key('Enter', self);
	key(' ', self);
	assert.equal(opened, 4);
	key('Enter', {});
	key('Tab', self);
	assert.equal(opened, 4);
});

test('a service page’s Edit opens its connection once', async () => {
	// The page's rows are OpenableRows; the first one, drawn, then its Edit clicked
	const qdrant = TYPES.find((type) => type.type === 'qdrant')!;
	const edited: string[] = [];
	const page = ServicePageView({ type: qdrant, ctx: CALLERS.admin, connections: await connectionsFor('admin'), onAdd: () => undefined, onEdit: (connection) => edited.push(connection.id) });
	const rowElement = findElement(page, (element) => element.type === OpenableRow);
	assert.ok(rowElement);
	const row = OpenableRow(rowElement.props as IOpenableRowProps);
	const edit = findElement(row.props.children, (element) => (element.props as { children?: unknown }).children === 'Edit');
	assert.ok(edit);
	click([row, edit]);
	assert.deepEqual(edited, ['c3']);
});

test('a type takes the shell mark, else the icon most of its services carry, and none when that icon is not one colour', () => {
	// anthropic: two services carry i2, one i1; postgres's own icon is multi-colour, so no other service's icon stands in; slack's mark wins over its icon
	const services = { llm_c: { icon: 'i2', credentials: { type: 'anthropic' } }, llm_b: { icon: 'i1', credentials: { type: 'anthropic' } }, llm_d: { icon: 'i2', credentials: { type: 'anthropic' } }, db_a: { icon: 'i3', credentials: { type: 'postgres' } }, db_a_hosted: { icon: 'i1', credentials: { type: 'postgres' } }, db_b: { icon: 'i3', credentials: { type: 'postgres' } }, tool_x: { icon: 'i1' }, tool_slack: { icon: 'i1', credentials: { type: 'slack' } } };
	const logos = logosByType(services, { i1: 'one', i2: 'two', i3: 'multi' }, (svg) => (svg === 'multi' ? null : `<${svg}>`), { slack: 'mark' });
	assert.deepEqual(logos, { slack: '<mark>', anthropic: '<two>' });
});

test('a logo drawn from hostile SVG keeps only its shapes', () => {
	// Comments, processing instructions and CDATA that break out when read as HTML, and outside urls
	const svg = (inner: string): string => `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">${inner}<path d="M0 0h24v24H0z" fill="#000" clip-path="url(#a)" style="clip-path:url(https://x.test/c#c)"/></svg>`;
	const payloads = ['<!--><img src=x onerror=alert(1)>-->', '<g><!--><img src=x onerror=alert(1)>--></g>', '<?x ><img src=x onerror=alert(1)>?>', '<title><?x ><img src=x onerror=alert(1)>?></title>', '<title><![CDATA[><img src=x onerror=alert(1)>]]></title>', '<path d="M0 0" fill="#000" clip-path="url(https://x.test/f#a)"><![CDATA[><img src=x onerror=alert(1)>]]></path>'];
	for (const payload of payloads) {
		const logo = oneColourLogo(svg(payload), '7');
		assert.ok(logo, payload);
		const markup = renderToStaticMarkup(logo);
		assert.doesNotMatch(markup, /<img|<!|<\?|CDATA|onerror|url\((?!#rr-logo-7-)/i, payload);
	}
});
