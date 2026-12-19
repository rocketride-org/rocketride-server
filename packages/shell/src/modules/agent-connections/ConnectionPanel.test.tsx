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
 * node:test behaviour suite for the connection record panel (ConnectionPanel),
 * over the store and the in-memory seam: adding (the owner switch, a
 * suggested name that follows it, the verb naming the owner, the note, a
 * picked service), editing (the default line and Make it the default, what
 * uses it), Test (disabled over unsaved edits, its verdict retired by an
 * edit or a save), Delete and Discard confirmed, a connection that cannot be
 * used, save warnings, the key entered again when an edit moves where it
 * goes, a refused destination, a storage connection's reach, a type with
 * regions, removing a held optional secret, and an open panel with its typed
 * secret surviving a reconnect. Run via `./builder shell:test`.
 *
 * The runner has no DOM, so a panel is drawn by a shallow render
 * (util/testShallow): its function is called with a hook dispatcher of its
 * own, its element tree is walked, and the handlers it wires are called as a
 * click or a typed value would call them. Child components are not drawn;
 * their props are what the panel gave them. A static render (with each record
 * drawer drawn in place) checks the words a person reads.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { ServiceProperty } from 'rocketride';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import type { INodeConfigFormProps } from '../../components/node-config/NodeConfigForm';
import BooleanWidget from '../../components/node-config/widgets/BooleanWidget';
import EnumWidget from '../../components/node-config/widgets/EnumWidget';
import PropertyField from '../../components/node-config/widgets/PropertyField';
import { ToggleGroup } from '../../components/toggle-group/ToggleGroup';
import { find, findAll, shallow } from '../../util/testShallow';

import type { IConnection, IConnectionType, IUpdateConnectionInput, LevelRef } from './api';
import { AgentConnections } from './AgentConnections';
import { AgentConnectionsPage } from './AgentConnectionsSettings';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions, IConnectionPanelProps } from './ConnectionPanel';
import { ConnectionTestView, testRowWords } from './ConnectionTestView';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import type { MemoryAgentConnectionsApi } from './memoryApi';
import { SAVE_BEFORE_TEST_HINT } from './model';
import { NeedsAttention } from './NeedsAttention';
import { CALLERS, DEV, TYPES, sampleFor } from './sampleWorkspace';
import { createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';
import { addNote, suggestedName } from './view';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the panel wired). */
type AnyProps = Record<string, any>;

/**
 * A shell Button by its label.
 *
 * @param label - Its text.
 * @returns The matcher.
 */
const button = (label: string) => (element: React.ReactElement): boolean => element.type === Button && (element.props as AnyProps).children === label;

/**
 * An element's props; fails the test when it is absent.
 *
 * @param element - The element.
 * @param what - What it is, for the failure.
 * @returns Its props.
 */
function propsOf(element: React.ReactElement | undefined, what: string): AnyProps {
	assert.ok(element, `no ${what}`);
	return element.props as AnyProps;
}

/** Lets every pending read and write of the store and the stand-in finish. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/** PostgreSQL: several plain fields and an optional password (the sample workspace has no database). */
const POSTGRES: IConnectionType = {
	type: 'postgres',
	label: 'PostgreSQL',
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string', placeholder: 'db.example.com' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	] as ServiceProperty[],
};

/** The team's Qdrant (team-vectors): a connection holding a key, which the workspace admin may change. */
const TEAM_VECTORS = 'c5';

/**
 * A store over the sample workspace (PostgreSQL served too), loaded, as its workspace admin sees it.
 *
 * @returns The store and the seam it reads.
 */
async function loadedStore(): Promise<{ store: AgentConnectionsStore; api: MemoryAgentConnectionsApi }> {
	const api = createMemoryAgentConnectionsApi({ ...sampleFor('workspaceAdmin'), types: [...TYPES, POSTGRES] });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return { store, api };
}

/**
 * A connection as the store now holds it.
 *
 * @param store - The store.
 * @param id - The connection.
 * @returns It.
 */
function connectionOf(store: AgentConnectionsStore, id: string): IConnection {
	const found = store.getState().data?.overview.connections.find((connection) => connection.id === id);
	assert.ok(found, `no connection ${id}`);
	return found;
}

/**
 * A type the store serves.
 *
 * @param store - The store.
 * @param type - Its name.
 * @returns It.
 */
function typeOf(store: AgentConnectionsStore, type: string): IConnectionType {
	const found = store.getState().data?.types.find((candidate) => candidate.type === type);
	assert.ok(found, `no type ${type}`);
	return found;
}

/**
 * The edit panel's props for a connection, from the store as it is now.
 *
 * @param store - The store.
 * @param id - The connection.
 * @param parts - Props that differ.
 * @returns The props.
 */
function editProps(store: AgentConnectionsStore, id: string, parts: Partial<IConnectionPanelProps> = {}): IConnectionPanelProps {
	const connection = connectionOf(store, id);
	return { type: typeOf(store, connection.type), level: connection.level, connection, ctx: store.getState().data!.overview.ctx, actions: store.actions, onClose: () => undefined, ...parts };
}

/**
 * The panel's form props now.
 *
 * @param tree - The panel's tree.
 * @returns The form's props.
 */
const formOf = (tree: React.ReactElement): INodeConfigFormProps => propsOf(find(tree, (element) => element.type === NodeConfigForm), 'form') as INodeConfigFormProps;

/**
 * A banner by its variant and text.
 *
 * @param tree - The panel's tree.
 * @param variant - Its variant.
 * @param text - Its text.
 * @returns The banner, when shown.
 */
const bannerOf = (tree: React.ReactElement, variant: string, text: string): React.ReactElement | undefined => find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === variant && (element.props as AnyProps).children === text);

/**
 * Types a name into the panel's name field.
 *
 * @param panel - The panel.
 * @param name - The name.
 */
function typeName(panel: { render: () => React.ReactElement }, name: string): void {
	propsOf(find(panel.render(), (element) => element.type === InputField), 'name field').onChange({ target: { value: name } });
}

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
 * @param props - `panel`: the panel element.
 * @returns The panel, drawn.
 */
function InPlace({ panel }: { panel: React.ReactElement }): React.ReactElement {
	const draw = panel.type as (props: unknown) => React.ReactNode;
	return <>{drawersInPlace(draw(panel.props))}</>;
}

/** Operations that do nothing (the static renders only draw). */
const NO_ACTIONS: IConnectionActions = {
	create: async () => {
		throw new Error('not in a static render');
	},
	update: async () => {
		throw new Error('not in a static render');
	},
	remove: async () => undefined,
	test: async () => ({ ok: true }),
	refresh: async () => undefined,
};

/** The sample workspace's types by name. */
const QDRANT = TYPES.find((type) => type.type === 'qdrant')!;
const OPENAI = TYPES.find((type) => type.type === 'openai')!;

// =============================================================================
// ADDING: WHOSE IT WILL BE
// =============================================================================

/**
 * The add panel as the content opens it from a use, for a caller over the sample workspace.
 *
 * @param caller - Who adds.
 * @param created - Records what the panel hands back.
 * @param sent - Records what it creates.
 * @returns The panel.
 */
function addPanel(caller: keyof typeof CALLERS, created: IConnection[] = [], sent: AnyProps[] = []) {
	const ctx = CALLERS[caller];
	const levels: LevelRef[] = caller === 'workspaceAdmin' ? [{ kind: 'user' }, { kind: 'team', teamId: DEV.id }, { kind: 'org' }] : caller === 'teamAdmin' ? [{ kind: 'user' }, { kind: 'team', teamId: DEV.id }] : [{ kind: 'user' }];
	const actions: IConnectionActions = {
		...NO_ACTIONS,
		create: async (input) => {
			sent.push(input);
			return { id: 'new', type: input.type, name: input.name, level: input.level, ownerName: 'Rod', origin: '', fields: input.fields, secretsSet: Object.keys(input.secretFields), status: 'active', canEdit: true, isDefault: true };
		},
	};
	return shallow(ConnectionPanel, {
		type: OPENAI,
		level: { kind: 'user' },
		levels,
		ctx,
		note: (level: LevelRef) => addNote('openai', 'OpenAI', level, ctx, []),
		suggestName: (level: LevelRef) => suggestedName('openai', level, []),
		actions,
		onCreated: (connection: IConnection) => created.push(connection),
		onClose: () => undefined,
	});
}

/** The owner switch: the ToggleGroup in the field titled "This connection is for". */
const ownerSwitch = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === ToggleGroup && (element.props as AnyProps)['aria-label'] === 'This connection is for');

test('the owner switch is drawn only when adding with more than one level', async () => {
	// A member adds for themselves alone: no switch
	assert.equal(ownerSwitch(addPanel('member').render()), undefined);
	// A team admin: Me | My team; a workspace admin: Me | My team | My workspace, Me first
	assert.deepEqual(
		propsOf(ownerSwitch(addPanel('teamAdmin').render()), 'owner switch').options.map((option: AnyProps) => option.label),
		['Me', 'My team'],
	);
	const admin = propsOf(ownerSwitch(addPanel('workspaceAdmin').render()), 'owner switch');
	assert.deepEqual(
		admin.options.map((option: AnyProps) => [option.id, option.label]),
		[
			['user', 'Me'],
			[`team:${DEV.id}`, 'My team'],
			['org', 'My workspace'],
		],
	);
	assert.equal(admin.value, 'user');
	// Editing, whatever levels are given: no switch
	const { store } = await loadedStore();
	assert.equal(ownerSwitch(shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { levels: [{ kind: 'user' }, { kind: 'org' }] })).render()), undefined);
});

test('the name starts on the suggestion and follows the owner switch until the person types their own', () => {
	const panel = addPanel('workspaceAdmin');
	const name = (): string => propsOf(find(panel.render(), (element) => element.type === InputField), 'name field').value;
	const owner = (key: string): void => propsOf(ownerSwitch(panel.render()), 'owner switch').onChange(key);
	assert.equal(name(), 'my-openai');
	// A suggestion is not an edit: the form starts clean
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').dirty, false);

	// Moved to the team, then the workspace: the name follows; the subtitle and the note say whose
	owner(`team:${DEV.id}`);
	assert.equal(name(), 'team-openai');
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').subtitle, 'OpenAI · for Team Development');
	assert.ok(findAll(panel.render(), (element) => (element.props as AnyProps).children === 'It becomes the default for Team Development: everyone there uses it unless they use their own.').length === 1, 'no team note');
	owner('org');
	assert.equal(name(), 'workspace-openai');

	// Typed: it stays whatever the owner
	typeName(panel, 'shared-openai');
	owner('user');
	assert.equal(name(), 'shared-openai');
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').subtitle, 'OpenAI · for Me');
	// An owner the panel was not given changes nothing
	owner('team:team-ds');
	assert.equal(propsOf(ownerSwitch(panel.render()), 'owner switch').value, 'user');
});

test('the primary verb names the owner, and the add sends that level', async () => {
	const created: IConnection[] = [];
	const sent: AnyProps[] = [];
	const panel = addPanel('workspaceAdmin', created, sent);
	const primary = (): React.ReactElement | undefined => find(panel.render(), (element) => element.type === Button && (element.props as AnyProps).variant === 'primary');
	// Clean: no primary verb yet
	assert.equal(primary(), undefined);

	// A key typed: the verb names the person, then follows the owner
	formOf(panel.render()).onChange({ apikey: 'sk-new-0001' });
	assert.equal(propsOf(primary(), 'primary').children, 'Add as my connection');
	propsOf(ownerSwitch(panel.render()), 'owner switch').onChange(`team:${DEV.id}`);
	assert.equal(propsOf(primary(), 'primary').children, 'Add for my team');
	propsOf(ownerSwitch(panel.render()), 'owner switch').onChange('org');
	assert.equal(propsOf(primary(), 'primary').children, 'Add for my workspace');

	// Added: at the workspace, under the name that followed, and handed back
	formOf(panel.render()).onSubmit({ apikey: 'sk-new-0001' });
	await settle();
	assert.deepEqual(sent, [{ type: 'openai', level: { kind: 'org' }, name: 'workspace-openai', fields: {}, secretFields: { apikey: 'sk-new-0001' } }]);
	assert.deepEqual(
		created.map((connection) => connection.name),
		['workspace-openai'],
	);
});

test('the connection panel adds from a use: its note, generated fields, no Delete, a clean footer', () => {
	const ctx = CALLERS.teamAdmin;
	const markup = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={QDRANT} level={{ kind: 'team', teamId: DEV.id }} ctx={ctx} note={() => 'For Stock Research › Filings. It is added for Team Development; its default for Qdrant stays as it is.'} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(markup, /New Qdrant connection Qdrant · for Team Development/);
	assert.match(markup, /For Stock Research › Filings\. It is added for Team Development; its default for Qdrant stays as it is\./);
	assert.match(markup, /Name/);
	assert.match(markup, /Server/);
	assert.match(markup, /API key/);
	assert.match(markup, /Test connection/);
	assert.doesNotMatch(markup, /Delete/);
	assert.doesNotMatch(markup, /Add as my connection|Add for my team/);
	// Without a note, none is drawn
	const plain = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={QDRANT} level={{ kind: 'user' }} ctx={ctx} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.doesNotMatch(plain, /For Stock Research/);
});

test('the name field gives the rule in words and an example it accepts', () => {
	const markup = renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={QDRANT} level={{ kind: 'user' }} ctx={CALLERS.workspaceAdmin} actions={NO_ACTIONS} onClose={() => undefined} />} />);
	assert.match(markup, /placeholder="work-qdrant"/);
	assert.match(text(markup), /Letters, digits, - and _ only, up to 64 characters\./);
	// The input names the hint, so a screen reader reads the rule with the field
	assert.match(markup, /id="rr-connection-name"[^>]*aria-describedby="rr-connection-name-help"|aria-describedby="rr-connection-name-help"[^>]*id="rr-connection-name"/);
	assert.match(markup, /id="rr-connection-name-help"/);
});

test('Add Connection given services asks for the service first, shows its fields once picked, and adds at the panel’s level', async () => {
	const { store } = await loadedStore();
	const data = store.getState().data!;
	const created: IConnection[] = [];
	const panel = shallow(ConnectionPanel, { services: data.types, level: { kind: 'user' }, ctx: data.overview.ctx, actions: store.actions, onCreated: (connection: IConnection) => created.push(connection), onClose: () => undefined });
	let form = panel.render();

	// The Service field comes first, offering every service by label; no fields, no Test, until one is picked
	assert.deepEqual(
		findAll(form, (element) => element.type === PropertyField).map((element) => (element.props as AnyProps).title),
		['Service', 'Name'],
	);
	const service = (): AnyProps => propsOf(find(form, (element) => element.type === EnumWidget), 'Service field');
	assert.deepEqual(
		service().options.map(([, label]: [unknown, string]) => label),
		['Anthropic', 'Google', 'OpenAI', 'PostgreSQL', 'Qdrant', 'Tavily'],
	);
	assert.equal(service().value, undefined);
	assert.equal(find(form, (element) => element.type === NodeConfigForm), undefined);
	assert.equal(find(form, button('Test connection')), undefined);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New connection');

	// Picked: that service's fields; another pick replaces them
	const fieldNames = (): string[] => formOf(form).schema.properties.map((property: { name: string }) => property.name);
	service().onChange('openai');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['apikey']);
	service().onChange('qdrant');
	form = panel.render();
	assert.deepEqual(fieldNames(), ['url', 'apikey']);
	assert.equal(propsOf(find(form, (element) => element.type === DetailPanel), 'panel').title, 'New Qdrant connection');
	assert.ok(find(form, button('Test connection')));

	// Named and added: the person's own Qdrant connection, their first, so their default
	typeName(panel, 'my-vectors');
	formOf(panel.render()).onSubmit({ url: 'https://mine.example:6333', apikey: 'my-key-1234' });
	await settle();
	const added = store.getState().data!.overview.connections.find((connection) => connection.name === 'my-vectors');
	assert.ok(added);
	assert.equal(added.type, 'qdrant');
	assert.deepEqual(added.level, { kind: 'user' });
	assert.equal(added.isDefault, true);
	assert.deepEqual(
		created.map((connection) => connection.id),
		[added.id],
	);
});

// =============================================================================
// EDITING: THE DEFAULT AND WHAT USES IT
// =============================================================================

/** The words on the default line. */
const defaultWords = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === 'span' && typeof (element.props as AnyProps).children === 'string' && /default for/.test((element.props as AnyProps).children)).map((element) => (element.props as AnyProps).children);

test('an edit says when the connection is its owner’s default, and offers no verb then', async () => {
	const { store } = await loadedStore();
	let set = 0;
	const tree = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { onSetDefault: async () => void set++ })).render();
	assert.deepEqual(defaultWords(tree), ['The default for Qdrant: everyone in Team Development uses it unless they use their own.']);
	assert.equal(find(tree, button('Make it the default')), undefined);
	assert.equal(set, 0);

	// The person's own default, and the workspace's
	assert.deepEqual(defaultWords(shallow(ConnectionPanel, editProps(store, 'c1')).render()), ['Your default for Anthropic: everything of yours uses it unless you choose otherwise.']);
	// The workspace's comes after a person's own and their home team's
	assert.deepEqual(defaultWords(shallow(ConnectionPanel, editProps(store, 'c3')).render()), ["The default for Anthropic: everyone in Workspace acme uses it unless they use their own or their home team's default."]);
});

test('an edit of a connection that is not the default offers Make it the default, only when it may be changed', async () => {
	const { store, api } = await loadedStore();
	const second = await store.actions.create({ type: 'qdrant', level: { kind: 'team', teamId: DEV.id }, name: 'team-vectors-2', fields: { url: 'https://q2.example:6333' }, secretFields: { apikey: 'key-0002' } });
	assert.equal(second.isDefault, false);

	// Editable, with the verb given: the line and the verb; the verb makes it the default
	const panel = shallow(ConnectionPanel, editProps(store, second.id, { onSetDefault: () => store.actions.setDefault(second.id) }));
	let tree = panel.render();
	assert.deepEqual(defaultWords(tree), ['Not the default for Qdrant.']);
	propsOf(find(tree, button('Make it the default')), 'Make it the default').onClick();
	await settle();
	assert.equal(connectionOf(store, second.id).isDefault, true);
	assert.equal((await api.overview()).connections.find((connection) => connection.id === TEAM_VECTORS)?.isDefault, false);
	// The page hands the panel the connection as now listed: the default line
	tree = panel.render({ connection: connectionOf(store, second.id) });
	assert.deepEqual(defaultWords(tree), ['The default for Qdrant: everyone in Team Development uses it unless they use their own.']);

	// One the caller may not change, or no verb given: the line, no verb
	const notMine = { ...connectionOf(store, TEAM_VECTORS), canEdit: false };
	tree = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { connection: notMine, onSetDefault: async () => undefined })).render();
	assert.deepEqual(defaultWords(tree), ['Not the default for Qdrant.']);
	assert.equal(find(tree, button('Make it the default')), undefined);
	tree = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS)).render();
	assert.equal(find(tree, button('Make it the default')), undefined);

	// A server that does not say whether it is a default: no line
	const { isDefault: _isDefault, ...unknown } = connectionOf(store, TEAM_VECTORS);
	assert.deepEqual(defaultWords(shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { connection: unknown })).render()), []);
});

test('Make it the default refused shows why, and the panel stays', async () => {
	const { store } = await loadedStore();
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { connection: { ...connectionOf(store, TEAM_VECTORS), isDefault: false }, onSetDefault: async () => Promise.reject(new Error('Only a team admin changes the team connections')) }));
	propsOf(find(panel.render(), button('Make it the default')), 'Make it the default').onClick();
	await settle();
	assert.ok(bannerOf(panel.render(), 'error', 'Only a team admin changes the team connections'), 'no error banner');
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').open, true);
});

test('an edit lists the caller’s uses that resolve to it, or says none of them does; none given draws no list', async () => {
	const { store } = await loadedStore();
	const words = (tree: React.ReactElement): string => text(renderToStaticMarkup(<>{drawersInPlace(tree)}</>));
	const listed = words(shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { usedByNames: ['Stock Research › Filings', 'trace_test › Embed'] })).render());
	assert.match(listed, /Your uses Stock Research › Filings trace_test › Embed/);
	// The list is the caller's own uses, so an empty one says nothing of anyone else's
	assert.match(words(shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { usedByNames: [] })).render()), /Your uses None of your listed uses resolve to it\./);
	assert.doesNotMatch(words(shallow(ConnectionPanel, editProps(store, TEAM_VECTORS)).render()), /Your uses/);
});

test('the connection panel edits: secrets saved securely with Replace, Delete on the left, Test enabled', async () => {
	const { store } = await loadedStore();
	const raw = renderToStaticMarkup(<InPlace panel={<ConnectionPanel {...editProps(store, TEAM_VECTORS)} actions={NO_ACTIONS} />} />);
	const markup = text(raw);
	assert.match(markup, /team-vectors Qdrant · for Team Development/);
	assert.match(markup, /Saved securely/);
	assert.match(markup, /Replace/);
	assert.match(markup, /Delete/);
	assert.doesNotMatch(markup, / Save /);
	// Unchanged, the saved connection can be tested: Test is enabled, with no hint beside it
	assert.match(raw, /<button type="button" style="[^"]*">Test connection<\/button>/);
	assert.doesNotMatch(markup, /Save your changes first/);
});

test('the connection panel of a type with scopes edits what the connection allows', async () => {
	const { store } = await loadedStore();
	// Qdrant as the server answers it: its collections are a field of the form
	const scoped = { ...QDRANT, fields: [...QDRANT.fields!, { name: 'scopes', path: 'scopes', title: 'Collections', description: 'The collections this connection may reach.', type: 'array', item: { name: 'collection', type: 'string', title: 'Collection' }, default: [] } as ServiceProperty] };
	const vectors = connectionOf(store, TEAM_VECTORS);
	const allowing = { ...vectors, fields: { ...vectors.fields, scopes: ['docs', 'invoices'] }, grants: ['docs', 'invoices'] };
	const markup = renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={scoped} level={allowing.level} connection={allowing} ctx={CALLERS.workspaceAdmin} actions={NO_ACTIONS} onClose={() => undefined} />} />);
	assert.match(text(markup), /Collections/);
	// Each collection it allows is a value of the form, to change or remove
	assert.match(markup, /value="docs"/);
	assert.match(markup, /value="invoices"/);
	// A new one offers the field too, empty
	const adding = text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel type={scoped} level={{ kind: 'user' }} ctx={CALLERS.workspaceAdmin} actions={NO_ACTIONS} onClose={() => undefined} />} />));
	assert.match(adding, /Collections/);
});

// =============================================================================
// TEST, DELETE, DISCARD
// =============================================================================

test('Test checks the saved connection: disabled over unsaved edits, its verdict retired by an edit and by a save', async () => {
	const { store } = await loadedStore();
	let closed = 0;
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { onClose: () => closed++ }));
	let tree = panel.render();

	// Unchanged: Test runs, and its pass shows
	const testButton = (): AnyProps => propsOf(find(tree, button('Test connection')), 'Test');
	assert.equal(testButton().disabled, false);
	testButton().onClick();
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === ConnectionTestView), 'verdict').result.ok, true);

	// A new key typed: the pass goes, Test waits for the save and says why
	const edited = { ...formOf(tree).config, apikey: 'bad-key-0000' };
	formOf(tree).onChange(edited);
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(testButton().disabled, true);
	assert.ok(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length === 1);

	// A discard is asked for while it is dirty
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onCancel();
	tree = panel.render();
	assert.equal(closed, 0);

	// Saved (the form submits its validated values): open, clean, Test back, no verdict from before
	formOf(tree).onSubmit(edited);
	await settle();
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, false);
	assert.equal(testButton().disabled, false);
	assert.equal(findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length, 0);
	assert.equal(find(tree, (element) => element.type === ConnectionTestView), undefined);
	assert.equal(closed, 0);
});

test('a dirty panel asks before it discards; a clean one closes at once', async () => {
	const { store } = await loadedStore();
	let closed = 0;
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { onClose: () => closed++ }));
	let tree = panel.render();

	// Clean: Cancel closes, no question
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	assert.equal(closed, 1);
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);

	// Dirty: the panel tells the shell (its X and Escape ask too), and Cancel asks
	typeName(panel, 'renamed-vectors');
	tree = panel.render();
	assert.equal(propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty, true);
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	const prompt = propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt');
	assert.deepEqual([prompt.title, prompt.confirmLabel, prompt.cancelLabel], ['Discard changes?', 'Discard', 'Keep Editing']);
	assert.equal(closed, 1);

	// Keep Editing: the prompt goes, the edit stays
	prompt.onCancel();
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);
	assert.equal(propsOf(find(tree, (element) => element.type === InputField), 'name').value, 'renamed-vectors');
	assert.equal(closed, 1);

	// Discard: the panel closes
	propsOf(find(tree, button('Cancel')), 'Cancel').onClick();
	tree = panel.render();
	propsOf(find(tree, (element) => element.type === ConfirmDialog), 'discard prompt').onConfirm();
	assert.equal(closed, 2);
});

test('a connection that cannot be used says why in its panel, and its Delete, confirmed, removes it', async () => {
	// The team's Qdrant, saved before its type, as the server lists it
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const seed = sampleFor('workspaceAdmin');
	const api = createMemoryAgentConnectionsApi({ ...seed, connections: (seed.connections ?? []).map((connection) => (connection.id === TEAM_VECTORS ? { ...connection, problem } : connection)) });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	let deleted = 0;
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { onDeleted: () => deleted++ }));
	let tree = panel.render();

	// Why, above its fields, in the warning tone
	assert.ok(bannerOf(tree, 'warning', problem), 'no problem banner');
	assert.match(text(renderToStaticMarkup(<InPlace panel={<ConnectionPanel {...editProps(store, TEAM_VECTORS)} actions={NO_ACTIONS} />} />)), new RegExp(`team-vectors Qdrant · for Team Development ${problem.slice(0, 30)}`));

	// Delete asks first, in the words the model gives; Cancel keeps it
	propsOf(find(tree, button('Delete')), 'Delete').onClick();
	tree = panel.render();
	const confirm = propsOf(find(tree, (element) => element.type === ConfirmDialog), 'delete confirmation');
	assert.equal(confirm.title, 'Delete connection?');
	assert.equal(confirm.message, 'team-vectors will be deleted.');
	confirm.onCancel();
	tree = panel.render();
	assert.equal(find(tree, (element) => element.type === ConfirmDialog), undefined);
	assert.equal(deleted, 0);

	// Confirmed: gone, and the panel's opener told
	propsOf(find(tree, button('Delete')), 'Delete').onClick();
	propsOf(find(panel.render(), (element) => element.type === ConfirmDialog), 'delete confirmation').onConfirm();
	await settle();
	assert.equal(deleted, 1);
	assert.equal(store.getState().data!.overview.connections.some((connection) => connection.id === TEAM_VECTORS), false);
});

test('a used connection’s Delete says how many uses it takes with it; a refused Delete says why and stays', async () => {
	const { store } = await loadedStore();
	let deleted = 0;
	const actions: IConnectionActions = { ...store.actions, remove: async () => Promise.reject(new Error('Only a team admin changes the team connections')) };
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { actions, onDeleted: () => deleted++ }));
	propsOf(find(panel.render(), button('Delete')), 'Delete').onClick();
	const confirm = propsOf(find(panel.render(), (element) => element.type === ConfirmDialog), 'delete confirmation');
	assert.equal(confirm.message, 'team-vectors will be deleted. The 1 use that resolves to it goes to the next connection in line, or will need setting up.');
	confirm.onConfirm();
	await settle();
	assert.equal(deleted, 0);
	assert.ok(bannerOf(panel.render(), 'error', 'Only a team admin changes the team connections'), 'no error banner');
	assert.equal(propsOf(find(panel.render(), button('Delete')), 'Delete').disabled, false);
});

// =============================================================================
// SAVE WARNINGS
// =============================================================================

const REGION_WARNING = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint. Clear the custom endpoint to use the region.';

test('a connection added with warnings stays to show them, its fields locked, and Done hands it to the opener', async () => {
	const { store } = await loadedStore();
	const ctx = store.getState().data!.overview.ctx;
	const handed: IConnection[] = [];
	const created: string[] = [];
	const tested: AnyProps[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		create: async (input) => {
			const connection = await store.actions.create(input);
			created.push(connection.id);
			return { ...connection, warnings: [REGION_WARNING] };
		},
		test: async (target) => (tested.push(target as AnyProps), { ok: true, message: 'reached' }),
	};
	const panel = shallow(ConnectionPanel, { type: QDRANT, level: { kind: 'user' }, ctx, actions, onCreated: (connection: IConnection) => handed.push(connection), onClose: () => undefined });

	typeName(panel, 'parse-eu');
	formOf(panel.render()).onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();

	// Added, and not yet handed back: the warning shows, the fields lock, and Done is the one verb
	assert.equal(handed.length, 0);
	assert.ok(bannerOf(panel.render(), 'warning', 'Added. ' + REGION_WARNING), 'no warning banner');
	assert.equal(formOf(panel.render()).disabled, true);
	const footer = propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').footer as React.ReactElement;
	assert.ok(button('Done')(footer), 'the footer is not Done');
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').dirty, false);

	// A second submit (the form is locked, but a stray Enter must not) creates nothing more
	formOf(panel.render()).onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();
	assert.equal(created.length, 1);

	// Test runs on the connection just added, by its id, not as an unsaved form
	propsOf(find(panel.render(), button('Test connection')), 'test').onClick();
	await settle();
	assert.deepEqual(tested, [{ connectionId: created[0] }]);

	// Done hands the added connection to the opener, as an add without warnings does at once
	(footer.props as AnyProps).onClick();
	assert.deepEqual(
		handed.map((connection) => [connection.name, connection.warnings]),
		[['parse-eu', [REGION_WARNING]]],
	);
});

test('with no opener to hand it to, Done and the panel close still close it', async () => {
	const { store } = await loadedStore();
	let closed = 0;
	const actions: IConnectionActions = {
		...store.actions,
		create: async (input) => ({ ...(await store.actions.create(input)), warnings: [REGION_WARNING] }),
	};
	const panel = shallow(ConnectionPanel, { type: QDRANT, level: { kind: 'user' }, ctx: store.getState().data!.overview.ctx, actions, onClose: () => closed++ });
	typeName(panel, 'parse-eu');
	formOf(panel.render()).onSubmit({ url: 'https://q.example.com', apikey: 'new-key-0001' });
	await settle();

	const detail = propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel');
	((detail.footer as React.ReactElement).props as AnyProps).onClick();
	detail.onClose();
	assert.equal(closed, 2);
});

test('a save that stood with warnings shows them under the form; the next save without any clears them', async () => {
	const { store } = await loadedStore();
	let warn = true;
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			const saved = await store.actions.update(connectionId, changes);
			return warn ? { ...saved, warnings: [REGION_WARNING] } : saved;
		},
	};
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { actions }));
	const rename = async (name: string): Promise<void> => {
		typeName(panel, name);
		formOf(panel.render()).onSubmit({ ...formOf(panel.render()).config });
		await settle();
	};

	await rename('vectors-2');
	assert.ok(bannerOf(panel.render(), 'warning', 'Saved. ' + REGION_WARNING), 'no warning banner');
	// The panel stays open on the saved connection, as any save does
	assert.ok(find(panel.render(), button('Cancel')), 'the edit footer is gone');

	warn = false;
	await rename('vectors-3');
	assert.equal(bannerOf(panel.render(), 'warning', 'Saved. ' + REGION_WARNING), undefined);
});

// =============================================================================
// THE KEY AGAIN
// =============================================================================

/** The server's refusal of a moved key without it (`rrext_credentials` `update`). */
const KEY_AGAIN_SENTENCE = "Changing url needs the key entered again: a connection's key goes only where it was entered for";

/**
 * Team-vectors' panel over the store, with every update it sends recorded,
 * and the first one refused when asked to be.
 *
 * @param sendingFields - Qdrant's sending fields as `types` answers them; undefined for a server before them.
 * @param refuseFirst - Whether the server refuses the first update as a move without the key.
 * @returns The panel, what it sent, its form's props now, and an error banner by its text.
 */
async function keyPanel(sendingFields: string[] | undefined, refuseFirst: boolean) {
	const { store } = await loadedStore();
	const type = sendingFields ? { ...QDRANT, sendingFields } : QDRANT;
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (refuseFirst && sent.length === 1) throw Object.assign(new Error(KEY_AGAIN_SENTENCE), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.url', requires: 'secretFields' });
			return store.actions.update(connectionId, changes);
		},
	};
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { type, actions }));
	const form = (): INodeConfigFormProps => formOf(panel.render());
	const banner = (words: string): React.ReactElement | undefined => bannerOf(panel.render(), 'error', words);
	return { panel, sent, form, banner };
}

test('an edit moving where the key goes asks for the key at the key field, and sends it with the move', async () => {
	const { sent, form, banner } = await keyPanel(['url'], false);
	assert.deepEqual(form().notes, {});

	// The server moved: the key field says the key is needed again
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { apikey: 'Changing url needs the key entered again' });

	// Saved without it: nothing is sent, the banner says why, and the edit stays
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 0);
	assert.ok(banner('Changing url needs the key entered again'), 'no banner');
	assert.equal(form().config.url, 'https://other.example:6333');

	// The key typed (Replace, then the new key): the move and the key go together, and the panel comes back clean
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } }]);
	assert.deepEqual(form().notes, {});
});

test('an edit that moves nothing asks for no key', async () => {
	const { panel, sent, form } = await keyPanel(['url'], false);

	// A rename: no note, and no key sent
	typeName(panel, 'vectors-2');
	assert.deepEqual(form().notes, {});
	form().onSubmit(form().config);
	await settle();
	assert.deepEqual(sent, [{ name: 'vectors-2' }]);
});

test('the server’s refusal of a move without the key shows its sentence, keeps the edit, and asks for the key', async () => {
	// A server before sendingFields: the form asks for nothing, and the server refuses
	const { sent, form, banner } = await keyPanel(undefined, true);
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, {});
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' } }]);

	// Its sentence on the form, in the banner and at the key field; the edit kept
	assert.ok(banner(KEY_AGAIN_SENTENCE), 'no banner with the server’s sentence');
	assert.deepEqual(form().notes, { apikey: KEY_AGAIN_SENTENCE });
	assert.equal(form().config.url, 'https://other.example:6333');

	// Saved again without the key: held here, not sent
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 1);

	// With the key: sent with the move
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent[1], { fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } });
});

test('an optional key left blank sends none with a move: the refusal shows at the key field, the edit stays, and the typed key goes', async () => {
	// PostgreSQL, its password optional, as a server with sendingFields answers it; a connection holding a password
	const postgres = { ...POSTGRES, sendingFields: ['host', 'port'] };
	const warehouse: IConnection = { id: 'p1', type: 'postgres', name: 'warehouse', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: { host: 'db.acme.io', port: 5432, user: 'reader' }, secretsSet: ['password'], status: 'active', canEdit: true };
	const sentence = "Changing host needs the key entered again: a connection's key goes only where it was entered for";

	// The server as T1 has it: a move without the key, of a row holding one, is refused
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...NO_ACTIONS,
		update: async (_connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (!changes.secretFields) throw Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field: 'fields.host', requires: 'secretFields' });
			return { ...warehouse, fields: { ...(changes.fields ?? warehouse.fields) } };
		},
	};
	const panel = shallow(ConnectionPanel, { type: postgres, level: warehouse.level, connection: warehouse, ctx: CALLERS.member, actions, onClose: () => undefined });
	const form = (): INodeConfigFormProps => formOf(panel.render());

	// The host moved: the optional password field says the key is needed again
	const moved = { ...form().config, host: 'db.attacker.example' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { password: 'Changing host needs the key entered again' });

	// Left blank: the move goes with NO secretFields (nothing cleared); refused, its sentence shows at the key field and in the banner, the edit kept
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { host: 'db.attacker.example', port: 5432, user: 'reader' } }]);
	assert.equal('secretFields' in sent[0], false);
	assert.ok(bannerOf(panel.render(), 'error', sentence), 'no banner with the server’s sentence');
	assert.deepEqual(form().notes, { password: sentence });
	assert.equal(form().config.host, 'db.attacker.example');

	// The password typed: it goes with the fields, and the panel comes back clean
	const typed = { ...moved, password: 'pw-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	assert.deepEqual(sent[1], { fields: { host: 'db.attacker.example', port: 5432, user: 'reader' }, secretFields: { password: 'pw-0001' }, destination: { host: 'db.attacker.example', port: 5432 } });
	assert.deepEqual(form().notes, {});
});

/** The server's refusal of a key stating a place the connection no longer sends to. */
const ELSEWHERE_SENTENCE = "This key would go elsewhere than you see: the connection's url is not what destination says. Load the connection again, check where it points, and enter the key again";

test('a key whose destination the server refuses: the panel loads the connection again, says where it points, shows the sentence, and the key is entered again', async () => {
	// Team-vectors open in the panel, its type answering its sending field
	const { store, api } = await loadedStore();
	const qdrant = { ...QDRANT, sendingFields: ['url'] };

	// The server as 3fd05f7dd has it: a key stating a place the connection no longer sends to is refused, naming the field
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (connectionId: string, changes: IUpdateConnectionInput): Promise<IConnection> => {
			sent.push(changes);
			if (sent.length === 1) throw Object.assign(new Error(ELSEWHERE_SENTENCE), { code: 'TASK_INVALID_ARGUMENT', field: 'destination.url', fields: ['destination.url'], requires: 'destination' });
			return store.actions.update(connectionId, changes);
		},
	};
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { type: qdrant, actions }));
	const form = (): INodeConfigFormProps => formOf(panel.render());

	// Another admin moves it after the panel loaded
	await api.updateConnection(TEAM_VECTORS, { fields: { url: 'https://moved.example:6333' } });

	// The admin enters a new key: it states where they see it go, the url as loaded
	const typed = { ...form().config, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://qdrant.dev.acme.io:6333' } }]);

	// Refused: the panel loaded it again, says where it points now, and shows the server's sentence
	assert.ok(bannerOf(panel.render(), 'error', ELSEWHERE_SENTENCE), 'no banner with the server’s sentence');
	assert.ok(bannerOf(panel.render(), 'warning', 'Where it sends its key now: Server https://moved.example:6333'), 'no word of where it points now');
	assert.equal(form().config.url, 'https://moved.example:6333');

	// The typed key is not in the reloaded form: the key field shows the saved marker, no text
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.deepEqual(form().heldSecrets, ['apikey']);
	assert.equal(propsOf(find(panel.render(), (element) => element.type === DetailPanel), 'panel').dirty, false);

	// Entered again, having seen where it goes: it states the new place, and goes
	const again = { ...form().config, apikey: 'new-key-0002' };
	form().onChange(again);
	form().onSubmit(again);
	await settle();
	assert.deepEqual(sent[1], { secretFields: { apikey: 'new-key-0002' }, destination: { url: 'https://moved.example:6333' } });
	assert.equal(bannerOf(panel.render(), 'warning', 'Where it sends its key now: Server https://moved.example:6333'), undefined);
});

test('a refused key whose reload fails is taken out of the form: the sentence and every other edit stay, and the key is entered again', async () => {
	// Before (CodeRabbit, #3745): a failed reload left the typed key in the form, so a later save sent it with an edited endpoint
	const { store } = await loadedStore();
	const qdrant = { ...QDRANT, sendingFields: ['url'] };
	const sent: IUpdateConnectionInput[] = [];
	const actions: IConnectionActions = {
		...store.actions,
		update: async (): Promise<IConnection> => {
			sent.push({});
			throw Object.assign(new Error(ELSEWHERE_SENTENCE), { code: 'TASK_INVALID_ARGUMENT', field: 'destination.url', fields: ['destination.url'], requires: 'destination' });
		},
		// The reload fails: the server cannot be read
		refresh: async (): Promise<IConnection | undefined> => {
			throw new Error('The connections could not be read again');
		},
	};
	const panel = shallow(ConnectionPanel, editProps(store, TEAM_VECTORS, { type: qdrant, actions }));
	const form = (): INodeConfigFormProps => formOf(panel.render());

	// A new key, with another edit beside it
	const typed = { ...form().config, apikey: 'new-key-0001', collection: 'edited' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.equal(sent.length, 1);

	// The typed key is gone; the other edit stays; the server's sentence is still shown
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.equal(form().config.collection, 'edited');
	assert.ok(bannerOf(panel.render(), 'error', ELSEWHERE_SENTENCE), 'no banner with the server’s sentence');
});

// =============================================================================
// A RECONNECT
// =============================================================================

test('a reconnect whose connect arrives before its account (VS Code) keeps the open panel and its typed secret', async () => {
	// A store whose host identity and session the test drives
	const api = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const host = { identity: 'rod/acme' as string | null, sessionChanged: null as (() => void) | null };
	const store = createAgentConnectionsStore({
		getApi: () => api,
		identity: () => host.identity,
		onSessionChange: (listener) => {
			host.sessionChanged = listener;
			return () => {
				host.sessionChanged = null;
			};
		},
	});
	store.subscribe(() => undefined);
	await settle();

	// Settings shows the page: the page, its body, the content
	const pageTree = shallow(AgentConnectionsPage, { store }).render();
	const bodyElement = find(pageTree, (element) => (element.props as AnyProps).store === store && element.type !== AgentConnectionsPage);
	assert.ok(bodyElement);
	const body = shallow(bodyElement.type as (props: AnyProps) => React.ReactElement, bodyElement.props as AnyProps);
	const content = shallow(AgentConnections, propsOf(find(body.render(), (element) => element.type === AgentConnections), 'content') as React.ComponentProps<typeof AgentConnections>);

	// Team-vectors opened for edit (Edit on a picker line), and a new key typed into it
	propsOf(find(content.render(), (element) => element.type === NeedsAttention), 'attention box').handlers.onEdit(TEAM_VECTORS);
	const panelElement = find(content.render(), (element) => element.type === ConnectionPanel);
	assert.equal(panelElement?.key, `edit-${TEAM_VECTORS}`);
	const panel = shallow(ConnectionPanel, propsOf(panelElement, 'connection panel') as IConnectionPanelProps);
	const form = formOf(panel.render());
	form.onChange({ ...form.config, apikey: 'typed-secret-9999' });
	panel.render();

	/** Draws the chain again as the store now is: the body, its content, its panel; what each holds. */
	const draw = (): { content: boolean; panelKey: unknown; typed: unknown; dirty: unknown } => {
		const contentNow = find(body.render(), (element) => element.type === AgentConnections);
		if (!contentNow) return { content: false, panelKey: undefined, typed: undefined, dirty: undefined };
		const panelNow = find(content.render(contentNow.props as AnyProps), (element) => element.type === ConnectionPanel);
		if (!panelNow) return { content: true, panelKey: undefined, typed: undefined, dirty: undefined };
		const tree = panel.render(panelNow.props as AnyProps);
		return { content: true, panelKey: panelNow.key, typed: formOf(tree).config.apikey, dirty: propsOf(find(tree, (element) => element.type === DetailPanel), 'panel').dirty };
	};
	const kept = { content: true, panelKey: `edit-${TEAM_VECTORS}`, typed: 'typed-secret-9999', dirty: true };
	assert.deepEqual(draw(), kept);

	// Every state the store passes through draws the same content, panel and secret
	const seen: Array<ReturnType<typeof draw>> = [];
	store.subscribe(() => seen.push(draw()));

	// The connection dropped and came back: connected, its account not known yet
	host.identity = null;
	assert.ok(host.sessionChanged);
	host.sessionChanged();
	await settle();
	// The account arrives as the same person: a reload in place
	host.identity = 'rod/acme';
	host.sessionChanged();
	await settle();

	assert.ok(seen.length > 0);
	for (const state of seen) assert.deepEqual(state, kept);
	assert.deepEqual(draw(), kept);
	assert.equal(store.getState().data?.identity, 'rod/acme');
});

// =============================================================================
// A TYPE WITH REGIONS
// =============================================================================

/**
 * The credential types as the engine resolves them: the snapshot the egress
 * tests run on, written by the engine alone (R269: a type with regions gets
 * its region field there).
 */
const ENGINE_TYPES = JSON.parse(readFileSync(new URL('../../../../ai/tests/ai/credentials/credential_types.json', import.meta.url), 'utf8')) as Record<string, { label: string; description: string; properties: unknown[] }>;

test('a connection of a type with regions picks its region in an enum field, the first its default', () => {
	// The real Baidu Qianfan type, its fields as the server's types answer hands them to the seam
	const qianfan = ENGINE_TYPES.qianfan;
	const type: IConnectionType = { type: 'qianfan', label: qianfan.label, fields: qianfan.properties as unknown as ServiceProperty[] };
	const panel = shallow(ConnectionPanel, { type, level: { kind: 'user' }, ctx: CALLERS.member, actions: NO_ACTIONS, onClose: () => undefined });
	const formProps = formOf(panel.render());

	// The form draws the region as it draws any enum field: its regions by label, in order, the first shown as the default
	const render = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: unknown) => React.ReactElement }).render;
	const form = shallow((props: INodeConfigFormProps) => render(props, null), formProps);
	const fields = findAll(form.render(), (element) => element.type === PropertyField);
	assert.deepEqual(
		fields.map((field) => (field.props as AnyProps).title),
		['API key', 'Region'],
	);
	assert.equal(propsOf(fields[1], 'Region field').required, false);
	const region = propsOf(find(fields[1], (element) => element.type === EnumWidget), 'Region enum');
	assert.deepEqual(region.options, [
		['china', 'China (mainland)'],
		['global', 'International'],
	]);
	assert.equal(region.value, 'china');
	assert.equal(region.ghost, true);
});

// =============================================================================
// A STORAGE CONNECTION'S REACH
// =============================================================================

/** The reach's field frame: its label and help line. */
const everyScopeField = (element: React.ReactElement): boolean => element.type === PropertyField && (element.props as AnyProps).id === 'rr-connection-every-scope';

/** A storage type's bucket list (titled as the shipped s3's). */
const BUCKET_LIST = [{ name: 'scopes', path: 'scopes', type: 'array', title: 'Buckets', item: { name: 'bucket', type: 'string', title: 'Bucket' } }] as unknown as IConnectionType['fields'];

/** A saved storage connection, holding the scopes given. */
const bucketsHolding = (scopes: string[]): IConnection => ({ id: 's1', type: 's3', name: 'photos', level: { kind: 'user' }, ownerName: 'Rod', origin: '', fields: { scopes }, grants: scopes, secretsSet: [], status: 'active', canEdit: true });

test('a storage connection turns its reach on or off: off, named buckets; on, every one in the account, saved as "*"', async () => {
	const fields = [{ name: 'endpoint', path: 'endpoint', type: 'string', title: 'Endpoint' }, ...BUCKET_LIST!] as unknown as IConnectionType['fields'];
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields, scopePatterns: true };
	const created: AnyProps[] = [];
	const actions: IConnectionActions = { ...NO_ACTIONS, create: async (input) => (created.push(input), bucketsHolding(['*'])) };
	const panel = shallow(ConnectionPanel, { type: buckets, level: { kind: 'user' }, ctx: CALLERS.member, actions, onClose: () => undefined });
	let tree = panel.render();

	// Off first (the shell's checkbox, in its field frame with the label and help line), the bucket list among the form's fields
	const field = (): AnyProps => propsOf(find(tree, everyScopeField), 'reach field');
	const toggle = (): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');
	const form = (): AnyProps => formOf(tree);
	const paths = (): string[] => form().schema.properties.map((property: AnyProps) => property.path);
	assert.equal(toggle().value, false);
	assert.equal(field().title, 'Every bucket in the account');
	assert.equal(field().description, 'This connection may reach any bucket the key can. Leave off to list buckets.');
	assert.equal(toggle().describedBy, 'rr-connection-every-scope-help');
	assert.deepEqual(paths(), ['endpoint', 'scopes']);
	form().onChange({ endpoint: 'https://s3.example.com', scopes: ['logs-*'] });
	tree = panel.render();

	// On: the list goes, the label and help stay, and the save sends "*"
	toggle().onChange(true);
	tree = panel.render();
	assert.equal(toggle().value, true);
	assert.deepEqual(paths(), ['endpoint']);
	assert.equal(findAll(tree, everyScopeField).length, 1);
	typeName(panel, 'all-buckets');
	tree = panel.render();
	form().onSubmit({ endpoint: 'https://s3.example.com' });
	await settle();
	assert.equal(created.length, 1);
	assert.deepEqual(created[0].fields.scopes, ['*']);

	// Off again: the buckets it named before come back, in the list
	toggle().onChange(false);
	tree = panel.render();
	assert.equal(toggle().value, false);
	assert.deepEqual(form().config.scopes, ['logs-*']);
	assert.deepEqual(paths(), ['endpoint', 'scopes']);
});

test('a saved storage connection holding "*" opens with every container on; a type that takes no patterns has no toggle', () => {
	const containersList = [{ name: 'scopes', path: 'scopes', type: 'array', title: 'Containers', item: { name: 'container', type: 'string', title: 'Container' } }] as unknown as IConnectionType['fields'];
	const containers: IConnectionType = { type: 'azure_blob', label: 'Azure Blob Storage', fields: containersList, scopePatterns: true };
	const holding = { ...bucketsHolding(['*']), type: 'azure_blob' };
	let tree = shallow(ConnectionPanel, { type: containers, level: holding.level, connection: holding, ctx: CALLERS.member, actions: NO_ACTIONS, onClose: () => undefined }).render();
	assert.equal(propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle').value, true);
	const field = propsOf(find(tree, everyScopeField), 'reach field');
	assert.equal(field.title, 'Every container in the account');
	assert.equal(field.description, 'This connection may reach any container the key can. Leave off to list containers.');

	// Without scopePatterns: no toggle, the list as before
	tree = shallow(ConnectionPanel, { type: { ...containers, scopePatterns: undefined }, level: holding.level, connection: holding, ctx: CALLERS.member, actions: NO_ACTIONS, onClose: () => undefined }).render();
	assert.equal(find(tree, (element) => element.type === BooleanWidget), undefined);
	assert.equal(find(tree, everyScopeField), undefined);
});

test('turning every bucket off brings back the buckets a saved connection names beside "*", and any a save came back with', async () => {
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields: BUCKET_LIST, scopePatterns: true };
	const toggle = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');

	// Saved holding logs-* and every bucket (CodeRabbit #3742): off names logs-*, so a save does not take it away
	const both = bucketsHolding(['logs-*', '*']);
	const opened = shallow(ConnectionPanel, { type: buckets, level: both.level, connection: both, ctx: CALLERS.member, actions: NO_ACTIONS, onClose: () => undefined });
	let tree = opened.render();
	assert.equal(toggle(tree).value, true);
	toggle(tree).onChange(false);
	tree = opened.render();
	assert.deepEqual(formOf(tree).config.scopes, ['logs-*']);

	// Saved naming logs, turned on and saved while photos was allowed elsewhere: the server keeps photos, and off shows it beside logs
	const logs = bucketsHolding(['logs']);
	const sent: AnyProps[] = [];
	const actions: IConnectionActions = { ...NO_ACTIONS, update: async (_id: string, changes: IUpdateConnectionInput) => (sent.push(changes), bucketsHolding(['*', 'photos'])) };
	const panel = shallow(ConnectionPanel, { type: buckets, level: logs.level, connection: logs, ctx: CALLERS.member, actions, onClose: () => undefined });
	tree = panel.render();
	toggle(tree).onChange(true);
	tree = panel.render();
	formOf(tree).onSubmit({});
	await settle();
	tree = panel.render();
	assert.deepEqual(sent[0].fields.scopes, ['*']);
	assert.equal(toggle(tree).value, true);
	toggle(tree).onChange(false);
	tree = panel.render();
	assert.deepEqual(formOf(tree).config.scopes, ['logs', 'photos']);
});

test('typing "*" into the bucket list keeps the unsaved buckets named before it, for turning every bucket off', () => {
	const buckets: IConnectionType = { type: 's3', label: 'Amazon S3', fields: BUCKET_LIST, scopePatterns: true };
	const toggle = (tree: React.ReactElement): AnyProps => propsOf(find(tree, (element) => element.type === BooleanWidget), 'reach toggle');

	// A new connection (CodeRabbit #3742 round 4): logs typed, never saved, then "*" typed beside it
	const panel = shallow(ConnectionPanel, { type: buckets, level: { kind: 'user' }, ctx: CALLERS.member, actions: NO_ACTIONS, onClose: () => undefined });
	let tree = panel.render();
	formOf(tree).onChange({ scopes: ['logs'] });
	tree = panel.render();
	formOf(tree).onChange({ scopes: ['logs', '*'] });
	tree = panel.render();
	assert.equal(toggle(tree).value, true);
	// Turning every bucket off names logs again, though no save ever held it
	toggle(tree).onChange(false);
	tree = panel.render();
	assert.deepEqual(formOf(tree).config.scopes, ['logs']);
});

// =============================================================================
// THE TEST'S VERDICT
// =============================================================================

test('a test result lists each database and tier, the read-only user apart', () => {
	const result = {
		ok: true,
		results: [
			{ scope: 'sales', tier: 'write' as const, ok: true, message: "the connection's user logged in and ran SELECT 1; pgvector is installed", pgvector: true },
			{ scope: 'sales', tier: 'read' as const, ok: false, message: 'The database refused the login (SQLSTATE 28P01)' },
		],
	};
	const tree = shallow(ConnectionTestView, { typeLabel: 'PostgreSQL', result }).render();
	const lines = findAll(tree, (element) => element.type === 'span').map((element) => (element.props as AnyProps).children);
	assert.ok(lines.includes("sales: the connection's user logged in and ran SELECT 1; pgvector is installed"));
	assert.ok(lines.includes('sales (read-only user): The database refused the login (SQLSTATE 28P01)'));
	assert.equal(testRowWords({ ok: true, message: 'HTTP 200' }), 'HTTP 200');
});

// =============================================================================
// REMOVING A HELD OPTIONAL SECRET
// =============================================================================

/**
 * A PostgreSQL connection of the person's own, holding a password, opened in its panel over the store.
 *
 * @param name - Its name.
 * @param actions - Changes to the store's operations.
 * @returns The panel, the seam, and the connection.
 */
async function heldPanel(name: string, actions: (store: AgentConnectionsStore) => Partial<IConnectionActions> = () => ({})) {
	const { store, api } = await loadedStore();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name, fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const panel = shallow(ConnectionPanel, { type: POSTGRES, level: created.level, connection: created, ctx: store.getState().data!.overview.ctx, actions: { ...store.actions, ...actions(store) }, onClose: () => undefined });
	panel.render();
	await settle();
	return { panel, api, created, store };
}

/** The removal banner (an info banner above the form). */
const removalBanner = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info');

test('a held optional secret is removed on save, said above the form until then, and Undo puts it back', async () => {
	const { panel, api, created } = await heldPanel('db');
	let tree = panel.render();

	// The server says it holds the password, which is optional: the form offers Remove for it
	assert.deepEqual(formOf(tree).heldSecrets, ['password']);
	assert.deepEqual(formOf(tree).removableSecrets, ['password']);

	// Removed: said above the form, with Undo; Undo puts it back
	formOf(tree).onHeldSecretsChange!([]);
	tree = panel.render();
	assert.ok(removalBanner(tree), 'no removal banner');
	propsOf(find(tree, button('Undo')), 'Undo').onClick();
	tree = panel.render();
	assert.equal(removalBanner(tree), undefined);

	// Removed again and saved: the server holds none, and the form reads that back
	formOf(tree).onHeldSecretsChange!([]);
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
	// The held list is read again after the save: once that read answers, the form holds none
	panel.render();
	await settle();
	assert.deepEqual(formOf(panel.render()).heldSecrets, []);
});

test('with no way to read which secrets are held, the form offers no Remove', async () => {
	const { store } = await loadedStore();
	const created = await store.actions.create({ type: 'postgres', level: { kind: 'user' }, name: 'db2', fields: { host: 'h' }, secretFields: { password: 'pw-12345678' } });
	const { held: _held, ...withoutHeld } = store.actions;
	const panel = shallow(ConnectionPanel, { type: POSTGRES, level: created.level, connection: created, ctx: store.getState().data!.overview.ctx, actions: withoutHeld, onClose: () => undefined });
	panel.render();
	await settle();
	assert.deepEqual(formOf(panel.render()).removableSecrets, []);
});

/**
 * A read of what is held that answers only when the test says, for the
 * cases where it answers late, never, or not at all.
 *
 * @param read - The real read.
 * @returns The read, and its cues.
 */
function heldOnCue(read: (connectionId: string) => Promise<IConnection | undefined>) {
	let cue: { resolve: () => void; reject: (error: Error) => void } | null = null;
	let mode: 'through' | 'held' = 'through';
	return {
		/** Reads that follow wait for answer() or fail(). */
		hold: () => {
			mode = 'held';
		},
		answer: () => cue?.resolve(),
		fail: () => cue?.reject(new Error('the server did not answer')),
		read: (connectionId: string): Promise<IConnection | undefined> => {
			if (mode === 'through') return read(connectionId);
			return new Promise((resolve, reject) => {
				cue = { resolve: () => void read(connectionId).then(resolve, reject), reject };
			});
		},
	};
}

test('a removed secret typed again is replaced on save, so the removal banner leaves it out', async () => {
	const { panel } = await heldPanel('db3');
	let tree = panel.render();

	// Removed: the banner says so
	formOf(tree).onHeldSecretsChange!([]);
	tree = panel.render();
	assert.ok(removalBanner(tree), 'no removal banner');

	// Typed again, the save replaces it (secretFields) rather than removing it, so no banner says removed
	formOf(tree).onChange!({ host: 'h', password: 'pw-new-87654321' });
	tree = panel.render();
	assert.equal(removalBanner(tree), undefined);
});

test('a removal the save confirmed stays removed while the held list is read again, and when that read fails', async () => {
	let held!: ReturnType<typeof heldOnCue>;
	// The SDK answers an update with the type's declared secrets, not what is held
	const { panel, api, created } = await heldPanel('db4', (store) => {
		held = heldOnCue(store.actions.held);
		return { held: held.read, update: async (id: string, changes: IUpdateConnectionInput) => ({ ...(await store.actions.update(id, changes)), secretsSet: ['password'] }) };
	});
	let tree = panel.render();

	// Removed and saved, the read after the save still out
	held.hold();
	formOf(tree).onHeldSecretsChange!([]);
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
	panel.render();
	await settle();
	tree = panel.render();
	// The form does not show the password saved, nor offer Remove for it, while the read is out
	assert.deepEqual(formOf(tree).heldSecrets, []);
	assert.deepEqual(formOf(tree).removableSecrets, []);

	// The read fails: the declared secrets stand in, less the one the server removed
	held.fail();
	await settle();
	assert.deepEqual(formOf(panel.render()).heldSecrets, []);
});

test('a removal made while the held list is read again after a save stays in the form when that read answers', async () => {
	let held!: ReturnType<typeof heldOnCue>;
	const { panel } = await heldPanel('db5', (store) => {
		held = heldOnCue(store.actions.held);
		return { held: held.read };
	});
	let tree = panel.render();

	// A save of the name alone, its read of what is held still out
	held.hold();
	typeName(panel, 'db5-renamed');
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();

	// Removed meanwhile, then the read answers that the password is held
	formOf(tree).onHeldSecretsChange!([]);
	panel.render();
	held.answer();
	await settle();
	tree = panel.render();
	// The answer's list does not show the password saved again while the save would remove it
	assert.deepEqual(formOf(tree).heldSecrets, []);
	assert.ok(removalBanner(tree), 'no removal banner');
});

test('a removal made while the held list is read again is still sent when that read fails', async () => {
	let held!: ReturnType<typeof heldOnCue>;
	const { panel, api, created } = await heldPanel('db6', (store) => {
		held = heldOnCue(store.actions.held);
		return { held: held.read };
	});
	let tree = panel.render();

	// A save of the name alone, its read of what is held still out; the password removed meanwhile
	held.hold();
	typeName(panel, 'db6-renamed');
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();
	formOf(tree).onHeldSecretsChange!([]);
	panel.render();

	// The read fails: the removal stays, and the next save sends it
	held.fail();
	await settle();
	tree = panel.render();
	assert.ok(removalBanner(tree), 'the removal banner went');
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	assert.deepEqual(api.secretsOf(created.id), {});
});

test('a secret saved again after its removal shows as held while the held list is read again', async () => {
	let held!: ReturnType<typeof heldOnCue>;
	const { panel, api, created } = await heldPanel('db7', (store) => {
		held = heldOnCue(store.actions.held);
		return { held: held.read };
	});
	let tree = panel.render();

	// Removed and saved, every read of what is held after it still out
	held.hold();
	formOf(tree).onHeldSecretsChange!([]);
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h' });
	await settle();
	panel.render();
	await settle();
	tree = panel.render();
	assert.deepEqual(formOf(tree).heldSecrets, []);

	// Typed again and saved: shown as held at once, before any read answers
	formOf(tree).onChange!({ host: 'h', password: 'pw-new-87654321' });
	tree = panel.render();
	formOf(tree).onSubmit!({ host: 'h', password: 'pw-new-87654321' });
	await settle();
	panel.render();
	await settle();
	assert.deepEqual(api.secretsOf(created.id), { password: 'pw-new-87654321' });
	assert.deepEqual(formOf(panel.render()).heldSecrets, ['password']);
});
