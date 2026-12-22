// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop's tile style (tileStyle.ts). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach, mock } from 'node:test';
import React, { Children, isValidElement, type CSSProperties } from 'react';
import { realmPrefsHub, type PrefsStore } from '../../components/workspace/prefsStore';
import { ConnectionManager } from '../../connection/connection';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow } from '../../util/testShallow';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { DesktopAppCard, type DesktopAppCardProps } from './DesktopAppCard';
import { TileMenu } from './TileMenu';
import { TileStatus } from './TileStatus';
import { DesktopView } from './DesktopView';
import type { DesktopViewProps } from './types';

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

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
	return shallow(DesktopAppCard as (p: DesktopAppCardProps) => React.ReactElement, { app: APP, onLaunch: () => {}, adapter: {}, allowRemove: false, onRemoved: () => {}, ...props }).render();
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

test('an Icons tile drops the description; a past-due one says Payment past due and does not open', () => {
	const onLaunch = mock.fn();
	const tree = drawTile({ look: 'icons', status: 'past_due', onLaunch });
	assert.ok(!hasText(tree, 'Write things down.'), 'the description is drawn');
	assert.equal((find(tree, (element) => element.type === TileStatus)?.props as AnyProps).status.words, 'Payment past due');
	(find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-label'] === 'Notes, Payment past due')?.props as AnyProps).onClick({ detail: 1 });
	assert.equal(onLaunch.mock.callCount(), 0);
});

test('while editing, a press selects a tile and Enter opens its menu, never the app', () => {
	const onLaunch = mock.fn();
	const view = shallow(DesktopAppCard as (p: DesktopAppCardProps) => React.ReactElement, { app: APP, onLaunch, adapter: {}, allowRemove: false, onRemoved: () => {}, editing: true });
	const hit = (tree: React.ReactElement) => find(tree, (element) => element.type === 'button' && (element.props as AnyProps)['aria-label'] === 'Notes')?.props as AnyProps;
	const menuOpen = () => (find(view.render(), (element) => element.type === TileMenu)?.props as AnyProps).open;
	hit(view.render()).onClick({ detail: 1, currentTarget: { focus: () => {} } });
	assert.equal(menuOpen(), false);
	hit(view.render()).onClick({ detail: 0, currentTarget: { focus: () => {} } });
	assert.equal(menuOpen(), true);
	assert.equal(onLaunch.mock.callCount(), 0);
});

test('the Desktop draws the chosen style, Details by default; in Icons the add tile spans two cells', () => {
	for (const [stored, look, span] of [
		[undefined, 'cards', undefined],
		['icons', 'icons', 'span 2'],
	] as const) {
		shellPrefs().set('desktopTiles', stored);
		const grid = gridOf(drawView());
		const cells = Children.toArray((grid.props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
		assert.equal((cells[0].props as AnyProps).look, look);
		assert.equal(styleOf(cells[1]).gridColumn, span);
	}
});
