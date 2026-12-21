// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for Find wired into DesktopView, drawn by the shallow
 * render. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React from 'react';
import { Button } from '../../components/button/Button';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow, type IShallow } from '../../util/testShallow';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import { DesktopView } from './DesktopView';
import { FindOffDesktop } from './FindOffDesktop';
import type { DesktopApp, DesktopViewProps } from './types';

type AnyProps = Record<string, any>;

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

afterEach(() => {
	mock.restoreAll();
	identity._currentValue = null;
});

const APPS: DesktopApp[] = [
	{ id: 'acme.planner', moduleId: 'acme_planner', name: 'Planner' },
	{ id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes' },
	{ id: 'acme.notebook', moduleId: 'acme_notebook', name: 'Notebook' },
];

interface IDrawn {
	view: IShallow<DesktopViewProps>;
	tree: React.ReactElement;
}

/** Runs a step with a stand-in document: the card cascade's effect looks for its keyframes there. */
function withDocument<T>(step: () => T): T {
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		return step();
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

function draw(props: Partial<DesktopViewProps> = {}): IDrawn {
	return withDocument(() => {
		const view = shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: APPS, showQuote: false, onAddApps: () => {}, ...props });
		return { view, tree: view.render() };
	});
}

const redraw = (d: IDrawn): React.ReactElement => (d.tree = withDocument(() => d.view.render()));
const field = (tree: React.ReactElement) => find(tree, (element) => (element.props as AnyProps)['aria-label'] === 'Search Desktop');

function type(d: IDrawn, value: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onChange({ target: { value } });
	return redraw(d);
}

function press(d: IDrawn, key: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onKeyDown({ key, nativeEvent: {}, preventDefault() {}, currentTarget: { blur() {} } });
	return redraw(d);
}

const tileIds = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === DesktopAppCard).map((card) => (card.props as AnyProps).app.id);
const addTile = (tree: React.ReactElement) => find(tree, (element) => element.type === 'button' && (element.props as AnyProps).title !== undefined);
const searchButton = (tree: React.ReactElement) => find(tree, (element) => element.type === Button && (element.props as AnyProps).children === 'Search the Catalog');

test('the field shows only with find on and the header row drawn', () => {
	const off = draw().tree;
	assert.equal(field(off), undefined);
	assert.deepEqual(tileIds(off), ['acme.planner', 'acme.notes', 'acme.notebook']);
	assert.equal(field(draw({ find: true, showHeader: false }).tree), undefined);
	assert.ok(field(draw({ find: true }).tree));
});

test('typing keeps the matching tiles and hides the add tile; Enter opens the first; Esc clears', () => {
	const onLaunch = mock.fn((_id: string) => {});
	const d = draw({ find: true, onLaunch });
	let tree = type(d, 'NO');
	assert.deepEqual(tileIds(tree), ['acme.notes', 'acme.notebook']);
	assert.equal(addTile(tree), undefined);
	press(d, 'Enter');
	assert.deepEqual(onLaunch.mock.calls.map((call) => call.arguments[0]), ['acme.notes']);

	tree = press(d, 'Escape');
	assert.equal((field(tree)!.props as AnyProps).value, '');
	assert.equal(tileIds(tree).length, 3);
	assert.ok(addTile(tree));
});

test('with groups, a collapsed group with a match is drawn open without changing it, and groups with none are not drawn', () => {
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
	const tree = type(draw({ find: true }), 'book');
	const groups = findAll(tree, (element) => element.type === DesktopGroup).map((group) => group.props as AnyProps);
	assert.deepEqual(groups.map((group) => [group.group.id, group.collapsed, group.group.collapsed]), [['g_reading', false, true]]);
	assert.deepEqual(tileIds(tree), ['acme.notebook']);
});

test('with no tile matching, Search the Catalog carries the trimmed text, else opens the Catalog, else is not drawn', () => {
	const onSearchCatalog = mock.fn((_text: string) => {});
	const onAddApps = mock.fn(() => {});
	(searchButton(type(draw({ find: true, onSearchCatalog, onAddApps }), '  zzz '))!.props as AnyProps).onClick();
	assert.deepEqual(onSearchCatalog.mock.calls.map((call) => call.arguments[0]), ['zzz']);
	assert.equal(onAddApps.mock.callCount(), 0);

	(searchButton(type(draw({ find: true, onAddApps }), 'zzz'))!.props as AnyProps).onClick();
	assert.equal(onAddApps.mock.callCount(), 1);

	assert.equal(searchButton(type(draw({ find: true, onAddApps: undefined }), 'zzz')), undefined);
});

test('a team app not on the Desktop is listed, and Add goes through the adapter', () => {
	identity._currentValue = {
		userId: 'u1',
		organization: { name: 'Acme', permissions: [] },
		apps: [{ id: 'acme.reports', moduleId: 'acme_reports', name: 'Reports', rung: 'team', mode: 'free', appStatus: 'free' }],
	};
	const addApp = mock.fn(async (_id: string) => {});
	const tree = type(draw({ find: true, adapter: { addApp } }), 'report');
	const props = find(tree, (element) => element.type === FindOffDesktop)!.props as AnyProps;
	assert.deepEqual(props.rows.map((row: AnyProps) => row.entry.id), ['acme.reports']);
	props.onAdd('acme.reports');
	assert.deepEqual(addApp.mock.calls.map((call) => call.arguments[0]), ['acme.reports']);
});
