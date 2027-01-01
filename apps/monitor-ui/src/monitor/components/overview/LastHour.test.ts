// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// Unit tests: the Overview's hour chart counts only minutes it holds whole.
//
// The chart is drawn from the activity lists, each capped (task and dashboard
// events at MAX_EVENTS, engine map changes at MAX_CHANGES). A list at its cap
// has dropped its oldest events, so the minute of its oldest kept event, and
// every minute before it, may hold fewer than arrived: those minutes are not
// counted, and the chart says from which minute it counts.
//
// Run by `./builder monitor-ui:test` from the repo root, which compiles the
// client SDK first. By hand, after `./builder client-typescript:build` (the
// shell loads the SDK's built entry, absent on a fresh checkout), from
// apps/shared (where tsx is installed):
//   node --require ./scripts/stub-css.cjs --import tsx --test ../monitor-ui/src/monitor/components/overview/LastHour.test.ts
// The module under test imports the shell barrel, which pulls the shell's
// stylesheets; the preload stubs those, and the shell itself is the real one.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ActivityEvent } from '../../types';
import { MAX_EVENTS } from '../../useDashboardData';
import { MAX_CHANGES } from '../../useEngineMap';
import { binLastHour, eventRows } from './LastHour';

// =============================================================================
// HELPERS
// =============================================================================

/** The current minute's start, and "now" a little into it. */
const NOW_MINUTE = Math.floor(Date.parse('2026-12-27T12:00:00Z') / 60000);
const NOW = NOW_MINUTE * 60000 + 30000;

/** A task start that arrived `minutesAgo` minutes before the current minute, `n` ms into it. */
function taskEvent(minutesAgo: number, n: number, warning = false): ActivityEvent {
	const receivedAt = (NOW_MINUTE - minutesAgo) * 60000 + n;
	const name = `task-${minutesAgo}-${n}`;
	return warning ? { source: 'task', body: { action: 'end', name, projectId: 'p', source: 's', reason: 'user' }, receivedAt } : { source: 'task', body: { action: 'begin', name, projectId: 'p', source: 's' }, receivedAt };
}

/** An engine map change that arrived `minutesAgo` minutes before the current minute, `n` ms into it. */
function mapChange(minutesAgo: number, n: number): ActivityEvent {
	const receivedAt = (NOW_MINUTE - minutesAgo) * 60000 + n;
	return { source: 'map', body: { id: `map-${minutesAgo}-${n}`, kind: 'engine', warning: false, message: 'Engine started', receivedAt }, receivedAt };
}

/**
 * Keep the events as the store does: newest first, the newest `cap` only.
 *
 * @param arrived - The events in arrival order.
 * @param cap - The store's cap.
 */
function kept(arrived: ActivityEvent[], cap: number): ActivityEvent[] {
	return [...arrived].reverse().slice(0, cap);
}

/** Bin the events as the chart does. */
function bin(events: ActivityEvent[]) {
	return binLastHour(eventRows(events), events, NOW);
}

// =============================================================================
// TESTS
// =============================================================================

test('one event past the cap: the minute it was dropped from is not counted short', () => {
	// Two events 30 minutes ago, then the rest of the cap 10 minutes ago: the first is dropped
	const arrived = [taskEvent(30, 1, true), taskEvent(30, 2, true), ...Array.from({ length: MAX_EVENTS - 1 }, (_unused, i) => taskEvent(10, i))];
	const events = kept(arrived, MAX_EVENTS);
	assert.equal(events.length, MAX_EVENTS);

	const chart = bin(events);
	assert.equal(chart.from, NOW_MINUTE - 30 + 1, 'counted from the minute after the oldest kept event');
	assert.equal(chart.count, MAX_EVENTS - 1, 'the minute that lost an event is not counted at all');
	assert.equal(chart.warnings, 0, 'nor are its warnings');
	const cut = chart.bins.find((minute) => minute.minute === NOW_MINUTE - 30);
	assert.deepEqual(cut?.rows, [], 'it is drawn empty, not short');
});

test('under the cap every minute of the hour counts', () => {
	const events = kept([taskEvent(59, 0, true), taskEvent(30, 0), mapChange(5, 0), taskEvent(0, 0)], MAX_EVENTS);
	const chart = bin(events);
	assert.equal(chart.from, null);
	assert.equal(chart.count, 4);
	assert.equal(chart.warnings, 1);
});

test('each list is judged against its own cap, and the later cut wins', () => {
	// The map changes fill their cap from 20 minutes ago; the task events are few and older
	const changes = kept(
		Array.from({ length: MAX_CHANGES }, (_unused, i) => mapChange(i < 1 ? 20 : 3, i)),
		MAX_CHANGES
	);
	const tasks = kept([taskEvent(40, 0), taskEvent(1, 0)], MAX_EVENTS);
	const chart = bin([...tasks, ...changes].sort((a, b) => b.receivedAt - a.receivedAt));
	assert.equal(chart.from, NOW_MINUTE - 20 + 1, 'the full map list was cut at 20 minutes ago');
	assert.equal(chart.count, MAX_CHANGES - 1 + 1, 'the change 20 minutes ago and the task 40 minutes ago are not counted; the rest are');
});
