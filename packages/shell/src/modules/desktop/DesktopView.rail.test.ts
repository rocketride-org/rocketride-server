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
 * node:test suite for the plan box hung at the window's right edge: a host
 * that says where its account button is gets the box in the fixed column
 * under it (from 760px wide), minimisable, and no two-column row; on a
 * narrower window the box takes its own line above the apps; a host that
 * passes no anchor keeps the column beside the desktop on a wide window
 * (DesktopView.test.ts) and the box's own line under 1280px.
 * Run via `./builder shell:test`.
 *
 * The runner has no DOM: the view is drawn by the shallow render with a
 * stand-in window, and its tree walked.
 */

import assert from 'node:assert/strict';
import test, { afterEach } from 'node:test';
import React, { Children, isValidElement, type CSSProperties } from 'react';
import { ShellIdentityContext } from '../../hooks/useAuthUser';
import { find, findAll, shallow } from '../../util/testShallow';
import { PlanTokensCard } from '../billing/components/PlanTokensCard';
import { DesktopView } from './DesktopView';
import { columnRoom, PlanRail } from './PlanRail';
import type { DesktopViewProps } from './types';

/** An element's props, read loosely. */
type AnyProps = Record<string, any>;

/** The identity context's value slot, which the shallow render's useContext reads. */
const identity = ShellIdentityContext as unknown as { _currentValue: unknown };

afterEach(() => {
	identity._currentValue = null;
});

const ANCHOR = { right: 40, top: 74 };

/**
 * Draws the desktop for an admin of an org on a server that sells plans, in a window of a width.
 *
 * @param innerWidth - The window's width.
 * @param props - The view's props beyond the apps.
 * @returns The tree.
 */
function draw(innerWidth: number, props: Partial<DesktopViewProps>): React.ReactElement {
	identity._currentValue = { userId: 'u1', organization: { id: 'o1', name: 'Acme', permissions: ['org.admin'] }, platformPlan: { appId: 'rocketride.platform', status: '', plan: null } };
	Reflect.set(globalThis, 'document', { getElementById: () => ({}) });
	Reflect.set(globalThis, 'window', { innerWidth, addEventListener() {}, removeEventListener() {} });
	try {
		return shallow(DesktopView as (p: DesktopViewProps) => React.ReactElement, { apps: [{ id: 'acme.one', moduleId: 'acme_one', name: 'One' }], showQuote: false, onAddApps: () => {}, ...props }).render() as React.ReactElement;
	} finally {
		Reflect.deleteProperty(globalThis, 'document');
		Reflect.deleteProperty(globalThis, 'window');
	}
}

/**
 * Whether a tree has the wrapping row of two column divs, one of them holding the plan box (the old layout).
 *
 * @param tree - The tree.
 * @returns True when the two-column row is drawn.
 */
function hasTwoColumnRow(tree: React.ReactElement): boolean {
	const holdsCard = (node: React.ReactElement): boolean => !!find(node, (element) => element.type === PlanTokensCard);
	return !!find(tree, (element) => {
		if (element.type !== 'div' || ((element.props as AnyProps).style as CSSProperties | undefined)?.flexWrap !== 'wrap-reverse') return false;
		const columns = Children.toArray((element.props as AnyProps).children).filter(isValidElement) as React.ReactElement[];
		return columns.length === 2 && columns.filter(holdsCard).length === 1;
	});
}

/**
 * The index in tree order of the first element that matches.
 *
 * @param tree - The tree.
 * @param match - The test.
 * @returns Its index, or -1.
 */
function orderOf(tree: React.ReactElement, match: (element: React.ReactElement) => boolean): number {
	return findAll(tree, () => true).findIndex(match);
}

/** The app grid: the element whose style lays out grid tracks. */
const isGrid = (element: React.ReactElement): boolean => !!((element.props as AnyProps).style as CSSProperties | undefined)?.gridTemplateColumns;

test('with an anchor on a wide window the box hangs in the rail, minimisable, and there is no two-column row', () => {
	const tree = draw(1440, { planRail: ANCHOR });
	const rails = findAll(tree, (element) => element.type === PlanRail);

	assert.equal(rails.length, 1);
	assert.deepEqual((rails[0].props as AnyProps).anchor, ANCHOR);
	const cards = findAll(rails[0], (element) => element.type === PlanTokensCard);
	assert.equal(cards.length, 1);
	assert.equal((cards[0].props as AnyProps).minimisable, true);
	assert.equal(findAll(tree, (element) => element.type === PlanTokensCard).length, 1);
	assert.equal(hasTwoColumnRow(tree), false);
	assert.equal(((tree.props as AnyProps).style as CSSProperties).paddingRight, 0);
});

test('with an anchor on a window under 760px the box takes its own line above the apps', () => {
	const tree = draw(600, { planRail: ANCHOR });
	const cardAt = orderOf(tree, (element) => element.type === PlanTokensCard);

	assert.equal(findAll(tree, (element) => element.type === PlanRail).length, 0);
	assert.equal(hasTwoColumnRow(tree), false);
	assert.ok(cardAt >= 0, 'no plan box');
	assert.ok(cardAt < orderOf(tree, isGrid), 'the box is not before the grid');
	assert.equal((find(tree, (element) => element.type === PlanTokensCard)!.props as AnyProps).minimisable, true);
});

test('without an anchor the box keeps its column beside the desktop on a wide window', () => {
	for (const width of [1280, 1440]) {
		const tree = draw(width, {});
		assert.equal(findAll(tree, (element) => element.type === PlanRail).length, 0, String(width));
		assert.equal(hasTwoColumnRow(tree), true, String(width));
		assert.equal(((tree.props as AnyProps).style as CSSProperties).paddingRight, undefined, String(width));
	}
});

test('without an anchor on a window under 1280px the box takes its own line, minimisable', () => {
	for (const width of [390, 768, 1000]) {
		const tree = draw(width, {});
		assert.equal(findAll(tree, (element) => element.type === PlanRail).length, 0, String(width));
		assert.equal(hasTwoColumnRow(tree), false, String(width));
		const card = find(tree, (element) => element.type === PlanTokensCard);
		assert.ok(card, String(width));
		assert.equal((card.props as AnyProps).minimisable, true, String(width));
		assert.ok(orderOf(tree, (element) => element.type === PlanTokensCard) < orderOf(tree, isGrid), String(width));
	}
});

test('without the header there is no plan box, anchor or not', () => {
	const tree = draw(1440, { planRail: ANCHOR, showHeader: false });

	assert.equal(findAll(tree, (element) => element.type === PlanTokensCard).length, 0);
	assert.equal(findAll(tree, (element) => element.type === PlanRail).length, 0);
});

test('beside the open card the centred column moves left only as far as it must, then narrows', () => {
	// The host pads the root 32px; the card hangs 16px from the right edge, 288 wide, 24px from the content
	const room = (width: number, open = true) => columnRoom({ left: 32, right: width - 32 }, width, 16, open);
	// 1440: the 880 column moves from 280 to 232
	assert.deepEqual(room(1440), { margin: 0, left: 200, right: 296, ring: 0 });
	// 1280: from 200 to 72
	assert.deepEqual(room(1280), { margin: 0, left: 40, right: 296, ring: 0 });
	// 1100: to the left edge, and 740 wide
	assert.deepEqual(room(1100), { margin: 0, left: 0, right: 296, ring: 0 });
	// Minimised it stays centred
	assert.deepEqual(room(1440, false), { margin: 0, left: 0, right: 0, ring: 0 });
});
