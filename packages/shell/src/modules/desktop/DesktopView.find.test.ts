// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for Find on the Desktop view, drawn by the shallow render:
 * the field shows only when the host asks for it with the header row; typing
 * keeps the matching tiles and hides the add tile; Enter opens the first
 * match and Esc clears; with no tile matching, "Search the Catalog" carries
 * the text (or just opens the Catalog); and team apps that are not on the
 * Desktop are listed, with Add going through the adapter. Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React, { type CSSProperties } from 'react';
import { Button } from '../../components/button/Button';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow, type IShallow } from '../../util/testShallow';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import { DesktopView } from './DesktopView';
import { FindOffDesktop } from './FindOffDesktop';
import type { DesktopApp, DesktopViewProps } from './types';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely (the test calls what the view wired). */
type AnyProps = Record<string, any>;

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

afterEach(() => {
	mock.restoreAll();
	identity._currentValue = null;
});

/** Three tiles on the Desktop. */
const APPS: DesktopApp[] = [
	{ id: 'acme.planner', moduleId: 'acme_planner', name: 'Planner' },
	{ id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes' },
	{ id: 'acme.notebook', moduleId: 'acme_notebook', name: 'Notebook' },
];

/** A held view and its latest tree. */
interface IDrawn {
	view: IShallow<DesktopViewProps>;
	tree: React.ReactElement;
}

/**
 * Runs a step with a stand-in document: the card cascade's effect looks for
 * its keyframes there.
 *
 * @param step - What to run.
 * @returns What it returned.
 */
function withDocument<T>(step: () => T): T {
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		return step();
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

/**
 * Draws the view.
 *
 * @param props - Props over the defaults (the three tiles, no quote, a Catalog to open).
 * @returns The held view and its tree.
 */
function draw(props: Partial<DesktopViewProps> = {}): IDrawn {
	return withDocument(() => {
		const view = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: APPS, showQuote: false, onAddApps: () => {}, ...props });
		return { view, tree: view.render() };
	});
}

/**
 * Draws the view again after a handler ran.
 *
 * @param d - The held view.
 * @returns Its new tree.
 */
const redraw = (d: IDrawn): React.ReactElement => (d.tree = withDocument(() => d.view.render()));

/** The search field. */
const field = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => (element.props as AnyProps)['aria-label'] === 'Search Desktop');

/**
 * Types into the field, then draws again.
 *
 * @param d - The held view.
 * @param value - The text.
 * @returns The new tree.
 */
function type(d: IDrawn, value: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onChange({ target: { value } });
	return redraw(d);
}

/**
 * Presses a key in the field, then draws again.
 *
 * @param d - The held view.
 * @param key - The key.
 * @returns The new tree.
 */
function press(d: IDrawn, key: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onKeyDown({ key, nativeEvent: {}, preventDefault() {}, currentTarget: { blur() {} } });
	return redraw(d);
}

/** The ids of the tiles drawn. */
const tileIds = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === DesktopAppCard).map((card) => (card.props as AnyProps).app.id);

/** The add tile, if drawn. */
const addTile = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === 'button' && (element.props as AnyProps).title !== undefined);

/** The "Nothing here called" line, if drawn. */
const noneLine = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === 'p' && String((element.props as AnyProps).children).startsWith('Nothing here called'));

/** The "Search the Catalog" button, if drawn. */
const searchButton = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => element.type === Button && (element.props as AnyProps).children === 'Search the Catalog');

/** The header row: the element whose children include the greeting's column. */
const headerRow = (tree: React.ReactElement): React.ReactElement | undefined => find(tree, (element) => ((element.props as AnyProps).style as CSSProperties | undefined)?.maxWidth === 1080 && ((element.props as AnyProps).style as CSSProperties).alignItems === 'flex-start');

// =============================================================================
// TESTS
// =============================================================================

test('without find, there is no field and the header row is drawn as before', () => {
	const { tree } = draw();
	assert.equal(field(tree), undefined);
	const row = headerRow(tree);
	assert.ok(row);
	assert.equal(((row.props as AnyProps).style as CSSProperties).flexWrap, undefined);
	assert.deepEqual(tileIds(tree), ['acme.planner', 'acme.notes', 'acme.notebook']);
	assert.ok(addTile(tree));
});

test('with find but no header row, there is no field', () => {
	const { tree } = draw({ find: true, showHeader: false });
	assert.equal(field(tree), undefined);
});

test('with find, the field is in the header row, which wraps on a narrow view', () => {
	const { tree } = draw({ find: true });
	const input = field(tree);
	assert.ok(input);
	assert.equal((input.props as AnyProps).type, 'search');
	assert.equal((input.props as AnyProps).placeholder, 'Search Desktop');
	const row = headerRow(tree);
	assert.ok(row && find(row, (element) => element === input));
	assert.equal(((row.props as AnyProps).style as CSSProperties).flexWrap, 'wrap');
});

test('typing keeps only the tiles whose names match, and hides the add tile', () => {
	const d = draw({ find: true });
	const tree = type(d, 'no');
	assert.deepEqual(tileIds(tree), ['acme.notes', 'acme.notebook']);
	assert.equal(addTile(tree), undefined);
	assert.equal(noneLine(tree), undefined);
});

test('Enter opens the first match; Esc clears the text', () => {
	const onLaunch = mock.fn((_id: string) => {});
	const d = draw({ find: true, onLaunch });
	type(d, 'NOTE');
	press(d, 'Enter');
	assert.deepEqual(onLaunch.mock.calls.map((call) => call.arguments[0]), ['acme.notes']);

	const tree = press(d, 'Escape');
	assert.equal((field(tree)!.props as AnyProps).value, '');
	assert.deepEqual(tileIds(tree), ['acme.planner', 'acme.notes', 'acme.notebook']);
	assert.ok(addTile(tree));
});

test('Enter with no match opens nothing', () => {
	const onLaunch = mock.fn((_id: string) => {});
	const d = draw({ find: true, onLaunch });
	type(d, 'zzz');
	press(d, 'Enter');
	assert.equal(onLaunch.mock.callCount(), 0);
});

test('with groups, a collapsed group with a match is drawn open, and groups with none are not drawn', () => {
	identity._currentValue = {
		userId: 'u1',
		desktopLayout: {
			version: 1,
			groups: [
				{ id: 'mine', name: 'My apps', collapsed: false, apps: [{ id: 'acme.planner', by: ['me'] }] },
				{ id: 'g_reading', name: 'Reading', collapsed: true, apps: [{ id: 'acme.notes', by: ['me'] }, { id: 'acme.notebook', by: ['me'] }] },
			],
		},
	};
	const d = draw({ find: true });
	const before = findAll(d.tree, (element) => element.type === DesktopGroup);
	assert.deepEqual(before.map((group) => (group.props as AnyProps).collapsed), [false, true]);

	const tree = type(d, 'book');
	const groups = findAll(tree, (element) => element.type === DesktopGroup);
	assert.deepEqual(groups.map((group) => (group.props as AnyProps).group.id), ['g_reading']);
	assert.equal((groups[0].props as AnyProps).collapsed, false);
	assert.equal((groups[0].props as AnyProps).group.collapsed, true);
	assert.deepEqual(tileIds(tree), ['acme.notebook']);
});

test('with no tile matching, Search the Catalog carries the trimmed text', () => {
	const onSearchCatalog = mock.fn((_text: string) => {});
	const onAddApps = mock.fn(() => {});
	const d = draw({ find: true, onSearchCatalog, onAddApps });
	const tree = type(d, '  zzz ');
	assert.equal((noneLine(tree)!.props as AnyProps).children, 'Nothing here called “zzz”.');
	(searchButton(tree)!.props as AnyProps).onClick();
	assert.deepEqual(onSearchCatalog.mock.calls.map((call) => call.arguments[0]), ['zzz']);
	assert.equal(onAddApps.mock.callCount(), 0);
});

test('without onSearchCatalog the button opens the Catalog; with neither, there is no button', () => {
	const onAddApps = mock.fn(() => {});
	const d = draw({ find: true, onAddApps });
	(searchButton(type(d, 'zzz'))!.props as AnyProps).onClick();
	assert.equal(onAddApps.mock.callCount(), 1);

	const bare = draw({ find: true, onAddApps: undefined });
	const tree = type(bare, 'zzz');
	assert.ok(noneLine(tree));
	assert.equal(searchButton(tree), undefined);
});

test('a team app that is not on the Desktop is listed, and Add goes through the adapter', () => {
	identity._currentValue = {
		userId: 'u1',
		organization: { name: 'Acme', permissions: [] },
		apps: [
			{ id: 'acme.reports', moduleId: 'acme_reports', name: 'Reports', rung: 'team', mode: 'free', appStatus: 'free' },
			{ id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes', rung: 'team', mode: 'free', appStatus: 'free', onDesktop: true },
		],
	};
	const addApp = mock.fn(async (_id: string) => {});
	const d = draw({ find: true, adapter: { addApp } });

	// no tile is called "report", so both the line and the list show
	const tree = type(d, 'report');
	assert.ok(noneLine(tree));
	const list = find(tree, (element) => element.type === FindOffDesktop);
	assert.ok(list);
	const props = list.props as AnyProps;
	assert.deepEqual(props.rows.map((row: AnyProps) => [row.entry.id, row.source, row.action]), [['acme.reports', 'team', 'add']]);
	assert.equal(props.workspaceName, 'Acme');
	props.onAdd('acme.reports');
	assert.deepEqual(addApp.mock.calls.map((call) => call.arguments[0]), ['acme.reports']);

	// Notes is a tile already: never listed
	const notes = find(type(d, 'notes'), (element) => element.type === FindOffDesktop);
	assert.deepEqual((notes!.props as AnyProps).rows, []);
});

test('the list itself: Add per row, and a row that needs a request is left out without a way to draw it', () => {
	const rows = [
		{ entry: { id: 'acme.reports', name: 'Reports' }, source: 'org' as const, action: 'add' as const },
		{ entry: { id: 'acme.billing', name: 'Billing' }, source: 'team' as const, action: 'request' as const },
	];
	const tree = FindOffDesktop({ rows, workspaceName: 'Acme', onAdd: () => {} });
	assert.ok(tree);
	assert.equal((tree.props as AnyProps)['aria-label'], 'Not on your Desktop');
	assert.equal(findAll(tree, (element) => element.type === 'li').length, 1);
	assert.ok(find(tree, (element) => (element.props as AnyProps).children === 'In Acme'));

	// with a request button, both rows draw
	const both = FindOffDesktop({ rows, onAdd: () => {}, renderRequest: () => React.createElement('span', null, 'ask') });
	assert.equal(findAll(both!, (element) => element.type === 'li').length, 2);
	assert.ok(find(both!, (element) => (element.props as AnyProps).children === 'From a team'));

	// nothing left to draw: nothing at all
	assert.equal(FindOffDesktop({ rows: rows.slice(1), onAdd: () => {} }), null);
});
