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
 * node:test behaviour suite for the one connection screen (ConnectionPane),
 * over a store on the in-memory seam: its five modes (closed, Add, View,
 * Override, Edit), the name offered, "Provided for" and the sentence an admin
 * reads, the rename warning, the override's fixed name and copied plain
 * fields, read-only View with "Override with my own…", Delete with its
 * confirmation, and a layout that holds in a narrow column. Then what the pane
 * keeps from its form: Test, Discard changes?, a connection's problem, save
 * warnings, the key entered again when an edit moves where it goes, what a
 * connection allows (drawn from the type, a new one starting as its type
 * starts one, an override copying it, an edit sending it when it changed, a
 * sign-in narrowing it only where the grant covers less than was asked),
 * removing a held optional secret, and a type with credential modes (its
 * selector, the sign-in only in the mode that holds it and its grant sent
 * under that mode's path, an add limited to the modes a node takes, the
 * chosen mode's key on top, a saved connection moved to another mode removing
 * the old mode's held secrets, and one saved before its type had modes saved
 * again with the mode shown). Run via `./builder shell:test`.
 *
 * The runner has no DOM, so the pane is drawn by a shallow render
 * (util/testShallow): its function is called with a hook dispatcher of its
 * own, its element tree is walked, and the handlers it wires are called as a
 * click or a typed value would call them. Child components are not drawn;
 * their props are what the pane gave them.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { Disclosure } from '../../components/disclosure/Disclosure';
import { InputField } from '../../components/input-field/InputField';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import NodeConfigForm from '../../components/node-config/NodeConfigForm';
import type { INodeConfigFormProps } from '../../components/node-config/NodeConfigForm';
import { ToggleGroup } from '../../components/toggle-group/ToggleGroup';
import SignInControl from '../../components/node-config/widgets/SignInControl';
import { coveredAccesses, requestedScopes } from '../../components/node-config/signIn';
import type { ISignInResult, SignInAllowed } from '../../components/node-config/signIn';
import { find, findAll, shallow } from '../../util/testShallow';

import type { CredentialTypeScope } from 'rocketride';

import type { AgentConnectionsApi, ConnectionPaneRequest, ConnectionTestTarget, IAgentConnectionsContext, IConnection, IConnectionRecord, IConnectionType, ICreateConnectionInput, IUpdateConnectionInput } from './api';
import { ConnectionPaneOver } from './ConnectionPane';
import type { IConnectionPaneOverProps } from './ConnectionPane';
import { ConnectionTestView } from './ConnectionTestView';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import type { IMemoryAgentConnectionsOptions, IMemoryConnectionSeed, MemoryAgentConnectionsApi } from './memoryApi';
import { NO_MODE_SAVED, SAVE_BEFORE_TEST_HINT } from './model';
import { CALLERS, TYPES, sampleFor, sampleWithModes } from './sampleWorkspace';
import { createAgentConnectionsStore } from './store';
import type { AgentConnectionsStore } from './store';
import { TypeTile } from './TypeTile';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the pane wired). */
type AnyProps = Record<string, any>;

/** Lets every pending read and write of the store and the stand-in finish. */
const settle = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

/**
 * A store over the sample workspace, loaded, as one caller sees it.
 *
 * @param caller - Who looks.
 * @returns The store and the seam it reads.
 */
async function loaded(caller: keyof typeof CALLERS): Promise<{ store: AgentConnectionsStore; api: MemoryAgentConnectionsApi }> {
	const api = createMemoryAgentConnectionsApi(sampleFor(caller));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return { store, api };
}

/** What the pane handed back through its callbacks. */
interface ICalls {
	saved: Array<[IConnection, ConnectionPaneRequest]>;
	deleted: IConnection[];
	closed: number;
}

/**
 * The pane as an opener holds it: the outer pane over the store, and the form
 * it draws, each held for shallow renders.
 *
 * @param store - The store.
 * @param request - What the opener asks for.
 * @returns The pane, its form's tree now, and the callbacks' record.
 */
function pane(store: AgentConnectionsStore, request: ConnectionPaneRequest | null) {
	const calls: ICalls = { saved: [], deleted: [], closed: 0 };
	const outer = shallow(ConnectionPaneOver, {
		store,
		request,
		onClose: () => calls.closed++,
		onSaved: (connection: IConnection, given: ConnectionPaneRequest) => calls.saved.push([connection, given]),
		onDeleted: (connection: IConnection) => calls.deleted.push(connection),
	} as IConnectionPaneOverProps);
	// The form the outer pane draws, held while its element's key stays the same
	let held: { key: React.Key | null; form: ReturnType<typeof shallow<AnyProps>> } | null = null;
	const tree = (): React.ReactElement => {
		const element = outer.render();
		if (element.type === DetailPanel || element.type === React.Fragment) return element;
		if (!held || held.key !== element.key) held = { key: element.key, form: shallow(element.type as (props: AnyProps) => React.ReactElement, element.props as AnyProps) };
		return held.form.render(element.props as AnyProps);
	};
	return { tree, calls, outer };
}

/** The drawer's props. */
const drawer = (tree: React.ReactElement): AnyProps => (find(tree, (element) => element.type === DetailPanel)?.props ?? {}) as AnyProps;

/** A shell Button by its words. */
const button = (tree: React.ReactElement, words: string): AnyProps | undefined => find(tree, (element) => element.type === Button && (element.props as AnyProps).children === words)?.props as AnyProps | undefined;

/** The name field's props. */
const nameField = (tree: React.ReactElement): AnyProps => find(tree, (element) => element.type === InputField && (element.props as AnyProps).id === 'rr-connection-name')!.props as AnyProps;

/** The form's props. */
const formOf = (tree: React.ReactElement): INodeConfigFormProps => find(tree, (element) => element.type === NodeConfigForm)!.props as INodeConfigFormProps;

/** Every banner's words, by variant. */
const banners = (tree: React.ReactElement, variant: string): unknown[] => findAll(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === variant).map((element) => (element.props as AnyProps).children);

/** The allowed part's props: the editor drawn from the type's scopes, if the pane draws one. */
const allowedOf = (tree: React.ReactElement): AnyProps | undefined => find(tree, (element) => Array.isArray((element.props as AnyProps).scopes) && typeof (element.props as AnyProps).onChange === 'function' && 'value' in (element.props as AnyProps))?.props as AnyProps | undefined;

// =============================================================================
// CLOSED
// =============================================================================

test('with no request the pane draws nothing', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, null).tree();
	assert.equal(tree.type, React.Fragment);
	assert.equal(find(tree, (element) => element.type === DetailPanel), undefined);
});

// =============================================================================
// ADD
// =============================================================================

test('Add offers the standard name, a contained drawer, and Provided for at the levels the person may create at', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'add', full: true, type: 'openai' }).tree();
	assert.equal(drawer(tree).title, 'New OpenAI connection');
	assert.equal(drawer(tree).contained, true);
	assert.equal(nameField(tree).value, 'OpenAI');
	// A member provides only for themselves: no field for it (the line saying so is tested below)
	assert.equal(find(tree, (element) => (element.props as AnyProps).id === 'rr-connection-owner'), undefined);
	assert.equal(find(tree, (element) => element.type === ToggleGroup), undefined);
	// Adding: the primary verb is there from the start, beside Cancel
	assert.ok(button(tree, 'Add connection'));
	assert.ok(button(tree, 'Cancel'));
});

test('the drawer’s avatar is the type’s tile, given the type id so it can draw the type’s logo', async () => {
	const { store } = await loaded('member');
	const avatar = drawer(pane(store, { mode: 'add', full: true, type: 'openai' }).tree()).avatar as React.ReactElement;
	assert.equal(avatar.type, TypeTile);
	assert.deepEqual([(avatar.props as AnyProps).type, (avatar.props as AnyProps).label], ['openai', 'OpenAI']);
});

test('Add offers the name the request gives instead of the standard name', async () => {
	const { store } = await loaded('member');
	assert.equal(nameField(pane(store, { mode: 'add', full: true, type: 'openai', name: 'Work key' }).tree()).value, 'Work key');
});

test('Add with the standard name already available starts empty and says the same name would be used in its place', async () => {
	const { store } = await loaded('member');
	// The workspace's Sales DB... the type's standard name is MySQL; Tavily's acme-tavily is not its standard name.
	// Anthropic's standard name is Claude, which the person has: theirs
	const own = pane(store, { mode: 'add', full: true, type: 'anthropic' }).tree();
	assert.equal(nameField(own).value, '');
	assert.deepEqual(banners(own, 'info'), ['You already have a connection named Claude.']);

	// One the team provides under the standard name: the same name would be the person's own in its place
	const api = createMemoryAgentConnectionsApi({ ...sampleFor('member'), connections: sampleFor('member').connections!.filter((connection) => connection.id !== 'c1') });
	const teamStore = createAgentConnectionsStore({ getApi: () => api });
	await teamStore.reload();
	const team = pane(teamStore, { mode: 'add', full: true, type: 'anthropic' }).tree();
	assert.equal(nameField(team).value, '');
	assert.deepEqual(banners(team, 'info'), ['Claude (Development) is available to you. A connection of yours named Claude would be used in its place.']);
});

test('an admin chooses whose it is, and providing for a team or the workspace says everyone there can use it', async () => {
	const { store } = await loaded('workspaceAdmin');
	const { tree } = pane(store, { mode: 'add', full: true, type: 'openai' });
	const owner = (): AnyProps => find(tree(), (element) => element.type === ToggleGroup)!.props as AnyProps;
	assert.deepEqual(
		owner().options.map((option: AnyProps) => option.label),
		['Me', 'Development', 'Workspace'],
	);
	// Their own: no sentence
	assert.deepEqual(banners(tree(), 'info'), []);
	owner().onChange('team:team-dev');
	assert.deepEqual(banners(tree(), 'info'), ['Everyone in Development can use this connection in any pipeline they run.']);
	assert.equal(drawer(tree()).subtitle, 'OpenAI · for Team Development');
	owner().onChange('org');
	assert.deepEqual(banners(tree(), 'info'), ['Everyone in acme can use this connection in any pipeline they run.']);
});

test('Add creates the connection at the level chosen, hands it on with the request, and closes', async () => {
	const { store, api } = await loaded('workspaceAdmin');
	const request: ConnectionPaneRequest = { mode: 'add', full: true, type: 'openai' };
	const { tree, calls } = pane(store, request);
	(find(tree(), (element) => element.type === ToggleGroup)!.props as AnyProps).onChange('team:team-dev');
	formOf(tree()).onChange({ apikey: 'sk-team-0001' });
	formOf(tree()).onSubmit({ apikey: 'sk-team-0001' });
	await settle();
	await settle();
	const added = (await api.listConnections()).find((connection) => connection.type === 'openai');
	assert.ok(added);
	assert.deepEqual([added.name, added.level], ['OpenAI', { kind: 'team', teamId: 'team-dev' }]);
	assert.deepEqual(api.secretsOf(added.id), { apikey: 'sk-team-0001' });
	assert.equal(calls.saved.length, 1);
	assert.equal(calls.saved[0][0].id, added.id);
	assert.equal(calls.saved[0][1], request);
	assert.equal(calls.closed, 1);
});

test('Add opens set to the level the request provides for, when the person may create there', async () => {
	const { store } = await loaded('teamAdmin');
	const tree = pane(store, { mode: 'add', full: true, type: 'openai', name: 'OpenAI', level: { kind: 'team', teamId: 'team-dev' } } as ConnectionPaneRequest).tree();
	assert.equal((find(tree, (element) => element.type === ToggleGroup)!.props as AnyProps).value, 'team:team-dev');
	assert.equal(drawer(tree).subtitle, 'OpenAI · for Team Development');
	assert.deepEqual(banners(tree, 'info'), ['Everyone in Development can use this connection in any pipeline they run.']);
	// The workspace, for its admin
	const { store: adminStore } = await loaded('workspaceAdmin');
	assert.equal(drawer(pane(adminStore, { mode: 'add', full: true, type: 'openai', level: { kind: 'org' } } as ConnectionPaneRequest).tree()).subtitle, 'OpenAI · for Workspace acme');
});

test('a level the person may not create at is not honoured: the add is their own', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'add', full: true, type: 'openai', level: { kind: 'team', teamId: 'team-dev' } } as ConnectionPaneRequest).tree();
	assert.equal(find(tree, (element) => (element.props as AnyProps).id === 'rr-connection-owner'), undefined);
	assert.equal(drawer(tree).subtitle, 'OpenAI · for Me');
});

test('the name rule accepts spaces and dots, and refuses what the keyring refuses', async () => {
	const { store } = await loaded('member');
	const { tree } = pane(store, { mode: 'add', full: true, type: 'openai' });
	const field = (): AnyProps => find(tree(), (element) => (element.props as AnyProps).id === 'rr-connection-name' && (element.props as AnyProps).title === 'Name')!.props as AnyProps;
	nameField(tree()).onChange({ target: { value: 'Sales DB v2.1' } });
	assert.equal(field().error, null);
	nameField(tree()).onChange({ target: { value: 'Sales/DB' } });
	assert.equal(field().error, 'may use only letters, digits, spaces, -, _ and .');
});

// =============================================================================
// VIEW AND OVERRIDE
// =============================================================================

test('View is read only, with Override with my own… and Close, and no Test', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'view', connectionId: 'c5' }).tree();
	assert.equal(drawer(tree).title, 'team-vectors');
	assert.equal(nameField(tree).readOnly, true);
	assert.equal(formOf(tree).disabled, true);
	assert.ok(button(tree, 'Override with my own…'));
	assert.ok(button(tree, 'Close'));
	assert.equal(button(tree, 'Test connection'), undefined);
	assert.equal(button(tree, 'Delete'), undefined);
	assert.equal(button(tree, 'Save'), undefined);
	// Who provides it, read only
	assert.equal((find(tree, (element) => element.type === InputField && (element.props as AnyProps).id === 'rr-connection-owner')!.props as AnyProps).value, 'Development');
});

test('Edit of a connection the person may not change opens as View', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'edit', connectionId: 'c6' }).tree();
	assert.ok(button(tree, 'Override with my own…'));
	assert.equal(button(tree, 'Delete'), undefined);
});

test('Override fixes the name, copies the plain fields, leaves the secrets empty, and creates one of the person own', async () => {
	const { store, api } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'view', full: true, connectionId: 'c5' });
	button(tree(), 'Override with my own…')!.onClick();
	const now = tree();
	assert.equal(drawer(now).title, 'My own team-vectors');
	assert.deepEqual([nameField(now).value, nameField(now).readOnly], ['team-vectors', true]);
	assert.equal((find(now, (element) => (element.props as AnyProps).title === 'Name')!.props as AnyProps).description, 'Same name: that is what makes it an override.');
	assert.deepEqual(formOf(now).config, { url: 'https://qdrant.dev.acme.io:6333' });
	assert.deepEqual(formOf(now).heldSecrets, []);
	assert.equal(drawer(now).subtitle, 'Qdrant · for Me');

	formOf(now).onSubmit({ url: 'https://qdrant.dev.acme.io:6333', apikey: 'my-own-key-1' });
	await settle();
	await settle();
	const rows = (await api.listConnections()).filter((connection) => connection.name === 'team-vectors');
	const mine = rows.find((connection) => connection.level.kind === 'user')!;
	assert.deepEqual([mine.used, mine.fields], [true, { url: 'https://qdrant.dev.acme.io:6333' }]);
	assert.equal(rows.find((connection) => connection.level.kind === 'team')!.used, false);
	assert.equal(calls.saved[0][1].mode, 'override');
	assert.equal(calls.closed, 1);
});

// =============================================================================
// EDIT
// =============================================================================

test('Edit: Delete, Cancel, Test; Save only once something changed; a rename warns', async () => {
	const { store, api } = await loaded('member');
	const request: ConnectionPaneRequest = { mode: 'edit', connectionId: 'c1' };
	const { tree, calls } = pane(store, request);
	let now = tree();
	assert.equal(drawer(now).title, 'Claude');
	assert.ok(button(now, 'Delete'));
	assert.ok(button(now, 'Cancel'));
	assert.ok(button(now, 'Test connection'));
	assert.equal(button(now, 'Save'), undefined);
	// Its own: no sentence about everyone
	assert.deepEqual(banners(now, 'info'), []);

	// A change of case only finds the same connection: no warning
	nameField(now).onChange({ target: { value: 'CLAUDE' } });
	assert.deepEqual(banners(tree(), 'warning'), []);
	nameField(tree()).onChange({ target: { value: 'Claude personal' } });
	now = tree();
	assert.deepEqual(banners(now, 'warning'), ['Pipelines that name Claude will no longer find this connection.']);
	assert.ok(button(now, 'Save'));

	// Saved: renamed, handed on, the pane stays open
	formOf(now).onSubmit({});
	await settle();
	await settle();
	assert.equal((await api.getConnection('c1')).name, 'Claude personal');
	assert.equal(calls.saved[0][0].name, 'Claude personal');
	assert.equal(calls.saved[0][1], request);
	assert.equal(calls.closed, 0);
});

test('an admin editing a team connection reads that everyone in the team can use it', async () => {
	const { store } = await loaded('teamAdmin');
	const tree = pane(store, { mode: 'edit', connectionId: 'c5' }).tree();
	assert.deepEqual(banners(tree, 'info'), ['Everyone in Development can use this connection in any pipeline they run.']);
});

test('Delete asks first, says what the name finds next, then deletes, hands it on and closes', async () => {
	const { store, api } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c1' });
	button(tree(), 'Delete')!.onClick();
	const dialog = find(tree(), (element) => element.type === ConfirmDialog)!.props as AnyProps;
	assert.equal(dialog.message, 'Claude will be deleted. Pipelines that name it will use Claude (team Development) instead.');
	dialog.onConfirm();
	await settle();
	await settle();
	assert.equal((await api.listConnections()).some((connection) => connection.id === 'c1'), false);
	assert.equal((await api.listConnections()).find((connection) => connection.id === 'c2')!.used, true);
	assert.deepEqual([calls.deleted.map((connection) => connection.id), calls.closed], [['c1'], 1]);
});

// =============================================================================
// DISABLED, AND SIGNED OUT
// =============================================================================

/**
 * A store over the sample workspace with some connections in another status.
 *
 * @param caller - Who looks.
 * @param statuses - The status of each connection by id.
 * @returns The store and the seam it reads.
 */
async function withStatus(caller: keyof typeof CALLERS, statuses: Record<string, IConnection['status']>) {
	const seeded = sampleFor(caller);
	const api = createMemoryAgentConnectionsApi({ ...seeded, connections: seeded.connections!.map((connection) => (connection.id in statuses ? { ...connection, status: statuses[connection.id] } : connection)) });
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	return { store, api };
}

test('an active connection the person may edit offers Disable, which asks once in the pane, saying what it does, then disables it', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleFor('member'), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c1' });
	assert.equal(button(tree(), 'Enable'), undefined);
	assert.ok(button(tree(), 'Disable'), 'an active connection offers Disable');
	button(tree(), 'Disable')!.onClick();
	// Asked in the footer: Go back sends nothing
	assert.ok(find(tree(), (element) => typeof (element.props as AnyProps).children === 'string' && (element.props as AnyProps).children === 'Runs using Claude are ended, and nodes that name it are refused until it is enabled.'));
	button(tree(), 'Go back')!.onClick();
	assert.deepEqual(sent, []);
	button(tree(), 'Disable')!.onClick();
	// The question's own Disable, after Go back
	const confirm = findAll(tree(), (element) => element.type === Button && (element.props as AnyProps).children === 'Disable');
	(confirm[confirm.length - 1].props as AnyProps).onClick();
	await settle();
	await settle();
	assert.deepEqual(sent, [{ status: 'disabled' }]);
	assert.equal((await api.getConnection('c1')).status, 'disabled');
	// Now disabled: the pane says so and offers Enable
	assert.ok(banners(tree(), 'warning').includes('Disabled'));
	assert.ok(button(tree(), 'Enable'));
});

test('a disabled connection says so in Edit, and Enable makes it active at once', async () => {
	const { store, api } = await withStatus('member', { c1: 'disabled' });
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c1' });
	assert.ok(banners(tree(), 'warning').includes('Disabled'));
	assert.equal(button(tree(), 'Disable'), undefined);
	button(tree(), 'Enable')!.onClick();
	await settle();
	await settle();
	assert.equal((await api.getConnection('c1')).status, 'active');
	assert.ok(button(tree(), 'Disable'));
	assert.equal(banners(tree(), 'warning').includes('Disabled'), false);
});

test('Disable names the revision the screen opened with; refused as changed by someone else, the pane says so and offers Reload', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		listConnections: async () => (await base.listConnections()).map((row) => (row.id === 'c1' ? { ...row, revision: 'r1' } : row)),
		updateConnection: async (_connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			throw Object.assign(new Error('This connection was changed by someone else since it was opened: reload it and make the change again'), { code: 'TASK_INVALID_ARGUMENT', field: 'revision' });
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c1' });
	button(tree(), 'Disable')!.onClick();
	const confirm = findAll(tree(), (element) => element.type === Button && (element.props as AnyProps).children === 'Disable');
	(confirm[confirm.length - 1].props as AnyProps).onClick();
	await settle();
	await settle();
	assert.deepEqual(sent, [{ status: 'disabled', revision: 'r1' }]);
	assert.ok(wordsIn(tree()).includes('This connection was changed by someone else. Reload to see it.'), JSON.stringify(wordsIn(tree())));
	assert.ok(button(tree(), 'Reload'));
});

test('someone who may only view a disabled connection reads who can enable it, and may override it with their own', async () => {
	const { store } = await withStatus('member', { c5: 'disabled' });
	const tree = pane(store, { mode: 'view', connectionId: 'c5' }).tree();
	assert.ok(banners(tree, 'warning').includes('Disabled. An admin of Development can enable it.'));
	assert.equal(button(tree, 'Enable'), undefined);
	assert.ok(button(tree, 'Override with my own…'));
	// The workspace's: its admins
	const { store: orgStore } = await withStatus('member', { c3: 'disabled' });
	assert.ok(banners(pane(orgStore, { mode: 'view', connectionId: 'c3' }).tree(), 'warning').includes('Disabled. A workspace admin can enable it.'));
});

test('a signed-out sign-in connection says so', async () => {
	const { store } = await loaded('member');
	assert.ok(banners(pane(store, { mode: 'edit', connectionId: 'c4' }).tree(), 'warning').includes('Signed out: sign in again'));
});

test('a connection no longer there says so', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'view', connectionId: 'gone' }).tree();
	assert.deepEqual(banners(tree, 'warning'), ['This connection is no longer available to you.']);
});

// =============================================================================
// A NARROW COLUMN
// =============================================================================

test('the pane holds in a narrow column: it may be as narrow as 280px, and its verbs wrap', async () => {
	// A VS Code sidebar is about 300px: one column of fields (each label over its control) and wrapping verbs
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'edit', connectionId: 'c1' }).tree();
	assert.equal(drawer(tree).minWidth, 280);
	const footer = drawer(tree).footer as React.ReactElement;
	assert.equal((footer.props as AnyProps).style.flexWrap, 'wrap');
});

// =============================================================================
// WHAT THE PANE KEEPS FROM THE FORM
// =============================================================================

/**
 * A store over a seam the options seed, loaded, with some of the seam's
 * operations replaced (a refusal, warnings, a record of what was sent).
 *
 * @param options - The seam's seed.
 * @param replace - The operations replaced, given the seam they may delegate to.
 * @returns The store and the seam underneath (its own operations, never the replaced ones).
 */
async function loadedOver(options: IMemoryAgentConnectionsOptions, replace: (api: MemoryAgentConnectionsApi) => Partial<AgentConnectionsApi> = () => ({})): Promise<{ store: AgentConnectionsStore; api: MemoryAgentConnectionsApi }> {
	const api = createMemoryAgentConnectionsApi(options);
	const seam: AgentConnectionsApi = { ...api, ...replace(api) };
	const store = createAgentConnectionsStore({ getApi: () => seam });
	await store.reload();
	return { store, api };
}

/** PostgreSQL: plain fields, an optional password, and the host and port deciding where the password goes. */
const POSTGRES: IConnectionType = {
	type: 'postgres',
	label: 'PostgreSQL',
	standardName: 'PostgreSQL',
	sendingFields: ['host', 'port'],
	fields: [
		{ name: 'host', path: 'host', title: 'Host', type: 'string' },
		{ name: 'port', path: 'port', title: 'Port', type: 'number', default: 5432 },
		{ name: 'user', path: 'user', title: 'User', type: 'string' },
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	],
};

/** The person's own PostgreSQL connection, holding a password. */
const WAREHOUSE: IMemoryConnectionSeed = { id: 'p1', type: 'postgres', name: 'warehouse', level: { kind: 'user' }, ownerName: 'Rod', fields: { host: 'db.acme.io', port: 5432, user: 'reader' }, scopes: {}, status: 'active', secrets: { password: 'pw-12345678' } };

/** The sample's types, Qdrant answering its sending field (`url`), with PostgreSQL served too. */
const SENDING_TYPES: IConnectionType[] = [...TYPES.map((type) => (type.type === 'qdrant' ? { ...type, sendingFields: ['url'] } : type)), POSTGRES];

/** The sample workspace as its admin sees it, with the types above. */
const ADMIN_SENDING: IMemoryAgentConnectionsOptions = { ...sampleFor('workspaceAdmin'), types: SENDING_TYPES };

/** The sample workspace as a member sees it, with the types above and the person's own PostgreSQL connection. */
const MEMBER_WITH_WAREHOUSE: IMemoryAgentConnectionsOptions = { ...sampleFor('member'), types: SENDING_TYPES, connections: [...sampleFor('member').connections!, WAREHOUSE] };

/** A warning a save stood with, in the server's words. */
const REGION_WARNING = 'The custom endpoint is used and the region "eu" is not: requests go to the custom endpoint. Clear the custom endpoint to use the region.';

/** The server's refusal of a moved key without it. */
const KEY_AGAIN_SENTENCE = "Changing url needs the key entered again: a connection's key goes only where it was entered for";

/** The server's refusal of a key stating a place the connection no longer sends to. */
const ELSEWHERE_SENTENCE = "This key would go elsewhere than you see: the connection's url is not what destination says. Load the connection again, check where it points, and enter the key again";

/**
 * The server's refusal of an update, with the marker the pane reads.
 *
 * @param sentence - Its words.
 * @param field - The argument it names.
 * @param requires - What it says the update requires.
 * @returns The error the seam throws.
 */
const refusal = (sentence: string, field: string, requires: string): Error => Object.assign(new Error(sentence), { code: 'TASK_INVALID_ARGUMENT', field, fields: [field], requires });

/** The verdict the pane shows beside Test, if any. */
const verdictOf = (tree: React.ReactElement): AnyProps | undefined => find(tree, (element) => element.type === ConnectionTestView)?.props as AnyProps | undefined;

/** How many elements carry the hint beside a waiting Test. */
const saveFirstHints = (tree: React.ReactElement): number => findAll(tree, (element) => (element.props as AnyProps).children === SAVE_BEFORE_TEST_HINT).length;

/** The info banner that says which held secrets a save removes: its words before Undo. */
const removalWords = (tree: React.ReactElement): string | undefined => {
	const banner = find(tree, (element) => element.type === Banner && (element.props as AnyProps).variant === 'info' && Array.isArray((element.props as AnyProps).children));
	return banner ? ((banner.props as AnyProps).children as unknown[])[0] as string : undefined;
};

// --- Test ---

test('Test checks the saved connection: disabled with its hint over unsaved edits, its verdict retired by an edit and by a save', async () => {
	const { store } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c1' });

	// Unchanged: Test runs, and its pass shows
	assert.equal(button(tree(), 'Test connection')!.disabled, false);
	assert.equal(saveFirstHints(tree()), 0);
	button(tree(), 'Test connection')!.onClick();
	await settle();
	assert.equal(verdictOf(tree())!.result.ok, true);

	// A new key typed: the pass goes, Test waits for the save and says why
	formOf(tree()).onChange({ apikey: 'bad-key-0000' });
	assert.equal(verdictOf(tree()), undefined);
	assert.equal(button(tree(), 'Test connection')!.disabled, true);
	assert.equal(saveFirstHints(tree()), 1);

	// Saved: open, clean, Test back, no verdict from before
	formOf(tree()).onSubmit({ apikey: 'bad-key-0000' });
	await settle();
	await settle();
	const now = tree();
	assert.equal(drawer(now).dirty, false);
	assert.equal(button(now, 'Test connection')!.disabled, false);
	assert.equal(saveFirstHints(now), 0);
	assert.equal(verdictOf(now), undefined);
	assert.equal(calls.closed, 0);
});

test('a test of a connection not added yet answers that it can be tested once it is added', async () => {
	const { store } = await loaded('member');
	const { tree } = pane(store, { mode: 'add', full: true, type: 'openai' });
	formOf(tree()).onChange({ apikey: 'sk-new-0001' });
	// Adding: Test runs on what is typed, edits and all
	assert.equal(button(tree(), 'Test connection')!.disabled, false);
	button(tree(), 'Test connection')!.onClick();
	await settle();
	const verdict = verdictOf(tree())!.result;
	assert.deepEqual([verdict.available, verdict.message], [false, 'A connection can be tested once it is added.']);
});

// --- Discard changes? ---

test('a dirty Cancel asks Discard changes?: Keep Editing keeps the edit, Discard closes; a clean Cancel closes at once', async () => {
	const { store } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c1' });

	// Clean: Cancel closes, no question
	button(tree(), 'Cancel')!.onClick();
	assert.equal(calls.closed, 1);
	assert.equal(find(tree(), (element) => element.type === ConfirmDialog), undefined);

	// Dirty: the drawer is told (its X and Escape ask too), and Cancel asks
	nameField(tree()).onChange({ target: { value: 'Claude work' } });
	assert.equal(drawer(tree()).dirty, true);
	button(tree(), 'Cancel')!.onClick();
	const prompt = find(tree(), (element) => element.type === ConfirmDialog)!.props as AnyProps;
	assert.deepEqual([prompt.title, prompt.confirmLabel, prompt.cancelLabel], ['Discard changes?', 'Discard', 'Keep Editing']);
	assert.equal(calls.closed, 1);

	// Keep Editing: the prompt goes, the edit stays
	prompt.onCancel();
	assert.equal(find(tree(), (element) => element.type === ConfirmDialog), undefined);
	assert.equal(nameField(tree()).value, 'Claude work');
	assert.equal(calls.closed, 1);

	// Discard: the pane closes
	button(tree(), 'Cancel')!.onClick();
	(find(tree(), (element) => element.type === ConfirmDialog)!.props as AnyProps).onConfirm();
	assert.equal(calls.closed, 2);
});

// --- A connection that cannot be used ---

test('a connection that cannot be used shows why, in the server words, above its fields', async () => {
	const problem = 'Saved before its type: its address is no longer one the type takes. Delete it and add it again.';
	const seed = sampleFor('workspaceAdmin');
	const { store } = await loadedOver({ ...seed, connections: seed.connections!.map((connection) => (connection.id === 'c5' ? { ...connection, problem } : connection)) });
	const tree = pane(store, { mode: 'edit', connectionId: 'c5' }).tree();
	assert.ok(banners(tree, 'warning').includes(problem));
	// Above the fields: the first of the two in the drawer's order
	const order = findAll(tree, (element) => element.type === NodeConfigForm || (element.type === Banner && (element.props as AnyProps).children === problem));
	assert.equal(order[0].type, Banner);
	assert.equal(order[1].type, NodeConfigForm);
});

// --- Save warnings ---

test('an add with warnings stays open, its fields locked, Test runs on it by id, and Done hands it on', async () => {
	const created: string[] = [];
	const tested: ConnectionTestTarget[] = [];
	const { store } = await loadedOver(sampleFor('member'), (api) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			const connection = await api.createConnection(input);
			created.push(connection.id);
			return { ...connection, warnings: [REGION_WARNING] };
		},
		testConnection: async (target: ConnectionTestTarget) => {
			tested.push(target);
			return api.testConnection(target);
		},
	}));
	const request: ConnectionPaneRequest = { mode: 'add', full: true, type: 'qdrant' };
	const { tree, calls } = pane(store, request);
	formOf(tree()).onSubmit({ url: 'https://q.example.com:6333', apikey: 'new-key-0001' });
	await settle();
	await settle();

	// Added, not yet handed on: the warning shows, the fields lock, and Done is the one verb
	assert.equal(created.length, 1);
	assert.deepEqual([calls.saved.length, calls.closed], [0, 0]);
	assert.ok(banners(tree(), 'warning').includes('Added. ' + REGION_WARNING));
	assert.equal(formOf(tree()).disabled, true);
	assert.equal(drawer(tree()).dirty, false);
	assert.ok(button(tree(), 'Done'));
	assert.equal(button(tree(), 'Add connection'), undefined);
	assert.equal(button(tree(), 'Cancel'), undefined);

	// A second submit (a stray Enter) creates nothing more
	formOf(tree()).onSubmit({ url: 'https://q.example.com:6333', apikey: 'new-key-0001' });
	await settle();
	assert.equal(created.length, 1);

	// Test runs on the connection just added, by its id
	button(tree(), 'Test connection')!.onClick();
	await settle();
	assert.deepEqual(tested, [{ connectionId: created[0] }]);

	// Done hands it on with the request, warnings and all, and closes
	button(tree(), 'Done')!.onClick();
	assert.deepEqual(
		calls.saved.map(([connection, given]) => [connection.id, (connection as IConnectionRecord).warnings, given]),
		[[created[0], [REGION_WARNING], request]],
	);
	assert.equal(calls.closed, 1);
});

test('a save that stood with warnings shows them and the pane stays; the next save without any clears them', async () => {
	let warn = true;
	const { store } = await loadedOver(sampleFor('member'), (api) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			const saved = await api.updateConnection(connectionId, changes);
			return warn ? { ...saved, warnings: [REGION_WARNING] } : saved;
		},
	}));
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c1' });
	const rename = async (name: string): Promise<void> => {
		nameField(tree()).onChange({ target: { value: name } });
		formOf(tree()).onSubmit({});
		await settle();
		await settle();
	};

	await rename('Claude 2');
	assert.ok(banners(tree(), 'warning').includes('Saved. ' + REGION_WARNING));
	assert.ok(button(tree(), 'Cancel'));
	assert.equal(calls.closed, 0);

	warn = false;
	await rename('Claude 3');
	assert.equal(banners(tree(), 'warning').includes('Saved. ' + REGION_WARNING), false);
});

// --- The key entered again ---

/**
 * Team-vectors (Qdrant, its key required) open for edit by the workspace
 * admin, every update sent recorded, the first one refused when asked.
 *
 * @param types - The types served.
 * @param refuseFirst - The refusal the first update gets, if any.
 * @returns The pane, what it sent, the seam underneath, and the form's props now.
 */
async function vectorsPane(types: IConnectionType[], refuseFirst?: Error) {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver({ ...ADMIN_SENDING, types }, (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			if (refuseFirst && sent.length === 1) throw refuseFirst;
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c5' });
	tree();
	await settle();
	const form = (): INodeConfigFormProps => formOf(tree());
	return { tree, sent, api, form };
}

test('an edit moving where the key goes notes it at the key field, holds a save without the key, and sends the key with the move', async () => {
	const { tree, sent, form } = await vectorsPane(SENDING_TYPES);
	assert.deepEqual(form().notes, {});

	// The server moved: the key field says the key is needed again
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { apikey: 'Changing url needs the key entered again' });

	// Saved without it: nothing is sent, the banner says why, the edit stays
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 0);
	assert.ok(banners(tree(), 'error').includes('Changing url needs the key entered again'));
	assert.equal(form().config.url, 'https://other.example:6333');

	// The key typed: the move and the key go together, stating where it goes, and the pane comes back clean
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } }]);
	assert.deepEqual(form().notes, {});
	assert.equal(drawer(tree()).dirty, false);
});

test('an edit that moves nothing asks for no key', async () => {
	const { tree, sent, form } = await vectorsPane(SENDING_TYPES);
	nameField(tree()).onChange({ target: { value: 'vectors-2' } });
	assert.deepEqual(form().notes, {});
	form().onSubmit(form().config);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ name: 'vectors-2' }]);
});

test('the server refusal of a move without the key shows its sentence at the key field and in the banner, and is kept until the key goes', async () => {
	// A type that names no sending field: the form asks for nothing, and the server refuses
	const { tree, sent, form } = await vectorsPane(TYPES, refusal(KEY_AGAIN_SENTENCE, 'fields.url', 'secretFields'));
	const moved = { ...form().config, url: 'https://other.example:6333' };
	form().onChange(moved);
	assert.deepEqual(form().notes, {});
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://other.example:6333' } }]);

	// Its sentence at the key field and in the banner; the edit kept
	assert.ok(banners(tree(), 'error').includes(KEY_AGAIN_SENTENCE));
	assert.deepEqual(form().notes, { apikey: KEY_AGAIN_SENTENCE });
	assert.equal(form().config.url, 'https://other.example:6333');

	// Saved again without the key: held here, not sent, the sentence still at the key field
	form().onSubmit(moved);
	await settle();
	assert.equal(sent.length, 1);
	assert.deepEqual(form().notes, { apikey: KEY_AGAIN_SENTENCE });

	// With the key: sent with the move, stating where it goes; the note goes
	const typed = { ...moved, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent[1], { fields: { url: 'https://other.example:6333' }, secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://other.example:6333' } });
	assert.deepEqual(form().notes, {});
});

test('an optional key left blank sends none with a move: the refusal shows at the key field, the edit stays, and the typed key goes', async () => {
	const sentence = "Changing host needs the key entered again: a connection's key goes only where it was entered for";
	const sent: IUpdateConnectionInput[] = [];
	// The server refuses a move of a connection holding a key without it
	const { store, api } = await loadedOver(MEMBER_WITH_WAREHOUSE, (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			if (!changes.secretFields) throw refusal(sentence, 'fields.host', 'secretFields');
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'p1' });
	const form = (): INodeConfigFormProps => formOf(tree());

	// The host moved: the optional password says the key is needed again
	const moved = { ...form().config, host: 'db.elsewhere.example' };
	form().onChange(moved);
	assert.deepEqual(form().notes, { password: 'Changing host needs the key entered again' });

	// Left blank: the move goes with no secret fields (nothing cleared); refused, its sentence at the field and in the banner
	form().onSubmit(moved);
	await settle();
	assert.deepEqual(sent, [{ fields: { host: 'db.elsewhere.example', port: 5432, user: 'reader' } }]);
	assert.ok(banners(tree(), 'error').includes(sentence));
	assert.deepEqual(form().notes, { password: sentence });
	assert.equal(form().config.host, 'db.elsewhere.example');

	// The password typed: it goes with the fields, stating where it goes, and the pane comes back clean
	const typed = { ...moved, password: 'pw-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent[1], { fields: { host: 'db.elsewhere.example', port: 5432, user: 'reader' }, secretFields: { password: 'pw-0001' }, destination: { host: 'db.elsewhere.example', port: 5432 } });
	assert.deepEqual(api.secretsOf('p1'), { password: 'pw-0001' });
	assert.deepEqual(form().notes, {});
});

test('a key whose destination the server refuses: the pane loads the connection again, says where it points, and the key is entered again', async () => {
	const { tree, sent, api, form } = await vectorsPane(SENDING_TYPES, refusal(ELSEWHERE_SENTENCE, 'destination.url', 'destination'));

	// Another admin moves it after the pane loaded
	await api.updateConnection('c5', { fields: { url: 'https://moved.example:6333' } });

	// A new key, stating where the person sees it go: the url as loaded
	const typed = { ...form().config, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ secretFields: { apikey: 'new-key-0001' }, destination: { url: 'https://qdrant.dev.acme.io:6333' } }]);

	// Refused: loaded again, where it points now, the server's sentence
	assert.ok(banners(tree(), 'error').includes(ELSEWHERE_SENTENCE));
	assert.ok(banners(tree(), 'warning').includes('Where it sends its key now: Server https://moved.example:6333'));
	assert.equal(form().config.url, 'https://moved.example:6333');

	// The typed key is not in the reloaded form: the key shows as held, the form clean
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.deepEqual(form().heldSecrets, ['apikey']);
	assert.equal(drawer(tree()).dirty, false);

	// Entered again, having seen where it goes: it states the new place, and the word of the move goes
	const again = { ...form().config, apikey: 'new-key-0002' };
	form().onChange(again);
	form().onSubmit(again);
	await settle();
	await settle();
	assert.deepEqual(sent[1], { secretFields: { apikey: 'new-key-0002' }, destination: { url: 'https://moved.example:6333' } });
	assert.equal(banners(tree(), 'warning').includes('Where it sends its key now: Server https://moved.example:6333'), false);
	assert.deepEqual(api.secretsOf('c5'), { apikey: 'new-key-0002' });
});

test('a refused destination loads what the connection allows again too: the key entered again sends no allowance the screen opened with', async () => {
	const scoped = SENDING_TYPES.map((type) => (type.type === 'qdrant' ? { ...type, scopes: [{ field: 'collection', kind: 'text', title: 'Collection' }] } : type)) as IConnectionType[];
	const { tree, sent, api, form } = await vectorsPane(scoped, refusal(ELSEWHERE_SENTENCE, 'destination.url', 'destination'));

	// Another admin moves it and narrows what it allows after the pane loaded
	await api.updateConnection('c5', { fields: { url: 'https://moved.example:6333' }, scopes: { collection: ['docs'] } });

	// A new key (saved as it allows nothing yet), refused: the pane loads the connection again
	const typed = { ...form().config, apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	button(tree(), 'Save anyway')!.onClick();
	await settle();
	await settle();
	assert.equal(sent.length, 1);
	assert.deepEqual(allowedOf(tree())!.value, { collection: ['docs'] });

	// Entered again: what it allows is not sent back as the screen first had it
	const again = { ...form().config, apikey: 'new-key-0002' };
	form().onChange(again);
	form().onSubmit(again);
	await settle();
	await settle();
	assert.equal('scopes' in sent[1], false, JSON.stringify(sent[1]));
});

test('a refused destination whose reload fails takes the typed key out of the form; every other edit and the sentence stay', async () => {
	let unreadable = false;
	const { store } = await loadedOver(ADMIN_SENDING, (base) => ({
		updateConnection: async () => {
			unreadable = true;
			throw refusal(ELSEWHERE_SENTENCE, 'destination.url', 'destination');
		},
		// The reload after the refusal fails: the server cannot be read
		listConnections: async () => {
			if (unreadable) throw new Error('The connections could not be read again');
			return base.listConnections();
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c5' });
	const form = (): INodeConfigFormProps => formOf(tree());

	// A move, with the key typed beside it
	const typed = { ...form().config, url: 'https://edited.example:6333', apikey: 'new-key-0001' };
	form().onChange(typed);
	form().onSubmit(typed);
	await settle();
	await settle();

	// The typed key is gone; the move stays; the server's sentence shows
	assert.notEqual(typeof form().config.apikey, 'string');
	assert.equal(form().config.url, 'https://edited.example:6333');
	assert.ok(banners(tree(), 'error').includes(ELSEWHERE_SENTENCE));
});

// --- What a connection allows ---

test('an Override’s create carries the map of what the source connection allows', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleFor('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	// The workspace's Sales DB, viewed by a member, overridden with a password of their own
	const { tree, calls } = pane(store, { mode: 'view', connectionId: 'c7' });
	button(tree(), 'Override with my own…')!.onClick();
	const typed = { ...formOf(tree()).config, password: 'my-pass-1234' };
	formOf(tree()).onChange(typed);
	formOf(tree()).onSubmit(typed);
	await settle();
	await settle();

	// Sent beside the fields, never among them; the created row allows what Sales DB allows
	assert.equal(created.length, 1);
	assert.deepEqual(created[0].scopes, { database: ['sales'] });
	assert.equal('scopes' in created[0].fields, false);
	const mine = (await api.listConnections()).find((connection) => connection.name === 'Sales DB' && connection.level.kind === 'user')!;
	assert.deepEqual(mine.scopes, { database: ['sales'] });
	assert.deepEqual(calls.saved[0][0].scopes, { database: ['sales'] });
	// The workspace's own is as it was
	assert.deepEqual((await api.getConnection('c7')).scopes, { database: ['sales'] });
});

test('an edit that leaves what the connection allows as it was sends no scopes', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleFor('workspaceAdmin'), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c7' });
	const moved = { ...formOf(tree()).config, host: 'db2.corp.com' };
	formOf(tree()).onChange(moved);
	formOf(tree()).onSubmit(moved);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ fields: { host: 'db2.corp.com' } }]);
	assert.equal('scopes' in sent[0], false);
	// What it allows is as it was
	assert.deepEqual((await api.getConnection('c7')).scopes, { database: ['sales'] });
});

test('an edit of what the connection allows makes the pane dirty, and Save sends the whole map as scopes', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleFor('workspaceAdmin'), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c7' });
	// The allowed part, drawn from the type's scopes over what the connection allows
	const editor = allowedOf(tree());
	assert.ok(editor, 'the pane draws what the connection allows from its type');
	assert.deepEqual([editor.scopes, editor.value, editor.readOnly], [TYPES.find((type) => type.type === 'mysql')!.scopes, { database: ['sales'] }, false]);
	assert.equal(button(tree(), 'Save'), undefined);

	// A database added: dirty, Save appears, Cancel asks first
	allowedOf(tree())!.onChange({ database: ['sales', 'inventory'] });
	assert.equal(drawer(tree()).dirty, true);
	assert.ok(button(tree(), 'Save'));

	// Saved: the map goes whole, the connection allows it, the pane comes back clean
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ scopes: { database: ['sales', 'inventory'] } }]);
	assert.deepEqual((await api.getConnection('c7')).scopes, { database: ['sales', 'inventory'] });
	assert.equal(drawer(tree()).dirty, false);
	assert.deepEqual(allowedOf(tree())!.value, { database: ['sales', 'inventory'] });
	assert.equal(calls.saved.length, 1);
});

test('while the allowed editor says a range cannot be saved, Save is held; once it can, Save is offered again', async () => {
	const { store } = await loadedOver(sampleFor('workspaceAdmin'), () => ({}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c7' });
	allowedOf(tree())!.onChange({ database: ['sales', 'inventory'] });
	assert.equal(button(tree(), 'Save')!.disabled, false);
	allowedOf(tree())!.onValidChange?.(false);
	assert.equal(button(tree(), 'Save')!.disabled, true);
	allowedOf(tree())!.onValidChange?.(true);
	assert.equal(button(tree(), 'Save')!.disabled, false);
});

test('opened from a need, closing More options drops the editor and its draft: Add follows what the connection keeps', async () => {
	const { store } = await loadedOver(needOptions('teamAdmin'));
	const { tree } = pane(store, { mode: 'add', type: 'mysql' });
	moreOf(tree())!.onToggle(true);
	allowedOf(tree())!.onValidChange?.(false);
	assert.equal(button(tree(), 'Add connection')!.disabled, true);
	// Closed: no draft is left, and what the connection keeps can be saved
	moreOf(tree())!.onToggle(false);
	assert.equal(button(tree(), 'Add connection')!.disabled, false);
});

test('the allowed part is handed what the connection allows as saved, so a deprecated choice unticked goes once saved', async () => {
	const seeded = sampleFor('member');
	const { store } = await loadedOver({ ...seeded, connections: seeded.connections!.map((row) => (row.id === 'c1' ? { ...row, scopes: { model: ['claude-sonnet-4-6', 'claude-3-opus'] } } : row)) });
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c1' });
	assert.deepEqual(allowedOf(tree())!.saved, { model: ['claude-sonnet-4-6', 'claude-3-opus'] });
	// Unticked: the saved map still holds it until the save
	allowedOf(tree())!.onChange({ model: ['claude-sonnet-4-6'] });
	assert.deepEqual(allowedOf(tree())!.saved, { model: ['claude-sonnet-4-6', 'claude-3-opus'] });
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	assert.deepEqual(allowedOf(tree())!.saved, { model: ['claude-sonnet-4-6'] });
	// A new one: what its type starts one with
	assert.deepEqual(allowedOf(pane(store, { mode: 'add', full: true, type: 'anthropic', name: 'Claude work' }).tree())!.saved, { model: '*' });
});

test('a new connection starts from what its type starts one with, and Add sends it', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'anthropic', name: 'Claude work' });
	const editor = allowedOf(tree());
	assert.ok(editor, 'the pane draws what a new connection allows from its type');
	// A choice starts with every one, including ones added later
	assert.deepEqual(editor.value, { model: '*' });
	allowedOf(tree())!.onChange({ model: ['claude-haiku-4-5'] });
	formOf(tree()).onSubmit({ apikey: 'sk-ant-0001' });
	await settle();
	await settle();
	assert.deepEqual(created[0].scopes, { model: ['claude-haiku-4-5'] });
});

test('View draws what a connection allows read only; a type that narrows nothing draws no allowed part', async () => {
	const { store } = await loaded('member');
	const viewed = allowedOf(pane(store, { mode: 'view', connectionId: 'c7' }).tree());
	assert.ok(viewed, 'the pane draws what the connection allows');
	assert.deepEqual([viewed.value, viewed.readOnly], [{ database: ['sales'] }, true]);
	// Edit of one the person may not change opens as View: read only too
	assert.equal(allowedOf(pane(store, { mode: 'edit', connectionId: 'c2' }).tree())!.readOnly, true);
	// Qdrant narrows nothing
	assert.equal(allowedOf(pane(store, { mode: 'view', connectionId: 'c5' }).tree()), undefined);
});

test('an Override starts from what the source connection allows, editable', async () => {
	const { store } = await loaded('member');
	const { tree } = pane(store, { mode: 'view', full: true, connectionId: 'c2' });
	button(tree(), 'Override with my own…')!.onClick();
	const editor = allowedOf(tree());
	assert.ok(editor, 'the override draws what it allows');
	assert.deepEqual([editor.value, editor.readOnly], [{ model: ['claude-haiku-4-5', 'claude-sonnet-4-6'] }, false]);
});

// --- Removing a held optional secret ---

test('a held optional secret: Remove says "Removed when you save" with Undo, and the save sends clearSecretFields', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver(MEMBER_WITH_WAREHOUSE, (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'p1' });
	tree();
	await settle();

	// The server says it holds the password, which is optional: the form offers Remove for it
	assert.deepEqual(formOf(tree()).heldSecrets, ['password']);
	assert.deepEqual(formOf(tree()).removableSecrets, ['password']);
	assert.equal(removalWords(tree()), undefined);

	// Removed: said above the form, with Undo; Undo puts it back
	formOf(tree()).onHeldSecretsChange!([]);
	assert.equal(removalWords(tree()), 'Removed when you save: Password. ');
	assert.equal(drawer(tree()).dirty, true);
	button(tree(), 'Undo')!.onClick();
	assert.equal(removalWords(tree()), undefined);
	assert.deepEqual(formOf(tree()).heldSecrets, ['password']);
	assert.equal(drawer(tree()).dirty, false);

	// Removed again and saved: clearSecretFields goes, the server holds none, and the form reads that back
	formOf(tree()).onHeldSecretsChange!([]);
	formOf(tree()).onSubmit({ host: 'db.acme.io', port: 5432, user: 'reader' });
	await settle();
	await settle();
	assert.deepEqual(sent, [{ clearSecretFields: ['password'] }]);
	assert.deepEqual(api.secretsOf('p1'), {});
	tree();
	await settle();
	assert.deepEqual(formOf(tree()).heldSecrets, []);
	assert.equal(removalWords(tree()), undefined);
});

test('a removed secret typed again is replaced on save, so the removal line leaves it out', async () => {
	const { store } = await loadedOver(MEMBER_WITH_WAREHOUSE);
	const { tree } = pane(store, { mode: 'edit', connectionId: 'p1' });
	tree();
	await settle();
	formOf(tree()).onHeldSecretsChange!([]);
	assert.equal(removalWords(tree()), 'Removed when you save: Password. ');
	formOf(tree()).onChange({ ...formOf(tree()).config, password: 'pw-new-87654321' });
	assert.equal(removalWords(tree()), undefined);
});

test('a read of which secrets are held that fails offers no Remove', async () => {
	const { store } = await loadedOver(MEMBER_WITH_WAREHOUSE, () => ({
		getConnection: async () => {
			throw new Error('the server did not answer');
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'p1' });
	tree();
	await settle();
	assert.deepEqual(formOf(tree()).removableSecrets, []);
});

/**
 * A read of which secrets are held that answers only when the test says, for
 * the cases where it answers late or fails.
 *
 * @param read - The seam's own read.
 * @returns The read, and its cues.
 */
function heldOnCue(read: (connectionId: string) => Promise<IConnectionRecord>) {
	let cue: { resolve: () => void; reject: (error: Error) => void } | null = null;
	let mode: 'through' | 'held' = 'through';
	return {
		/** Reads that follow wait for answer() or fail(). */
		hold: (): void => {
			mode = 'held';
		},
		answer: (): void => cue?.resolve(),
		fail: (): void => cue?.reject(new Error('the server did not answer')),
		read: (connectionId: string): Promise<IConnectionRecord> => {
			if (mode === 'through') return read(connectionId);
			return new Promise((resolve, reject) => {
				cue = { resolve: () => void read(connectionId).then(resolve, reject), reject };
			});
		},
	};
}

/**
 * The person's PostgreSQL connection open for edit, its reads of what is held on cue.
 *
 * @returns The pane, the seam underneath, and the cues.
 */
async function warehouseOnCue() {
	let held!: ReturnType<typeof heldOnCue>;
	const { store, api } = await loadedOver(MEMBER_WITH_WAREHOUSE, (base) => {
		held = heldOnCue(base.getConnection);
		return { getConnection: held.read };
	});
	const { tree } = pane(store, { mode: 'edit', connectionId: 'p1' });
	tree();
	await settle();
	return { tree, api, held };
}

/** The plain fields of the person's PostgreSQL connection, as the form submits them. */
const WAREHOUSE_FIELDS = { host: 'db.acme.io', port: 5432, user: 'reader' };

test('a removal the save confirmed stays removed while the held list is read again, and when that read fails', async () => {
	const { tree, api, held } = await warehouseOnCue();

	// Removed and saved, the read after the save still out
	held.hold();
	formOf(tree()).onHeldSecretsChange!([]);
	formOf(tree()).onSubmit(WAREHOUSE_FIELDS);
	await settle();
	assert.deepEqual(api.secretsOf('p1'), {});
	tree();
	await settle();
	// The form neither shows the password held nor offers Remove for it while the read is out
	assert.deepEqual(formOf(tree()).heldSecrets, []);
	assert.deepEqual(formOf(tree()).removableSecrets, []);

	// The read fails: the declared secrets stand in, less the one the save removed
	held.fail();
	await settle();
	assert.deepEqual(formOf(tree()).heldSecrets, []);
});

test('a removal made while the held list is read again after a save stays in the form when that read answers', async () => {
	const { tree, held } = await warehouseOnCue();

	// A rename saved, its read of what is held still out
	held.hold();
	nameField(tree()).onChange({ target: { value: 'warehouse-2' } });
	formOf(tree()).onSubmit(WAREHOUSE_FIELDS);
	await settle();
	tree();
	await settle();

	// Removed meanwhile, then the read answers that the password is held
	formOf(tree()).onHeldSecretsChange!([]);
	tree();
	held.answer();
	await settle();
	// The answer does not show the password held again while the save would remove it
	assert.deepEqual(formOf(tree()).heldSecrets, []);
	assert.equal(removalWords(tree()), 'Removed when you save: Password. ');
});

test('a removal made while the held list is read again is still sent when that read fails', async () => {
	const { tree, api, held } = await warehouseOnCue();

	// A rename saved, its read still out; the password removed meanwhile
	held.hold();
	nameField(tree()).onChange({ target: { value: 'warehouse-3' } });
	formOf(tree()).onSubmit(WAREHOUSE_FIELDS);
	await settle();
	tree();
	await settle();
	formOf(tree()).onHeldSecretsChange!([]);
	tree();

	// The read fails: the removal stays, and the next save sends it
	held.fail();
	await settle();
	assert.equal(removalWords(tree()), 'Removed when you save: Password. ');
	formOf(tree()).onSubmit(WAREHOUSE_FIELDS);
	await settle();
	assert.deepEqual(api.secretsOf('p1'), {});
});

test('a secret saved again after its removal shows as held while the held list is read again', async () => {
	const { tree, api, held } = await warehouseOnCue();

	// Removed and saved, every read of what is held after it still out
	held.hold();
	formOf(tree()).onHeldSecretsChange!([]);
	formOf(tree()).onSubmit(WAREHOUSE_FIELDS);
	await settle();
	tree();
	await settle();
	assert.deepEqual(formOf(tree()).heldSecrets, []);

	// Typed again and saved: shown as held at once, before any read answers
	formOf(tree()).onChange({ ...formOf(tree()).config, password: 'pw-new-87654321' });
	formOf(tree()).onSubmit({ ...WAREHOUSE_FIELDS, password: 'pw-new-87654321' });
	await settle();
	tree();
	await settle();
	assert.deepEqual(api.secretsOf('p1'), { password: 'pw-new-87654321' });
	assert.deepEqual(formOf(tree()).heldSecrets, ['password']);
});

// --- A refused Delete ---

test('a refused Delete says why and the pane stays', async () => {
	const { store } = await loadedOver(sampleFor('member'), () => ({
		deleteConnection: async () => {
			throw new Error('Only a team admin changes the team connections');
		},
	}));
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c1' });
	button(tree(), 'Delete')!.onClick();
	(find(tree(), (element) => element.type === ConfirmDialog)!.props as AnyProps).onConfirm();
	await settle();
	assert.ok(banners(tree(), 'error').includes('Only a team admin changes the team connections'));
	assert.deepEqual([calls.deleted.length, calls.closed], [0, 0]);
	assert.equal(button(tree(), 'Delete')!.disabled, false);
});

// =============================================================================
// A SIGN-IN CONNECTION
// =============================================================================

/** The sign-in control's props in a pane's tree. */
const signInOf = (tree: React.ReactElement): AnyProps | undefined => find(tree, (element) => element.type === SignInControl)?.props as AnyProps | undefined;

/** What a finished Google sign-in hands back: the grant, and the accesses it covers. */
const SIGNED_IN = { grant: '{"refresh_token":"new-refresh-0001"}', allowed: { driveAccess: ['readonly'], gmailAccess: ['send'] } };

/** What signing the signed-out c4 in again hands back: the one access it allows, Drive read only, covered. */
const SIGNED_IN_AGAIN = { grant: SIGNED_IN.grant, allowed: { driveAccess: ['readonly'] } };

/** Google's API scope root, as the sign-in table names its scopes. */
const GOOGLE_API = 'https://www.googleapis.com/auth';

/** A setting of Google's that no sign-in asks for: a vision model. */
const VISION_MODEL: CredentialTypeScope = {
	field: 'model',
	kind: 'choice',
	title: 'Vision Model',
	choices: [
		{ value: 'gemini-3-flash-preview', title: 'Gemini 3 Flash Preview', service: 'llm_vision_gemini', serviceTitle: 'Gemini Vision' },
		{ value: 'gemini-3-pro-preview', title: 'Gemini 3 Pro Preview', service: 'llm_vision_gemini', serviceTitle: 'Gemini Vision' },
	],
};

/**
 * The sample workspace with Google allowing a vision model beside its accesses.
 *
 * @param connections - The connections, besides the sample's.
 * @returns The options.
 */
const sampleWithVision = (connections: IMemoryConnectionSeed[] = []): IMemoryAgentConnectionsOptions => {
	const seeded = sampleFor('member');
	return { ...seeded, types: TYPES.map((type) => (type.type === 'google' ? { ...type, scopes: [...(type.scopes ?? []), VISION_MODEL] } : type)), connections: [...seeded.connections!, ...connections] };
};

/**
 * What a finished Google sign-in hands back for what the control asks, the grant naming the scopes given.
 *
 * @param asked - What the control asks for (its `allowed`).
 * @param grantedScope - The scopes the person granted, space-separated; absent: every scope asked.
 * @returns The result.
 */
const googleSignIn = (asked: SignInAllowed, grantedScope?: string): ISignInResult => ({ grant: SIGNED_IN.grant, allowed: coveredAccesses('google', asked, grantedScope ?? requestedScopes('google', asked).join(' '), []) });

test('a sign-in connection not signed in: no grant input, the sign-in under what it allows, and Add waits for it', async () => {
	const { store } = await loaded('member');
	const tree = pane(store, { mode: 'add', full: true, type: 'google' }).tree();
	// The grant is the control's, never an input of the form
	assert.deepEqual(formOf(tree).schema.properties, []);
	const control = signInOf(tree)!;
	assert.deepEqual([control.type, control.signedIn, control.disabled], ['google', false, false]);
	// A new one allows every access its type declares until narrowed, and the sign-in asks for exactly that
	assert.deepEqual(control.allowed, { driveAccess: '*', gmailAccess: '*' });
	assert.equal(button(tree, 'Add connection')!.disabled, true);
});

test('signed in: Add sends the grant as the grant secret field and what it covers as scopes, and shows what it covers', async () => {
	const { store, api } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'add', full: true, type: 'google' });
	nameField(tree()).onChange({ target: { value: 'Google work' } });
	signInOf(tree())!.onSignedIn(SIGNED_IN);
	const now = tree();
	assert.equal(signInOf(now)!.signedIn, true);
	assert.deepEqual(signInOf(now)!.allowed, SIGNED_IN.allowed);
	assert.equal(button(now, 'Add connection')!.disabled, false);
	// What the grant covers, shown in the allowed part above the sign-in
	assert.deepEqual(allowedOf(now)!.value, SIGNED_IN.allowed);
	const order = findAll(now, (element) => element.type === SignInControl || (Array.isArray((element.props as AnyProps).scopes) && 'value' in (element.props as AnyProps)));
	assert.deepEqual(
		order.map((element) => element.type === SignInControl),
		[false, true],
	);
	formOf(now).onSubmit({});
	await settle();
	await settle();
	const added = (await api.listConnections()).find((connection) => connection.name === 'Google work')!;
	assert.deepEqual(added.scopes, SIGNED_IN.allowed);
	assert.deepEqual(api.secretsOf(added.id), { grant: SIGNED_IN.grant });
	assert.equal(calls.closed, 1);
});

test('signed out: signing in again sends the grant and what it covers, and no status', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c4' });
	signInOf(tree())!.onSignedIn(SIGNED_IN_AGAIN);
	formOf(tree()).onSubmit({});
	await settle();
	// c4 allows no Gmail, and the sign-in adds no access the connection did not allow: the save asks first
	button(tree(), 'Save anyway')!.onClick();
	await settle();
	await settle();
	assert.equal(sent.length, 1);
	assert.deepEqual(sent[0], { scopes: SIGNED_IN_AGAIN.allowed, secretFields: { grant: SIGNED_IN.grant } });
	assert.equal('status' in sent[0], false);
});

test('signed out: the sign-in offers itself again, and signing in makes it active', async () => {
	const { store, api } = await loaded('member');
	const { tree, calls } = pane(store, { mode: 'edit', connectionId: 'c4' });
	assert.equal(signInOf(tree())!.signedIn, false);
	assert.deepEqual(signInOf(tree())!.allowed, { driveAccess: ['readonly'] });
	signInOf(tree())!.onSignedIn(SIGNED_IN_AGAIN);
	const now = tree();
	assert.ok(button(now, 'Save'));
	formOf(now).onSubmit({});
	await settle();
	// c4 allows no Gmail, so the save asks first
	button(tree(), 'Save anyway')!.onClick();
	await settle();
	await settle();
	const row = await api.getConnection('c4');
	assert.deepEqual([row.status, row.scopes], ['active', SIGNED_IN_AGAIN.allowed]);
	assert.deepEqual(api.secretsOf('c4'), { grant: SIGNED_IN.grant });
	assert.equal(calls.saved.length, 1);
	// Saved: signed in, what it covers shown, nothing left to save
	const after = tree();
	assert.equal(signInOf(after)!.signedIn, true);
	assert.equal(button(after, 'Save'), undefined);
});

test('read only: someone else sign-in connection shows signed in, and its sign-in is disabled', async () => {
	const seeded = sampleFor('member');
	const api = createMemoryAgentConnectionsApi({
		...seeded,
		connections: [...seeded.connections!, { id: 'g2', name: 'Team Google', type: 'google', level: { kind: 'team', teamId: 'team-dev' }, ownerName: 'Development', fields: {}, scopes: { driveAccess: '*' }, status: 'active', secrets: { grant: '{"refresh_token":"team"}' } }],
	});
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const control = signInOf(pane(store, { mode: 'view', connectionId: 'g2' }).tree())!;
	assert.deepEqual([control.signedIn, control.disabled], [true, true]);
});

test('signed in with everything granted: Add keeps "All" for every access and every other setting, and so does the saved connection', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleWithVision(), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'google' });
	nameField(tree()).onChange({ target: { value: 'Google work' } });
	const everything = { driveAccess: '*', gmailAccess: '*', model: '*' };
	assert.deepEqual(allowedOf(tree())!.value, everything);
	// The person grants every scope asked at the consent screen
	signInOf(tree())!.onSignedIn(googleSignIn(signInOf(tree())!.allowed));
	assert.deepEqual(allowedOf(tree())!.value, everything);
	formOf(tree()).onSubmit({});
	await settle();
	await settle();
	assert.deepEqual(
		created.map((input) => input.scopes),
		[everything],
	);
	const added = (await api.listConnections()).find((connection) => connection.name === 'Google work')!;
	assert.deepEqual(added.scopes, everything);
});

test('signing in again keeps every setting the sign-in does not ask for, and narrows an access only to what was granted', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const signedOut: IMemoryConnectionSeed = { id: 'g5', name: 'Google vision', type: 'google', level: { kind: 'user' }, ownerName: 'Rod', fields: {}, scopes: { driveAccess: '*', gmailAccess: ['readonly'], model: '*' }, status: 'auth_required', secrets: { grant: '{"refresh_token":"sample-refresh-5e0a"}' } };
	const { store, api } = await loadedOver(sampleWithVision([signedOut]), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'g5' });
	assert.deepEqual(signInOf(tree())!.allowed, { driveAccess: '*', gmailAccess: ['readonly'], model: '*' });
	// Drive granted read only at the consent screen, Gmail as asked
	signInOf(tree())!.onSignedIn(googleSignIn(signInOf(tree())!.allowed, `${GOOGLE_API}/drive.readonly ${GOOGLE_API}/gmail.readonly`));
	formOf(tree()).onSubmit({});
	await settle();
	await settle();
	const kept = { driveAccess: ['readonly'], gmailAccess: ['readonly'], model: '*' };
	assert.deepEqual(sent, [{ scopes: kept, secretFields: { grant: SIGNED_IN.grant } }]);
	assert.deepEqual((await api.getConnection('g5')).scopes, kept);
});
// =============================================================================
// A SETTING THAT ALLOWS NOTHING
// =============================================================================

/** The footer's words: its text children, as a person reads them. */
const footerWords = (tree: React.ReactElement): string[] => {
	const found: string[] = [];
	const walk = (node: React.ReactNode): void => {
		if (typeof node === 'string') found.push(node);
		else if (Array.isArray(node)) node.forEach(walk);
		else if (React.isValidElement(node)) walk((node.props as AnyProps).children);
	};
	walk(drawer(tree).footer);
	return found;
};

test('a new connection starts allowing every value of a text setting, and Add sends that, asking nothing', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'mysql', name: 'Orders' });
	assert.deepEqual(allowedOf(tree())!.value, { database: ['*'] });
	formOf(tree()).onSubmit({ host: 'db.local' });
	await settle();
	await settle();
	assert.equal(footerWords(tree()).includes('Save without allowing any database?'), false);
	assert.equal(created.length, 1);
	assert.deepEqual(created[0].scopes, { database: ['*'] });
});

test('the service the pane was opened from orders and opens the allowed part’s groups; from Settings, none', async () => {
	const { store } = await loadedOver(sampleFor('member'));
	assert.equal(allowedOf(pane(store, { mode: 'add', full: true, type: 'anthropic', name: 'Mine', service: 'llm_anthropic' } as ConnectionPaneRequest).tree())!.from, 'llm_anthropic');
	assert.equal(allowedOf(pane(store, { mode: 'edit', connectionId: 'c1', service: 'llm_anthropic' } as ConnectionPaneRequest).tree())!.from, 'llm_anthropic');
	assert.equal(allowedOf(pane(store, { mode: 'add', full: true, type: 'anthropic', name: 'Mine' }).tree())!.from, undefined);
});

test('a text setting re-ticked to "All" over listed values asks in the footer: Go back keeps the list, Allow all discards it', async () => {
	const { store } = await loadedOver(sampleFor('member'));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'mysql', name: 'Orders' });
	allowedOf(tree())!.onChange({ database: ['sales'] });
	assert.equal(typeof allowedOf(tree())!.onAskAll, 'function', 'the pane hands the editor a way to ask before discarding a list');
	allowedOf(tree())!.onAskAll('database');
	const question = 'Allow any database? The 1 listed is removed.';
	assert.ok(footerWords(tree()).includes(question), JSON.stringify(footerWords(tree())));
	assert.equal(find(tree(), (element) => element.type === ConfirmDialog), undefined, 'asked in the pane, not in a dialog');
	// Go back: the question goes, the list stays
	button(tree(), 'Go back')!.onClick();
	assert.equal(footerWords(tree()).includes(question), false);
	assert.deepEqual(allowedOf(tree())!.value, { database: ['sales'] });
	// Allow all: every database, the list gone
	allowedOf(tree())!.onChange({ database: ['sales', 'hr'] });
	allowedOf(tree())!.onAskAll('database');
	assert.ok(footerWords(tree()).includes('Allow any database? The 2 listed are removed.'));
	button(tree(), 'Allow all')!.onClick();
	assert.deepEqual(allowedOf(tree())!.value, { database: ['*'] });
	assert.equal(footerWords(tree()).includes('Allow any database? The 2 listed are removed.'), false);
});

test('Add with a setting that allows nothing asks once, in the pane: Go back adds nothing, Save anyway adds it', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree, calls } = pane(store, { mode: 'add', full: true, type: 'mysql', name: 'Orders' });
	// The person empties the database list on purpose
	allowedOf(tree())!.onChange({ database: [] });
	formOf(tree()).onSubmit({ host: 'db.local' });
	await settle();
	assert.equal(created.length, 0, 'nothing is added before the answer');
	assert.ok(footerWords(tree()).includes('Save without allowing any database?'), JSON.stringify(footerWords(tree())));
	assert.equal(find(tree(), (element) => element.type === ConfirmDialog), undefined, 'asked in the pane, not in a dialog');
	// While it asks, what it would save cannot change under the answer
	assert.deepEqual([formOf(tree()).disabled, allowedOf(tree())!.disabled], [true, true]);

	// Go back: the question goes, nothing is added, and the fields are editable again
	button(tree(), 'Go back')!.onClick();
	assert.equal(footerWords(tree()).includes('Save without allowing any database?'), false);
	assert.equal(created.length, 0);
	assert.deepEqual([formOf(tree()).disabled, allowedOf(tree())!.disabled], [false, false]);

	// Asked again on the next Add; Save anyway adds it as it is
	formOf(tree()).onSubmit({ host: 'db.local' });
	await settle();
	button(tree(), 'Save anyway')!.onClick();
	await settle();
	await settle();
	assert.equal(created.length, 1);
	assert.deepEqual(created[0].scopes, { database: [] });
	assert.equal(calls.saved.length, 1);
});

test('Add with every setting allowing something asks nothing', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'mysql', name: 'Orders' });
	allowedOf(tree())!.onChange({ database: ['orders'] });
	formOf(tree()).onSubmit({ host: 'db.local' });
	await settle();
	await settle();
	assert.equal(created.length, 1);
});

// =============================================================================
// OPENED FROM A NEED: THE KEY FIRST, THE REST UNDER "MORE OPTIONS"
// =============================================================================

/** An OpenAI-compatible server and a MySQL login, declared as the catalogue declares them. */
const NEED_TYPES: IConnectionType[] = [
	{
		type: 'openai_compatible',
		label: 'OpenAI-compatible server',
		standardName: 'OpenAI-compatible server',
		fields: [
			{ name: 'url', path: 'url', title: 'URL', type: 'string', required: true },
			{ name: 'caCertificate', path: 'caCertificate', title: 'CA certificate (optional)', type: 'string' },
			{ name: 'apikey', path: 'apikey', title: 'API key', type: 'string', secret: true },
		],
		scopes: [{ field: 'model', kind: 'text', title: 'Model' }],
	},
	{
		type: 'mysql',
		label: 'MySQL',
		standardName: 'MySQL',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string', required: true },
			{ name: 'port', path: 'port', title: 'Port', type: 'integer', default: 3306, advanced: true },
			{ name: 'user', path: 'user', title: 'User', type: 'string', required: true },
			{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
			{ name: 'readUser', path: 'readUser', title: 'Read-only user', type: 'string', advanced: true },
			{ name: 'readPassword', path: 'readPassword', title: 'Read-only password', type: 'string', secret: true, advanced: true },
		],
		scopes: [{ field: 'database', kind: 'text', title: 'Database' }],
	},
];

/** The sample workspace's options with the two need types in place of its MySQL. */
const needOptions = (caller: keyof typeof CALLERS, context: Partial<IAgentConnectionsContext> = {}): IMemoryAgentConnectionsOptions => ({
	...sampleFor(caller),
	context: { ...CALLERS[caller], ...context },
	types: [...TYPES.filter((type) => type.type !== 'mysql'), ...NEED_TYPES],
});

/** The "More options" line's props, if the pane draws one. */
const moreOf = (tree: React.ReactElement): AnyProps | undefined => find(tree, (element) => element.type === Disclosure)?.props as AnyProps | undefined;

/** Whether an element with this id is drawn. */
const drawnId = (tree: React.ReactElement, id: string): boolean => find(tree, (element) => (element.props as AnyProps).id === id) !== undefined;

/** Every string the tree holds, the drawer's footer included, as a person reads them. */
const wordsIn = (tree: React.ReactElement): string[] => {
	const found: string[] = [];
	const walk = (node: React.ReactNode): void => {
		if (typeof node === 'string') found.push(node);
		else if (Array.isArray(node)) node.forEach(walk);
		else if (React.isValidElement(node)) {
			const props = node.props as AnyProps;
			walk(props.children);
			if (node.type === DetailPanel) walk(props.footer);
		}
	};
	walk(tree);
	return found;
};

test('opened from a need, Add shows the key first; the name, whom it is for, what it allows and the rarely used fields wait under a closed "More options"', async () => {
	const { store } = await loadedOver(needOptions('teamAdmin'));
	const { tree } = pane(store, { mode: 'add', type: 'mysql' });
	assert.equal(drawnId(tree(), 'rr-connection-name'), false, 'no name at the top');
	assert.equal(find(tree(), (element) => element.type === ToggleGroup), undefined, 'no "Provided for" at the top');
	assert.equal(allowedOf(tree()), undefined, 'no allowed part at the top');
	assert.equal(button(tree(), 'Test connection'), undefined);
	assert.ok(button(tree(), 'Add connection'));
	// Required with no default, and the first secret: the top; the rest under More options
	assert.deepEqual([...(formOf(tree()).drawnElsewhere ?? [])].sort(), ['port', 'readPassword', 'readUser']);
	assert.deepEqual([moreOf(tree())?.summary, moreOf(tree())?.open], ['More options', false]);

	// Opened: the name filled in, the levels, every value allowed, and the other fields
	moreOf(tree())!.onToggle(true);
	assert.equal(nameField(tree()).value, 'MySQL');
	assert.ok(find(tree(), (element) => element.type === ToggleGroup));
	assert.deepEqual(allowedOf(tree())!.value, { database: ['*'] });
	const forms = findAll(tree(), (element) => element.type === NodeConfigForm).map((element) => [...((element.props as INodeConfigFormProps).drawnElsewhere ?? [])].sort());
	assert.deepEqual(forms, [
		['port', 'readPassword', 'readUser'],
		['host', 'password', 'user'],
	]);
});

test('the fields a type marks advanced: from Settings under the form’s own "More options"; from a need, in place under the pane’s, never under a second one', async () => {
	const { store } = await loadedOver(needOptions('member'));
	/** Which fields of a form's schema carry the advanced flag. */
	const flagged = (props: INodeConfigFormProps): string[] => (props.schema.properties ?? []).filter((field) => (field as AnyProps).advanced === true).map((field) => String(field.path));
	// From Settings: one form, handed the flags, which draws Port and the read-only login under its "More options"
	const whole = pane(store, { mode: 'add', type: 'mysql', full: true }).tree();
	assert.deepEqual(findAll(whole, (element) => element.type === NodeConfigForm).map((element) => flagged(element.props as INodeConfigFormProps)), [['port', 'readUser', 'readPassword']]);
	// From a need: the form under the pane's "More options" draws them in place
	const { tree } = pane(store, { mode: 'add', type: 'mysql' });
	moreOf(tree())!.onToggle(true);
	assert.deepEqual(findAll(tree(), (element) => element.type === NodeConfigForm).map((element) => flagged(element.props as INodeConfigFormProps)), [['port', 'readUser', 'readPassword'], []]);
});

test('a server whose key is optional shows its URL and its key first, and its CA certificate under More options', async () => {
	const { store } = await loadedOver(needOptions('member'));
	const tree = pane(store, { mode: 'add', type: 'openai_compatible' }).tree();
	assert.deepEqual([...(formOf(tree).drawnElsewhere ?? [])], ['caCertificate']);
});

test('opened from a need, Add sends the offered name and every value allowed, asking nothing', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(needOptions('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree, calls } = pane(store, { mode: 'add', type: 'mysql' });
	formOf(tree()).onSubmit({ host: 'db.local', port: 3306, user: 'app', password: 'pw' });
	await settle();
	await settle();
	assert.deepEqual(
		created.map((input) => [input.name, input.level, input.scopes]),
		[['MySQL', { kind: 'user' }, { database: ['*'] }]]
	);
	assert.equal(calls.closed, 1);
});

test('a problem in a field under More options opens it', async () => {
	const { store } = await loadedOver(needOptions('member'));
	const { tree } = pane(store, { mode: 'add', type: 'mysql' });
	formOf(tree()).onError?.([{ path: 'readUser', message: 'must be text' }]);
	assert.equal(moreOf(tree())?.open, true);
});

test('a name the person must choose (the standard one is taken) stays at the top', async () => {
	const { store } = await loadedOver(needOptions('member'));
	const tree = pane(store, { mode: 'add', type: 'anthropic' }).tree();
	assert.equal(nameField(tree).value, '');
	assert.deepEqual(banners(tree, 'info'), ['You already have a connection named Claude.']);
});

test('opened from Settings, the screen is whole: no "More options"', async () => {
	const { store } = await loadedOver(needOptions('teamAdmin'));
	const tree = pane(store, { mode: 'add', type: 'mysql', full: true }).tree();
	assert.equal(moreOf(tree), undefined);
	assert.equal(nameField(tree).value, 'MySQL');
	assert.ok(allowedOf(tree));
	assert.equal(formOf(tree).drawnElsewhere, undefined);
});

test('a connection provided for a team says so at the top, even from a need', async () => {
	const { store } = await loadedOver(needOptions('teamAdmin'));
	const tree = pane(store, { mode: 'add', type: 'mysql', level: { kind: 'team', teamId: 'team-dev' } }).tree();
	assert.deepEqual(banners(tree, 'info'), ['Everyone in Development can use this connection in any pipeline they run.']);
});

test('a person who administers nothing is not asked whose it is: one line says only they can use it', async () => {
	const { store } = await loadedOver(needOptions('member'));
	for (const request of [
		{ mode: 'add', type: 'mysql', full: true },
		{ mode: 'add', type: 'mysql' },
	] as ConnectionPaneRequest[]) {
		const tree = pane(store, request).tree();
		assert.equal(drawnId(tree, 'rr-connection-owner'), false, JSON.stringify(request));
		assert.ok(wordsIn(tree).includes('Only you can use it.'), JSON.stringify(request));
	}
});

test('on the open-source server the screen says nothing of whom a connection is for', async () => {
	const { store } = await loadedOver(needOptions('member', { openSource: true }));
	const tree = pane(store, { mode: 'add', type: 'mysql', full: true }).tree();
	assert.equal(drawer(tree).subtitle, 'MySQL');
	assert.equal(drawnId(tree, 'rr-connection-owner'), false);
	assert.equal(wordsIn(tree).includes('Only you can use it.'), false);
});

test('switching a field that says nothing of where the key goes (May write) sends only that change, and asks for no key', async () => {
	const updates: IUpdateConnectionInput[] = [];
	const mysql: IConnectionType = {
		type: 'mysql',
		label: 'MySQL',
		standardName: 'MySQL',
		fields: [
			{ name: 'host', path: 'host', title: 'Host', type: 'string', required: true },
			{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
			{ name: 'mayWrite', path: 'mayWrite', title: 'May write', type: 'boolean', default: true },
		],
		sendingFields: ['host'],
		scopes: [{ field: 'database', kind: 'text', title: 'Database' }],
	};
	const seed: IMemoryConnectionSeed = { id: 'm1', name: 'Mine', type: 'mysql', level: { kind: 'user' }, ownerName: 'Rod', fields: { host: 'db.local', mayWrite: true }, scopes: { database: ['*'] }, status: 'active', secrets: { password: 'pw' } };
	const { store } = await loadedOver({ ...sampleFor('member'), types: [mysql], connections: [seed] }, (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			updates.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'm1', full: true });
	formOf(tree()).onChange({ host: 'db.local', mayWrite: false });
	assert.deepEqual(banners(tree(), 'warning'), []);
	formOf(tree()).onSubmit({ host: 'db.local', mayWrite: false });
	await settle();
	await settle();
	assert.deepEqual(updates, [{ fields: { host: 'db.local', mayWrite: false } }]);
});

// =============================================================================
// TWO EDITORS
// =============================================================================

test('a save sends the revision the screen opened with; refused as changed by someone else, Reload shows their change and keeps what the person typed', async () => {
	const updates: IUpdateConnectionInput[] = [];
	// Someone else saves the connection while this screen is open: a narrower list, a new revision
	let otherSaved = false;
	const { store } = await loadedOver(sampleFor('member'), (base) => ({
		listConnections: async () => (await base.listConnections()).map((row) => (row.id === 'c1' ? { ...row, revision: otherSaved ? 'r2' : 'r1', ...(otherSaved ? { scopes: { model: ['claude-haiku-4-5'] } } : {}) } : row)),
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			updates.push(changes);
			if (updates.length === 1) {
				otherSaved = true;
				throw Object.assign(new Error('This connection was changed by someone else since it was opened: reload it and make the change again'), { code: 'TASK_INVALID_ARGUMENT', field: 'revision' });
			}
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c1', full: true });
	nameField(tree()).onChange({ target: { value: 'Claude work' } });
	formOf(tree()).onSubmit({});
	await settle();
	await settle();
	assert.equal(updates[0]?.revision, 'r1', 'the save names the revision it was opened with');
	assert.ok(wordsIn(tree()).includes('This connection was changed by someone else. Reload to see it.'), JSON.stringify(wordsIn(tree())));
	button(tree(), 'Reload')!.onClick();
	await settle();
	await settle();
	// Their change is shown; what this person typed is kept
	assert.deepEqual(allowedOf(tree())!.value, { model: ['claude-haiku-4-5'] });
	assert.equal(nameField(tree()).value, 'Claude work');
	assert.equal(wordsIn(tree()).includes('This connection was changed by someone else. Reload to see it.'), false);
	formOf(tree()).onSubmit({});
	await settle();
	await settle();
	assert.deepEqual([updates[1]?.name, updates[1]?.revision], ['Claude work', 'r2']);
});

// =============================================================================
// A TYPE WITH CREDENTIAL MODES
// =============================================================================

/** The modes a form's credentialMode selector offers, and the fields each holds, by path. */
const modesIn = (props: INodeConfigFormProps): Record<string, string[]> => {
	const selector = (props.schema.properties ?? []).find((field) => field.path === 'credentialMode');
	return Object.fromEntries(Object.entries((selector?.enum ?? {}) as Record<string, { properties?: Array<{ path?: string }> }>).map(([mode, branch]) => [mode, (branch.properties ?? []).map((field) => String(field.path))]));
};

test('a type with modes: the selector and its modes are drawn, the sign-in field none of them, and the sign-in shows only in the mode that holds it', async () => {
	const { store } = await loadedOver(sampleWithModes('member'));
	const { tree } = pane(store, { mode: 'add', full: true, type: 'google' });
	// The grant is the sign-in control's: the user mode draws no input for it
	assert.deepEqual(modesIn(formOf(tree())), { user: [], serviceAccount: ['serviceAccount.serviceKey', 'serviceAccount.projectId'], apiKey: ['apiKey.apikey'] });
	// The default mode (user) signs in: the control is there, and Add waits for it
	assert.ok(signInOf(tree()));
	assert.equal(button(tree(), 'Add connection')!.disabled, true);

	// A service account, or an API key: no sign-in, and Add does not wait for one
	formOf(tree()).onChange({ credentialMode: 'serviceAccount' });
	assert.equal(signInOf(tree()), undefined);
	assert.equal(button(tree(), 'Add connection')!.disabled, false);
	formOf(tree()).onChange({ credentialMode: 'apiKey' });
	assert.equal(signInOf(tree()), undefined);
});

test("signed in on a type with modes: Add sends the mode and the grant under the mode's sign-in field", async () => {
	const created: ICreateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleWithModes('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree, calls } = pane(store, { mode: 'add', full: true, type: 'google' });
	nameField(tree()).onChange({ target: { value: 'Google work' } });
	signInOf(tree())!.onSignedIn(SIGNED_IN);
	formOf(tree()).onSubmit({ credentialMode: 'user' });
	await settle();
	await settle();
	assert.deepEqual(
		created.map((input) => [input.fields, input.secretFields, input.scopes]),
		[[{ credentialMode: 'user' }, { 'user.grant': SIGNED_IN.grant }, SIGNED_IN.allowed]],
	);
	const added = (await api.listConnections()).find((connection) => connection.name === 'Google work')!;
	assert.deepEqual(api.secretsOf(added.id), { 'user.grant': SIGNED_IN.grant });
	assert.equal(calls.closed, 1);
});

test('signed out in its user mode: signing in again sends the grant under user.grant and makes it active', async () => {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver(sampleWithModes('member'), (base) => ({
		updateConnection: async (connectionId: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(connectionId, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId: 'c4' });
	assert.equal(signInOf(tree())!.signedIn, false);
	signInOf(tree())!.onSignedIn(SIGNED_IN_AGAIN);
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	// c4 allows no Gmail, so the save asks first
	button(tree(), 'Save anyway')!.onClick();
	await settle();
	await settle();
	assert.deepEqual(sent, [{ scopes: SIGNED_IN_AGAIN.allowed, secretFields: { 'user.grant': SIGNED_IN.grant } }]);
	assert.equal((await api.getConnection('c4')).status, 'active');
	// A connection in its API key mode draws no sign-in at all
	assert.equal(signInOf(pane(store, { mode: 'edit', connectionId: 'g3' }).tree()), undefined);
});

test('an add started from a node that takes one mode offers that mode alone, preselected, and adds in it', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleWithModes('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', type: 'google', name: 'Gemini work', credentialModes: ['apiKey'] });
	const form = formOf(tree());
	assert.deepEqual(modesIn(form), { apiKey: ['apiKey.apikey'] });
	assert.equal((form.schema.properties ?? []).find((field) => field.path === 'credentialMode')?.default, 'apiKey');
	// No sign-in in that mode; the selector and the key on top, nothing of another mode
	assert.equal(signInOf(tree()), undefined);
	assert.equal(button(tree(), 'Add connection')!.disabled, false);
	assert.deepEqual([...(form.drawnElsewhere ?? [])], []);
	form.onSubmit({ apiKey: { apikey: 'the-pasted-key' } });
	await settle();
	await settle();
	assert.deepEqual(
		created.map((input) => [input.name, input.fields, input.secretFields]),
		[['Gemini work', { credentialMode: 'apiKey' }, { 'apiKey.apikey': 'the-pasted-key' }]],
	);
});

test("opened from a need, a type with modes shows the selector and the chosen mode's key on top, and that mode's other fields under More options", async () => {
	const { store } = await loadedOver(sampleWithModes('member'));
	const { tree } = pane(store, { mode: 'add', type: 'google', name: 'Robot' });
	formOf(tree()).onChange({ credentialMode: 'serviceAccount' });
	// On top: the selector and the service account's key; every other field of any mode drawn elsewhere
	assert.deepEqual([...(formOf(tree()).drawnElsewhere ?? [])].sort(), ['apiKey.apikey', 'serviceAccount.projectId']);
	// Under More options: the mode's other field by its own path, never the selector (drawn on top: there it only
	// declares the other modes' fields)
	moreOf(tree())!.onToggle(true);
	const more = findAll(tree(), (element) => element.type === NodeConfigForm)[1].props as INodeConfigFormProps;
	assert.deepEqual(
		(more.schema.properties ?? []).map((field) => field.path),
		['serviceAccount.serviceKey', 'serviceAccount.projectId', 'credentialMode']
	);
	assert.deepEqual([...(more.drawnElsewhere ?? [])].sort(), ['credentialMode', 'serviceAccount.serviceKey']);

	// The API key mode: its key on top, nothing of it left for More options
	formOf(tree()).onChange({ credentialMode: 'apiKey' });
	assert.deepEqual([...(formOf(tree()).drawnElsewhere ?? [])].sort(), ['serviceAccount.projectId', 'serviceAccount.serviceKey']);
});

test('opened from a need, a key typed in one mode before switching to another is kept, never an unknown setting under More options, and never sent', async () => {
	const created: ICreateConnectionInput[] = [];
	const { store } = await loadedOver(sampleWithModes('member'), (base) => ({
		createConnection: async (input: ICreateConnectionInput) => {
			created.push(input);
			return base.createConnection(input);
		},
	}));
	const { tree } = pane(store, { mode: 'add', type: 'google', name: 'Robot' });
	// An API key typed, then the service account chosen and its key typed: the draft keeps the API key
	formOf(tree()).onChange({ credentialMode: 'apiKey', apiKey: { apikey: 'typed-first' } });
	formOf(tree()).onChange({ credentialMode: 'serviceAccount', apiKey: { apikey: 'typed-first' }, serviceAccount: { serviceKey: 'the-service-key' } });
	moreOf(tree())!.onToggle(true);
	const more = findAll(tree(), (element) => element.type === NodeConfigForm)[1].props as INodeConfigFormProps;
	assert.deepEqual(more.config, { credentialMode: 'serviceAccount', apiKey: { apikey: 'typed-first' }, serviceAccount: { serviceKey: 'the-service-key' } });

	// The More options form, drawn: the chosen mode's other field, and no banner calling the API key unknown
	const renderForm = (NodeConfigForm as unknown as { render: (props: INodeConfigFormProps, ref: React.Ref<unknown>) => React.ReactElement }).render;
	const drawn = shallow((given: INodeConfigFormProps) => renderForm(given, { current: null }), more).render();
	assert.equal(
		find(drawn, (element) => element.type === Banner),
		undefined,
		'no "cannot be saved" banner'
	);
	const ids = new Set(findAll(drawn, (element) => typeof (element.props as AnyProps).id === 'string').map((element) => String((element.props as AnyProps).id)));
	assert.deepEqual(
		[...ids].filter((id) => /apiKey|serviceAccount|credentialMode/.test(id)),
		['rr-cfg-connection-google-serviceAccount-projectId']
	);

	// Added, it holds the chosen mode alone
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	assert.deepEqual(
		created.map((input) => [input.fields, input.secretFields]),
		[[{ credentialMode: 'serviceAccount' }, { 'serviceAccount.serviceKey': 'the-service-key' }]]
	);
});

test("an add started from a node of one credential mode offers the standard name and that mode's title, beside a sign-in holding the bare name", async () => {
	const { store } = await loadedOver(sampleWithModes('member'));
	// The person's sign-in is named Google: the API key connection is offered Google API key, never told the name is taken
	const tree = pane(store, { mode: 'add', full: true, type: 'google', credentialModes: ['apiKey'] }).tree();
	assert.equal(nameField(tree).value, 'Google API key');
	assert.deepEqual(banners(tree, 'info'), []);
	// Every mode: the bare standard name, which the sign-in holds
	assert.equal(nameField(pane(store, { mode: 'add', full: true, type: 'google' }).tree()).value, '');
});

// =============================================================================
// A SAVED CONNECTION MOVED TO ANOTHER CREDENTIAL MODE
// =============================================================================

/** OpenSearch: a user and password (basic), or no login; the password required in basic alone. */
const OPENSEARCH: IConnectionType = {
	type: 'opensearch',
	label: 'OpenSearch',
	standardName: 'OpenSearch',
	sendingFields: ['url', 'basic.username', 'caCertificate'],
	fields: [
		{ name: 'url', path: 'url', title: 'URL', type: 'string', required: true },
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Authentication',
			type: 'string',
			default: 'basic',
			enum: {
				basic: {
					title: 'Basic authentication',
					properties: [
						{ name: 'username', path: 'basic.username', title: 'Username', type: 'string', required: true },
						{ name: 'password', path: 'basic.password', title: 'Password', type: 'string', secret: true, required: true },
					],
				},
				none: { title: 'No authentication', properties: [] },
			},
		},
		{ name: 'caCertificate', path: 'caCertificate', title: 'CA certificate', type: 'string' },
	],
};

/** n8n: an API key every mode shares, and the webhook's credential in its mode. */
const N8N: IConnectionType = {
	type: 'n8n',
	label: 'n8n',
	standardName: 'n8n',
	sendingFields: ['url', 'verifyTls'],
	fields: [
		{ name: 'url', path: 'url', title: 'n8n URL', type: 'string', required: true },
		{ name: 'apikey', path: 'apikey', title: 'API Key', type: 'string', secret: true },
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Webhook authentication',
			type: 'string',
			default: 'none',
			enum: {
				none: { title: 'None', properties: [] },
				bearer: { title: 'Bearer token', properties: [{ name: 'webhookToken', path: 'bearer.webhookToken', title: 'Webhook token', type: 'string', secret: true, required: true }] },
				jwt: { title: 'JWT', properties: [{ name: 'webhookToken', path: 'jwt.webhookToken', title: 'Webhook token', type: 'string', secret: true, required: true }] },
			},
		},
		{ name: 'verifyTls', path: 'verifyTls', title: 'Verify TLS', type: 'boolean', default: true },
	],
};

/** Weaviate: a key of the same short name in each mode, required in the cloud alone. */
const WEAVIATE: IConnectionType = {
	type: 'weaviate',
	label: 'Weaviate',
	standardName: 'Weaviate',
	sendingFields: ['url', 'own.grpcPort'],
	fields: [
		{ name: 'url', path: 'url', title: 'URL', type: 'string', required: true },
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Server',
			type: 'string',
			default: 'own',
			enum: {
				own: {
					title: 'Your own Weaviate server',
					properties: [
						{ name: 'grpcPort', path: 'own.grpcPort', title: 'gRPC Port', type: 'number', default: 50051 },
						{ name: 'apikey', path: 'own.apikey', title: 'API key', type: 'string', secret: true },
					],
				},
				cloud: { title: 'Weaviate Cloud server', properties: [{ name: 'apikey', path: 'cloud.apikey', title: 'API key', type: 'string', secret: true, required: true }] },
			},
		},
	],
};

/** FalkorDB: a host and port, or a URL that is itself a secret; a password every mode shares. */
const FALKORDB: IConnectionType = {
	type: 'falkordb',
	label: 'FalkorDB',
	standardName: 'FalkorDB',
	sendingFields: ['server.host', 'server.port', 'server.username', 'server.tls'],
	fields: [
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Connect with',
			type: 'string',
			default: 'server',
			enum: {
				server: {
					title: 'Host and port',
					properties: [
						{ name: 'host', path: 'server.host', title: 'Host', type: 'string', required: true },
						{ name: 'port', path: 'server.port', title: 'Port', type: 'number', required: true },
						{ name: 'username', path: 'server.username', title: 'Username (optional)', type: 'string' },
						{ name: 'tls', path: 'server.tls', title: 'TLS', type: 'boolean', default: false },
					],
				},
				url: { title: 'URL', properties: [{ name: 'url', path: 'url.url', title: 'URL', type: 'string', secret: true, required: true }] },
			},
		},
		{ name: 'password', path: 'password', title: 'Password', type: 'string', secret: true },
	],
};

/** MCP: over Streamable HTTP with an optional token, or a local command with its variables. */
const MCP: IConnectionType = {
	type: 'mcp',
	label: 'MCP server',
	standardName: 'MCP',
	sendingFields: ['streamableHttp.url', 'stdio.commandLine'],
	fields: [
		{
			name: 'credentialMode',
			path: 'credentialMode',
			title: 'Transport',
			type: 'string',
			default: 'streamableHttp',
			enum: {
				streamableHttp: {
					title: 'Streamable HTTP',
					properties: [
						{ name: 'url', path: 'streamableHttp.url', title: 'URL', type: 'string', required: true },
						{ name: 'bearer', path: 'streamableHttp.bearer', title: 'Bearer token (optional)', type: 'string', secret: true },
					],
				},
				stdio: {
					title: 'STDIO',
					properties: [
						{ name: 'commandLine', path: 'stdio.commandLine', title: 'Command line', type: 'string', required: true, default: 'python -m rocketride_mcp' },
						{ name: 'env', path: 'stdio.env', title: 'Environment variables', type: 'string', secret: true },
					],
				},
			},
		},
	],
};

/**
 * One of the person's own active connections.
 *
 * @param id - Its id.
 * @param type - Its type.
 * @param fields - Its plain fields.
 * @param secrets - The secret fields it holds.
 * @returns The seed.
 */
const ownSeed = (id: string, type: string, fields: Record<string, unknown>, secrets: Record<string, string>): IMemoryConnectionSeed => ({ id, type, name: `${type}-${id}`, level: { kind: 'user' }, ownerName: 'Rod', fields, scopes: {}, status: 'active', secrets });

/** The person's connections, each in the mode the review moved it from, and one saved before its type had modes. */
const MODE_SEEDS: IMemoryConnectionSeed[] = [
	ownSeed('os1', 'opensearch', { url: 'https://search.example.com:9200', credentialMode: 'basic', 'basic.username': 'admin' }, { 'basic.password': 'pw-0001' }),
	ownSeed('n1', 'n8n', { url: 'https://n8n.example.com', credentialMode: 'bearer', verifyTls: true }, { apikey: 'n8n-key-0001', 'bearer.webhookToken': 'tok-0001' }),
	ownSeed('w1', 'weaviate', { url: 'https://abc.weaviate.cloud', credentialMode: 'cloud' }, { 'cloud.apikey': 'wv-cloud-0001' }),
	ownSeed('w2', 'weaviate', { url: 'http://localhost:8080', credentialMode: 'own', 'own.grpcPort': 50051 }, { 'own.apikey': 'wv-own-0001' }),
	ownSeed('f1', 'falkordb', { credentialMode: 'url' }, { 'url.url': 'redis://user:pass@db.example.com:6379' }),
	ownSeed('m1', 'mcp', { credentialMode: 'stdio', 'stdio.commandLine': 'python -m my_server' }, { 'stdio.env': 'TOKEN=abc' }),
	// Saved before n8n had modes: it states none
	ownSeed('n0', 'n8n', { url: 'https://old-n8n.example.com', verifyTls: true }, { apikey: 'n8n-key-0002' }),
];

/**
 * A saved connection opened in Edit, every update sent recorded and passed to
 * the seam, once the pane has read which secrets it holds.
 *
 * @param connectionId - The connection.
 * @returns The pane, what it sent, and the seam underneath.
 */
async function modesPane(connectionId: string) {
	const sent: IUpdateConnectionInput[] = [];
	const { store, api } = await loadedOver({ context: CALLERS.member, types: [OPENSEARCH, N8N, WEAVIATE, FALKORDB, MCP], connections: MODE_SEEDS }, (base) => ({
		updateConnection: async (id: string, changes: IUpdateConnectionInput) => {
			sent.push(changes);
			return base.updateConnection(id, changes);
		},
	}));
	const { tree } = pane(store, { mode: 'edit', connectionId });
	tree();
	await settle();
	return { tree, sent, api };
}

/**
 * Moves the open connection to another mode, with what that mode is given,
 * and saves the form's values.
 *
 * @param tree - The pane.
 * @param values - The mode and the new mode's values, over what the form holds.
 * @returns The "Removed when you save" words just before the save.
 */
async function moveAndSave(tree: () => React.ReactElement, values: Record<string, unknown>): Promise<string | undefined> {
	formOf(tree()).onChange({ ...formOf(tree()).config, ...values });
	const words = removalWords(tree());
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	return words;
}

test('OpenSearch basic to no authentication: the save removes the basic password, and says so first', async () => {
	const { tree, sent, api } = await modesPane('os1');
	const words = await moveAndSave(tree, { credentialMode: 'none' });
	assert.equal(words, 'Removed when you save: Password (Basic authentication). ');
	assert.deepEqual(sent, [{ fields: { url: 'https://search.example.com:9200', credentialMode: 'none' }, clearSecretFields: ['basic.password'] }]);
	assert.deepEqual(api.secretsOf('os1'), {});
	assert.deepEqual(banners(tree(), 'error'), []);
});

test("a move of mode offers no Undo for the old mode's key; choosing that mode again takes the removal back", async () => {
	const { tree } = await modesPane('os1');
	formOf(tree()).onChange({ ...formOf(tree()).config, credentialMode: 'none' });
	assert.equal(removalWords(tree()), 'Removed when you save: Password (Basic authentication). ');
	assert.equal(button(tree(), 'Undo'), undefined);
	formOf(tree()).onChange({ ...formOf(tree()).config, credentialMode: 'basic' });
	assert.equal(removalWords(tree()), undefined);
});

test('n8n bearer to JWT: the new token goes, the bearer token is removed, the shared API key is kept', async () => {
	const { tree, sent, api } = await modesPane('n1');
	const words = await moveAndSave(tree, { credentialMode: 'jwt', jwt: { webhookToken: 'jwt-0001' } });
	assert.equal(words, 'Removed when you save: Webhook token (Bearer token). ');
	assert.deepEqual(sent, [
		{
			fields: { url: 'https://n8n.example.com', credentialMode: 'jwt', verifyTls: true },
			secretFields: { 'jwt.webhookToken': 'jwt-0001' },
			clearSecretFields: ['bearer.webhookToken'],
			destination: { url: 'https://n8n.example.com', verifyTls: true },
		},
	]);
	assert.deepEqual(api.secretsOf('n1'), { apikey: 'n8n-key-0001', 'jwt.webhookToken': 'jwt-0001' });
});

test('n8n bearer to none: the bearer token is removed, the shared API key is kept', async () => {
	const { tree, sent, api } = await modesPane('n1');
	await moveAndSave(tree, { credentialMode: 'none' });
	assert.deepEqual(sent, [{ fields: { url: 'https://n8n.example.com', credentialMode: 'none', verifyTls: true }, clearSecretFields: ['bearer.webhookToken'] }]);
	assert.deepEqual(api.secretsOf('n1'), { apikey: 'n8n-key-0001' });
});

test('Weaviate cloud to its own server without a key: the cloud key is removed, named with its mode', async () => {
	const { tree, sent, api } = await modesPane('w1');
	const words = await moveAndSave(tree, { credentialMode: 'own' });
	assert.equal(words, 'Removed when you save: API key (Weaviate Cloud server). ');
	assert.deepEqual(sent, [{ fields: { url: 'https://abc.weaviate.cloud', credentialMode: 'own', 'own.grpcPort': 50051 }, clearSecretFields: ['cloud.apikey'] }]);
	assert.deepEqual(api.secretsOf('w1'), {});
});

test('Weaviate own server to the cloud, its key typed: the key of the same short name is given, and only the old one removed', async () => {
	const { tree, sent, api } = await modesPane('w2');
	const words = await moveAndSave(tree, { credentialMode: 'cloud', cloud: { apikey: 'wv-cloud-0002' } });
	assert.equal(words, 'Removed when you save: API key (Your own Weaviate server). ');
	assert.deepEqual(sent, [
		{
			fields: { url: 'http://localhost:8080', credentialMode: 'cloud' },
			secretFields: { 'cloud.apikey': 'wv-cloud-0002' },
			clearSecretFields: ['own.apikey'],
			destination: { url: 'http://localhost:8080' },
		},
	]);
	assert.deepEqual(api.secretsOf('w2'), { 'cloud.apikey': 'wv-cloud-0002' });
});

test("FalkorDB URL to host and port: the URL is removed and only the host mode's fields are sent", async () => {
	const { tree, sent, api } = await modesPane('f1');
	const words = await moveAndSave(tree, { credentialMode: 'server', server: { host: 'db.example.com', port: 6379 } });
	assert.equal(words, 'Removed when you save: URL (URL). ');
	assert.deepEqual(sent, [{ fields: { credentialMode: 'server', 'server.host': 'db.example.com', 'server.port': 6379, 'server.tls': false }, clearSecretFields: ['url.url'] }]);
	assert.deepEqual(api.secretsOf('f1'), {});
});

test('MCP STDIO with variables to Streamable HTTP without a token: the variables are removed and the command line is not sent', async () => {
	const { tree, sent, api } = await modesPane('m1');
	const words = await moveAndSave(tree, { credentialMode: 'streamableHttp', streamableHttp: { url: 'https://mcp.example.com/mcp' } });
	assert.equal(words, 'Removed when you save: Environment variables (STDIO). ');
	assert.deepEqual(sent, [{ fields: { credentialMode: 'streamableHttp', 'streamableHttp.url': 'https://mcp.example.com/mcp' }, clearSecretFields: ['stdio.env'] }]);
	assert.deepEqual(api.secretsOf('m1'), {});
});

test('an edit that keeps the mode removes nothing', async () => {
	const { tree, sent } = await modesPane('w2');
	formOf(tree()).onChange({ ...formOf(tree()).config, own: { grpcPort: 50051, apikey: 'wv-own-0002' } });
	assert.equal(removalWords(tree()), undefined);
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ secretFields: { 'own.apikey': 'wv-own-0002' }, destination: { url: 'http://localhost:8080', 'own.grpcPort': 50051 } }]);
});

// --- Saved before its type had credential modes ---

test('a connection saved before credential modes says so and offers Save at once, which saves it with the mode shown', async () => {
	const { tree, sent, api } = await modesPane('n0');
	// Said once above the fields, and Save offered though nothing was changed
	assert.deepEqual(banners(tree(), 'warning'), [NO_MODE_SAVED]);
	assert.equal(drawer(tree()).dirty, false);
	assert.equal(button(tree(), 'Save')?.disabled, false);
	// Saved: the mode shown goes, nothing is removed, and the pane is clean with neither the words nor Save
	formOf(tree()).onSubmit(formOf(tree()).config);
	await settle();
	await settle();
	assert.deepEqual(sent, [{ fields: { url: 'https://old-n8n.example.com', credentialMode: 'none', verifyTls: true } }]);
	assert.deepEqual(api.secretsOf('n0'), { apikey: 'n8n-key-0002' });
	assert.deepEqual(banners(tree(), 'warning'), []);
	assert.equal(button(tree(), 'Save'), undefined);
});

test('a connection that states its mode says nothing of credential modes and offers no Save until changed', async () => {
	const { tree } = await modesPane('os1');
	assert.deepEqual(banners(tree(), 'warning'), []);
	assert.equal(button(tree(), 'Save'), undefined);
});
