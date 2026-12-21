// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Day 1 look (day1Layout.ts): the sizes at common
 * window sizes, the balanced grid, how many apps fit, and the Composed
 * latch. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { DAY1_PLAN_ROOM, balancedGrid, composedFit, composedNext, d1Lay, d1Metrics, day1Layout, type ComposedGroup, type ComposedState } from './day1Layout';

/** To one decimal, as the table is written. */
const r1 = (x: number): number => Math.round(x * 10) / 10;

/** One line of the expected-size table. */
interface Row {
	w: number;
	h: number;
	n: number;
	plan: boolean;
	fit: number;
	greetingPx: number;
	padTop: number;
	lay: number;
	ic: number;
	icon: number;
	cols: number;
	rows: number;
	card: number;
	cardIcon: number;
	shiftI: number;
}

const TABLE: Row[] = [
	{ w: 1024, h: 768, n: 1, plan: false, fit: 6, greetingPx: 28, padTop: 73, lay: 880, ic: 112, icon: 76.8, cols: 1, rows: 1, card: 480, cardIcon: 88.3, shiftI: 0 },
	{ w: 1024, h: 768, n: 6, plan: true, fit: 6, greetingPx: 28, padTop: 73, lay: 640, ic: 100, icon: 68, cols: 2, rows: 3, card: 307.2, cardIcon: 66.6, shiftI: -136 },
	{ w: 1280, h: 720, n: 4, plan: false, fit: 6, greetingPx: 31, padTop: 62.4, lay: 972.8, ic: 118.4, icon: 86.4, cols: 2, rows: 2, card: 384, cardIcon: 83.2, shiftI: 0 },
	{ w: 1280, h: 720, n: 6, plan: true, fit: 6, greetingPx: 31, padTop: 62.4, lay: 640, ic: 100, icon: 68, cols: 2, rows: 3, card: 312.3, cardIcon: 83.2, shiftI: -8 },
	{ w: 1440, h: 900, n: 3, plan: false, fit: 6, greetingPx: 35, padTop: 102, lay: 1094.4, ic: 140, icon: 108, cols: 2, rows: 2, card: 432, cardIcon: 93.6, shiftI: 0 },
	{ w: 1440, h: 900, n: 6, plan: true, fit: 6, greetingPx: 35, padTop: 102, lay: 784, ic: 123.5, icon: 91.5, cols: 2, rows: 3, card: 383.4, cardIcon: 93.6, shiftI: 0 },
	{ w: 1600, h: 960, n: 3, plan: true, fit: 6, greetingPx: 38, padTop: 115.2, lay: 944, ic: 147.2, icon: 115.2, cols: 3, rows: 1, card: 301.9, cardIcon: 90.6, shiftI: 0 },
	{ w: 1600, h: 960, n: 4, plan: false, fit: 6, greetingPx: 38, padTop: 115.2, lay: 1216, ic: 147.2, icon: 115.2, cols: 2, rows: 2, card: 480, cardIcon: 104, shiftI: 0 },
	{ w: 1920, h: 1080, n: 6, plan: false, fit: 6, greetingPx: 46, padTop: 141.6, lay: 1459.2, ic: 161.6, icon: 129.6, cols: 3, rows: 2, card: 471, cardIcon: 124.8, shiftI: 0 },
	{ w: 1920, h: 1080, n: 1, plan: true, fit: 6, greetingPx: 46, padTop: 141.6, lay: 1264, ic: 161.6, icon: 129.6, cols: 1, rows: 1, card: 844.8, cardIcon: 149, shiftI: 0 },
	{ w: 2560, h: 1440, n: 6, plan: false, fit: 6, greetingPx: 56, padTop: 220.8, lay: 1792, ic: 204.8, icon: 172.8, cols: 3, rows: 2, card: 576.9, cardIcon: 166.4, shiftI: 0 },
];

for (const row of TABLE) {
	test(`Day 1 sizes at ${row.w}x${row.h}, ${row.n} apps, plan ${row.plan ? 'open' : 'closed'}`, () => {
		const m = d1Metrics(row.w, row.h);
		assert.equal(composedFit(row.w, m), row.fit);
		assert.equal(r1(d1Lay(row.w, m.max, row.plan).lay), row.lay);

		const icons = day1Layout({ w: row.w, h: row.h, n: row.n, planOpen: row.plan, style: 'icons' });
		assert.equal(icons.greetingPx, row.greetingPx);
		assert.equal(r1(icons.padTop), row.padTop);
		assert.equal(icons.tile.look, 'icons');
		assert.equal(r1(icons.tile.width), row.ic);
		assert.equal(r1(icons.tile.icon), row.icon);
		assert.equal(icons.cols, row.n);
		assert.equal(r1(icons.shift), row.shiftI);

		const cards = day1Layout({ w: row.w, h: row.h, n: row.n, planOpen: row.plan, style: 'cards' });
		assert.equal(cards.greetingPx, row.greetingPx);
		assert.equal(cards.cols, row.cols);
		assert.equal(balancedGrid(row.n, row.w).rows, row.rows);
		assert.equal(cards.tile.look, 'cards');
		assert.equal(r1(cards.tile.width), row.card);
		assert.equal(r1(cards.tile.icon), row.cardIcon);
	});
}

test('the balanced grid: two a row under 1600px, three from 1600px', () => {
	const at = (w: number) => [1, 2, 3, 4, 5, 6].map((n) => {
		const g = balancedGrid(n, w);
		return `${g.cols}x${g.rows}`;
	});
	assert.deepEqual(at(1599), ['1x1', '2x1', '2x2', '2x2', '2x3', '2x3']);
	assert.deepEqual(at(1600), ['1x1', '2x1', '3x1', '2x2', '3x2', '3x2']);
	assert.equal(balancedGrid(1, 1600).solo, true);
	assert.equal(balancedGrid(2, 1600).solo, false);
});

test('names step up to the title style only at 1600 x 960 and over', () => {
	const name = (w: number, h: number) => {
		const tile = day1Layout({ w, h, n: 3, planOpen: false, style: 'cards' }).tile;
		return tile.look === 'cards' ? tile.name : null;
	};
	assert.equal(name(1600, 960), 'title');
	assert.equal(name(1600, 959), 'heading');
	assert.equal(name(1599, 960), 'heading');
	assert.equal(name(1920, 1080), 'title');
});

test('five apps fit a 760px window', () => {
	assert.equal(composedFit(760, d1Metrics(760, 800)), 5);
});

test('opening the plan box never moves an app to another row', () => {
	for (const w of [1024, 1280, 1440, 1600, 1920, 2560]) {
		for (let n = 1; n <= 6; n++) {
			const closed = day1Layout({ w, h: 900, n, planOpen: false, style: 'cards' });
			const open = day1Layout({ w, h: 900, n, planOpen: true, style: 'cards' });
			assert.equal(open.cols, closed.cols, `${w} ${n}`);
		}
	}
});

test('the plan room follows the plan box constants', () => {
	assert.equal(DAY1_PLAN_ROOM, 296);
});

// =============================================================================
// THE COMPOSED LATCH
// =============================================================================

/** My apps with n apps. */
const mine = (n: number): ComposedGroup[] => [{ id: 'mine', count: n, first: true }];
const FRESH: ComposedState = { latch: null };
const ON: ComposedState = { latch: true };
const OFF: ComposedState = { latch: false };
const step = (s: ComposedState, groups: ComposedGroup[], extra: { frozen?: boolean; phone?: boolean } = {}) =>
	composedNext(s, { groups, fit: 6, frozen: !!extra.frozen, phone: !!extra.phone });

test('a fresh load starts the Day 1 look at four apps or fewer', () => {
	assert.equal(step(FRESH, mine(5)).latch, false);
	assert.equal(step(FRESH, mine(4)).latch, true);
	assert.equal(step(FRESH, mine(1)).latch, true);
});

test('an empty Desktop leaves the latch undecided', () => {
	assert.equal(step(FRESH, mine(0)), FRESH);
	assert.equal(step(FRESH, []), FRESH);
});

test('the Day 1 look holds to six apps and ends at the seventh', () => {
	assert.equal(step(ON, mine(6)).latch, true);
	assert.equal(step(ON, mine(7)).latch, false);
});

test('a second group with apps ends the Day 1 look', () => {
	assert.equal(step(ON, [...mine(2), { id: 'g1', count: 1, first: false }]).latch, false);
	// An empty second group does not
	assert.equal(step(ON, [...mine(2), { id: 'g1', count: 0, first: false }]).latch, true);
});

test('once ended, the Day 1 look stays ended', () => {
	assert.equal(step(OFF, mine(4)).latch, false);
	assert.equal(step(OFF, mine(1)).latch, false);
});

test('a frozen Desktop keeps the latch either way', () => {
	assert.equal(step(ON, mine(7), { frozen: true }).latch, true);
	assert.equal(step(OFF, mine(3), { frozen: true }).latch, false);
});

test('on a phone the latch is unchanged', () => {
	assert.equal(step(FRESH, mine(3), { phone: true }), FRESH);
	assert.equal(step(ON, mine(9), { phone: true }), ON);
	assert.equal(step(OFF, mine(1), { phone: true }), OFF);
});
