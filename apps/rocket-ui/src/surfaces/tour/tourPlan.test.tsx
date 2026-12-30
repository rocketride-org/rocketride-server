// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The RocketRide app's tour, one per mode: the stops each mode shows on the screens that matter, and when a tour is due and
// what closing it records, walked through a new account, a first switch to Coder, a menu replay, and an older account.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { installFakeDom, type FakeElement } from '../../../../../packages/shell/src/util/testDom';
import type { RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, CODER_TOUR_ENABLED, isReplayOf, keysOnClose, keysOnRead, modeHasTour, recordReader, tourDue as tourDueNow, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_KEPT, BUILDER_NAV, BUILDER_PROMPT, BUILDER_SESSIONS as SESSIONS, BUILDER_TRAY_OPEN, CODER_FINISH, CODER_STOPS, COMPACT_MENU, builderStops, coderTour, isOnScreen, keptTarget, setStartState, startIsIdle } from './tourStops';

type FirstUse = Set<string>;
/** The rules with Coder's tour on, as they are when it is back; the switch itself has its own test. */
const tourDue = (mode: RocketMode, seen: TourSeen): boolean => tourDueNow(mode, seen, true);
const seenOf = (r: FirstUse): TourSeen => ({ app: r.has(APP_ID), builder: r.has(BUILDER_KEY), coder: r.has(CODER_KEY) });
/** The tour reads the record: what a read sets is written at once. */
const read = (r: FirstUse): void => keysOnRead(seenOf(r)).forEach((key) => void r.add(key));
const close = (r: FirstUse, mode: RocketMode): void => keysOnClose(mode).forEach((key) => void r.add(key));
/** The account menu's "Tour": it clears the app's key. */
const replay = (r: FirstUse): void => void r.delete(APP_ID);
const due = (r: FirstUse): string => `builder:${tourDue('builder', seenOf(r))} coder:${tourDue('coder', seenOf(r))}`;

const RAIL = BUILDER_KEPT[2];
const MODE = '[data-rr-tour="mode-switch"]';
const ACCOUNT = '#rr-shell-sidebar [data-rr-tour="account"]';
const BOX = `${BUILDER_PROMPT} textarea`;
const FULL = [BUILDER_PROMPT, BOX, BUILDER_CONNECT, BUILDER_TRAY_OPEN, MODE, ACCOUNT, ...BUILDER_KEPT];
const CODER_IDS = CODER_STOPS.map((s) => s.id);

/** Where an element of the stand-in page is: in view, in the closed drawer (hidden, off to the left), slid or half out of it, in the closed panel (no box), on the rail. */
type Place = 'shown' | 'drawer' | 'slid' | 'half' | 'panel' | 'rail';
const BOXES: Record<Place, FakeElement['rect']> = { shown: { left: 400, top: 200, width: 300, height: 40 }, drawer: { left: -320, top: 600, width: 320, height: 40 }, slid: { left: -320, top: 600, width: 320, height: 40 }, half: { left: -160, top: 600, width: 320, height: 40 }, panel: { left: 0, top: 0, width: 0, height: 0 }, rail: { left: 0, top: 60, width: 48, height: 40 } };
/** Runs `body` on a stand-in page where each selector matches one element at its place. */
function onPage<T>(page: Record<string, Place>, body: () => T): T {
	const dom = installFakeDom();
	for (const selector of [...CODER_STOPS.map((s) => s.selector), ...FULL]) dom.document.targets.set(selector, []);
	for (const [selector, place] of Object.entries(page)) {
		const el = dom.document.createElement('div');
		Object.assign(el, { rect: BOXES[place] });
		if (place === 'drawer') el.style.visibility = 'hidden';
		dom.document.targets.set(selector, [el]);
	}
	try {
		return body();
	} finally {
		dom.uninstall();
	}
}
const placed = (place: Place, selectors: string[]): Record<string, Place> => Object.fromEntries(selectors.map((s) => [s, place]));

test('Coder keeps its seven stops and its two cards', () => {
	const tour = onPage({}, coderTour);
	assert.deepEqual([tour.stops.map((s) => s.id), tour.finish, tour.welcome.dismiss], [CODER_IDS, CODER_FINISH, 'Skip the tour']);
});

test('Builder shows three stops at most, each only while its thing is on view; the last points at the menu button on a narrow window', () => {
	// the stops that would show, and what the last one points at
	const shown = (): string[] => [
		...builderStops(() => false)
			.filter((s) => s.when?.() !== false)
			.map((s) => s.id),
		keptTarget() ? (BUILDER_KEPT.find(isOnScreen) ?? '') : 'nothing',
	];
	const start = [BUILDER_PROMPT, BOX];
	const rows: Array<[string, Record<string, Place>, string[]]> = [
		['no model connected', placed('shown', [...start, BUILDER_CONNECT, BUILDER_NAV, SESSIONS]), ['builder-connect', 'builder-prompt', 'builder-kept', BUILDER_NAV]],
		['a model ready: no connect stop', placed('shown', [...start, BUILDER_NAV]), ['builder-prompt', 'builder-kept', BUILDER_NAV]],
		['a chat on view (a replay from the menu): only where things are kept', placed('shown', [BUILDER_NAV, ACCOUNT]), ['builder-kept', BUILDER_NAV]],
		['sidebar collapsed to its rail', { ...placed('shown', start), [RAIL]: 'rail' }, ['builder-prompt', 'builder-kept', RAIL]],
		['narrow window, drawer closed: the menu button', { ...placed('shown', [...start, COMPACT_MENU]), ...placed('drawer', [BUILDER_NAV, SESSIONS, ACCOUNT]) }, ['builder-prompt', 'builder-kept', COMPACT_MENU]],
	];
	for (const [name, page, want] of rows) assert.deepEqual(onPage(page, shown), want, name);
});

test('a first Builder tour opens only on an idle start screen: a box on view with no text, the model tray closed', () => {
	const idle = (page: Record<string, Place>, text = ''): boolean =>
		onPage(page, () => {
			for (const el of document.querySelectorAll(BOX)) Object.assign(el, { value: text });
			return startIsIdle();
		});
	const start = placed('shown', [BUILDER_PROMPT, BOX]);
	assert.deepEqual([idle(start), idle(start, 'A habit tr'), idle({ ...start, [BUILDER_TRAY_OPEN]: 'shown' }), idle({}), idle(placed('panel', [BUILDER_PROMPT, BOX]))], [true, false, false, false, false]);
});

test('an element in the closed drawer, or wholly off to the left as it slides shut, is not on screen; one partly in view is', () => {
	onPage({ [SESSIONS]: 'drawer', [MODE]: 'shown', [ACCOUNT]: 'slid', [RAIL]: 'half' }, () =>
		assert.deepEqual(
			[SESSIONS, MODE, ACCOUNT, RAIL].map((s) => isOnScreen(s)),
			[false, true, false, true]
		)
	);
});

// Flags are (app, builder, coder). Each cell: nothing to show, a first tour (Builder's waits for a start screen), or a replay.
test('the rules, cell by cell: what each record shows in each mode, what its first read sets, and what a close or the menu leaves', () => {
	const KEYS = [APP_ID, BUILDER_KEY, CODER_KEY];
	const record = (flags: string): FirstUse => new Set(KEYS.filter((_, i) => flags[i] === '1'));
	const flagsOf = (r: FirstUse): string => KEYS.map((key) => (r.has(key) ? '1' : '0')).join('');
	const cell = (mode: RocketMode, r: FirstUse): string => {
		const seen = seenOf(r);
		if (!tourDue(mode, seen)) return 'none';
		return isReplayOf(mode, seen) ? 'replay' : tourWaitsForStart(mode, seen) ? 'first, waits' : 'first';
	};
	const after = (flags: string, act: (r: FirstUse) => void): string => {
		const r = record(flags);
		act(r);
		return flagsOf(r);
	};
	// flags | in Builder | in Coder | after its first read | then Builder closed | then Coder closed | then the menu's Tour
	const rows: Array<[string, string, string, string, string, string, string]> = [
		['000', 'first, waits', 'first', '000', '110', '101', '000'],
		['100', 'first, waits', 'none', '101', '111', '101', '001'],
		['110', 'none', 'first', '110', '110', '111', '010'],
		['101', 'first, waits', 'none', '101', '111', '101', '001'],
		['111', 'none', 'none', '111', '111', '111', '011'],
		// pressed in this visit: a replay where that mode was seen, a first tour where it was not; found at load: put back
		['010', 'replay', 'first', '110', '110', '111', '010'],
		['001', 'first, waits', 'replay', '101', '111', '101', '001'],
		['011', 'replay', 'replay', '111', '111', '111', '011'],
	];
	for (const [flags, builder, coder, onRead, closedBuilder, closedCoder, menu] of rows) {
		const got = [
			cell('builder', record(flags)),
			cell('coder', record(flags)),
			after(flags, read),
			after(onRead, (r) => close(r, 'builder')),
			after(onRead, (r) => close(r, 'coder')),
			after(onRead, replay),
		];
		assert.deepEqual(got, [builder, coder, onRead, closedBuilder, closedCoder, menu], flags);
		// a closed tour is not due again in its mode, and a close never undoes the other mode's mark
		assert.deepEqual([cell('builder', record(closedBuilder)), cell('coder', record(closedCoder))], ['none', 'none'], flags);
	}

	// a close half written (APP_ID first) looks like a record from before the split: only the page's first read may say so
	const page = recordReader();
	assert.deepEqual([page(seenOf(record('000'))), page(seenOf(record('100')))], [[], []], 'a half-written close is not an older account');
	// a replay mark found at load is put back and nothing opens; pressed later in the same visit, it plays
	const visit = recordReader();
	const left = record('011');
	visit(seenOf(left)).forEach((key) => void left.add(key));
	assert.equal(due(left), 'builder:false coder:false', 'a replay mark found at load does not open');
	replay(left);
	assert.deepEqual([visit(seenOf(left)), cell('builder', left)], [[], 'replay'], 'the menu, pressed in this visit, replays');
});

test('each tour shows once: Builder first, waiting for the start screen; Coder on the first switch, or later for an account that started there', () => {
	const r: FirstUse = new Set();
	assert.deepEqual([due(r), tourWaitsForStart('builder', seenOf(r))], ['builder:true coder:true', true]);
	close(r, 'builder');
	assert.deepEqual([due(r), tourWaitsForStart('coder', seenOf(r))], ['builder:false coder:true', false], 'a Builder tour closed does not hold back Coder');
	close(r, 'coder');
	assert.equal(due(r), 'builder:false coder:false');
	const coderFirst: FirstUse = new Set();
	close(coderFirst, 'coder');
	assert.equal(due(coderFirst), 'builder:true coder:false');
});

test("Coder's tour is put away: with the switch off it is never due, first visit or menu replay, and Coder has no tour to offer", () => {
	assert.equal(CODER_TOUR_ENABLED, false);
	const first: TourSeen = { app: false, builder: false, coder: false };
	const replayed: TourSeen = { app: false, builder: true, coder: true };
	assert.deepEqual([tourDueNow('coder', first), tourDueNow('coder', replayed), modeHasTour('coder')], [false, false, false]);
	assert.deepEqual([tourDueNow('builder', first), tourDueNow('builder', replayed), modeHasTour('builder')], [true, true, true], 'Builder is as it was');
});

test("the menu's Tour replays the mode on screen at once, then it is seen again; a Builder replay leaves a first Coder tour to come", () => {
	for (const mode of ['builder', 'coder'] as const) {
		const r: FirstUse = new Set();
		close(r, 'builder');
		close(r, 'coder');
		replay(r);
		assert.deepEqual([tourDue(mode, seenOf(r)), tourWaitsForStart(mode, seenOf(r))], [true, false], mode);
		close(r, mode);
		assert.equal(due(r), 'builder:false coder:false', mode);
	}
	const r: FirstUse = new Set();
	close(r, 'builder');
	replay(r);
	close(r, 'builder');
	assert.equal(due(r), 'builder:false coder:true');
});

test('an account from before the split: Coder counts as seen, and Builder shows once', () => {
	const r: FirstUse = new Set([APP_ID]);
	assert.equal(due(r), 'builder:true coder:false');
	read(r);
	close(r, 'builder');
	assert.equal(due(r), 'builder:false coder:false');
});

test("an account from before the split keeps Coder seen when the menu's Tour replays Builder before its first Builder tour", () => {
	const r: FirstUse = new Set([APP_ID]);
	read(r);
	replay(r);
	close(r, 'builder');
	assert.equal(due(r), 'builder:false coder:false');
});

test('a new account gets nothing on read: Coder stays unseen after its first Builder tour', () => {
	const r: FirstUse = new Set();
	read(r);
	close(r, 'builder');
	read(r);
	assert.equal(due(r), 'builder:false coder:true');
});

test('the start-screen signal: none on view, then loading, then settled; a settled screen counts while another loads', async () => {
	const { useStartView } = await import('./tourStops');
	const view = (): string => {
		let seen = '';
		const Probe = (): null => {
			seen = useStartView();
			return null;
		};
		renderToStaticMarkup(React.createElement(Probe));
		return seen;
	};
	const [a, b] = [{}, {}];
	assert.equal(view(), 'none');
	setStartState(a, 'loading');
	assert.equal(view(), 'loading');
	setStartState(b, 'settled');
	assert.equal(view(), 'settled');
	setStartState(b, null);
	setStartState(a, null);
	assert.equal(view(), 'none');
});
