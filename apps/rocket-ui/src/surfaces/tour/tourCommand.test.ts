// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The tour's browser console command: how it is put on the page (hidden,
// not overwritten, taken off only by its own install), how it reads what a
// person types, and what each call does to the tour.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { RocketMode } from '../mode/rocketMode';
import { TOUR_COMMAND, installTourCommand, tourCommandHandlers, tourModeArg, type TourCommandHandlers, type TourCommandState, type TourStatus } from './tourCommand';
import { APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY, tourKeysToReset } from './tourPlan';

// =============================================================================
// HELPERS
// =============================================================================

/** Stub handlers that log their calls. */
function stubHandlers(): { handlers: TourCommandHandlers; calls: unknown[][] } {
	const calls: unknown[][] = [];
	const status: TourStatus = { mode: 'builder', ready: true, open: null, asked: null, due: false, seen: { app: true, builder: true, coder: false, replay: false } };
	return {
		calls,
		handlers: {
			start: (mode) => (calls.push(['start', mode]), 'started'),
			reset: () => (calls.push(['reset']), 'cleared'),
			status: () => (calls.push(['status']), status),
		},
	};
}

/** The command as a person reaches it on the target. */
function commandOn(target: object): { start(mode?: unknown): string; reset(): string; status(): TourStatus } {
	return (target as Record<string, never>)[TOUR_COMMAND];
}

/** A tour's state for the handlers, ready and closed by default. */
function state(over: Partial<TourCommandState> = {}): TourCommandState {
	return { ready: true, mode: 'builder', open: null, asked: null, due: false, seen: { app: true, builder: true, coder: true, replay: false }, ...over };
}

/** The handlers over a state, logging what they ask the tour to do. */
function handlersOver(read: () => TourCommandState): { handlers: TourCommandHandlers; done: unknown[][] } {
	const done: unknown[][] = [];
	const handlers = tourCommandHandlers(read, {
		setMode: (mode: RocketMode) => done.push(['setMode', mode]),
		ask: (mode: RocketMode) => done.push(['ask', mode]),
		resetUsed: (key: string) => done.push(['resetUsed', key]),
		release: () => done.push(['release']),
	});
	return { handlers, done };
}

// =============================================================================
// INSTALL
// =============================================================================

test('the command is put on the page hidden from enumeration, and cannot be overwritten', () => {
	const target: Record<string, unknown> = {};
	const { handlers } = stubHandlers();
	const remove = installTourCommand(target, handlers);
	assert.ok(TOUR_COMMAND in target);
	assert.ok(!Object.keys(target).includes(TOUR_COMMAND));
	const before = target[TOUR_COMMAND];
	try {
		target[TOUR_COMMAND] = 1;
	} catch {
		// step: a strict-mode assignment to a read-only property throws; either way it must not land
	}
	assert.ok(target[TOUR_COMMAND] === before, 'the command is still there');
	remove();
});

test('nothing runs when the command is installed', () => {
	const { handlers, calls } = stubHandlers();
	const remove = installTourCommand({}, handlers);
	assert.equal(calls.length, 0);
	remove();
});

test('start reads its argument: none, builder or coder; anything else gets the usage text', () => {
	const target = {};
	const { handlers, calls } = stubHandlers();
	const remove = installTourCommand(target, handlers);
	const command = commandOn(target);
	assert.equal(command.start(), 'started');
	assert.equal(command.start('builder'), 'started');
	assert.equal(command.start('coder'), 'started');
	assert.deepEqual(calls, [
		['start', undefined],
		['start', 'builder'],
		['start', 'coder'],
	]);
	for (const bad of ['Builder', 1, {}, null]) assert.match(command.start(bad), /^Usage: /, String(bad));
	assert.equal(calls.length, 3, 'a bad argument starts nothing');
	assert.equal(tourModeArg('coder'), 'coder');
	assert.equal(tourModeArg(undefined), undefined);
	assert.equal(tourModeArg('x'), null);
	remove();
});

test('reset and status pass straight through', () => {
	const target = {};
	const { handlers, calls } = stubHandlers();
	const remove = installTourCommand(target, handlers);
	assert.equal(commandOn(target).reset(), 'cleared');
	assert.equal(commandOn(target).status().mode, 'builder');
	assert.deepEqual(calls, [['reset'], ['status']]);
	remove();
});

test('taking the command off removes it, but an older install never removes a newer one', () => {
	const target = {};
	const removeFirst = installTourCommand(target, stubHandlers().handlers);
	const removeSecond = installTourCommand(target, stubHandlers().handlers);
	const second = commandOn(target);
	removeFirst();
	assert.ok(commandOn(target) === second, 'the newer install is still there');
	removeSecond();
	assert.ok(!(TOUR_COMMAND in target));
});

// =============================================================================
// WHAT EACH CALL DOES
// =============================================================================

test('nothing starts or clears while the workspace is loading, or while a tour is open', () => {
	for (const s of [state({ ready: false }), state({ open: 'builder' })]) {
		const { handlers, done } = handlersOver(() => s);
		assert.equal(typeof handlers.start(undefined), 'string');
		assert.equal(typeof handlers.start('coder'), 'string');
		assert.equal(typeof handlers.reset(), 'string');
		assert.deepEqual(done, []);
	}
});

test('start() opens the tour for the mode on screen without switching mode', () => {
	const { handlers, done } = handlersOver(() => state({ mode: 'coder' }));
	handlers.start(undefined);
	assert.deepEqual(done, [['ask', 'coder']]);
});

test('start of the other mode switches to it first, as the mode switch does', () => {
	const { handlers, done } = handlersOver(() => state({ mode: 'builder' }));
	handlers.start('coder');
	assert.deepEqual(done, [
		['setMode', 'coder'],
		['ask', 'coder'],
	]);
	const same = handlersOver(() => state({ mode: 'builder' }));
	same.handlers.start('builder');
	assert.deepEqual(same.done, [['ask', 'builder']]);
});

test('reset clears exactly the tour keys and lets a closed tour show again', () => {
	const { handlers, done } = handlersOver(() => state());
	handlers.reset();
	assert.deepEqual(done, [...tourKeysToReset().map((key) => ['resetUsed', key]), ['release']]);
	assert.deepEqual(tourKeysToReset().sort(), [APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY].sort());
});

test('status reports the record, with replay false when it was never written', () => {
	const { handlers, done } = handlersOver(() => state({ mode: 'coder', asked: 'coder', due: true, seen: { app: true, builder: true, coder: false } }));
	assert.deepEqual(handlers.status(), { mode: 'coder', ready: true, open: null, asked: 'coder', due: true, seen: { app: true, builder: true, coder: false, replay: false } });
	assert.deepEqual(done, []);
});
