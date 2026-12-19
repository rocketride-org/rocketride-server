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
 * node:test suite for the Agent Connections content over the sample
 * workspace, for each of its callers (a workspace admin, a team admin, a
 * member): the attention box (exactly the uses that need the person, grouped
 * and ordered as view.ts says, nothing when nothing needs them), the group
 * headers and the view switch, a row's button and its picker (which lines can
 * be chosen and edited, what a choice sends), the add and edit panels the
 * content opens, Allow, the page's states (not connected, loading, failed
 * with Retry), the section source the shell registers,
 * and the identity the group follows. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';
import { AnchoredPopup } from '../../components/AnchoredPopup';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import { EmptyState } from '../../components/empty-state/EmptyState';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { PopupRow } from '../../components/PopupRow';
import { find, findAll, shallow } from '../../util/testShallow';

import type { IConnection, IOverview, IUse } from './api';
import { AgentConnections } from './AgentConnections';
import type { IAgentConnectionsActions } from './AgentConnections';
import { AGENT_CONNECTIONS_SOURCE_ID, AgentConnectionsPage, agentConnectionsSource, identityKey, onIdentityEvents, onSignOutEvent } from './AgentConnectionsSettings';
import type { IIdentityAccount, IIdentityEvents } from './AgentConnectionsSettings';
import { ConnectionPanel } from './ConnectionPanel';
import { createMemoryAgentConnectionsApi } from './memoryApi';
import type { MemoryAgentConnectionsApi } from './memoryApi';
import { NeedsAttention } from './NeedsAttention';
import { CALLERS, DEV, TYPES, sampleFor } from './sampleWorkspace';
import { createAgentConnectionsStore } from './store';
import { UseRow } from './UseRow';
import type { IUseRowHandlers } from './UseRow';
import type { ViewMode } from './view';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the content wired). */
type AnyProps = Record<string, any>;

/** The three callers of the sample workspace. */
const CALLER_NAMES = Object.keys(CALLERS) as Array<keyof typeof CALLERS>;

/**
 * The sample workspace's overview, for a caller.
 *
 * @param caller - Who is looking.
 * @returns The overview and the seam it came from.
 */
async function overviewFor(caller: keyof typeof CALLERS): Promise<{ overview: IOverview; api: MemoryAgentConnectionsApi }> {
	const api = createMemoryAgentConnectionsApi(sampleFor(caller));
	return { overview: await api.overview(), api };
}

/**
 * One use of an overview.
 *
 * @param overview - The overview.
 * @param nodeId - The node (unique in the sample workspace).
 * @returns The use.
 */
function findUseByNodeId(overview: IOverview, nodeId: string): IUse {
	const found = overview.uses.find((use) => use.nodeId === nodeId);
	assert.ok(found, `no use ${nodeId}`);
	return found;
}

/**
 * Markup as the words a person reads: the tiles' letters (hidden from a
 * screen reader) and tags dropped, entities decoded.
 *
 * @param markup - Static markup.
 * @returns Its text, whitespace collapsed and trimmed.
 */
function text(markup: string): string {
	return markup
		.replace(/<span[^>]*aria-hidden="true"[^>]*>[^<]*<\/span>/g, ' ')
		.replace(/<[^>]+>/g, ' ')
		.replace(/&#x27;/g, "'")
		.replace(/&quot;/g, '"')
		.replace(/&lt;/g, '<')
		.replace(/&gt;/g, '>')
		.replace(/&amp;/g, '&')
		.replace(/\s+/g, ' ')
		.trim();
}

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

/** What every handler call a row made, in order. */
interface IHandled {
	calls: string[];
	handlers: IUseRowHandlers;
}

/**
 * Row handlers that record each call.
 *
 * @returns The record and the handlers.
 */
function recordingHandlers(): IHandled {
	const calls: string[] = [];
	return {
		calls,
		handlers: {
			onPick: (use, choice) => calls.push(`pick ${use.nodeId} ${choice}`),
			onAdd: (use) => calls.push(`add ${use.nodeId}`),
			onAllow: (use) => calls.push(`allow ${use.nodeId}`),
			onEdit: (connectionId) => calls.push(`edit ${connectionId}`),
		},
	};
}

/**
 * Operations that record each call and change nothing.
 *
 * @param created - What `create` answers.
 * @returns The record and the operations.
 */
function recordingActions(created?: Partial<IConnection>): { calls: string[]; actions: IAgentConnectionsActions } {
	const calls: string[] = [];
	return {
		calls,
		actions: {
			setUse: async (agentKey, nodeId, choice) => void calls.push(`setUse ${agentKey} ${nodeId} ${choice}`),
			setDefault: async (connectionId) => void calls.push(`setDefault ${connectionId}`),
			allow: async (connectionId, scopes) => void calls.push(`allow ${connectionId} ${scopes.join(',')}`),
			create: async (input) => {
				calls.push(`create ${input.name}`);
				return { id: 'new', type: input.type, name: input.name, level: input.level, ownerName: 'Rod', origin: '', fields: {}, secretsSet: [], status: 'active', canEdit: true, ...created };
			},
			update: async () => {
				throw new Error('not here');
			},
			remove: async () => undefined,
			test: async () => ({ ok: true }),
			refresh: async () => undefined,
		},
	};
}

/**
 * The attention box's groups and rows, as it draws them.
 *
 * @param uses - Every use.
 * @param mode - How it groups.
 * @returns Each group's title and kind, and its rows as `<agent> › <node>`.
 */
function attentionOf(uses: readonly IUse[], mode: ViewMode): Array<[string, string | undefined, string[]]> {
	const box = NeedsAttention({ uses, mode, types: TYPES, handlers: recordingHandlers().handlers });
	assert.ok(box, 'no attention box');
	const groups = (box.props as AnyProps).children[1] as React.ReactElement[];
	return groups.map((group) => {
		const title = find(group, (element) => element.type === 'span' && typeof (element.props as AnyProps).children === 'string' && (element.props as AnyProps).style === undefined);
		const kind = find(group, (element) => element.type === 'span' && (element.props as AnyProps).style !== undefined && typeof (element.props as AnyProps).children === 'string');
		const rows = findAll(group, (element) => element.type === UseRow).map((row) => {
			const use = (row.props as AnyProps).use as IUse;
			return `${use.agentName} › ${use.nodeTitle}`;
		});
		return [propsOf(title, 'group title').children, kind ? (kind.props as AnyProps).children : undefined, rows];
	});
}

// =============================================================================
// THE ATTENTION BOX
// =============================================================================

test('the attention box lists exactly the uses that need the person, for every caller: Write sheet needs Allow, Embed needs Setup', async () => {
	for (const caller of CALLER_NAMES) {
		const { overview } = await overviewFor(caller);
		// By service: Google, then OpenAI, each named once with its use under it
		assert.deepEqual(
			attentionOf(overview.uses, 'service'),
			[
				['Google', undefined, ['company_research › Write sheet']],
				['OpenAI', undefined, ['trace_test › Embed']],
			],
			caller,
		);
		// By app or agent: the agents, alphabetically, each with its kind
		assert.deepEqual(
			attentionOf(overview.uses, 'app'),
			[
				['company_research', 'agent', ['company_research › Write sheet']],
				['trace_test', 'agent', ['trace_test › Embed']],
			],
			caller,
		);
	}
});

test('the attention box reads its heading, each row’s reason and its verb', async () => {
	const { overview } = await overviewFor('member');
	const box = text(renderToStaticMarkup(<NeedsAttention uses={overview.uses} types={TYPES} handlers={recordingHandlers().handlers} />));
	assert.equal(box, 'Needs your attention Google company_research › Write sheet agent Sheets: edit Not allowed yet Allow rod-gmail OpenAI trace_test › Embed agent No connection yet Setup');
	// By app or agent, a row names its service
	const byApp = text(renderToStaticMarkup(<NeedsAttention uses={overview.uses} mode="app" types={TYPES} handlers={recordingHandlers().handlers} />));
	assert.equal(byApp, 'Needs your attention company_research agent Google › Write sheet Sheets: edit Not allowed yet Allow rod-gmail trace_test agent OpenAI › Embed No connection yet Setup');
});

test('the attention box draws nothing when nothing needs the person', async () => {
	const { overview, api } = await overviewFor('member');
	await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-0001' } });
	await api.allowAccess('c4', ['sheets.edit']);
	const fixed = (await api.overview()).uses;
	assert.equal(NeedsAttention({ uses: fixed, types: TYPES, handlers: recordingHandlers().handlers }), null);
	assert.equal(renderToStaticMarkup(<NeedsAttention uses={fixed} types={TYPES} handlers={recordingHandlers().handlers} />), '');
	assert.equal(NeedsAttention({ uses: [], types: TYPES, handlers: recordingHandlers().handlers }), null);
	// The content draws no heading and no line under it then
	const content = text(renderToStaticMarkup(<AgentConnections overview={{ ...overview, uses: fixed }} types={TYPES} actions={recordingActions().actions} />));
	assert.doesNotMatch(content, /Needs your attention/);
});

// =============================================================================
// THE GROUPS AND THE VIEW SWITCH
// =============================================================================

/**
 * The group headers of the content as drawn now: each one's words.
 *
 * @param tree - The content's tree.
 * @returns The words of each header.
 */
function headersOf(tree: React.ReactElement): string[] {
	return findAll(tree, (element) => element.type === 'div' && (element.props as AnyProps).role === 'button').map((header) => text(renderToStaticMarkup(header)));
}

test('the content groups by service: a header per service, with who uses it, all closed', async () => {
	for (const caller of CALLER_NAMES) {
		const { overview } = await overviewFor(caller);
		const tree = shallow(AgentConnections, { overview, types: TYPES, actions: recordingActions().actions }).render();
		assert.deepEqual(
			headersOf(tree),
			['Anthropic Anthropic, company_research, Mail Digest, Stock Research and trace_test', 'Google company_research, Mail Digest and Stock Research', 'OpenAI trace_test', 'Qdrant Stock Research', 'Tavily company_research'],
			caller,
		);
		// Closed: no rows but the attention box's
		assert.equal(findAll(tree, (element) => element.type === UseRow).length, 0);
		assert.ok(findAll(tree, (element) => element.type === 'div' && (element.props as AnyProps).role === 'button').every((header) => (header.props as AnyProps)['aria-expanded'] === false));
	}
});

test('switching the view regroups by app or agent, the attention box and the subtitle with it', async () => {
	const { overview } = await overviewFor('teamAdmin');
	const content = shallow(AgentConnections, { overview, types: TYPES, actions: recordingActions().actions });
	let tree = content.render();
	const header = propsOf(find(tree, (element) => element.type === ContentHeader), 'header');
	assert.equal(header.title, 'Agent Connections');
	assert.equal(header.subtitle, 'The services your apps and agents sign in to, and the connection each one uses.');
	const toggle = header.actions as React.ReactElement;
	assert.deepEqual((toggle.props as AnyProps).options, [
		{ id: 'service', label: 'By service' },
		{ id: 'app', label: 'By app or agent' },
	]);
	assert.equal((toggle.props as AnyProps).value, 'service');
	assert.equal(propsOf(find(tree, (element) => element.type === NeedsAttention), 'attention box').mode, 'service');

	// By app or agent
	(toggle.props as AnyProps).onChange('app');
	tree = content.render();
	assert.deepEqual(headersOf(tree), ['Anthropic agent Anthropic', 'company_research agent Anthropic, Google and Tavily', 'Mail Digest app Anthropic and Google', 'Stock Research app Anthropic, Google and Qdrant', 'trace_test agent Anthropic and OpenAI']);
	assert.equal(propsOf(find(tree, (element) => element.type === NeedsAttention), 'attention box').mode, 'app');
	assert.equal(propsOf(find(tree, (element) => element.type === ContentHeader), 'header').subtitle, 'Your apps and agents, and the connection each uses for every service it signs in to.');
});

test('a group opens to its uses, in order, by a click or Enter, and closes again', async () => {
	const { overview } = await overviewFor('member');
	const content = shallow(AgentConnections, { overview, types: TYPES, actions: recordingActions().actions });
	const headers = (): AnyProps[] => findAll(content.render(), (element) => element.type === 'div' && (element.props as AnyProps).role === 'button').map((element) => element.props as AnyProps);
	const rows = (): string[] => findAll(content.render(), (element) => element.type === UseRow).map((row) => `${((row.props as AnyProps).use as IUse).agentName} › ${((row.props as AnyProps).use as IUse).nodeTitle}`);

	// Google opened by a click
	headers()[1].onClick();
	assert.equal(headers()[1]['aria-expanded'], true);
	assert.deepEqual(rows(), ['company_research › Write sheet', 'Mail Digest › Read inbox', 'Stock Research › Email report']);
	// Anthropic opened by Enter; another key does nothing
	let prevented = 0;
	headers()[0].onKeyDown({ key: 'Tab', preventDefault: () => prevented++ });
	assert.equal(headers()[0]['aria-expanded'], false);
	headers()[0].onKeyDown({ key: 'Enter', preventDefault: () => prevented++ });
	assert.equal(prevented, 1);
	assert.deepEqual(rows().slice(0, 5), ['Anthropic › Anthropic', 'company_research › Researcher', 'Mail Digest › Summarize', 'Stock Research › Analyst', 'trace_test › Summarize']);
	// Closed again by Space
	headers()[1].onKeyDown({ key: ' ', preventDefault: () => prevented++ });
	assert.equal(rows().length, 5);
});

test('with no uses the content is an empty state', () => {
	const tree = shallow(AgentConnections, { overview: { ctx: CALLERS.member, connections: [], uses: [] }, types: TYPES, actions: recordingActions().actions }).render();
	assert.equal(propsOf(find(tree, (element) => element.type === EmptyState), 'empty state').title, 'Nothing to connect yet');
	assert.equal(find(tree, (element) => element.type === NeedsAttention), undefined);
});

// =============================================================================
// A ROW AND ITS PICKER
// =============================================================================

/**
 * A row's words, as a person reads them.
 *
 * @param use - The use.
 * @param mode - How the page groups.
 * @returns The words.
 */
const rowWords = (use: IUse, mode: ViewMode = 'service'): string => text(renderToStaticMarkup(<UseRow use={use} mode={mode} types={TYPES} handlers={recordingHandlers().handlers} />));

test('a row’s button names the connection in use: the person’s own by its name, a team’s or the workspace’s by whose it is', async () => {
	const { overview } = await overviewFor('member');
	// Stock Research › Analyst: their own MyClaude
	assert.equal(rowWords(findUseByNodeId(overview, 'n2')), 'Stock Research › Analyst app MyClaude');
	// company_research › Researcher: their own too (nothing chooses a team's for them)
	assert.equal(rowWords(findUseByNodeId(overview, 'n4')), 'company_research › Researcher agent MyClaude');
	// Stock Research › Filings: the team's Qdrant; Web search: the workspace's Tavily
	assert.equal(rowWords(findUseByNodeId(overview, 'n3')), 'Stock Research › Filings app Team Development');
	assert.equal(rowWords(findUseByNodeId(overview, 'n5')), 'company_research › Web search agent Workspace acme');
	// A row with a scope names it in its service's words
	assert.equal(rowWords(findUseByNodeId(overview, 'n8')), 'Stock Research › Email report app Gmail: send rod-gmail');
	// By app or agent, a row names its service
	assert.equal(rowWords(findUseByNodeId(overview, 'n2'), 'app'), 'Anthropic › Analyst MyClaude');
});

/**
 * One picker line as drawn: whose, its name, its note, and whether it can be chosen or edited.
 *
 * @param line - The line's element.
 * @returns Its parts.
 */
function lineOf(line: React.ReactElement): { words: string; selectable: boolean; editable: boolean; checked: boolean } {
	const selectable = find(line, (element) => element.type === PopupRow) !== undefined;
	const disabled = find(line, (element) => (element.props as AnyProps)['aria-disabled'] === 'true') !== undefined;
	assert.notEqual(selectable, disabled, 'a line is either chosen or shown');
	const edit = find(line, (element) => element.type === Button && (element.props as AnyProps).children === 'Edit');
	const cells = findAll(line, (element) => element.type === 'span').map((span) => (span.props as AnyProps).children);
	const checked = cells[0] !== false && cells[0] !== undefined;
	return { words: cells.slice(1).filter((cell) => typeof cell === 'string' && cell.length > 0).join(' | '), selectable, editable: edit !== undefined, checked };
}

/**
 * A row's picker, opened by its button.
 *
 * @param use - The use.
 * @param handled - The row's handlers.
 * @returns The row and its open picker's lines.
 */
function openPicker(use: IUse, handled: IHandled = recordingHandlers()) {
	const row = shallow(UseRow, { use, mode: 'service', types: TYPES, handlers: handled.handlers });
	const verb = find(row.render(), (element) => element.type === Button);
	propsOf(verb, 'the row’s button').onClick();
	const popup = propsOf(find(row.render(), (element) => element.type === AnchoredPopup), 'picker');
	assert.equal(popup.open, true);
	const tree = row.render();
	const lines = findAll(find(tree, (element) => element.type === AnchoredPopup), (element) => element.type === 'div' && element.key !== null);
	return { row, lines, tree };
}

test('the picker lists the workspace’s, the team’s, then the person’s own; only their own can be chosen; which can be edited follows the caller', async () => {
	const expected = {
		workspaceAdmin: [true, true, true],
		teamAdmin: [false, true, true],
		member: [false, false, true],
	};
	for (const caller of CALLER_NAMES) {
		const { overview } = await overviewFor(caller);
		const { lines, tree } = openPicker(findUseByNodeId(overview, 'n2'));
		assert.deepEqual(
			lines.map(lineOf).map((line) => [line.words, line.selectable, line.checked]),
			[
				['Workspace acme | acme-claude | your connection is used', false, false],
				['Team Development | dev-claude | your connection is used', false, false],
				['Mine | MyClaude | my default', true, true],
			],
			caller,
		);
		assert.deepEqual(
			lines.map(lineOf).map((line) => line.editable),
			expected[caller],
			caller,
		);
		// "Add a connection…" ends the list
		const rows = findAll(find(tree, (element) => element.type === AnchoredPopup), (element) => element.type === PopupRow);
		assert.equal(text(renderToStaticMarkup(<>{(rows[rows.length - 1].props as AnyProps).children}</>)), 'Add a connection…');
	}
});

test('with nothing of the person’s own the team’s line is the one in use, unnoted, and the workspace’s says the team’s is used; neither can be chosen', async () => {
	const api = createMemoryAgentConnectionsApi({ ...sampleFor('member'), connections: (sampleFor('member').connections ?? []).filter((row) => row.id !== 'c1') });
	const { lines } = openPicker(findUseByNodeId(await api.overview(), 'n2'));
	assert.deepEqual(
		lines.map(lineOf).map((line) => [line.words, line.selectable, line.checked]),
		[
			['Workspace acme | acme-claude | team connection is used', false, false],
			['Team Development | dev-claude', false, true],
		],
	);
	assert.ok(lines.every((line) => find(line, (element) => element.type === PopupRow) === undefined));
});

test('a picker line chosen sends the connection of the person’s own by its id; Edit and Add go to the page', async () => {
	const { overview: before, api } = await overviewFor('workspaceAdmin');
	const work = await api.createConnection({ type: 'anthropic', level: { kind: 'user' }, name: 'work-claude', fields: {}, secretFields: { apikey: 'work-key-1234' } });
	const analyst = findUseByNodeId(await api.overview(), 'n2');
	assert.equal(findUseByNodeId(before, 'n2').options.length, 3);
	const handled = recordingHandlers();
	const pick = (index: number): void => {
		const { lines } = openPicker(analyst, handled);
		propsOf(find(lines[index], (element) => element.type === PopupRow), 'line').onClick();
	};
	pick(3);
	pick(2);
	// The workspace's and the team's lines are drawn but have nothing to click
	const { lines, tree } = openPicker(analyst, handled);
	assert.equal(find(lines[0], (element) => element.type === PopupRow), undefined);
	assert.equal(find(lines[1], (element) => element.type === PopupRow), undefined);
	// Edit on the team's line, and Add at the end
	propsOf(find(lines[1], (element) => element.type === Button), 'Edit').onClick();
	const rows = findAll(find(tree, (element) => element.type === AnchoredPopup), (element) => element.type === PopupRow);
	(rows[rows.length - 1].props as AnyProps).onClick();
	assert.deepEqual(handled.calls, [`pick n2 ${work.id}`, 'pick n2 c1', 'edit c2', 'add n2']);
});

test('Setup goes straight to the add form with nothing to choose, else opens the picker; Allow asks the page', async () => {
	const { overview } = await overviewFor('member');
	const handled = recordingHandlers();
	// Embed: nothing anywhere, so Setup adds
	const embed = shallow(UseRow, { use: findUseByNodeId(overview, 'n7'), mode: 'service', types: TYPES, handlers: handled.handlers });
	const setup = propsOf(find(embed.render(), (element) => element.type === Button), 'Setup');
	assert.equal(setup.children, 'Setup');
	assert.equal(setup.ariaExpanded, undefined);
	setup.onClick();
	assert.equal(propsOf(find(embed.render(), (element) => element.type === AnchoredPopup), 'picker').open, false);

	// A use that resolves to nothing but has a line to choose: Setup opens the picker
	const choosable: IUse = { ...findUseByNodeId(overview, 'n7'), options: [{ connectionId: 'k1', name: 'spare', level: { kind: 'user' }, ownerName: 'Rod', selectable: true, isDefault: false, canEdit: true }] };
	const { lines } = openPicker(choosable, handled);
	assert.deepEqual(
		lines.map(lineOf).map((line) => line.words),
		['Mine | spare'],
	);

	// Write sheet: Allow
	const sheet = shallow(UseRow, { use: findUseByNodeId(overview, 'n11'), mode: 'service', types: TYPES, handlers: handled.handlers });
	propsOf(find(sheet.render(), (element) => element.type === Button), 'Allow').onClick();
	assert.deepEqual(handled.calls, ['add n7', 'allow n11']);

	// While the page runs an operation, nothing can be chosen
	const busy = shallow(UseRow, { use: findUseByNodeId(overview, 'n2'), mode: 'service', types: TYPES, busy: true, handlers: handled.handlers });
	assert.equal(propsOf(find(busy.render(), (element) => element.type === Button), 'button').disabled, true);
});

/**
 * Whether an element is a row's Allow button.
 *
 * @param element - The element.
 * @returns True for Allow.
 */
const isAllow = (element: React.ReactElement): boolean => element.type === Button && (element.props as AnyProps).children === 'Allow';

/**
 * Whether an element is a row's button naming the connection in use (the one that opens the picker).
 *
 * @param element - The element.
 * @returns True for that button.
 */
const isPickerButton = (element: React.ReactElement): boolean => element.type === Button && typeof (element.props as AnyProps).ariaExpanded === 'boolean';

test('a use whose connection has not allowed what it needs keeps its picker; Allow shows only to whoever may change that connection', async () => {
	const { overview } = await overviewFor('member');
	const handled = recordingHandlers();

	// Write sheet resolves to the person's own rod-gmail: Allow, and the picker beside it
	const sheet = findUseByNodeId(overview, 'n11');
	assert.equal(rowWords(sheet), 'company_research › Write sheet agent Sheets: edit Not allowed yet Allow rod-gmail');
	const own = shallow(UseRow, { use: sheet, mode: 'service', types: TYPES, handlers: handled.handlers });
	propsOf(find(own.render(), isAllow), 'Allow').onClick();
	propsOf(find(own.render(), isPickerButton), 'picker button').onClick();
	assert.equal(propsOf(find(own.render(), (element) => element.type === AnchoredPopup), 'picker').open, true);
	assert.deepEqual(handled.calls, ['allow n11']);

	// Filings resolves to the team's Qdrant, which a member may not change: no Allow, why, and the picker still opens to add their own
	const filings: IUse = { ...findUseByNodeId(overview, 'n3'), scopes: ['filings'], missing: ['filings'] };
	assert.equal(rowWords(filings), 'Stock Research › Filings app filings Ask its owner to allow it Team Development');
	const theirs = shallow(UseRow, { use: filings, mode: 'service', types: TYPES, handlers: handled.handlers });
	assert.equal(find(theirs.render(), isAllow), undefined);
	propsOf(find(theirs.render(), isPickerButton), 'picker button').onClick();
	const popup = find(theirs.render(), (element) => element.type === AnchoredPopup);
	assert.equal(propsOf(popup, 'picker').open, true);
	const rows = findAll(popup, (element) => element.type === PopupRow);
	(rows[rows.length - 1].props as AnyProps).onClick();
	assert.deepEqual(handled.calls, ['allow n11', 'add n3']);
});

test('a picker open when the page starts an operation closes, and stays closed after it', async () => {
	const { overview } = await overviewFor('member');
	const { row } = openPicker(findUseByNodeId(overview, 'n2'));
	assert.equal(propsOf(find(row.render(), (element) => element.type === AnchoredPopup), 'picker').open, true);
	assert.equal(propsOf(find(row.render({ busy: true }), (element) => element.type === AnchoredPopup), 'picker').open, false);
	assert.equal(propsOf(find(row.render({ busy: false }), (element) => element.type === AnchoredPopup), 'picker').open, false);
});

// =============================================================================
// WHAT THE CONTENT OPENS
// =============================================================================

/**
 * The content over a caller's overview, with its operations recorded.
 *
 * @param caller - Who is looking.
 * @param created - What an add answers.
 * @returns The content, its overview and what it called.
 */
async function contentFor(caller: keyof typeof CALLERS, created?: Partial<IConnection>) {
	const { overview } = await overviewFor(caller);
	const recorded = recordingActions(created);
	const content = shallow(AgentConnections, { overview, types: TYPES, actions: recorded.actions });
	const handlers = (): IUseRowHandlers => propsOf(find(content.render(), (element) => element.type === NeedsAttention), 'attention box').handlers;
	return { content, overview, calls: recorded.calls, handlers };
}

test('a choice in a row is saved at once through the page’s setUse', async () => {
	const { overview, calls, handlers } = await contentFor('member');
	handlers().onPick(findUseByNodeId(overview, 'n2'), 'c1');
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(calls, ['setUse app:acme.stockresearch/main n2 c1']);
});

test('Add opens the service’s form for the use: the levels the caller may add for, the note and a suggested name', async () => {
	const levels = { workspaceAdmin: ['user', 'team', 'org'], teamAdmin: ['user', 'team'], member: ['user'] };
	for (const caller of CALLER_NAMES) {
		const { content, overview, handlers } = await contentFor(caller);
		handlers().onAdd(findUseByNodeId(overview, 'n7'));
		const panel = propsOf(find(content.render(), (element) => element.type === ConnectionPanel), 'add panel');
		assert.equal(panel.type.type, 'openai');
		assert.deepEqual(panel.level, { kind: 'user' });
		assert.deepEqual(
			panel.levels.map((level: AnyProps) => level.kind),
			levels[caller],
			caller,
		);
		assert.equal(panel.connection, undefined);
		assert.equal(panel.note({ kind: 'user' }), 'For trace_test › Embed. It becomes your default for OpenAI: everything of yours uses it unless you choose otherwise.');
		assert.equal(panel.suggestName({ kind: 'user' }), 'my-openai');
		assert.equal(panel.suggestName({ kind: 'team', teamId: DEV.id }), 'team-openai');
	}
});

test('a connection of the person’s own added beside their default is chosen for the use it was added from; a default is not', async () => {
	// Not their default (they had one): chosen for the use, and the panel closes
	const second = await contentFor('member', { isDefault: false });
	second.handlers().onAdd(findUseByNodeId(second.overview, 'n2'));
	propsOf(find(second.content.render(), (element) => element.type === ConnectionPanel), 'add panel').onCreated({ id: 'new', level: { kind: 'user' }, isDefault: false });
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(second.calls, ['setUse app:acme.stockresearch/main n2 new']);
	assert.equal(find(second.content.render(), (element) => element.type === ConnectionPanel), undefined);

	// A server that does not say whether it is the default: taken as not the default, so chosen for the use
	const unsaid = await contentFor('member');
	unsaid.handlers().onAdd(findUseByNodeId(unsaid.overview, 'n2'));
	propsOf(find(unsaid.content.render(), (element) => element.type === ConnectionPanel), 'add panel').onCreated({ id: 'new3', level: { kind: 'user' } });
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(unsaid.calls, ['setUse app:acme.stockresearch/main n2 new3']);

	// Their first (the default), and a team's: the ladder decides, nothing is chosen
	const first = await contentFor('workspaceAdmin');
	first.handlers().onAdd(findUseByNodeId(first.overview, 'n7'));
	propsOf(find(first.content.render(), (element) => element.type === ConnectionPanel), 'add panel').onCreated({ id: 'new', level: { kind: 'user' }, isDefault: true });
	first.handlers().onAdd(findUseByNodeId(first.overview, 'n2'));
	propsOf(find(first.content.render(), (element) => element.type === ConnectionPanel), 'add panel').onCreated({ id: 'new2', level: { kind: 'team', teamId: DEV.id }, isDefault: false });
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(first.calls, []);
});

test('Edit opens the connection’s record with the uses that resolve to it, and its Make it the default', async () => {
	const { content, calls, handlers } = await contentFor('workspaceAdmin');
	handlers().onEdit('c4');
	const panel = find(content.render(), (element) => element.type === ConnectionPanel);
	assert.equal(panel?.key, 'edit-c4');
	const props = propsOf(panel, 'edit panel');
	assert.equal(props.connection.name, 'rod-gmail');
	assert.deepEqual(props.level, { kind: 'user' });
	assert.equal(props.type.type, 'google');
	assert.deepEqual(props.usedByNames, ['Stock Research › Email report', 'Mail Digest › Read inbox', 'company_research › Write sheet']);
	await props.onSetDefault();
	assert.deepEqual(calls, ['setDefault c4']);
	// Deleted: the panel closes
	props.onDeleted();
	assert.equal(find(content.render(), (element) => element.type === ConnectionPanel), undefined);
	// A connection the overview does not list opens nothing
	handlers().onEdit('no-such');
	assert.equal(find(content.render(), (element) => element.type === ConnectionPanel), undefined);
});

test('Allow asks first, naming what it allows, then allows the use’s missing scopes on the connection in use', async () => {
	const { content, overview, calls, handlers } = await contentFor('member');
	handlers().onAllow(findUseByNodeId(overview, 'n11'));
	const confirm = propsOf(find(content.render(), (element) => element.type === ConfirmDialog), 'Allow confirmation');
	assert.equal(confirm.title, 'Allow Sheets: edit?');
	assert.equal(confirm.message, 'rod-gmail will be allowed Sheets: edit for company_research › Write sheet. What it already allows stays as it is.');
	assert.equal(confirm.confirmLabel, 'Allow');
	confirm.onConfirm();
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(calls, ['allow c4 sheets.edit']);
	assert.equal(find(content.render(), (element) => element.type === ConfirmDialog), undefined);

	// Cancelled: nothing allowed
	handlers().onAllow(findUseByNodeId(overview, 'n11'));
	propsOf(find(content.render(), (element) => element.type === ConfirmDialog), 'Allow confirmation').onCancel();
	assert.deepEqual(calls, ['allow c4 sheets.edit']);
});

test('Allow on a per-call use whose connection lists no target opens the connection’s record to name one; the mark is never allowed', async () => {
	const { content, overview, calls, handlers } = await contentFor('member');
	// Write sheet's own rod-gmail, as the server answers a per-call node whose connection lists no target
	handlers().onAllow({ ...findUseByNodeId(overview, 'n11'), missing: ['/per-call'] });
	assert.equal(find(content.render(), (element) => element.type === ConfirmDialog), undefined);
	assert.equal(find(content.render(), (element) => element.type === ConnectionPanel)?.key, 'edit-c4');
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(calls, []);

	// The mark beside a concrete scope: the record too, where both are set
	propsOf(find(content.render(), (element) => element.type === ConnectionPanel), 'edit panel').onClose();
	handlers().onAllow({ ...findUseByNodeId(overview, 'n11'), missing: ['sheets.edit', '/per-call'] });
	assert.equal(find(content.render(), (element) => element.type === ConfirmDialog), undefined);
	assert.equal(find(content.render(), (element) => element.type === ConnectionPanel)?.key, 'edit-c4');

	// A connection the caller may not change: nothing opens and nothing is allowed
	propsOf(find(content.render(), (element) => element.type === ConnectionPanel), 'edit panel').onClose();
	handlers().onAllow({ ...findUseByNodeId(overview, 'n3'), missing: ['/per-call'] });
	assert.equal(find(content.render(), (element) => element.type === ConfirmDialog), undefined);
	assert.equal(find(content.render(), (element) => element.type === ConnectionPanel), undefined);
	await new Promise((resolve) => setImmediate(resolve));
	assert.deepEqual(calls, []);
});

test('a refused operation says why above the content', async () => {
	const { overview } = await overviewFor('member');
	const { actions } = recordingActions();
	const content = shallow(AgentConnections, { overview, types: TYPES, actions: { ...actions, setUse: async () => Promise.reject(new Error('acme-claude cannot be chosen for this node')) } });
	propsOf(find(content.render(), (element) => element.type === NeedsAttention), 'attention box').handlers.onPick(findUseByNodeId(overview, 'n2'), 'c3');
	await new Promise((resolve) => setImmediate(resolve));
	const banner = propsOf(find(content.render(), (element) => element.type === Banner), 'error banner');
	assert.equal(banner.variant, 'error');
	assert.equal(banner.children, 'acme-claude cannot be chosen for this node');
});

// =============================================================================
// THE PAGE
// =============================================================================

test('the page: the content once loaded; not connected, loading, and a failed load with Retry', async () => {
	// Loaded: the content, under no notice of any kind
	const store = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin')) });
	await store.reload();
	const loaded = text(renderToStaticMarkup(<AgentConnectionsPage store={store} />));
	assert.ok(loaded.startsWith('Agent Connections By service By app or agent The services your apps and agents sign in to'), loaded.slice(0, 80));
	assert.match(loaded, /Needs your attention/);
	assert.equal(find(shallow(AgentConnections, { overview: store.getState().data!.overview, types: TYPES, actions: store.actions }).render(), (element) => element.type === Banner), undefined);

	// No server
	const offline = createAgentConnectionsStore({ getApi: () => null });
	await offline.reload();
	assert.equal(text(renderToStaticMarkup(<AgentConnectionsPage store={offline} />)), 'Not connected Connect to a RocketRide server to choose the connections your apps and agents use.');

	// Before the first load
	const loading = createAgentConnectionsStore({ getApi: () => createMemoryAgentConnectionsApi() });
	assert.equal(text(renderToStaticMarkup(<AgentConnectionsPage store={loading} />)), 'Loading…');

	// The first load failed: why, with Retry, which loads again
	let fail = true;
	const seeded = createMemoryAgentConnectionsApi(sampleFor('member'));
	const flaky = createAgentConnectionsStore({ getApi: () => ({ ...seeded, overview: async () => (fail ? Promise.reject(new Error('Session expired')) : seeded.overview()) }) });
	await flaky.reload();
	assert.equal(text(renderToStaticMarkup(<AgentConnectionsPage store={flaky} />)), 'Could not load the connections: Session expired Retry');
	fail = false;
	const page = shallow(AgentConnectionsPage, { store: flaky }).render();
	const body = find(page, (element) => (element.props as AnyProps).store === flaky && element.type !== AgentConnectionsPage);
	assert.ok(body);
	const retry = find(shallow(body.type as (props: AnyProps) => React.ReactElement, body.props as AnyProps).render(), (element) => element.type === Button && (element.props as AnyProps).children === 'Retry');
	propsOf(retry, 'Retry').onClick();
	await new Promise((resolve) => setImmediate(resolve));
	assert.equal(flaky.getState().phase, 'ready');
});

test('a reload that fails while data is shown keeps the content, with why and Retry above it', async () => {
	let fail = false;
	const seeded = createMemoryAgentConnectionsApi(sampleFor('member'));
	const store = createAgentConnectionsStore({ getApi: () => ({ ...seeded, overview: async () => (fail ? Promise.reject(new Error('Session expired')) : seeded.overview()) }) });
	await store.reload();
	fail = true;
	await store.reload();
	const page = text(renderToStaticMarkup(<AgentConnectionsPage store={store} />));
	assert.ok(page.startsWith('Could not refresh the connections: Session expired Retry Agent Connections By service'), page.slice(0, 80));
	assert.match(page, /Needs your attention/);
});

// =============================================================================
// THE SECTION SOURCE AND THE IDENTITY
// =============================================================================

test('the source gives one section at order 25, with no icon, its count in the error tone, stable between changes', async () => {
	const api = createMemoryAgentConnectionsApi(sampleFor('workspaceAdmin'));
	const store = createAgentConnectionsStore({ getApi: () => api });
	await store.reload();
	const source = agentConnectionsSource(store);
	assert.equal(source.id, AGENT_CONNECTIONS_SOURCE_ID);
	assert.equal(AGENT_CONNECTIONS_SOURCE_ID, 'agent-connections');
	const sections = source.getSections();
	assert.equal(source.getSections(), sections);
	assert.deepEqual(
		sections.map((section) => [section.id, section.title, section.group, section.order, section.count, section.severity]),
		[[CONNECTIONS_LANDING_SECTION, 'Agent Connections', undefined, 25, 2, 'error']],
	);
	// No icon: the entry is its title alone
	assert.equal(sections[0].icon, undefined);
	assert.match(text(renderToStaticMarkup(<>{sections[0].render()}</>)), /^Agent Connections .*Needs your attention/);

	// Nothing needing the person: no count and no tone
	await api.createConnection({ type: 'openai', level: { kind: 'user' }, name: 'my-openai', fields: {}, secretFields: { apikey: 'sk-0001' } });
	await api.allowAccess('c4', ['sheets.edit']);
	await store.reload();
	assert.notEqual(source.getSections(), sections);
	assert.deepEqual(
		source.getSections().map((section) => [section.count, section.severity]),
		[[undefined, undefined]],
	);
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

	// A connect with no account update still reloads; so does an account update; a logout does not
	emit('shell:connected');
	emit('shell:accountUpdate');
	emit('shell:logout');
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
