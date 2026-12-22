// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for Find wired into DesktopView, drawn by the shallow
 * render, and the Info ask from the bell over a search that hides the tile.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React from 'react';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow, type IShallow } from '../../util/testShallow';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopGroup } from './DesktopGroup';
import { FindField } from './FindField';
import { FindOffDesktop } from './FindOffDesktop';
import type { OffDesktopRow } from './findDesktop';
import { DesktopView } from './DesktopView';
import { openAppInfo } from './openAppInfo';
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
	Reflect.set(globalThis, 'document', { getElementById: () => ({}), addEventListener: () => {}, removeEventListener: () => {} });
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
const field = (tree: React.ReactElement) => find(tree, (element) => element.type === FindField);

function type(d: IDrawn, value: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onChange(value);
	return redraw(d);
}

function press(d: IDrawn, key: string): React.ReactElement {
	(field(d.tree)!.props as AnyProps).onKeyDown({ key, nativeEvent: {}, preventDefault() {}, currentTarget: { blur() {} } });
	return redraw(d);
}

const tileIds = (tree: React.ReactElement): string[] => findAll(tree, (element) => element.type === DesktopAppCard).map((card) => (card.props as AnyProps).app.id);
const addTile = (tree: React.ReactElement) => find(tree, (element) => element.type === 'button' && (element.props as AnyProps).title !== undefined);
const searchButton = (tree: React.ReactElement) => find(tree, (element) => element.type === 'button' && (element.props as AnyProps).children === 'Search the Catalog');

test('the field shows only with find on and the header row drawn', () => {
	const off = draw().tree;
	assert.equal(field(off), undefined);
	assert.deepEqual(tileIds(off), ['acme.planner', 'acme.notes', 'acme.notebook']);
	assert.equal(field(draw({ find: true, showHeader: false }).tree), undefined);
	assert.ok(field(draw({ find: true }).tree));
});

test('typing keeps the matching tiles and hides the add tile; Enter presses the first tile; Esc clears', () => {
	const onLaunch = mock.fn((_id: string) => {});
	const d = draw({ find: true, onLaunch });
	let tree = type(d, 'NO');
	assert.deepEqual(tileIds(tree), ['acme.notes', 'acme.notebook']);
	assert.equal(addTile(tree), undefined);
	// The root's DOM, standing in: which tile button Enter presses
	const pressed: string[] = [];
	(tree as unknown as { ref: { current: unknown } }).ref.current = {
		querySelector: (selector: string) => ({ click: () => pressed.push(selector) }),
	};
	press(d, 'Enter');
	assert.deepEqual(pressed, ['[data-rr-desktop-tile="acme.notes"] .rr-dk-tile-hit']);
	// The tile decides what a press does (open, a lapsed plan's fix, its menu while editing): Find never launches itself
	assert.equal(onLaunch.mock.callCount(), 0);

	tree = press(d, 'Escape');
	assert.equal((field(tree)!.props as AnyProps).value, '');
	assert.equal(tileIds(tree).length, 3);
	assert.ok(addTile(tree));
});

test('an Enter that ends an IME composition (keyCode 229, isComposing false as Safari sends it) presses no tile', () => {
	const d = draw({ find: true });
	const tree = type(d, 'NO');
	const pressed: string[] = [];
	(tree as unknown as { ref: { current: unknown } }).ref.current = {
		querySelector: (selector: string) => ({ click: () => pressed.push(selector) }),
	};
	(field(tree)!.props as AnyProps).onKeyDown({ key: 'Enter', keyCode: 229, nativeEvent: { isComposing: false }, preventDefault() {}, currentTarget: { blur() {} } });
	// Before the fix only isComposing was read, and the first match opened while the person was still picking characters
	assert.deepEqual(pressed, []);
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
	// Folding it now would change nothing, so it offers no fold while the search holds it open
	assert.equal(groups[0].controls.onToggle, undefined);
	assert.deepEqual(tileIds(tree), ['acme.notebook']);
});

test('a row found off the Desktop offers Add only when the host can add apps', () => {
	const rows: OffDesktopRow[] = [{ entry: { id: 'acme.sheets', name: 'Sheets' }, source: 'org', action: 'add' }];
	const addButton = (tree: React.ReactElement | null) => find(tree, (element) => typeof element.type === 'function' && element.type.name === 'AddButton');
	assert.ok(addButton(FindOffDesktop({ rows, onAdd: () => {} })));
	assert.equal(addButton(FindOffDesktop({ rows })), undefined);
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

test('asked for the Info of an app a search hides, the Desktop ends the search and its tile opens the Info', () => {
	// An app only this test draws: a view an earlier test left listening does not hold it
	const d = draw({ find: true, apps: [...APPS, { id: 'acme.ledger', moduleId: 'acme_ledger', name: 'Ledger' }] });
	assert.deepEqual(tileIds(type(d, 'plan')), ['acme.planner']);

	// Before the fix the Ledger tile was not drawn, so nothing heard the ask and nothing opened
	assert.equal(openAppInfo('acme.ledger'), true);
	const tree = redraw(d);
	assert.equal((field(tree)!.props as AnyProps).value, '');
	const card = find(tree, (element) => element.type === DesktopAppCard && (element.props as AnyProps).app.id === 'acme.ledger');
	assert.equal((card?.props as AnyProps | undefined)?.infoAsked, true, 'the Ledger tile was not asked to open its Info');

	// Once the tile has opened it, the ask is spent
	(card!.props as AnyProps).onInfoShown();
	const after = redraw(d);
	assert.equal((find(after, (element) => element.type === DesktopAppCard && (element.props as AnyProps).app.id === 'acme.ledger')!.props as AnyProps).infoAsked, false);
});

test('an app the Desktop does not hold is not claimed', () => {
	draw({ find: true });
	assert.equal(openAppInfo('acme.nowhere'), false);
});
