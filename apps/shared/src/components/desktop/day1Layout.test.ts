// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Day 1 look (day1Layout.ts): the sizes at common
 * window sizes, the balanced grid, how many apps fit, and the Composed
 * latch. Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { balancedGrid, composedFit, composedNext, composedShows, d1Lay, d1Metrics, day1Layout, type ComposedState } from './day1Layout';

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

// =============================================================================
// THE COMPOSED LATCH
// =============================================================================

/** Groups from app counts: the first is My apps, the rest g1, g2... */
const gs = (...counts: number[]) => counts.map((n, at) => ({ id: at === 0 ? 'mine' : `g${at}`, n }));
const ON: ComposedState = { on: true, endedBy: null };
const OFF: ComposedState = { on: false, endedBy: null };

test('the Composed latch: starts at four apps or fewer, holds to six, a seventh ends it for good; frozen and phone keep it', () => {
	const cases: Array<[ComposedState, number[], { frozen?: boolean; phone?: boolean }, ComposedState]> = [
		[null, [5], {}, OFF],
		[null, [4], {}, ON],
		[null, [0], {}, null],
		[null, [], {}, null],
		[ON, [6], {}, ON],
		[ON, [7], {}, OFF],
		[ON, [2, 0], {}, ON],
		[OFF, [1], {}, OFF],
		[ON, [7], { frozen: true }, ON],
		[ON, [2, 1], { frozen: true }, ON],
		[null, [3], { phone: true }, null],
		[ON, [9], { phone: true }, ON],
	];
	for (const [state, counts, extra, want] of cases) {
		assert.deepEqual(composedNext(state, { groups: gs(...counts), frozen: !!extra.frozen, phone: !!extra.phone }), want, `${JSON.stringify(state)} ${counts} ${JSON.stringify(extra)}`);
	}
});

test('Day 1 comes back once the groups the person made that ended it are empty again', () => {
	const at = (s: ComposedState, ...counts: number[]) => composedNext(s, { groups: gs(...counts), frozen: false, phone: false });
	const ended = at(ON, 2, 1, 0);
	assert.deepEqual(ended, { on: false, endedBy: ['g1'] });
	assert.deepEqual(at(ended, 2, 1, 1), ended);
	assert.deepEqual(at(ended, 3, 0, 0), ON);
	assert.deepEqual(at(ended, 7, 0, 0), OFF);
});

test('Day 1 waits on another group the person made when the app moves there, and comes back once it is empty too', () => {
	const at = (s: ComposedState, ...counts: number[]) => composedNext(s, { groups: gs(...counts), frozen: false, phone: false });
	const ended = at(ON, 2, 1, 0);
	const moved = at(ended, 2, 0, 1);
	assert.deepEqual(moved, { on: false, endedBy: ['g2'] });
	assert.deepEqual(at(moved, 3, 0, 0), ON);
});

test('a seventh app in a group the person made ends Day 1 for the session: emptying that group does not bring it back', () => {
	const at = (s: ComposedState, ...counts: number[]) => composedNext(s, { groups: gs(...counts), frozen: false, phone: false });
	// Before the fix the latch waited on g1, and Day 1 came back at six apps once g1 was empty
	const ended = at(ON, 6, 1);
	assert.deepEqual(ended, OFF);
	assert.deepEqual(at(ended, 6, 0), OFF);
	// A latch already waiting on a group ends for the session when the apps reach seven
	assert.deepEqual(at({ on: false, endedBy: ['g1'] }, 5, 2), OFF);
});

test('a first day starts Day 1 with up to six apps at once; a reload only with four', () => {
	const first = (n: number, firstDay: boolean) => composedNext(null, { groups: gs(n), frozen: false, phone: false, firstDay });
	assert.deepEqual(first(6, true), ON);
	assert.deepEqual(first(6, false), OFF);
});

test('a narrow window draws the grid but keeps Day 1: wide again, it comes back', () => {
	const at = (s: ComposedState, w: number) => {
		const next = composedNext(s, { groups: gs(6), frozen: false, phone: false });
		return { next, shows: composedShows(next, { n: 6, fit: composedFit(w, d1Metrics(w, 800)), phone: false }) };
	};
	const wide = at(ON, 1440);
	assert.equal(wide.shows, true);
	const narrow = at(wide.next, 720);
	assert.deepEqual(narrow.next, ON);
	assert.equal(narrow.shows, false);
	assert.equal(at(narrow.next, 1440).shows, true);
});
