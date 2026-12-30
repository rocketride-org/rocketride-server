// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

/**
 * node:test suite for the Desktop tour's stops (desktopTour.tsx) and the
 * guide that shows them (../guide/guideLogic.ts).
 * Run via `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { desktopTour, firstVisit, tourSeen, tourSeenKey, type IVisitRecord } from './desktopTour';
import { isTextField, keyAction, mayTakeFocus, nextStop, placeStop, progressOf, wantedStops, type Rect, type Size } from '../guide/guideLogic';
import type { GuideStop } from '../guide/types';
import type { DesktopApp } from './types';

const HOST = 'rocketride.home';
const NOTES: DesktopApp = { id: 'acme.notes', moduleId: 'acme_notes', name: 'Notes' };
const BUILDER: DesktopApp = { id: 'rocketride.pipeBuilder', moduleId: 'pb', name: 'RocketRide' };
const HOST_STOPS = [
	{ id: 'catalog', selector: '[data-catalog]', title: 'Catalog', text: 'More apps.' },
	{ id: 'account', selector: '[data-account]', title: 'Your account', text: 'Settings.' },
];

/** A first-use record holding these keys as done. */
const record = (done: string[], mode?: 'builder' | 'user'): IVisitRecord => ({ ready: true, mode, isFirstUse: (key) => !done.includes(key) });

test('Tour in the account menu replays only the tour: a record with no answer is not a first visit again', () => {
	// Nothing recorded: a first visit, with the first tour's words
	assert.equal(firstVisit(record([]), HOST), true);
	assert.equal(tourSeen(record([]), HOST), false);
	// The tour ended once (an invited person, or an account older than the question: no answer), then the menu's
	// Tour cleared the tour's own flag. Not a first visit: no name step, no starter apps, no "set up for you" window
	const replayed = record([tourSeenKey(HOST), 'named']);
	assert.equal(firstVisit(replayed, HOST), false);
	assert.equal(tourSeen(replayed, HOST), true);
	// A record from before the mark existed: the menu's Tour left the tour's flag there, cleared
	assert.equal(firstVisit({ ...record(['named']), asked: true }, HOST), false);
	assert.equal(tourSeen({ ...record([]), asked: true }, HOST), true);
	// And one whose tour was finished
	assert.equal(firstVisit(record([`${HOST}:finished`]), HOST), false);
});

test('an invited person whose apps all came from their team opens on those, then the Catalog, the pencil and the account', () => {
	const tour = desktopTour({ mode: undefined, invite: true, teamTiles: [NOTES.id], apps: [NOTES], menuAppId: NOTES.id, canAdd: false, hostStops: HOST_STOPS });
	assert.deepEqual(tour.stops.map((stop) => stop.id), ['team', 'catalog', 'edit', 'account']);
	assert.equal(tour.dock, '[data-account]');
	// With an app of their own beside the team's, the Desktop stop comes first
	const mixed = desktopTour({ mode: undefined, invite: true, teamTiles: [NOTES.id], apps: [NOTES, BUILDER], menuAppId: NOTES.id, canAdd: false, hostStops: HOST_STOPS });
	assert.deepEqual(mixed.stops.map((stop) => stop.id), ['apps', 'team', 'catalog', 'edit', 'account']);
});

test('the first tour names only the starter apps that are on the Desktop, and a replay is shorter', () => {
	const input = { mode: 'builder' as const, menuAppId: BUILDER.id, canAdd: false, hostStops: HOST_STOPS, onOpenBuilder: () => {} };
	const first = desktopTour({ ...input, apps: [BUILDER] });
	assert.deepEqual(first.stops.map((stop) => stop.id), ['apps', 'catalog', 'edit', 'account']);
	assert.equal(first.stops[0].body, 'This is your Desktop. You start with RocketRide, where you build apps and agents.');
	assert.equal(first.stops[3].action?.label, 'Open RocketRide');
	const again = desktopTour({ ...input, apps: [BUILDER], first: false });
	assert.deepEqual(again.stops.map((stop) => stop.id), ['apps', 'catalog', 'edit']);
	assert.equal(again.stops.some((stop) => stop.action), false);
});

// The guide the tour is shown with (../guide): which stop comes next, where its card and mascot go, the keys it takes.

const stop = (id: string, when?: () => boolean): GuideStop => ({ id, target: `#${id}`, title: id, body: id, when });

test('stops: `when` hides a stop, a missing target is passed over, and the ends are -1', () => {
	let connected = true;
	const stops = [stop('a'), stop('model', () => !connected), stop('c'), stop('d')];
	const present = (s: GuideStop): boolean => s.id !== 'c';

	assert.deepEqual(wantedStops(stops), [0, 2, 3]);
	assert.equal(nextStop(stops, -1, 1, present), 0);
	// from a: `model` is not wanted and c is not on the page, so Next lands on d
	assert.equal(nextStop(stops, 0, 1, present), 3);
	assert.equal(nextStop(stops, 3, 1, present), -1);
	assert.equal(nextStop(stops, 3, -1, present), 0);
	assert.equal(nextStop(stops, 0, -1, present), -1);
	assert.deepEqual(progressOf(stops, 3), { at: 2, total: 3 });

	// `when` is read again before each move
	connected = false;
	assert.equal(nextStop(stops, 0, 1, present), 1);
	assert.deepEqual(progressOf(stops, 1), { at: 1, total: 4 });
});

test('placement: card, outline tail and mascot stay inside the viewport at 390 wide and 330 tall', () => {
	const card: Size = { width: 272, height: 190 };
	const viewports: Size[] = [
		{ width: 1280, height: 800 },
		{ width: 390, height: 844 },
		{ width: 844, height: 330 },
		{ width: 390, height: 330 },
	];
	for (const vp of viewports) {
		const targets: Rect[] = [
			{ left: 16, top: 90, width: 148, height: 148 },
			{ left: vp.width - 52, top: 8, width: 36, height: 36 },
			{ left: 0, top: 0, width: vp.width, height: 56 },
			{ left: 12, top: vp.height - 60, width: vp.width - 24, height: 48 },
			{ left: vp.width / 2 - 20, top: vp.height / 2 - 20, width: 40, height: 40 },
		];
		for (const t of targets) {
			for (const side of ['auto', 'top', 'bottom', 'left', 'right'] as const) {
				const p = placeStop(t, card, vp, side, 46);
				const where = `${vp.width}x${vp.height} target ${t.left},${t.top} ${side}`;
				assert.ok(p.card.left >= 10 && p.card.left + p.card.width <= vp.width - 10, `card x ${where}`);
				assert.ok(p.card.top >= 10 && p.card.top + Math.min(card.height, p.card.maxHeight) <= vp.height - 10, `card y ${where}`);
				assert.ok(p.card.maxHeight <= vp.height - 20, `card height ${where}`);
				assert.ok(p.mascot.x >= 23 && p.mascot.x <= vp.width - 23 && p.mascot.y >= 23 && p.mascot.y <= vp.height - 23, `mascot ${where}`);
				assert.ok(p.tail >= 22, `tail ${where}`);
			}
		}
	}
	// with room, the card sits under a tile and the mascot perches on its top edge
	const p = placeStop({ left: 200, top: 200, width: 148, height: 148 }, card, { width: 1280, height: 800 });
	assert.equal(p.side, 'bottom');
	assert.ok(p.mascot.y < 200 && p.mascot.x > 274 && p.mascot.x < 353);
});

test('typing: a stop never takes focus from a text field, and no key typed there acts on the tour', () => {
	const typing = { inCard: false, inTextField: true };
	const onCard = { inCard: true, inTextField: false };
	const elsewhere = { inCard: false, inTextField: false };

	assert.equal(isTextField({ tagName: 'INPUT', type: 'text' }), true);
	assert.equal(isTextField({ tagName: 'TEXTAREA' }), true);
	assert.equal(isTextField({ tagName: 'DIV', isContentEditable: true }), true);
	assert.equal(isTextField({ tagName: 'INPUT', type: 'checkbox' }), false);
	assert.equal(isTextField({ tagName: 'BUTTON' }), false);

	assert.equal(mayTakeFocus(typing), false);
	assert.equal(mayTakeFocus(elsewhere), true);
	for (const key of [' ', 'Enter', 'Escape', 'ArrowRight', 'ArrowLeft', 'a']) assert.equal(keyAction(key, typing), null, key);
	// Space and Enter are never the guide's own keys: only a focused button takes them
	assert.equal(keyAction(' ', onCard), null);
	assert.equal(keyAction('Enter', elsewhere), null);
	assert.equal(keyAction('Escape', elsewhere), 'skip');
	assert.equal(keyAction('Escape', onCard), 'skip');
	assert.equal(keyAction('ArrowRight', onCard), 'next');
	assert.equal(keyAction('ArrowLeft', onCard), 'back');
	assert.equal(keyAction('ArrowRight', elsewhere), null);
});

test('placement: a target in any corner keeps the card full width, on screen and off the target; a lock keeps the spot', () => {
	const card: Size = { width: 272, height: 190 };
	const hit = (a: Rect, b: Rect): boolean => a.left < b.left + b.width && b.left < a.left + a.width && a.top < b.top + b.height && b.top < a.top + a.height;
	for (const vp of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
		const corners: Rect[] = [
			{ left: 12, top: 8, width: 38, height: 38 },
			{ left: vp.width - 50, top: 8, width: 38, height: 38 },
			{ left: 12, top: vp.height - 46, width: 38, height: 38 },
			{ left: vp.width - 50, top: vp.height - 46, width: 38, height: 38 },
		];
		for (const t of corners) {
			// a cost that dislikes everything must not squeeze or move the card onto the target either
			for (const cost of [undefined, () => 5]) {
				const p = placeStop(t, card, vp, 'auto', 52, { cost });
				const where = `${vp.width}x${vp.height} corner ${t.left},${t.top}`;
				const box: Rect = { left: p.card.left, top: p.card.top, width: p.card.width, height: card.height };
				assert.equal(p.card.width, Math.min(272, vp.width - 20), `full width ${where}`);
				assert.ok(box.left >= 10 && box.left + box.width <= vp.width - 10 && box.top >= 10 && box.top + box.height <= vp.height - 10, `on screen ${where}`);
				assert.ok(!hit(box, p.ring), `off the target ${where}`);
				assert.ok(!hit(box, { left: p.mascot.x - 26, top: p.mascot.y - 26, width: 52, height: 52 }), `mascot clear of the card ${where}`);
			}
		}
	}
	// the spot that covers least wins, and a re-place with that choice locked stays put whatever the page says later
	const pencil: Rect = { left: 300, top: 100, width: 32, height: 32 };
	const vp = { width: 1280, height: 800 };
	const nameOnLeft = (b: Rect): number => (b.left < 300 && b.top < 140 && b.top + b.height > 96 ? 9 : 0);
	const first = placeStop(pencil, card, vp, 'auto', 52, { cost: nameOnLeft });
	assert.ok(first.mascot.x > 332, 'mascot sits right of the pencil, off the name');
	const again = placeStop(pencil, card, vp, 'auto', 52, { lock: first.choice, cost: () => 0 });
	assert.deepEqual(again.choice, first.choice);
	assert.equal(placeStop(pencil, card, vp, 'auto', 52).mascot.x < 300, true, 'without a cost it would sit on the left');
	// a spot standing further out is kept as well, with no cost given: that is how the guide re-places
	const far = placeStop(pencil, card, vp, 'bottom', 52, { cost: (b) => (b.top < 300 ? 9 : 0) });
	assert.ok(far.card.top >= 300, 'the card stands out past the panel');
	assert.equal(placeStop(pencil, card, vp, 'bottom', 52, { lock: far.choice }).card.top, far.card.top);
});
