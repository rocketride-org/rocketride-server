// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// Rocket Builder's tour, one per mode: which stops each mode's tour shows
// (tourFor, builderStops), and when a tour is due and what closing it
// records (tourDue, tourWaitsForStart, tourKeysToMark), walked through the
// journeys that matter: a new account, a first switch to Coder, a replay
// from the account menu, and an account from before the split.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY, closedHoldsBack, isLegacy, isReplay, tourDue, tourKeysToClear, tourKeysToMark, tourKeysToReset, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_APPS, BUILDER_CONNECT, BUILDER_FINISH, BUILDER_FINISH_CONNECT, BUILDER_IDEAS, BUILDER_PROMPT, BUILDER_SESSIONS, BUILDER_SESSIONS_CLOSED, CODER_FINISH, CODER_STOPS, CODER_WELCOME, OPEN_OVERLAY, builderFinish, builderStops, isOnScreen, tourFor } from './tourStops';

// =============================================================================
// HELPERS
// =============================================================================

/** A first-use record as a set of keys that are true. */
type FirstUse = Set<string>;

/** The keys the plan reads from a record. */
function seenOf(record: FirstUse): TourSeen {
	return { app: record.has(APP_ID), builder: record.has(BUILDER_KEY), coder: record.has(CODER_KEY), replay: record.has(REPLAY_KEY) };
}

/** Closes a mode's tour: sets and clears the keys the plan says to. */
function close(record: FirstUse, mode: RocketMode): void {
	const seen = seenOf(record);
	for (const key of tourKeysToMark(mode, seen)) record.add(key);
	for (const key of tourKeysToClear(seen)) record.delete(key);
}

/** The account menu's "Tour" on a current shell: clears the app's own key and sets the replay key. */
function menuTour(record: FirstUse): void {
	record.delete(APP_ID);
	record.add(REPLAY_KEY);
}

/** What the tour does once the record is read for an account from before the split. */
function migrate(record: FirstUse): void {
	if (isLegacy(seenOf(record))) record.add(CODER_KEY);
}

/** The account menu's "Tour": clears the app's own key, as useTourMenu's replay does. */
function replay(record: FirstUse): void {
	record.delete(APP_ID);
}

/** A screen where the given selectors are on view. */
function screen(...shown: string[]): (selector: string) => boolean {
	return (selector) => shown.includes(selector);
}

const SESSIONS = BUILDER_SESSIONS;
const MODE = '[data-rr-tour="mode-switch"]';
const ACCOUNT = '#rr-shell-sidebar [data-rr-tour="account"]';
const FULL = [BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, SESSIONS, MODE, ACCOUNT];

// =============================================================================
// STOPS BY MODE
// =============================================================================

test('Coder mode keeps its seven stops and cards while none of them is hidden', () => {
	const tour = tourFor('coder', screen(), () => false);
	assert.deepEqual(tour.stops, CODER_STOPS);
	assert.deepEqual(
		tour.stops.map((s) => s.id),
		['home', 'toolbar', 'sidebar', 'editors', 'docs', 'account', 'status-bar']
	);
	assert.equal(tour.welcome, CODER_WELCOME);
	assert.equal(tour.finish, CODER_FINISH);
});

test('Builder mode on a full start screen: six stops, in order, with its own cards', () => {
	const tour = tourFor('builder', screen(...FULL));
	assert.deepEqual(
		tour.stops.map((s) => s.id),
		['builder-prompt', 'builder-connect', 'builder-ideas', 'sessions', 'mode-switch', 'account']
	);
	assert.equal(tour.finish, BUILDER_FINISH_CONNECT);
	assert.equal(tour.finish.action, 'Connect a model');
});

test('with a model ready (no connect card) the finish card leads to the prompt box', () => {
	const tour = tourFor('builder', screen(BUILDER_PROMPT, BUILDER_IDEAS, SESSIONS, MODE, ACCOUNT));
	assert.deepEqual(
		tour.stops.map((s) => s.id),
		['builder-prompt', 'builder-ideas', 'sessions', 'mode-switch', 'account']
	);
	assert.equal(tour.finish, BUILDER_FINISH);
	assert.equal(tour.finish.action, 'Start building');
});

test('Builder mode leaves out what is not on screen (no connect card, the compact drawer closed)', () => {
	const ids = builderStops(screen(BUILDER_PROMPT, BUILDER_IDEAS, MODE)).map((s) => s.id);
	assert.deepEqual(ids, ['builder-prompt', 'builder-ideas', 'mode-switch']);
});

test('a new account opens Builder with the panel closed: the sessions stop lights the Agent tab that opens it', () => {
	const stops = builderStops(screen(BUILDER_PROMPT, BUILDER_CONNECT, BUILDER_IDEAS, BUILDER_SESSIONS_CLOSED, MODE, ACCOUNT));
	assert.deepEqual(
		stops.map((s) => s.id),
		['builder-prompt', 'builder-connect', 'builder-ideas', 'sessions', 'mode-switch', 'account']
	);
	const sessions = stops.find((s) => s.id === 'sessions');
	assert.equal(sessions?.selector, BUILDER_SESSIONS_CLOSED);
	assert.match(sessions?.text ?? '', /^Each chat is a session\. They are in the Agent panel/);
});

test('with the panel open the sessions stop lights the list itself, though the Agent tab shows too', () => {
	const sessions = builderStops(screen(...FULL, BUILDER_SESSIONS_CLOSED)).find((s) => s.id === 'sessions');
	assert.equal(sessions?.selector, BUILDER_SESSIONS);
});

test('the Builder tour cannot be skipped and its welcome card offers no way out', () => {
	const tour = tourFor('builder', screen(...FULL));
	assert.equal(tour.skippable, false);
	assert.equal(tour.welcome.dismiss, undefined);
	assert.equal(tour.finish.dismiss, undefined);
});

test('the Coder tour can be skipped, from its welcome card too', () => {
	const tour = tourFor('coder', screen(), () => false);
	assert.equal(tour.skippable, true);
	assert.equal(tour.welcome.dismiss, 'Skip the tour');
});

test('with "Your apps" on screen the ideas stop covers both, and the count stays at six', () => {
	const stops = builderStops(screen(...FULL, BUILDER_APPS));
	assert.equal(stops.length, 6);
	const ideas = stops.find((s) => s.id === 'builder-ideas');
	assert.ok(ideas);
	assert.ok(ideas.selector.includes(BUILDER_IDEAS) && ideas.selector.includes(BUILDER_APPS));
});

test('Builder welcomes people to RocketRide; Coder says what Coder is', () => {
	assert.equal(tourFor('builder', screen(...FULL)).welcome.title, 'Welcome to RocketRide');
	const coder = tourFor('coder', screen(), () => false).welcome;
	assert.equal(coder.title, 'This is Coder');
	assert.match(coder.text, /files, the pipeline canvas, the code editor and developer tools/);
});

test('the starting points stop says what a starting point does, with or without "Your apps"', () => {
	const ideas = builderStops(screen(...FULL)).find((s) => s.id === 'builder-ideas');
	assert.equal(ideas?.title, 'Starting points');
	assert.equal(ideas?.text, 'Pick one to start a sentence in the box, then finish it in your own words.');
	const withApps = builderStops(screen(...FULL, BUILDER_APPS)).find((s) => s.id === 'builder-ideas');
	assert.equal(withApps?.title, 'Starting points and your apps');
	assert.equal(withApps?.text, 'Start a sentence here, or open an app you have already made.');
});

test('the mode stop says what Coder gives access to', () => {
	const mode = builderStops(screen(...FULL)).find((s) => s.id === 'mode-switch');
	assert.equal(mode?.title, 'Builder and Coder modes');
	assert.equal(mode?.text, 'Switch to Coder for access to workspace files, pipeline canvas, dev tools, and code editor.');
});

test('Builder copy: sentence case, no em dashes, short', () => {
	const tour = tourFor('builder', screen(...FULL, BUILDER_APPS));
	const stops = [...tour.stops, ...builderStops(screen(BUILDER_SESSIONS_CLOSED))];
	for (const text of [...stops.flatMap((s) => [s.title, s.text]), tour.welcome.title, tour.welcome.text, tour.finish.title, tour.finish.text]) {
		assert.ok(!text.includes('\u2014'), text);
		assert.ok(text.length <= 100, text);
	}
	for (const s of stops) assert.equal(s.selector.includes('aria-label'), false, s.id);
});

// =============================================================================
// SEEN KEYS
// =============================================================================

test('a new account sees the Builder tour once, waiting for the start screen', () => {
	const record: FirstUse = new Set();
	assert.equal(tourDue('builder', seenOf(record)), true);
	assert.equal(tourWaitsForStart('builder', seenOf(record)), true);
	close(record, 'builder');
	assert.equal(tourDue('builder', seenOf(record)), false);
});

test('the first switch to Coder shows the Coder tour once; switching back shows nothing', () => {
	const record: FirstUse = new Set();
	close(record, 'builder');
	assert.equal(tourDue('coder', seenOf(record)), true);
	assert.equal(tourWaitsForStart('coder', seenOf(record)), false);
	close(record, 'coder');
	assert.equal(tourDue('coder', seenOf(record)), false);
	assert.equal(tourDue('builder', seenOf(record)), false);
});

test('an account that starts in Coder later sees the Builder tour on its first Builder visit', () => {
	const record: FirstUse = new Set();
	close(record, 'coder');
	assert.equal(tourDue('builder', seenOf(record)), true);
	close(record, 'builder');
	assert.equal(tourDue('builder', seenOf(record)), false);
});

test('the account menu replays the tour for the mode on screen, at once, then it is seen again', () => {
	for (const mode of ['builder', 'coder'] as const) {
		const record: FirstUse = new Set();
		close(record, 'builder');
		close(record, 'coder');
		replay(record);
		assert.equal(isReplay(seenOf(record)), true);
		assert.equal(tourDue(mode, seenOf(record)), true, mode);
		assert.equal(tourWaitsForStart(mode, seenOf(record)), false, mode);
		close(record, mode);
		assert.equal(tourDue('builder', seenOf(record)), false);
		assert.equal(tourDue('coder', seenOf(record)), false);
	}
});

test('a replay in Builder before Coder was ever visited leaves the first Coder tour still to come', () => {
	const record: FirstUse = new Set();
	close(record, 'builder');
	replay(record);
	close(record, 'builder');
	assert.equal(tourDue('coder', seenOf(record)), true);
});

test('an account from before the split: Coder counts as seen, Builder shows once', () => {
	const record: FirstUse = new Set([APP_ID]);
	assert.equal(tourDue('coder', seenOf(record)), false);
	assert.equal(tourDue('builder', seenOf(record)), true);
	close(record, 'builder');
	assert.equal(tourDue('builder', seenOf(record)), false);
	assert.equal(tourDue('coder', seenOf(record)), false);
});

test("the menu's Tour on an account that has seen no tour yet opens at once, without waiting for a start screen", () => {
	const record: FirstUse = new Set();
	menuTour(record);
	assert.equal(isReplay(seenOf(record)), true);
	assert.equal(tourDue('builder', seenOf(record)), true);
	assert.equal(tourWaitsForStart('builder', seenOf(record)), false);
	close(record, 'builder');
	assert.equal(record.has(REPLAY_KEY), false);
	assert.equal(tourDue('builder', seenOf(record)), false);
});

test('an account from before the split keeps Coder seen through a replay from the menu', () => {
	const record: FirstUse = new Set([APP_ID]);
	migrate(record);
	assert.equal(record.has(CODER_KEY), true);
	menuTour(record);
	close(record, 'builder');
	assert.equal(tourDue('coder', seenOf(record)), false);
	assert.equal(tourDue('builder', seenOf(record)), false);
});

test('the migration leaves every other record as it is', () => {
	for (const keys of [[], [BUILDER_KEY], [APP_ID, BUILDER_KEY], [APP_ID, CODER_KEY]]) {
		const record: FirstUse = new Set(keys);
		migrate(record);
		assert.deepEqual([...record].sort(), [...keys].sort());
	}
});

test('a Builder tour closed while Coder is on screen does not hold back the Coder tour', () => {
	assert.equal(closedHoldsBack('builder', 'coder'), false);
	assert.equal(closedHoldsBack('builder', 'builder'), true);
	assert.equal(closedHoldsBack(null, 'coder'), false);
	const record: FirstUse = new Set();
	close(record, 'builder');
	assert.equal(tourDue('coder', seenOf(record)), true);
});

test('the Builder finish card follows the connect card: it leads to the prompt box once a model is connected', () => {
	assert.equal(builderFinish(screen(...FULL)), BUILDER_FINISH_CONNECT);
	assert.equal(builderFinish(screen(BUILDER_PROMPT, BUILDER_IDEAS)), BUILDER_FINISH);
});

test('a tour waits for shell overlays and modal dialogs, but not for its own cards or the compact sidebar', () => {
	assert.ok(OPEN_OVERLAY.includes('[data-rr-overlay-root]'));
	assert.ok(OPEN_OVERLAY.includes('[aria-modal="true"]'));
	for (const own of ['.rr-tour-card', '.rr-tour-tip', '#rr-shell-sidebar']) assert.ok(OPEN_OVERLAY.includes(`:not(${own})`), own);
});

// =============================================================================
// COMPACT LAYOUT (the sidebar is a drawer, hidden while closed)
// =============================================================================

/** An element on a fake page: its box and its computed visibility. */
interface FakeElement {
	box: { left: number; top: number; width: number; height: number };
	visibility: 'visible' | 'hidden';
}

/** An element in view. */
const shown: FakeElement = { box: { left: 400, top: 200, width: 300, height: 40 }, visibility: 'visible' };
/** An element in the closed compact drawer: it keeps its box, off to the left, and is hidden. */
const inClosedDrawer: FakeElement = { box: { left: -320, top: 600, width: 320, height: 40 }, visibility: 'hidden' };

/**
 * Runs `body` with `document` and `getComputedStyle` standing in for a page
 * where each selector matches the given elements, then puts the globals back.
 */
function onPage(page: Record<string, FakeElement[]>, body: () => void): void {
	const g = globalThis as Record<string, unknown>;
	const saved = { document: g.document, getComputedStyle: g.getComputedStyle };
	g.document = {
		querySelectorAll: (selector: string) => (page[selector] ?? []).map((el) => ({ el, getBoundingClientRect: () => ({ ...el.box, right: el.box.left + el.box.width, bottom: el.box.top + el.box.height }) })),
	};
	g.getComputedStyle = (node: { el: FakeElement }) => ({ visibility: node.el.visibility });
	try {
		body();
	} finally {
		for (const [key, value] of Object.entries(saved)) {
			if (value === undefined) delete g[key];
			else g[key] = value;
		}
	}
}

/** Coder's stops that live in the sidebar. */
const CODER_SIDEBAR = CODER_STOPS.filter((s) => s.selector.startsWith('#rr-shell-sidebar')).map((s) => s.selector);
/** Coder's stops outside it. */
const CODER_MAIN = ['[data-rr-tour="editors"]', '[data-rr-tour="status-bar"]'];

test('an element hidden in the closed compact drawer is not on screen, though it has a size', () => {
	onPage({ [SESSIONS]: [inClosedDrawer], [MODE]: [shown] }, () => {
		assert.equal(isOnScreen(SESSIONS), false);
		assert.equal(isOnScreen(MODE), true);
	});
});

test('an element of the drawer still sliding shut is not on screen once it is wholly off to the left', () => {
	const slidOut: FakeElement = { box: { left: -320, top: 600, width: 320, height: 40 }, visibility: 'visible' };
	const halfOut: FakeElement = { box: { left: -160, top: 600, width: 320, height: 40 }, visibility: 'visible' };
	onPage({ [SESSIONS]: [slidOut], [ACCOUNT]: [halfOut] }, () => {
		assert.equal(isOnScreen(SESSIONS), false);
		assert.equal(isOnScreen(ACCOUNT), true, 'an element still partly in view counts');
	});
});

test('Builder in the compact layout with the drawer closed leaves out Your sessions and Settings', () => {
	onPage({ [BUILDER_PROMPT]: [shown], [BUILDER_CONNECT]: [shown], [BUILDER_IDEAS]: [shown], [MODE]: [shown], [SESSIONS]: [inClosedDrawer], [ACCOUNT]: [inClosedDrawer] }, () => {
		const tour = tourFor('builder', isOnScreen);
		assert.deepEqual(
			tour.stops.map((s) => s.id),
			['builder-prompt', 'builder-connect', 'builder-ideas', 'mode-switch']
		);
	});
});

/** An element in the closed workbench panel (display: none): no box at all. */
const inClosedPanel: FakeElement = { box: { left: 0, top: 0, width: 0, height: 0 }, visibility: 'visible' };
/** The rail's Agent tab: always on view. */
const railTab: FakeElement = { box: { left: 0, top: 60, width: 48, height: 40 }, visibility: 'visible' };

test('Builder on a wide window with the panel closed (a new account) keeps Your sessions, on the Agent tab', () => {
	onPage({ [BUILDER_PROMPT]: [shown], [BUILDER_CONNECT]: [shown], [BUILDER_IDEAS]: [shown], [MODE]: [shown], [SESSIONS]: [inClosedPanel], [BUILDER_SESSIONS_CLOSED]: [railTab], [ACCOUNT]: [shown] }, () => {
		const stops = tourFor('builder', isOnScreen).stops;
		assert.deepEqual(
			stops.map((s) => s.id),
			['builder-prompt', 'builder-connect', 'builder-ideas', 'sessions', 'mode-switch', 'account']
		);
		assert.equal(stops[3].selector, BUILDER_SESSIONS_CLOSED);
	});
});

test('Coder in the compact layout with the drawer closed leaves out the sidebar stops', () => {
	const page: Record<string, FakeElement[]> = {};
	for (const selector of CODER_SIDEBAR) page[selector] = [inClosedDrawer];
	for (const selector of CODER_MAIN) page[selector] = [shown];
	onPage(page, () => {
		assert.deepEqual(
			tourFor('coder', isOnScreen).stops.map((s) => s.id),
			['editors', 'status-bar']
		);
	});
});

test('Coder keeps a stop whose element is not on the page yet: the tour waits for it and passes it over itself', () => {
	onPage({ [CODER_MAIN[0]]: [shown] }, () => {
		assert.deepEqual(tourFor('coder', isOnScreen).stops, CODER_STOPS.filter((s) => s.id !== 'home'));
	});
});

test('Coder with the sidebar panel closed has no home button, so the tour starts on its modules', () => {
	const home = CODER_STOPS.find((s) => s.id === 'home')!.selector;
	const page: Record<string, FakeElement[]> = {};
	for (const selector of [...CODER_SIDEBAR, ...CODER_MAIN]) if (selector !== home) page[selector] = [shown];
	onPage(page, () => {
		const stops = tourFor('coder', isOnScreen).stops;
		assert.equal(stops[0].id, 'toolbar');
		assert.deepEqual(stops.map((s) => s.id), ['toolbar', 'sidebar', 'editors', 'docs', 'account', 'status-bar']);
	});
});

test('Coder with the drawer open, or on a wide window, keeps all seven stops', () => {
	const page: Record<string, FakeElement[]> = {};
	for (const selector of [...CODER_SIDEBAR, ...CODER_MAIN]) page[selector] = [shown];
	onPage(page, () => {
		assert.deepEqual(tourFor('coder', isOnScreen).stops, CODER_STOPS);
	});
});

// =============================================================================
// RESET (the browser console's __rrTour.reset())
// =============================================================================

/** Clears the keys a reset clears (written as false, which reads as unset). */
function reset(record: FirstUse): void {
	for (const key of tourKeysToReset()) record.delete(key);
}

test("a reset makes any record read as a new account's", () => {
	const records: Array<[string, string[]]> = [
		['new', []],
		['from before the split', [APP_ID]],
		['Builder seen', [APP_ID, BUILDER_KEY]],
		['both seen', [APP_ID, BUILDER_KEY, CODER_KEY]],
		['replay asked', [BUILDER_KEY, CODER_KEY, REPLAY_KEY]],
	];
	for (const [name, keys] of records) {
		const record: FirstUse = new Set(keys);
		reset(record);
		const seen = seenOf(record);
		assert.ok(tourDue('builder', seen), name);
		assert.ok(tourWaitsForStart('builder', seen), name);
		assert.ok(tourDue('coder', seen), name);
		assert.ok(!isLegacy(seen), name);
		assert.ok(!isReplay(seen), name);
		close(record, 'builder');
		assert.deepEqual([...record].sort(), [APP_ID, BUILDER_KEY].sort(), name);
		assert.ok(tourDue('coder', seenOf(record)), name);
	}
});

test('a reset leaves the keys of other apps and the desktop question alone', () => {
	assert.deepEqual([...tourKeysToReset()].sort(), [APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY].sort());
});
