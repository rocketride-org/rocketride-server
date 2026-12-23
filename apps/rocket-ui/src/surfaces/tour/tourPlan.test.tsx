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
import type { IGuidedTourCard, IGuidedTourStop } from 'shell';
import type { RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, keysOnClose, keysOnRead, tourDue, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_FINISH, BUILDER_FINISH_CONNECT, BUILDER_IDEAS, BUILDER_PROMPT, BUILDER_SESSIONS as SESSIONS, BUILDER_SESSIONS_CLOSED as CLOSED, CODER_FINISH, CODER_STOPS, isOnScreen, setStartState, tourFor } from './tourStops';

type FirstUse = Set<string>;
const seenOf = (r: FirstUse): TourSeen => ({ app: r.has(APP_ID), builder: r.has(BUILDER_KEY), coder: r.has(CODER_KEY) });
/** The tour reads the record: what a read sets is written at once. */
const read = (r: FirstUse): void => keysOnRead(seenOf(r)).forEach((key) => void r.add(key));
const close = (r: FirstUse, mode: RocketMode): void => keysOnClose(mode).forEach((key) => void r.add(key));
/** The account menu's "Tour": it clears the app's key. */
const replay = (r: FirstUse): void => void r.delete(APP_ID);
const due = (r: FirstUse): string => `builder:${tourDue('builder', seenOf(r))} coder:${tourDue('coder', seenOf(r))}`;
const screen = (...shown: string[]): ((selector: string) => boolean) => shown.includes.bind(shown);

const RAIL = CLOSED[0];
const MODE = '[data-rr-tour="mode-switch"]';
const ACCOUNT = '#rr-shell-sidebar [data-rr-tour="account"]';
const FULL = [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, SESSIONS, MODE, ACCOUNT];
const CODER_IDS = CODER_STOPS.map((s) => s.id);

/** Where an element of the stand-in page is: in view, in the closed drawer (hidden, off to the left), slid or half out of it, in the closed panel (no box), on the rail. */
type Place = 'shown' | 'drawer' | 'slid' | 'half' | 'panel' | 'rail';
const BOXES: Record<Place, FakeElement['rect']> = { shown: { left: 400, top: 200, width: 300, height: 40 }, drawer: { left: -320, top: 600, width: 320, height: 40 }, slid: { left: -320, top: 600, width: 320, height: 40 }, half: { left: -160, top: 600, width: 320, height: 40 }, panel: { left: 0, top: 0, width: 0, height: 0 }, rail: { left: 0, top: 60, width: 48, height: 40 } };
/** Runs `body` on a stand-in page where each selector matches one element at its place. */
function onPage<T>(page: Record<string, Place>, body: () => T): T {
	const dom = installFakeDom();
	for (const selector of [...CODER_STOPS.map((s) => s.selector), ...FULL, ...CLOSED]) dom.document.targets.set(selector, []);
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

test('each mode shows the stops that are on screen, in order, and the finish card that fits', () => {
	// a stop's id, but the sessions and ideas stops by what they light
	const named = (stops: readonly IGuidedTourStop[]): string[] => stops.map((s) => (s.id === 'sessions' || s.id === 'builder-ideas' ? s.selector : s.id));
	const rows: Array<[string, RocketMode, string[] | Record<string, Place>, string[], IGuidedTourCard]> = [
		['Coder, nothing hidden', 'coder', [], CODER_IDS, CODER_FINISH],
		['Builder, full start screen', 'builder', FULL, ['builder-prompt', 'builder-connect', BUILDER_IDEAS, SESSIONS, 'mode-switch', 'account'], BUILDER_FINISH_CONNECT],
		['a model ready: no connect card', 'builder', [BUILDER_PROMPT, BUILDER_IDEAS, SESSIONS, MODE, ACCOUNT], ['builder-prompt', BUILDER_IDEAS, SESSIONS, 'mode-switch', 'account'], BUILDER_FINISH],
		['Builder compact, drawer closed', 'builder', { ...placed('shown', [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, MODE]), ...placed('drawer', [SESSIONS, ACCOUNT]) }, ['builder-prompt', 'builder-connect', BUILDER_IDEAS, 'mode-switch'], BUILDER_FINISH_CONNECT],
	];
	for (const [name, mode, page, ids, finish] of rows) {
		const tour = Array.isArray(page) ? tourFor(mode, screen(...page)) : onPage(page, () => tourFor(mode, isOnScreen));
		assert.deepEqual(named(tour.stops), ids, name);
		assert.equal(tour.finish, finish, name);
	}
});

test('an element in the closed drawer, or wholly off to the left as it slides shut, is not on screen; one partly in view is', () => {
	onPage({ [SESSIONS]: 'drawer', [MODE]: 'shown', [ACCOUNT]: 'slid', [RAIL]: 'half' }, () =>
		assert.deepEqual(
			[SESSIONS, MODE, ACCOUNT, RAIL].map((s) => isOnScreen(s)),
			[false, true, false, true]
		)
	);
});

test('both tours can be skipped from their welcome card', () => {
	assert.deepEqual([tourFor('builder', screen(...FULL)).welcome.dismiss, tourFor('coder', screen()).welcome.dismiss], ['Skip the tour', 'Skip the tour']);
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
