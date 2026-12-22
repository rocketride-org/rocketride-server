// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Day 1 look on the Desktop view, drawn by the
 * shallow render (no window: the view sizes itself for 1280 x 800): only a
 * host that opts in gets it; it draws the plain greeting and one centred
 * block of tiles at their Day 1 size; and a seventh app ends it. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React from 'react';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow } from '../../util/testShallow';
import { ComposedGrid, ComposedHeader } from './ComposedDesktop';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopView } from './DesktopView';
import { resetComposedLatches } from './useComposed';
import type { DesktopApp, DesktopViewProps } from './types';

// The card cascade's effect looks for its keyframes in a document: hold() puts a stand-in there
afterEach(() => {
	mock.restoreAll();
	resetComposedLatches();
	identity._currentValue = null;
	Reflect.deleteProperty(globalThis, 'document');
});

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };
/** Signs a person in whose sign-in reply carries this groups document. */
const withLayout = (desktopLayout: unknown): void => void (identity._currentValue = { userId: 'u1', desktopLayout });
/** One group entry per tile. */
const entries = (apps: DesktopApp[]) => apps.map((app) => ({ id: app.id, by: ['me'] }));

/** n neutral tiles. */
const tiles = (n: number): DesktopApp[] =>
	Array.from({ length: n }, (_, i) => ({ id: `test.tile${i + 1}`, moduleId: `test_tile${i + 1}`, name: `Tile ${i + 1}`, description: 'A test tile.' }));

/** The words a node draws, its elements' children joined. */
const textOf = (node: React.ReactNode): string =>
	node == null || typeof node === 'boolean' ? '' : typeof node === 'string' || typeof node === 'number' ? String(node) : Array.isArray(node) ? node.map(textOf).join('') : textOf((node as React.ReactElement).props.children);

/** Whether an element is of a component type. */
const isType = (type: unknown) => (el: React.ReactElement): boolean => el.type === type;

/** The view, held, with the given props over a quiet default. */
const hold = (props: Partial<DesktopViewProps>) => {
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: tiles(3), showQuote: false, greetingName: 'Ada', ...props });
};

test('without the composed prop the Desktop draws as it always has', () => {
	const tree = hold({}).render();
	assert.equal(find(tree, isType(ComposedHeader)), undefined);
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
	assert.ok(find(tree, (el) => el.type === 'h1'));
});

test('with it, a few apps draw the plain greeting and one block of Day 1 tiles', () => {
	const tree = hold({ composed: true }).render();
	assert.match(textOf(find(tree, isType(ComposedHeader))?.props.greeting), /^Good (morning|afternoon|evening), Ada$/);
	assert.equal(find(tree, (el) => el.type === 'h1'), undefined);
	const grid = find(tree, isType(ComposedGrid));
	assert.ok(grid);
	const card = grid.props.renderTile(grid.props.apps[0], grid.props.layout.tile) as React.ReactElement;
	assert.equal(card.type, DesktopAppCard);
	assert.deepEqual(card.props.day1, grid.props.layout.tile);
});

test('a seventh app ends it, and it does not come back', () => {
	const view = hold({ composed: true, apps: tiles(4) });
	const drawn = [4, 6, 7, 3].map((n) => !!find(view.render({ apps: tiles(n) }), isType(ComposedGrid)));
	assert.deepEqual(drawn, [true, true, false, false]);
});

test('a host without the header row never gets it', () => {
	const tree = hold({ composed: true, showHeader: false }).render();
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
});

test('with groups, Day 1 is sized from the tiles it draws, not a team app the person removed', () => {
	const [mine, team] = tiles(2);
	withLayout({ version: 1, push: true, groups: [{ id: 'mine', name: 'My apps', collapsed: false, apps: entries([mine]) }] });
	const grid = find(hold({ composed: true, apps: [mine, { ...team, rung: 'team' } as DesktopApp] }).render(), isType(ComposedGrid));
	assert.deepEqual(grid?.props.apps.map((app: DesktopApp) => app.id), [mine.id]);
	assert.equal(grid?.props.layout.cols, 1);
});

test('editing holds Day 1: a tile moved to another group stays on screen in the block, and Done ends it', () => {
	mock.method(ConnectionManager.getInstance(), 'getClient', () => ({ account: { setDesktop: () => new Promise(() => {}) } }));
	const apps = tiles(3);
	withLayout({ version: 1, groups: [{ id: 'mine', name: 'My apps', collapsed: false, apps: entries(apps) }, { id: 'g_tools', name: 'Tools', collapsed: false, apps: [] }] });
	const view = hold({ composed: true, apps });
	const pencil = () => find(find(view.render(), isType(ComposedHeader))?.props.afterGreeting, (el) => el.type === 'button');
	pencil()?.props.onClick();
	const tiled = find(view.render(), isType(ComposedGrid));
	(tiled?.props.renderTile(apps[0], tiled.props.layout.tile) as React.ReactElement).props.moveTo.onMove('g_tools');
	const grid = find(view.render(), isType(ComposedGrid));
	assert.ok(grid);
	assert.deepEqual(findAll(grid, isType(DesktopAppCard)).map((card) => card.props.app.id).sort(), apps.map((app) => app.id));
	pencil()?.props.onClick();
	assert.equal(find(view.render(), isType(ComposedGrid)), undefined);
});

test('a member with a team group the server made still gets Day 1, the team apps in the block after her own', () => {
	const [own, ...team] = tiles(3).map((app, i) => (i ? ({ ...app, rung: 'team' } as DesktopApp) : app));
	withLayout({ version: 1, groups: [{ id: 'mine', name: 'My apps', collapsed: false, apps: entries([own]) }, { id: 'team-t1', name: 'Team A', collapsed: false, apps: team.map((app) => ({ id: app.id, by: ['team:t1'] })) }] });
	const grid = find(hold({ composed: true, apps: [own, ...team] }).render(), isType(ComposedGrid));
	assert.deepEqual(grid?.props.apps.map((app: DesktopApp) => app.id), [own, ...team].map((app) => app.id));
});
