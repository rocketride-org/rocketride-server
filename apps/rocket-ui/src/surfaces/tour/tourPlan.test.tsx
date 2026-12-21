// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Rocket Builder's tour, one per mode: the stops each mode shows on the screens that matter, and when a tour is due and
// what closing it records, walked through a new account, a first switch to Coder, a menu replay, and an older account.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { installFakeDom, type FakeElement } from '../../../../../packages/shell/src/util/testDom';
import type { IGuidedTourCard, IGuidedTourStop } from 'shell';
import type { RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY, isLegacy, keysOnClose, tourDue, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_APPS, BUILDER_CONNECT, BUILDER_FINISH, BUILDER_FINISH_CONNECT, BUILDER_IDEAS, BUILDER_PROMPT, BUILDER_SESSIONS as SESSIONS, BUILDER_SESSIONS_CLOSED as RAIL, CODER_FINISH, CODER_STOPS, OPEN_OVERLAY, isOnScreen, tourFor } from './tourStops';

type FirstUse = Set<string>;
const seenOf = (r: FirstUse): TourSeen => ({ app: r.has(APP_ID), builder: r.has(BUILDER_KEY), coder: r.has(CODER_KEY), replay: r.has(REPLAY_KEY) });
const close = (r: FirstUse, mode: RocketMode): void => Object.entries(keysOnClose(mode, seenOf(r))).forEach(([key, set]) => void (set ? r.add(key) : r.delete(key)));
/** The account menu's "Tour" on a current shell sets the replay key; on an older one it only clears the app's key. */
const menuTour = (r: FirstUse): void => void (r.delete(APP_ID), r.add(REPLAY_KEY));
const replay = (r: FirstUse): void => void r.delete(APP_ID);
const migrate = (r: FirstUse): void => void (isLegacy(seenOf(r)) && r.add(CODER_KEY));
const due = (r: FirstUse): string => `builder:${tourDue('builder', seenOf(r))} coder:${tourDue('coder', seenOf(r))}`;
const screen = (...shown: string[]): ((selector: string) => boolean) => shown.includes.bind(shown);

const MODE = '[data-rr-tour="mode-switch"]';
const ACCOUNT = '#rr-shell-sidebar [data-rr-tour="account"]';
const FULL = [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, SESSIONS, MODE, ACCOUNT];
const IDEAS_APPS = `${BUILDER_IDEAS}, ${BUILDER_APPS}`;
const CODER_IDS = CODER_STOPS.map((s) => s.id);
const SIDEBAR = CODER_STOPS.filter((s) => s.selector.startsWith('#rr-shell-sidebar')).map((s) => s.selector);
const MAIN = ['[data-rr-tour="editors"]', '[data-rr-tour="status-bar"]'];

/** Where an element of the stand-in page is: in view, in the closed drawer (hidden, off to the left), slid or half out of it, in the closed panel (no box), on the rail. */
type Place = 'shown' | 'drawer' | 'slid' | 'half' | 'panel' | 'rail';
const BOXES: Record<Place, FakeElement['rect']> = { shown: { left: 400, top: 200, width: 300, height: 40 }, drawer: { left: -320, top: 600, width: 320, height: 40 }, slid: { left: -320, top: 600, width: 320, height: 40 }, half: { left: -160, top: 600, width: 320, height: 40 }, panel: { left: 0, top: 0, width: 0, height: 0 }, rail: { left: 0, top: 60, width: 48, height: 40 } };
/** Runs `body` on a stand-in page where each selector matches one element at its place. */
function onPage<T>(page: Record<string, Place>, body: () => T): T {
	const dom = installFakeDom();
	for (const selector of [...CODER_STOPS.map((s) => s.selector), ...FULL, RAIL]) dom.document.targets.set(selector, []);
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
		['the compact drawer closed', 'builder', [BUILDER_PROMPT, BUILDER_IDEAS, MODE], ['builder-prompt', BUILDER_IDEAS, 'mode-switch'], BUILDER_FINISH],
		['a new account: the panel closed, the rail tab lit', 'builder', [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, RAIL, MODE, ACCOUNT], ['builder-prompt', 'builder-connect', BUILDER_IDEAS, RAIL, 'mode-switch', 'account'], BUILDER_FINISH_CONNECT],
		['the panel open: the list, though the rail tab shows', 'builder', [...FULL, RAIL], ['builder-prompt', 'builder-connect', BUILDER_IDEAS, SESSIONS, 'mode-switch', 'account'], BUILDER_FINISH_CONNECT],
		['"Your apps" too: one ideas stop covers both', 'builder', [...FULL, BUILDER_APPS], ['builder-prompt', 'builder-connect', IDEAS_APPS, SESSIONS, 'mode-switch', 'account'], BUILDER_FINISH_CONNECT],
		['Builder compact, drawer closed', 'builder', { ...placed('shown', [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, MODE]), ...placed('drawer', [SESSIONS, ACCOUNT]) }, ['builder-prompt', 'builder-connect', BUILDER_IDEAS, 'mode-switch'], BUILDER_FINISH_CONNECT],
		['Builder wide, panel closed', 'builder', { ...placed('shown', [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, MODE, ACCOUNT]), [SESSIONS]: 'panel', [RAIL]: 'rail' }, ['builder-prompt', 'builder-connect', BUILDER_IDEAS, RAIL, 'mode-switch', 'account'], BUILDER_FINISH_CONNECT],
		['Coder compact, drawer closed', 'coder', { ...placed('drawer', SIDEBAR), ...placed('shown', MAIN) }, ['editors', 'status-bar'], CODER_FINISH],
		['Coder, a stop not on the page yet is kept', 'coder', { [MAIN[0]]: 'shown' }, CODER_IDS, CODER_FINISH],
		['Coder, drawer open or wide', 'coder', placed('shown', [...SIDEBAR, ...MAIN]), CODER_IDS, CODER_FINISH],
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

test('the Builder tour cannot be skipped and its cards offer no way out; the Coder tour can, from its welcome card too', () => {
	const builder = tourFor('builder', screen(...FULL));
	assert.deepEqual([builder.skippable, builder.welcome.dismiss, builder.finish.dismiss], [false, undefined, undefined]);
	const coder = tourFor('coder', screen());
	assert.deepEqual([coder.skippable, coder.welcome.dismiss], [true, 'Skip the tour']);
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
		for (const press of [replay, menuTour]) {
			const r: FirstUse = new Set();
			close(r, 'builder');
			close(r, 'coder');
			press(r);
			assert.deepEqual([tourDue(mode, seenOf(r)), tourWaitsForStart(mode, seenOf(r))], [true, false], `${mode} ${press.name}`);
			close(r, mode);
			assert.deepEqual([due(r), r.has(REPLAY_KEY)], ['builder:false coder:false', false], `${mode} ${press.name}`);
		}
	}
	assert.equal(tourWaitsForStart('builder', { app: false, builder: false, coder: false, replay: true }), false, 'no tour seen yet: it opens at once');
	const r: FirstUse = new Set();
	close(r, 'builder');
	replay(r);
	close(r, 'builder');
	assert.equal(due(r), 'builder:false coder:true');
});

test('an account from before the split: Coder counts as seen, Builder shows once, a menu replay keeps Coder seen, and no other record is migrated', () => {
	const r: FirstUse = new Set([APP_ID]);
	assert.equal(due(r), 'builder:true coder:false');
	close(r, 'builder');
	assert.equal(due(r), 'builder:false coder:false');
	const replayed: FirstUse = new Set([APP_ID]);
	migrate(replayed);
	menuTour(replayed);
	close(replayed, 'builder');
	assert.deepEqual([replayed.has(CODER_KEY), due(replayed)], [true, 'builder:false coder:false']);
	for (const keys of [[], [BUILDER_KEY], [APP_ID, BUILDER_KEY], [APP_ID, CODER_KEY]]) {
		const other: FirstUse = new Set(keys);
		migrate(other);
		assert.deepEqual([...other].sort(), [...keys].sort());
	}
});

test('a tour waits for shell overlays and modal dialogs, but not for its own cards or the compact sidebar', () => {
	assert.ok(OPEN_OVERLAY.includes('[data-rr-overlay-root]') && OPEN_OVERLAY.includes('[aria-modal="true"]'));
	for (const own of ['.rr-tour-card', '.rr-tour-tip', '#rr-shell-sidebar']) assert.ok(OPEN_OVERLAY.includes(`:not(${own})`), own);
});
