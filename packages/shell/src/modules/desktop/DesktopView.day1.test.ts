// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Day 1 look on the Desktop view, drawn by the
 * shallow render (no window: the view sizes itself for 1280 x 800): only a
 * host that opts in gets it; it draws the plain greeting and one centred
 * block of tiles at their Day 1 size; a fresh load with five apps does not
 * start it; and a seventh app ends it. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test, { afterEach } from 'node:test';
import React from 'react';
import { find, findAll, shallow } from '../../util/testShallow';
import { ComposedGrid, ComposedHeader } from './ComposedDesktop';
import { DesktopAppCard } from './DesktopAppCard';
import { DesktopView } from './DesktopView';
import { resetComposedLatches } from './useComposed';
import type { DesktopApp, DesktopViewProps } from './types';

afterEach(() => resetComposedLatches());

/** n neutral tiles. */
const tiles = (n: number): DesktopApp[] =>
	Array.from({ length: n }, (_, i) => ({ id: `test.tile${i + 1}`, moduleId: `test_tile${i + 1}`, name: `Tile ${i + 1}`, description: 'A test tile.' }));

/**
 * Runs a step with a stand-in document: the card cascade's effect looks for its keyframes there.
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

/** Whether an element is of a component type. */
const isType = (type: unknown) => (el: React.ReactElement): boolean => el.type === type;

/** The view, held, with the given props over a quiet default. */
const hold = (props: Partial<DesktopViewProps>) =>
	shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: tiles(3), showQuote: false, greetingName: 'Ada', ...props });

test('without the composed prop the Desktop draws as it always has', () => {
	const tree = withDocument(() => hold({}).render());
	assert.equal(find(tree, isType(ComposedHeader)), undefined);
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
	assert.ok(find(tree, (el) => el.type === 'h1'));
});

test('with it, a few apps draw the Day 1 look: the plain greeting and one centred block', () => {
	const tree = withDocument(() => hold({ composed: true }).render());
	const header = find(tree, isType(ComposedHeader));
	assert.ok(header);
	assert.match(header.props.greeting, /^Good (morning|afternoon|evening), Ada$/);
	// Today's header row is gone
	assert.equal(find(tree, (el) => el.type === 'h1'), undefined);
	const grid = find(tree, isType(ComposedGrid));
	assert.ok(grid);
	assert.equal(grid.props.apps.length, 3);
	assert.equal(grid.props.layout.cols, 2);
	const card = grid.props.renderTile(grid.props.apps[0], grid.props.layout.tile) as React.ReactElement;
	assert.equal(card.type, DesktopAppCard);
	assert.deepEqual(card.props.day1, grid.props.layout.tile);
	assert.equal(card.props.animStyle, undefined);
});

test('a fresh load with five apps does not start it', () => {
	const tree = withDocument(() => hold({ composed: true, apps: tiles(5) }).render());
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
	assert.equal(findAll(tree, isType(DesktopAppCard)).length, 5);
});

test('a seventh app ends it, and it does not come back', () => {
	const view = hold({ composed: true, apps: tiles(6) });
	// Six on a fresh load is too many to start: begin at four
	let tree = withDocument(() => view.render({ apps: tiles(4) }));
	assert.ok(find(tree, isType(ComposedGrid)));
	tree = withDocument(() => view.render({ apps: tiles(6) }));
	assert.ok(find(tree, isType(ComposedGrid)));
	tree = withDocument(() => view.render({ apps: tiles(7) }));
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
	tree = withDocument(() => view.render({ apps: tiles(3) }));
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
});

test('a host without the header row never gets it', () => {
	const tree = withDocument(() => hold({ composed: true, showHeader: false }).render());
	assert.equal(find(tree, isType(ComposedGrid)), undefined);
});
