// =============================================================================
// Unit tests: the in-memory live-edge session.
//
// These pin the regression from PR #1661, which rewired every accumulating pane
// (Trace, Errors, Status, Tokens, Flow, Log, Analyze) to read through a
// host-injected DVR session obtained via `openEventStream` — a prop no host in
// this repo binds. `useTaskEvents.ingestLive` then dropped every live event
// (`const target = sessionRef.current; if (!target) return;`) and the panes
// rendered their empty states mid-run, silently.
//
// The contract that matters to `useTaskEvents.deliver`: it is a pure append —
// no sort, no dedupe — so a view must hand each event over EXACTLY ONCE, oldest
// first, across repeated `play` calls.
//
// Run via `shared:test` (node --import tsx --test), matching the package convention.
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createLiveEventSession, createLiveEventStore, LIVE_BUFFER_CAP } from './liveEventSession';
import type { TaskEventMessage } from './useTaskEvents';

// --- helpers -----------------------------------------------------------------

let seq = 0;

const evt = (event: string, body: Record<string, unknown> = {}): TaskEventMessage => {
	seq += 1;
	return { event, body: { eventTime: 1000 + seq, logSeq: seq, ...body } };
};

const flow = (op: string, pipe: number, extra: Record<string, unknown> = {}): TaskEventMessage =>
	evt('apaevt_flow', { op, id: pipe, ...extra });

/** Collect everything a view delivers. */
const collector = () => {
	const seen: TaskEventMessage[] = [];
	return { seen, sink: (item: { event: TaskEventMessage }) => seen.push(item.event) };
};

// --- delivery ----------------------------------------------------------------

test('play delivers buffered events oldest first', async () => {
	const session = createLiveEventSession();
	const a = evt('apaevt_flow');
	const b = evt('apaevt_flow');
	session.ingestLive(a);
	session.ingestLive(b);

	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);

	assert.deepEqual(
		seen.map((m) => m.body.logSeq),
		[a.body.logSeq, b.body.logSeq],
	);
});

test('each event is delivered exactly once across repeated play calls', async () => {
	const session = createLiveEventSession();
	session.ingestLive(evt('apaevt_flow'));

	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);
	await session.play(undefined, 0, sink);
	await session.play(undefined, 0, sink);

	assert.equal(seen.length, 1, 'a replayed watermark would duplicate rows in the fold');
});

test('events arriving while playing reach the sink immediately', async () => {
	const session = createLiveEventSession();
	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);

	session.ingestLive(evt('apaevt_flow'));
	session.ingestLive(evt('apaevt_flow'));

	assert.equal(seen.length, 2, 'live arrivals must not wait for the next play() nudge');
});

test('pause stops delivery and play resumes from the watermark', async () => {
	const session = createLiveEventSession();
	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);

	session.ingestLive(evt('apaevt_flow'));
	session.pause();
	session.ingestLive(evt('apaevt_flow'));
	assert.equal(seen.length, 1, 'paused view must not receive');

	await session.play(undefined, 0, sink);
	assert.equal(seen.length, 2, 'resuming delivers exactly the missed event');
});

// --- seeking -----------------------------------------------------------------

test("seek('live') treats everything observed as delivered", async () => {
	const session = createLiveEventSession();
	session.ingestLive(evt('apaevt_flow'));
	session.ingestLive(evt('apaevt_flow'));

	await session.seek('live');
	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);

	assert.deepEqual(seen, []);
});

test('numeric seek rewinds to the first event at or after the position', async () => {
	const session = createLiveEventSession();
	const first = evt('apaevt_flow');
	const second = evt('apaevt_flow');
	session.ingestLive(first);
	session.ingestLive(second);
	await session.seek('live');

	await session.seek(second.body.eventTime);
	const { seen, sink } = collector();
	await session.play(undefined, 0, sink);

	assert.deepEqual(
		seen.map((m) => m.body.logSeq),
		[second.body.logSeq],
	);
});

// --- status ------------------------------------------------------------------

test('getStatus returns null before any snapshot', async () => {
	assert.equal(await createLiveEventSession().getStatus(), null);
});

test('getStatus returns the most recent snapshot at the live edge', async () => {
	const session = createLiveEventSession();
	session.ingestLive(evt('apaevt_status', { objects: 1 }));
	session.ingestLive(evt('apaevt_flow'));
	session.ingestLive(evt('apaevt_status_update', { objects: 7 }));

	await session.seek('live');
	const status = await session.getStatus();
	assert.equal(status?.objects, 7);
});

test('getStatus is bounded by the session position, not the live edge', async () => {
	const session = createLiveEventSession();
	const early = evt('apaevt_status', { objects: 1 });
	const later = evt('apaevt_status_update', { objects: 7 });
	session.ingestLive(early);
	session.ingestLive(evt('apaevt_flow'));
	session.ingestLive(later);

	// Rewind to just after the early snapshot: the status seeded for a replayed
	// run must be the one in force back then, not the current one.
	await session.seek(Number(later.body.eventTime));
	assert.equal((await session.getStatus())?.objects, 1);

	await session.seek(Number(early.body.eventTime));
	assert.equal(await session.getStatus(), null);
});

// --- trace detail ------------------------------------------------------------

test('getTrace returns one request keyed by its begin seq', async () => {
	const session = createLiveEventSession();
	const begin = flow('begin', 1);
	session.ingestLive(begin);
	session.ingestLive(flow('enter', 1, { component: 'llm' }));
	session.ingestLive(flow('leave', 1, { component: 'llm' }));
	session.ingestLive(flow('end', 1));

	const { events } = await session.getTrace(begin.body.logSeq);
	assert.deepEqual(
		events.map((m) => m.body.op),
		['begin', 'enter', 'leave', 'end'],
	);
});

test('getTrace ignores other pipe slots', async () => {
	const session = createLiveEventSession();
	const begin = flow('begin', 1);
	session.ingestLive(begin);
	session.ingestLive(flow('enter', 2, { component: 'other' }));
	session.ingestLive(flow('end', 1));

	const { events } = await session.getTrace(begin.body.logSeq);
	assert.deepEqual(
		events.map((m) => m.body.id),
		[1, 1],
	);
});

test('getTrace stops at the next request reusing the same slot', async () => {
	const session = createLiveEventSession();
	const begin = flow('begin', 1);
	session.ingestLive(begin);
	session.ingestLive(flow('enter', 1, { component: 'llm' }));
	// No `end` — the slot is recycled by the next request.
	session.ingestLive(flow('begin', 1));
	session.ingestLive(flow('enter', 1, { component: 'later' }));

	const { events } = await session.getTrace(begin.body.logSeq);
	assert.equal(events.length, 2, 'a pipe id is a slot, not an identity');
});

test('getTrace returns nothing for an unknown id', async () => {
	const session = createLiveEventSession();
	session.ingestLive(flow('begin', 1));
	assert.deepEqual((await session.getTrace(999_999)).events, []);
});

// --- buffer cap --------------------------------------------------------------

test('the buffer evicts oldest first and reports what was dropped', () => {
	const session = createLiveEventSession();
	assert.equal(session.truncatedBefore, null);

	for (let i = 0; i < LIVE_BUFFER_CAP + 1; i++) session.ingestLive(evt('apaevt_flow'));

	assert.ok(session.size <= LIVE_BUFFER_CAP, `size ${session.size} exceeded the cap`);
	assert.ok(typeof session.truncatedBefore === 'number', 'coverage loss must be reported, not silent');
});

// --- store / views -----------------------------------------------------------

test('a second view sees events ingested through the first', async () => {
	const store = createLiveEventStore();
	const pane = store.open();
	const walker = store.open();

	pane.ingestLive(evt('apaevt_flow'));

	const { seen, sink } = collector();
	await walker.play(undefined, 0, sink);
	assert.equal(seen.length, 1, 'the export walker must see what the pane recorded');
});

test('views keep independent watermarks', async () => {
	const store = createLiveEventStore();
	const pane = store.open();
	const walker = store.open();

	pane.ingestLive(evt('apaevt_flow'));

	const paneSink = collector();
	await pane.play(undefined, 0, paneSink.sink);
	assert.equal(paneSink.seen.length, 1);

	// The walker has consumed nothing yet, so it still owes the same event.
	const walkerSink = collector();
	await walker.play(undefined, 0, walkerSink.sink);
	assert.equal(walkerSink.seen.length, 1, 'one view draining must not advance another');
});

test('closing one view leaves siblings working', async () => {
	const store = createLiveEventStore();
	const pane = store.open();
	const walker = store.open();
	pane.ingestLive(evt('apaevt_flow'));

	walker.closeEventStream();

	const { seen, sink } = collector();
	await pane.play(undefined, 0, sink);
	assert.equal(seen.length, 1, 'the surviving view keeps the buffer');
});

test('a closed view stops accepting events', () => {
	const store = createLiveEventStore();
	const view = store.open();
	view.closeEventStream();
	view.ingestLive(evt('apaevt_flow'));
	assert.equal(store.size, 0);
});

// --- show: the one call -------------------------------------------------------

test('show delivers one snapshot of the position, then the later events and arrivals', async () => {
	const session = createLiveEventSession();
	const early = evt('apaevt_status_update', { objects: 1 });
	const middle = evt('apaevt_flow');
	const later = evt('apaevt_status_update', { objects: 7 });
	for (const message of [early, middle, later]) session.ingestLive(message);

	const items: Array<{ snapshot?: { position: number; status: Record<string, unknown> | null }; event?: TaskEventMessage }> = [];
	await session.show(Number(middle.body.eventTime), 0, (item) => items.push(item));

	// The snapshot first: the status in force at the position
	assert.equal(items[0].snapshot?.status?.objects, 1);
	assert.equal(items[0].snapshot?.position, Number(middle.body.eventTime));
	// Then what the view holds from the position on, and whatever arrives after
	const arrival = evt('apaevt_flow');
	session.ingestLive(arrival);
	assert.deepEqual(
		items.slice(1).map((item) => item.event),
		[middle, later, arrival],
	);
	assert.equal(items.filter((item) => item.snapshot).length, 1);
});

test('show on a view that has observed nothing gives a null status and then the arrivals', async () => {
	const session = createLiveEventSession();
	const items: Array<{ snapshot?: { status: Record<string, unknown> | null }; event?: TaskEventMessage }> = [];
	await session.show('live', 0, (item) => items.push(item));
	assert.equal(items.length, 1);
	assert.equal(items[0].snapshot?.status, null);

	const arrival = evt('apaevt_flow');
	session.ingestLive(arrival);
	assert.deepEqual(items[1].event, arrival);
});

test('a show paused before it reached its position delivers nothing, then or later', async () => {
	const store = createLiveEventStore();
	const view = store.open();
	const feeder = store.open();
	feeder.ingestLive(evt('apaevt_status_update', { objects: 1 }));

	const items: unknown[] = [];
	const pending = view.show(0, 0, (item) => items.push(item));
	view.pause();
	await pending;
	feeder.ingestLive(evt('apaevt_flow'));
	assert.equal(items.length, 0);
});

test('a show closed before it reached its position delivers nothing', async () => {
	const store = createLiveEventStore();
	const view = store.open();
	const feeder = store.open();
	feeder.ingestLive(evt('apaevt_status_update', { objects: 1 }));

	const items: unknown[] = [];
	const pending = view.show(0, 0, (item) => items.push(item));
	view.closeEventStream();
	await pending;
	feeder.ingestLive(evt('apaevt_flow'));
	assert.equal(items.length, 0);
});

test('a play takes over from a show still reaching its position', async () => {
	const session = createLiveEventSession();
	const first = evt('apaevt_flow');
	session.ingestLive(first);

	const shown: unknown[] = [];
	const { seen, sink } = collector();
	const pending = session.show(0, 0, (item) => shown.push(item));
	await session.play(0, 0, sink);
	await pending;
	const arrival = evt('apaevt_flow');
	session.ingestLive(arrival);

	assert.equal(shown.length, 0);
	assert.deepEqual(seen, [first, arrival]);
});

test('a play that rewinds takes the sink at once: an ingest during its seek never replays to the show before it', async () => {
	const store = createLiveEventStore();
	const view = store.open();
	const feeder = store.open();
	const first = evt('apaevt_flow');
	feeder.ingestLive(first);

	// A show is active on the view and has delivered what the store holds
	const shown: Array<{ event?: TaskEventMessage }> = [];
	await view.show('live', 0, (item) => shown.push(item));
	const shownBefore = shown.length;

	// The play rewinds to the start; a sibling view's ingest lands while it is still seeking
	const { seen, sink } = collector();
	const pending = view.play(0, 0, sink);
	const arrival = evt('apaevt_flow');
	feeder.ingestLive(arrival);
	await pending;

	// Nothing more reached the show, and the play got everything from its position, once, in order
	assert.equal(shown.length, shownBefore);
	assert.deepEqual(seen, [first, arrival]);
});

test('a seek stops delivery until the next play: an arrival after it is not replayed to the callback before', async () => {
	const session = createLiveEventSession();
	const first = evt('apaevt_flow');
	session.ingestLive(first);
	const before = collector();
	await session.play(undefined, 0, before.sink);
	assert.deepEqual(before.seen, [first]);

	// A seek only positions: delivery stops until play() or show() is called again
	await session.seek(0);
	const arrival = evt('apaevt_flow');
	session.ingestLive(arrival);
	assert.deepEqual(before.seen, [first]);

	const after = collector();
	await session.play(undefined, 0, after.sink);
	assert.deepEqual(after.seen, [first, arrival]);
});

test('a seek from inside the callback ends the drain under way and keeps its position', async () => {
	const session = createLiveEventSession();
	const first = evt('apaevt_flow');
	const second = evt('apaevt_flow');
	const third = evt('apaevt_flow');
	for (const message of [first, second, third]) session.ingestLive(message);

	// The callback seeks back to the second event as soon as it is handed the first
	const seen: TaskEventMessage[] = [];
	await session.play(0, 0, (item) => {
		seen.push(item.event);
		if (item.event === first) void session.seek(Number(second.body.eventTime));
	});
	// The drain ended at the seek: nothing more was delivered, and the cleared sink was never called
	assert.deepEqual(seen, [first]);

	// The seek's position stands: the next play starts at the second event
	const after = collector();
	await session.play(undefined, 0, after.sink);
	assert.deepEqual(after.seen, [second, third]);
});

test('a play from inside the callback takes the rest of the drain, once and in order', async () => {
	const session = createLiveEventSession();
	const first = evt('apaevt_flow');
	const second = evt('apaevt_flow');
	const third = evt('apaevt_flow');
	for (const message of [first, second, third]) session.ingestLive(message);

	const seen: TaskEventMessage[] = [];
	const after = collector();
	await session.play(0, 0, (item) => {
		seen.push(item.event);
		if (item.event === first) void session.play(undefined, 0, after.sink);
	});
	assert.deepEqual(seen, [first]);
	assert.deepEqual(after.seen, [second, third]);
});
