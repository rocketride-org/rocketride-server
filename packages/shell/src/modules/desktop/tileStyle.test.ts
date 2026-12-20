// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's tile style (tileStyle.ts): reading and
 * writing the `desktopTiles` preference, the grid each style draws, and the
 * two looks of a tile. Run via `./builder shell:test`.
 *
 * The runner has no DOM: the tile and the view are drawn by the shallow
 * render and their trees walked.
 */

import assert from 'node:assert/strict';
import test, { afterEach } from 'node:test';
import React, { Children, isValidElement, type CSSProperties } from 'react';
import { realmPrefsHub, typedPrefs, type PrefsStore, type ShellPrefsMap } from '../../components/workspace/prefsStore';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow } from '../../util/testShallow';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { DesktopAppCard, type DesktopAppCardProps } from './DesktopAppCard';
import { DesktopView } from './DesktopView';
import { DEFAULT_TILE_STYLE, readTileStyle, tileGridStyle, tileStyleOf, writeTileStyle } from './tileStyle';
import type { DesktopViewProps } from './types';

// =============================================================================
// HELPERS
// =============================================================================

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/**
 * An in-memory prefs store over a plain object.
 *
 * @returns The store, typed by the shell's map.
 */
function memoryPrefs() {
	let values: Record<string, unknown> = {};
	const subs = new Set<() => void>();
	const store: PrefsStore = {
		snapshot: () => values,
		get: (key) => values[key],
		set(key, value) {
			values = { ...values, [key]: value };
			subs.forEach((cb) => cb());
		},
		subscribe(cb) {
			subs.add(cb);
			return () => subs.delete(cb);
		},
		ready: Promise.resolve(),
	};
	return typedPrefs<ShellPrefsMap>(store);
}

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

/** The shell partition the view reads its tile style from. */
const shellPrefs = (): PrefsStore => realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION);

afterEach(() => {
	identity._currentValue = null;
	shellPrefs().set('desktopTiles', undefined);
});

const APP = { id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes', description: 'Write things down.', version: '1.0.0' };

/**
 * Draws one tile.
 *
 * @param props - Props over a plain tile.
 * @returns The tree.
 */
function drawTile(props: Partial<DesktopAppCardProps> = {}): React.ReactElement {
	return shallow(DesktopAppCard as (p: DesktopAppCardProps) => React.ReactElement, { app: APP, onLaunch: () => {}, adapter: {}, allowRemove: false, ...props }).render();
}

/** The style of an element. */
const styleOf = (element: React.ReactElement | undefined): CSSProperties => ((element?.props as AnyProps)?.style ?? {}) as CSSProperties;

/** Whether any element in the tree draws the given text as its own child. */
const hasText = (tree: React.ReactElement, text: string): boolean => !!find(tree, (element) => (element.props as AnyProps).children === text);

/**
 * Draws the Desktop for a signed-in person.
 *
 * @param props - Extra view props.
 * @returns The tree.
 */
function drawView(props: Partial<DesktopViewProps> = {}): React.ReactElement {
	identity._currentValue = { userId: 'u1' };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	try {
		return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: [APP], showQuote: false, onAddApps: () => {}, ...props }).render();
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
	}
}

/** The view's app grid: the one element styled with grid columns. */
const gridOf = (tree: React.ReactElement): React.ReactElement => {
	const all = findAll(tree, (element) => !!styleOf(element).gridTemplateColumns);
	assert.equal(all.length, 1);
	return all[0];
};

// =============================================================================
// THE PREFERENCE
// =============================================================================

test('only "icons" reads as Icons; anything else is Details', () => {
	assert.equal(DEFAULT_TILE_STYLE, 'cards');
	assert.equal(tileStyleOf(undefined), 'cards');
	assert.equal(tileStyleOf('cards'), 'cards');
	assert.equal(tileStyleOf('bogus'), 'cards');
	assert.equal(tileStyleOf(1), 'cards');
	assert.equal(tileStyleOf('icons'), 'icons');
});

test('an empty store reads Details', () => {
	assert.equal(readTileStyle(memoryPrefs()), 'cards');
});

test('a written style is stored as desktopTiles and reads back', () => {
	const p = memoryPrefs();
	writeTileStyle(p, 'icons');
	assert.equal(p.get('desktopTiles'), 'icons');
	assert.equal(readTileStyle(p), 'icons');
	writeTileStyle(p, 'cards');
	assert.equal(p.get('desktopTiles'), 'cards');
	assert.equal(readTileStyle(p), 'cards');
});

// =============================================================================
// THE GRID
// =============================================================================

test('Details is the responsive grid of cards, as the Desktop has always drawn it', () => {
	assert.deepEqual(tileGridStyle('cards'), {
		display: 'grid',
		gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))',
		gap: 24,
		width: '100%',
		maxWidth: 1080,
	});
});

test('Icons is a grid of fixed cells from the left', () => {
	const style = tileGridStyle('icons');
	assert.equal(style.gridTemplateColumns, 'repeat(auto-fill, 112px)');
	assert.equal(style.gap, 8);
	assert.equal(style.justifyContent, 'start');
	assert.equal(style.maxWidth, 1080);
});

// =============================================================================
// THE TILE
// =============================================================================

test('a Details tile is the card: icon beside the name, a line of description', () => {
	for (const look of [undefined, 'cards'] as const) {
		const tree = drawTile(look ? { look } : {});
		assert.equal(styleOf(tree).gap, 14);
		assert.equal(styleOf(tree).padding, 20);
		assert.ok(hasText(tree, 'Write things down.'), 'no description');
		assert.ok(find(tree, (element) => styleOf(element).width === 52), 'no 52px icon chip');
	}
});

test('an Icons tile is a big icon with the name under it and no description', () => {
	const tree = drawTile({ look: 'icons' });
	const root = styleOf(tree);
	assert.equal(root.flexDirection, 'column');
	assert.equal(root.alignItems, 'center');
	assert.equal(root.gap, undefined, 'flexbox gap is not used');
	assert.equal(root.textAlign, 'center');
	assert.ok(find(tree, (element) => styleOf(element).width === 64 && styleOf(element).borderRadius === 14), 'no 64px icon chip');
	assert.ok(!hasText(tree, 'Write things down.'), 'the description is drawn');
	const name = find(tree, (element) => (element.props as AnyProps).children === 'Notes');
	assert.equal(styleOf(name).fontSize, 13);
	assert.equal(styleOf(name).fontWeight, 600);
	assert.equal(styleOf(name).WebkitLineClamp, 2);
	assert.equal(styleOf(name).marginTop, 8);
});

test('an Icons tile keeps its launch control and its past-due badge', () => {
	const tree = drawTile({ look: 'icons', status: 'past_due' });
	const launch = find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-label'] === 'Open Notes');
	assert.ok(launch, 'no launch control');
	assert.equal((launch.props as AnyProps).disabled, true);
	assert.ok(hasText(tree, 'Payment Required'), 'no past-due badge');
});

// =============================================================================
// THE VIEW
// =============================================================================

test('with no choice made the Desktop draws Details', () => {
	const tree = drawView();
	const grid = gridOf(tree);
	assert.deepEqual(styleOf(grid), tileGridStyle('cards'));
	const cells = Children.toArray((grid.props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
	assert.equal((cells[0].props as AnyProps).look, 'cards');
	assert.equal(styleOf(cells[1]).gridColumn, undefined);
});

test('with Icons chosen the Desktop draws the icon grid, and the add tile spans two cells', () => {
	shellPrefs().set('desktopTiles', 'icons');
	const tree = drawView();
	const grid = gridOf(tree);
	assert.deepEqual(styleOf(grid), tileGridStyle('icons'));
	const cells = Children.toArray((grid.props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
	assert.equal((cells[0].props as AnyProps).look, 'icons');
	assert.equal(cells[1].type, 'button');
	assert.equal(styleOf(cells[1]).gridColumn, 'span 2');
});
