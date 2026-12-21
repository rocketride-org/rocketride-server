// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DAY 1 LAYOUT: the centred look of a Desktop with a few apps
// =============================================================================
//
// A Desktop with one group of up to six apps draws centred: a greeting that
// grows with the window, and the apps as a balanced grid of big cards
// (Details) or one row of big icons (Icons). Every size here is a pure
// function of the window, turned into inline px by the view, so nothing
// needs CSS clamp() or container units.
//
// The look is derived, never stored: the "Composed latch" decides it once per
// workspace and session (at four apps or fewer on a fresh load), keeps it
// while the Desktop still fits, and ends it for the session once a seventh
// app or a second group with apps arrives.
//
// This file is pure: no React, no DOM.

import { PLAN_CARD_WIDTH, PLAN_GAP } from '../billing/planBox';
import type { TileStyle } from './tileStyle';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * A value held between two bounds, in CSS clamp() order. Rounding with
 * Math.round matches CSS round(nearest) for positive values only, which is
 * all this file rounds.
 *
 * @param lo - The least value.
 * @param v - The preferred value.
 * @param hi - The greatest value.
 * @returns v, held between lo and hi (lo wins when they cross).
 */
export function clamp(lo: number, v: number, hi: number): number {
	return Math.max(lo, Math.min(v, hi));
}

/** The side padding the Day 1 column keeps on each side of the window, in px. */
const SIDE = 32;

/** Most apps the Day 1 look holds. */
const FIT_MAX = 6;

/** Most apps a fresh load starts in the Day 1 look with. */
const FRESH_LIMIT = 4;

/** A window this wide or narrower is a phone: no Day 1 look. */
export const PHONE_MAX = 600;

/** The least width the plan box is kept clear of from (narrower, the Day 1 column ignores it). */
const PLAN_ROOM_FROM = 1024;

// =============================================================================
// METRICS
// =============================================================================

/** The window-driven sizes every Day 1 size is built from, in px. */
export interface Day1Metrics {
	/** The big icon. */
	s: number;
	/** One Icons cell. */
	cell: number;
	/** The Icons gap. */
	gap: number;
	/** The widest the Day 1 column gets. */
	max: number;
	/** Above the greeting. */
	top: number;
	/** Between the greeting and the apps. */
	headGap: number;
}

/**
 * The Day 1 metrics for a window.
 *
 * @param w - The window's width.
 * @param h - The window's height.
 * @returns The metrics.
 */
export function d1Metrics(w: number, h: number): Day1Metrics {
	const m = Math.min(0.075 * w, 0.12 * h);
	return {
		s: clamp(72, m, 192),
		cell: clamp(112, m + 32, 224),
		gap: clamp(8, 0.006 * w, 16),
		max: Math.min(w - 2 * SIDE, Math.max(880, 0.76 * w), 1792),
		top: clamp(24, 0.22 * h - 96, 288),
		headGap: clamp(16, 0.04 * h, 56),
	};
}

/** The room the open plan box takes from the Day 1 column: the card, a 16px right inset, the gap, less the column's own side. */
export const DAY1_PLAN_ROOM = PLAN_CARD_WIDTH + 16 + PLAN_GAP - SIDE;

/**
 * The Day 1 column's width, kept clear of the open plan box.
 *
 * @param w - The window's width.
 * @param max - The column's widest ({@link Day1Metrics.max}).
 * @param planOpen - Whether the plan box is open beside it.
 * @returns The room the box takes (`plan`) and the column's width (`lay`).
 */
export function d1Lay(w: number, max: number, planOpen: boolean): { plan: number; lay: number } {
	const plan = planOpen && w >= PLAN_ROOM_FROM ? DAY1_PLAN_ROOM : 0;
	const lay = Math.min(max, Math.max(w - 2 * SIDE - 2 * plan, Math.min(640, w - 2 * SIDE - plan)));
	return { plan, lay };
}

/**
 * How many apps the Day 1 look holds at a window width.
 *
 * @param w - The window's width.
 * @param m - Its metrics.
 * @returns 1 to 6.
 */
export function composedFit(w: number, m: Day1Metrics): number {
	const wf = Math.min(w - 2 * SIDE, Math.max(Math.min(944, w) - 2 * SIDE, m.max));
	return Math.min(FIT_MAX, Math.max(1, Math.floor((wf + m.gap) / (m.cell + m.gap))));
}

/**
 * The balanced Details grid: as few rows as the cap allows, the apps spread
 * evenly over them (the last row starts at the left).
 *
 * @param n - How many apps.
 * @param w - The window's width (two a row under 1600px, else three).
 * @returns Columns, rows, and whether it is a lone app.
 */
export function balancedGrid(n: number, w: number): { cols: number; rows: number; solo: boolean } {
	const cap = w < 1600 ? 2 : 3;
	const rows = Math.ceil(n / cap);
	const cols = Math.ceil(n / rows);
	return { cols, rows, solo: n === 1 };
}

/**
 * The greeting's size, growing with the window in whole pixels.
 *
 * @param w - The window's width.
 * @param h - The window's height.
 * @returns 28 to 56.
 */
export function greetingFontPx(w: number, h: number): number {
	return Math.round(clamp(28, Math.min(0.024 * w, 0.044 * h), 56));
}

// =============================================================================
// LAYOUT
// =============================================================================

/** One Day 1 tile's size: a Details card, or an Icons cell. */
export type Day1TileSize =
	| { look: 'cards'; width: number; icon: number; pad: number; name: 'heading' | 'title' }
	| { look: 'icons'; width: number; icon: number };

/** Everything the view draws the Day 1 look with, in px. */
export interface Day1Layout {
	/** The greeting's font size. */
	greetingPx: number;
	/** Above the greeting. */
	padTop: number;
	/** Between the greeting and the apps. */
	headGap: number;
	/** Grid columns. */
	cols: number;
	/** Between columns. */
	colGap: number;
	/** Between rows. */
	rowGap: number;
	/** The grid's width. */
	blockW: number;
	/** How far left of centre the block sits to keep clear of the plan box (0 or less). */
	shift: number;
	/** Each tile's size. */
	tile: Day1TileSize;
}

/**
 * The Day 1 look for a window and a count of apps.
 *
 * @param i - The window's size, the count, whether the plan box is open, and the tile style.
 * @returns The layout.
 */
export function day1Layout(i: { w: number; h: number; n: number; planOpen: boolean; style: TileStyle }): Day1Layout {
	const { w, h, n, planOpen, style } = i;
	const m = d1Metrics(w, h);
	const { plan, lay } = d1Lay(w, m.max, planOpen);

	let cols: number;
	let colGap: number;
	let rowGap: number;
	let blockW: number;
	let tile: Day1TileSize;
	if (style === 'icons') {
		cols = n;
		const ic = Math.min(m.cell, (lay - (n - 1) * m.gap) / n);
		colGap = rowGap = m.gap;
		blockW = n * ic + (n - 1) * m.gap;
		tile = { look: 'icons', width: ic, icon: Math.min(m.s, ic - 32) };
	} else {
		const grid = balancedGrid(n, w);
		cols = grid.cols;
		colGap = clamp(12, 0.012 * w, 32);
		rowGap = clamp(8, 0.02 * h, 32);
		const pad = clamp(12, Math.min(0.014 * w, 0.024 * h), 40);
		const preferred = grid.solo ? clamp(480, 0.44 * w, 1040) : clamp(300, 0.25 * w + (3 - cols) * 0.05 * w, 680);
		const card = Math.min(preferred, (lay - (cols - 1) * colGap) / cols);
		const icon = Math.min(grid.solo ? 1.15 * m.s : clamp(64, Math.min(0.065 * w, 0.12 * h), 176), 0.3 * card);
		blockW = cols * card + (cols - 1) * colGap;
		tile = { look: 'cards', width: card, icon, pad, name: w >= 1600 && h >= 960 ? 'title' : 'heading' };
	}

	return {
		greetingPx: greetingFontPx(w, h),
		padTop: m.top,
		headGap: m.headGap,
		cols,
		colGap,
		rowGap,
		blockW,
		shift: Math.min(0, 0.5 * w - SIDE - plan - Math.max(blockW, 400) / 2),
		tile,
	};
}

// =============================================================================
// THE COMPOSED LATCH
// =============================================================================

/** One of the person's groups, as the latch sees it. */
export interface ComposedGroup {
	id: string;
	/** Its apps. */
	count: number;
	/** Whether it is My apps. */
	first: boolean;
}

/** The latch: undecided (null), on, or ended for the session. */
export interface ComposedState {
	latch: boolean | null;
}

/**
 * Whether a Desktop fits the Day 1 look: exactly one group with apps, and no
 * more apps than fit (and than the limit, when given).
 *
 * @param groups - The person's groups.
 * @param fit - How many apps the window holds ({@link composedFit}).
 * @param limit - A lower cap (a fresh load's).
 * @returns True when it fits.
 */
export function composedFits(groups: readonly ComposedGroup[], fit: number, limit?: number): boolean {
	const filled = groups.filter((group) => group.count > 0);
	if (filled.length !== 1) return false;
	const total = filled[0].count;
	return total <= Math.min(fit, limit ?? fit) && groups.every((group) => group.count <= fit);
}

/**
 * The latch after one look at the Desktop. A fresh latch decides at four apps
 * or fewer; an empty Desktop leaves it undecided (its apps may not have
 * arrived yet). Once on, it ends when the Desktop stops fitting, unless the
 * Desktop is frozen (being edited, searched or dragged in); once ended, it
 * stays ended. On a phone nothing changes.
 *
 * @param s - The latch now.
 * @param i - The groups, how many fit, whether the Desktop is frozen, and whether it is a phone.
 * @returns The latch next (the same object when unchanged).
 */
export function composedNext(s: ComposedState, i: { groups: readonly ComposedGroup[]; fit: number; frozen: boolean; phone: boolean }): ComposedState {
	if (i.phone) return s;
	if (s.latch === null) {
		if (!i.groups.some((group) => group.count > 0)) return s;
		return { latch: composedFits(i.groups, i.fit, FRESH_LIMIT) };
	}
	if (s.latch && !i.frozen && !composedFits(i.groups, i.fit)) return { latch: false };
	return s;
}
