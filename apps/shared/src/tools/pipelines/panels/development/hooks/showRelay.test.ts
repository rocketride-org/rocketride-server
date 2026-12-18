// =============================================================================
// Unit tests: the gate a relayed show() delivers through.
//
// A realm that reaches its DVR session through the shell's ops gets the show's
// items on one channel per session. Items of a show that was already replaced
// (or of the play before it) can still be in flight on that channel when the
// next show's handler is registered; delivered, they would append stale,
// out-of-order events to the fold the new show just cleared. Each show names
// itself with an id, the relay stamps it on every item, and the gate passes
// only its own show's items.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { playGate, showGate } from './showRelay';
import type { TaskShowItem } from './useTaskEvents';

const event = (seq: number): TaskShowItem => ({ event: { event: 'apaevt_flow', body: { eventTime: 1000 + seq, logSeq: seq } } });
const snapshot = (): TaskShowItem => ({ snapshot: { position: 1000, status: null } });

test("the gate passes its own show's items, in order", () => {
	const seen: TaskShowItem[] = [];
	const gate = showGate(2, (item) => seen.push(item));
	gate({ ...snapshot(), showId: 2 });
	gate({ ...event(1), showId: 2 });
	gate({ ...event(2), showId: 2 });
	assert.equal(seen.length, 3);
	assert.ok(seen[0].snapshot);
	assert.deepEqual(seen.slice(1).map((item) => item.event?.body.logSeq), [1, 2]);
});

test('items of a show that was replaced never reach the new one', () => {
	const seen: TaskShowItem[] = [];
	const gate = showGate(2, (item) => seen.push(item));
	// Still in flight from the show before: its events, even its snapshot
	gate({ ...event(7), showId: 1 });
	gate({ ...snapshot(), showId: 1 });
	gate({ ...snapshot(), showId: 2 });
	gate({ ...event(8), showId: 1 });
	gate({ ...event(1), showId: 2 });
	assert.equal(seen.length, 2);
	assert.ok(seen[0].snapshot);
	assert.equal(seen[1].event?.body.logSeq, 1);
});

test('items that name no show (a play still in flight) are not the show\'s', () => {
	const seen: TaskShowItem[] = [];
	const gate = showGate(1, (item) => seen.push(item));
	gate(event(5));
	gate(null);
	gate('not an item');
	assert.equal(seen.length, 0);
});

// --- the play's gate ----------------------------------------------------------

test('a resume takes what the show it resumes still had in flight, then its own events', () => {
	const seen: number[] = [];
	const gate = playGate(3, (item) => seen.push(item.event.body.logSeq as number));
	// Delivered by show 3 on the broker's side before the resume landed: the same fold
	gate({ ...event(4), showId: 3 });
	gate({ ...event(5), showId: 3 });
	// The resume's own
	gate(event(6));
	assert.deepEqual(seen, [4, 5, 6]);
});

test('a resume drops the items of any show but the one it resumes, and a snapshot', () => {
	const seen: number[] = [];
	const gate = playGate(3, (item) => seen.push(item.event.body.logSeq as number));
	gate({ ...event(1), showId: 2 });
	gate({ ...snapshot(), showId: 3 });
	gate(snapshot());
	gate(null);
	assert.deepEqual(seen, []);
});

test("a play with a position takes only its own events: the show before it is stale", () => {
	const seen: number[] = [];
	const gate = playGate(null, (item) => seen.push(item.event.body.logSeq as number));
	gate({ ...event(9), showId: 3 });
	gate(event(1));
	gate(event(2));
	assert.deepEqual(seen, [1, 2]);
});
