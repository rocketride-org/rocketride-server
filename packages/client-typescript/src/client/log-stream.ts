/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * LogEventStream — the DVR session over one source continuum.
 *
 * The PUBLIC replay/monitoring surface: consumers think in positions,
 * chapters, traces, and console — segments, keyframes, and deltas are
 * invisible internals. Everything is relative to the session's position.
 *
 * PROTOCOL (seed-then-stream): `seek(pos)` positions the session; the
 * `get*()` calls seed panels from state-at-position (each answer is "as of
 * seq S" — the watermark); `play(speed, cb)` then delivers reconstructed
 * events strictly AFTER the watermark, in order, paced by speed (0 = as
 * fast as possible, 1 = real time, 10 = 10×). Playing from a past position
 * AUTO-PINS on catching the wall clock — replay flows into live with no
 * seam. Live is not a separate mode: it is the position pinned to now.
 *
 * THE ONE CALL: `show(pos, speed, cb)` is the whole protocol in one verb —
 * "show this time, and play forward". It delivers one snapshot of the
 * state at the position, then every later event, whether or not a log
 * exists there: a stream that never logged, a position between two runs
 * and a server not reachable yet all simply deliver nothing until there is
 * something. The session hears its own stream's live events from the
 * client, so a host routes nothing in (`ingestLive` remains for hosts
 * whose transport cannot give the session the client's events).
 */

import type { MonitorKey, RocketRideClient } from './client.js';
import type {
	LogChaptersResult,
	LogEvent,
	LogPlayCallback,
	LogPosition,
	LogShowCallback,
	LogStreamRef,
	LogTraceDetail,
	LogTraceSummary,
	LogTracesResult,
} from './types/log.js';
import { SegmentDecoder, parseSegmentChunk, type SegmentKeyframe } from './log-codec.js';

// =============================================================================
// INTERNAL TYPES / CONSTANTS
// =============================================================================

/** One cached (decoded) segment; the decoder persists for active growth. */
interface CachedSegment {
	id: number;
	keyframe: SegmentKeyframe | null;
	events: LogEvent[];
	decoder: SegmentDecoder;
	/** Byte offset to continue fetching from (active segments grow). */
	nextOffset: number | null;
	/** True when the fetch reached the segment's end at fetch time. */
	final: boolean;
	/** The read of this segment in flight, if any: a second caller awaits it instead of reading the same bytes and appending them twice. */
	extending?: Promise<void> | null;
	/** The session's clock when the last read of this segment was ASKED: a read asked after an event arrived holds everything recorded before that event. */
	checkedAt: number;
}

/** Timeline cache lifetime — chapters/segments are one small server read. */
const TIMELINE_TTL_MS = 5_000;

/** Max traces a getTraces() call may request (the recency-window contract). */
const MAX_TRACES = 50;

/** Batch size between event-loop yields when playing at speed 0. */
const FLAT_OUT_BATCH = 250;

/**
 * How long a failed read waits before it is made again: `show()` reaching a
 * position it could not read (the server is not reachable yet), and the
 * delivery loop after a read that failed mid-delivery (the connection dropped).
 */
const SHOW_RETRY_MS = 1_000;

/**
 * The least time between two catch-ups a gap in the wire's sequence asks
 * for (see `catchUp`).
 *
 * Why it exists: gaps are NORMAL on a healthy connection (the server
 * records the run-begin and run-end markers and never sends them; an event
 * it routes to no control still takes a seq; on an engine shared with
 * another control every event of that control is a gap here), and each
 * catch-up is two round trips (the catalog and the last segment). Unpaced,
 * a stream whose wire skips seqs all the time would make two requests per
 * event. The first gap is read at once; the next no sooner than this after
 * it. A quarter of a second: short enough that a live log does not visibly
 * lag, long enough to turn a burst of gaps into one read.
 */
const CATCH_UP_MS = 250;

/** The longest wait one timer can take: beyond it a JavaScript timer fires at once. */
const MAX_TIMER_MS = 2 ** 31 - 1;

/**
 * How long after a run's end is delivered the disk is read once more, for
 * the run-end marker the server records after it and never sends (see
 * `armTailRead`).
 */
const TAIL_READ_MS = 1_000;

/**
 * Live-bucket split trigger (approx serialized bytes retained): crossing it
 * reloads the catalog and SPLITS the bucket — events provably covered by a
 * SEALED server segment (seq below the active segment's first seq) drop out
 * (they are fetchable as real segments now); the still-buffered suffix
 * stays. Residue is therefore at most the active segment (~16MB), so the
 * trigger always frees the sealed portion — the bucket stays bounded
 * through an arbitrarily long live watch.
 */
const LIVE_BUCKET_SPLIT_BYTES = 24 * 1024 * 1024;

/**
 * The live bucket's segment id — sorts AFTER every server segment id, so
 * ordered walks (pump, trace collection) reach it last, exactly like the
 * newest segment it conceptually is.
 */
const LIVE_BUCKET_ID = Number.MAX_SAFE_INTEGER;

/**
 * Resident decoded-segment cap. Eviction is LEAST RECENTLY USED — every
 * real access pattern (playback, seeded folds, trace expansion) touches the
 * segments that matter for the current position, so recency tracks the
 * needle without position math. Evicted segments re-materialize with one
 * raw fetch (sealed segments are immutable).
 */
const MAX_RESIDENT_SEGMENTS = 6;

const STATUS_COUNT_FIELDS = [
	'totalSize',
	'totalCount',
	'completedSize',
	'completedCount',
	'failedSize',
	'failedCount',
	'wordsSize',
	'wordsCount',
] as const;

const STATUS_HISTORY_LIMIT = 1000;

function foldStatusEvent(status: Record<string, unknown> | null, ev: LogEvent): Record<string, unknown> | null {
	const body = ev.body as Record<string, unknown> | undefined;
	if (!body || typeof body !== 'object' || Array.isArray(body)) return status;
	if (ev.event === 'apaevt_status_update') return Object.keys(body).length > 0 ? { ...body } : status;
	if (!status) return null;
	if (ev.event === 'apaevt_status_counts') {
		for (const field of STATUS_COUNT_FIELDS) {
			if (field in body) status[field] = body[field];
		}
	} else if (ev.event === 'apaevt_status_message') {
		if ('message' in body) status.status = String(body.message ?? '');
	} else if (ev.event === 'apaevt_status_download') {
		const info = body.info as Record<string, unknown> | undefined;
		status.status = `Downloading "${String(info?.name ?? 'unknown')}"`;
	} else if (ev.event === 'apaevt_status_object') {
		if ('object' in body) status.currentObject = body.object;
		if ('size' in body) status.currentSize = body.size;
	} else if (ev.event === 'apaevt_status_error') {
		if ('message' in body) {
			const errors = Array.isArray(status.errors) ? [...status.errors] : [];
			errors.push(String(body.message ?? ''));
			status.errors = errors.length > STATUS_HISTORY_LIMIT ? errors.slice(-STATUS_HISTORY_LIMIT) : errors;
		}
	} else if (ev.event === 'apaevt_status_warning') {
		if ('message' in body) {
			const warnings = Array.isArray(status.warnings) ? [...status.warnings] : [];
			warnings.push(String(body.message ?? ''));
			status.warnings = warnings.length > STATUS_HISTORY_LIMIT ? warnings.slice(-STATUS_HISTORY_LIMIT) : warnings;
		}
	} else if (ev.event === 'apaevt_status_state') {
		if ('service' in body) status.serviceUp = Boolean(body.service);
	}
	return status;
}

// =============================================================================
// SESSION
// =============================================================================

/**
 * A stateful DVR session over one source continuum.
 *
 * Create via {@link LogApi.openEventStream}; dispose with
 * {@link closeEventStream}.
 *
 * OWNERSHIP: ONE generation, and the last transport call wins.
 *
 * The transport calls are `seek(pos)`, `show(pos)`, `play(pos)`, `play()`
 * (positionless: a resume), `pause()` and `closeEventStream()`. Each takes
 * the session's one generation the moment it is called (`take()`).
 * Whatever an earlier call still has in flight compares its own generation
 * after every await and stops when it is no longer the newest, so a server
 * answer that arrives late never positions, snapshots, starts or re-pins
 * anything. The `get*()` reads and `ingestLive()` take nothing.
 *
 * What each call does at once, before its first await:
 *
 * | call         | the position                | the delivery under way                         |
 * |--------------|-----------------------------|------------------------------------------------|
 * | `seek(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `show(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `play(pos)`  | unchanged until it is read  | stopped; arrivals are kept                     |
 * | `play()`     | kept, watermark included    | restarted: ONE loop, the new callback and speed|
 * | `pause()`    | frozen where it is, unpinned| stopped                                        |
 * | close        | (the session is unusable)   | stopped                                        |
 *
 * and then, only if it is still the newest call: `seek` commits the
 * position and delivers nothing (the next `play()`/`show()` does);
 * `show` commits the position, sends its ONE snapshot and starts
 * delivering, going live where the recording ends; `play(pos)` commits
 * the position and starts delivering, pausing where a finished recording
 * ends.
 *
 * What a call still in flight does when a later call lands on it. The
 * later call is the column; every cell is pinned by a test in
 * `tests/log-stream-show.test.ts`:
 *
 * | in flight                                | `seek` / `show` / `play(pos)` | `play()`                  | `pause()`              | close     |
 * |------------------------------------------|-------------------------------|---------------------------|------------------------|-----------|
 * | a positioning read (seek, show, play(pos))| commits nothing; a show or play(pos) then never starts | commits nothing: the position stays where the resume found it | commits nothing: the position stays frozen | commits nothing |
 * | a show positioned (before or inside its snapshot handler) | delivers no event | delivers no event | delivers no event | delivers no event |
 * | a show's retry (server unreachable)      | cancelled                     | cancelled                 | cancelled              | cancelled |
 * | a delivery (the history loop, live arrivals, a read's retry) | stopped at once; arrivals are kept and belong to the call that starts the next delivery | restarted with the new callback | stopped | stopped |
 *
 * A `seek` and a `play(pos)` have no window of their own after the
 * position: a seek ends when it commits, and a play(pos) starts delivering
 * in the same step.
 *
 * A read that fails is not a replacement: a show's positioning is tried
 * again with the generation it took, and a delivery read is made again
 * from the delivered watermark, each every second until it succeeds or a
 * later call takes the transport.
 *
 * LIVE ARRIVALS: an arrival is delivered directly ONLY when the delivery
 * loop has nothing left to deliver.
 *
 * Every arrival goes into the live bucket first. The delivery loop walks
 * the recording in the CATALOG's order, from the segment that holds the
 * next seq, and reaches the bucket LAST. Only when that walk has run out
 * does the loop hand over (`direct`), and from then on an arrival that is
 * the very next seq goes straight to the callback. Until then an arrival
 * waits its turn in the bucket, whatever the loop is doing: not started (a
 * `play()` whose loop has made no read yet), reading (a positioning read,
 * the history walk), pacing (timed playback), or waiting to make a failed
 * read again. Delivered at once it would move the watermark past events
 * the disk holds and the loop has not delivered yet, and those would never
 * be delivered. Every transport call ends the direct state together with
 * the delivery it stops (`take()`), so the next loop starts with its own
 * walk to finish.
 *
 * DISK FIRST: the disk is the record, the wire a faster copy of part of it.
 *
 * The server records every event before it sends it, and records more than
 * it sends (the run-begin and run-end markers; whatever was sent while this
 * connection was down). So the wire alone cannot be trusted to be complete:
 *
 * - in the direct state an arrival is delivered only when it is the very
 *   next seq. A gap sends the stream back to the delivery loop, which reads
 *   the disk up to that arrival, delivers what it finds, then the arrival;
 * - a connection that comes back does the same without waiting for an
 *   arrival to reveal the gap (none may come: the run may have ended);
 * - the loop itself delivers a bucket event across a gap only when the
 *   catalog and the last segment were read AFTER that event arrived: a
 *   read asked later holds everything recorded before it. It judges that
 *   on the catalog its own walk used, never on one stored meanwhile;
 * - a run's end is followed by one more read of the disk a moment later:
 *   the run-end marker is recorded after the last event sent, so no
 *   arrival would ever reveal it.
 *
 * A gap the disk does not fill either (a seq the server gave an event it
 * sent to no one) is then crossed. The disk reads a gap asks for are paced
 * wherever the loop makes them (`CATCH_UP_MS`), so a wire that skips seqs
 * constantly costs a read per interval; arrivals wait in the bucket
 * meanwhile and nothing is lost. A stream that is live keeps its playback
 * clock at now through a catch-up, so a paced playback (speed above 0)
 * never holds a live event back by the time it sat idle.
 *
 * A CALLBACK THAT FAILS does not stop the stream: the failure is reported
 * through the client's debug channel (`debugMessage`) and delivery goes on
 * with the next event.
 */
export class LogEventStream {
	private timeline: LogChaptersResult | null = null;
	private timelineAt = 0;
	/**
	 * Catalog reads as they were ASKED, and the newest one whose answer is
	 * stored. Answers can arrive out of order (a slow one after a later,
	 * faster one), and an older answer must never replace a newer catalog.
	 */
	private timelineAsked = 0;
	private timelineStored = 0;
	private cache = new Map<number, CachedSegment>();
	/**
	 * The LIVE BUCKET — incoming live events held as a segment like any
	 * other: it sorts after every server segment, its span is its events'
	 * seq range, and every read/walk iterates it uniformly. It shrinks by
	 * SPLITTING: events the server provably holds (sealed segments per the
	 * catalog, or a fetched active-segment prefix) drop out; the
	 * still-buffered suffix remains.
	 *
	 * INVARIANT: the bucket is NEVER discarded. Nothing leaves it except a
	 * PROVABLY server-backed prefix (sealed per a fresh catalog, or bytes
	 * actually fetched from disk) and exact duplicate arrivals — no size
	 * cap, no age cap, no drop-on-error. Unbacked events outlive any
	 * failure short of closing the session.
	 */
	private live: CachedSegment = { id: LIVE_BUCKET_ID, keyframe: null, events: [], decoder: new SegmentDecoder(), nextOffset: null, final: false, checkedAt: 0 };
	/** Approximate serialized size of the bucket + split-in-flight guard. */
	private liveBytes = 0;
	private reconciling = false;
	/**
	 * The session's own clock: one tick per arrival and per disk read asked,
	 * so "this read was asked after that event arrived" is an exact
	 * comparison (wall-clock milliseconds tie). The server records an event
	 * before it sends it, so a read asked after an arrival holds everything
	 * recorded before that arrival: that is what tells the delivery loop
	 * whether it may deliver a bucket event across a gap in the sequence, or
	 * must read the disk first (see DISK FIRST in the class comment).
	 */
	private clock = 0;
	/** The clock when each bucket event arrived. */
	private arrivals = new WeakMap<LogEvent, number>();
	/** The clock when the stored catalog was asked for, and when it was stored. */
	private catalogAskedAt = 0;
	/**
	 * The clock when the catalog was last declared stale (a reconnect, a
	 * run's end, a failed read). Only a catalog ASKED after it counts as
	 * fresh: an answer that was already on its way when the catalog was
	 * declared stale is stored like any other (the catalog only moves
	 * forward) but does not satisfy the declaration, so it cannot quietly
	 * undo it.
	 */
	private staleAt = 0;
	private catalogStoredAt = 0;
	/** When the last catch-up a gap asked for began (wall-clock ms): paces the ones a run of gaps asks for. */
	private caughtUpAt = 0;
	/** Highest seq ever fetched from disk — arrivals at/below it are already stored. */
	private maxDiskSeq = 0;

	/** The DVR position (epoch seconds) and whether it is pinned to now. */
	private basePos = 0;
	private pinned = false;
	/** Seed watermark: get*() answers are as-of this seq; play delivers > it. */
	private watermark = 0;

	private playing = false;
	private speed = 1;
	private callback: LogPlayCallback | null = null;
	private timer: ReturnType<typeof setTimeout> | null = null;
	/** Monotonic pump generation — stale delivery loops retire themselves. */
	private pumpEpoch = 0;
	private closed = false;

	/**
	 * THE transport generation (see OWNERSHIP in the class comment): every
	 * transport call (`seek`, `show`, `play` with or without a position,
	 * `pause`, close) takes a new one through {@link take}. Whatever an
	 * earlier call still has in flight compares its own generation after
	 * every await and stops when it is no longer the newest.
	 */
	private generation = 0;
	/**
	 * Arrivals go straight to the callback (see LIVE ARRIVALS in the class
	 * comment). Set by the delivery loop alone, when its walk has run out and
	 * it has delivered what the bucket held; cleared by every transport call
	 * ({@link take}).
	 */
	private direct = false;
	/** The pending retry of a `show()` whose position could not be read yet. */
	private retryTimer: ReturnType<typeof setTimeout> | null = null;
	/**
	 * `show()` keeps delivering past the end of the recording: where `play()`
	 * pauses when a completed stream runs out, a shown stream goes live
	 * there, so the next arrival (a new run) is delivered as it lands. Set
	 * when a show has reached its position (before its snapshot, so a show
	 * paused from its own snapshot handler is still a shown stream when a
	 * `play()` resumes it) and cleared when a `play(pos)` starts delivering;
	 * it stays as it is through `seek()`, `pause()` and a positionless
	 * `play()`.
	 */
	private keepWatching = false;
	/** Removes this session's listener for the client's events. */
	private unsubscribe: (() => void) | null = null;
	/** Removes this session's listener for the client's (re)connections. */
	private unsubscribeConnected: (() => void) | null = null;
	/** Whether the client holds this stream's monitor registration, and the registration in flight (see {@link registerMonitor}). */
	private monitorRegistered = false;
	private monitorPending: Promise<void> | null = null;
	/** Segments being fetched for the first time, by id: a second caller awaits the same fetch instead of making a second copy. */
	private loading = new Map<number, Promise<CachedSegment | null>>();
	/** Segments whose fetch found nothing there, by id: the session clock when that read was asked (see {@link nextEvent}, the last span). */
	private emptyAt = new Map<number, number>();
	/**
	 * A run's end was delivered, so its run-end marker is due: the server
	 * records that marker after the last event it sends and never sends it,
	 * so no arrival will ever reveal it. One delayed disk read fetches it
	 * (see {@link armTailRead}).
	 */
	private tailDue = false;
	private tailTimer: ReturnType<typeof setTimeout> | null = null;

	/** @param client - Owning client. @param stream - Identity tuple. */
	constructor(
		private client: RocketRideClient,
		private stream: LogStreamRef,
	) {
		// The session hears its own stream's live events from the client, so
		// no host has to route them in. Registered before the monitor below,
		// so nothing the registration brings is missed.
		this.unsubscribe = this.client.subscribeEvents?.((message) => this.hear(message)) ?? null;
		// A connection that comes back may have missed events while it was
		// away, and none may ever arrive to reveal it (the run ended
		// meanwhile): the stream goes back to the disk on every reconnect
		this.unsubscribeConnected = this.client.subscribeConnected?.(() => this.catchUp(true)) ?? null;
		// The session owns its monitor registration: streaming needs
		// essentially every event class, and consumers should not have to
		// know that. Refcounted server-side, so it coexists with any host
		// registration on the same key. The stream's scope rides the key —
		// a team stream subscribes the team's run; a teamless stream the
		// caller's own run, with runKind selecting dev vs the personal @me
		// deploy continuum. Best-effort — a session opened before connect
		// simply streams from disk until reconnect.
		void this.registerMonitor();
	}

	/**
	 * Register this stream's monitor with the client, once.
	 *
	 * The client's `addMonitor` takes a count for the key and, when the
	 * server refuses the subscription, hands that count back itself and
	 * throws. So the session keeps the OUTCOME: only a registration that
	 * succeeded is released at close (releasing one that failed would take
	 * a count that belongs to another holder of the key), and one that
	 * failed is asked for again by the next positioning, so the stream is
	 * not left without a live feed for its lifetime.
	 *
	 * @returns Settles when the registration in flight has (it never rejects).
	 */
	private registerMonitor(): Promise<void> {
		if (this.monitorRegistered || this.closed) return Promise.resolve();
		if (!this.monitorPending) {
			const key = this.monitorScope();
			this.monitorPending = this.client.addMonitor(key, ['all']).then(
				() => {
					this.monitorPending = null;
					// Closed while the registration was on its way: the count
					// it took is handed straight back
					if (this.closed) void this.client.removeMonitor(key, ['all']).catch(() => undefined);
					else this.monitorRegistered = true;
				},
				() => {
					this.monitorPending = null;
				},
			);
		}
		return this.monitorPending;
	}

	/**
	 * The monitor key for this stream's scope. Registration (constructor) and
	 * deregistration (closeEventStream) MUST subscribe the IDENTICAL key —
	 * the server ref-counts by it — so both build it here and can never drift.
	 * The scope rides the key: a team stream keys the team's run; a teamless
	 * stream the caller's own run, with runKind selecting dev vs the personal
	 * @me deploy continuum (dev is the default, so only 'deploy' rides).
	 *
	 * @returns The MonitorKey for addMonitor/removeMonitor.
	 */
	private monitorScope(): MonitorKey {
		const { projectId, source, teamId, runKind, owner, version } = this.stream;
		// The owner wins over teamId (LogStreamRef), as it does on the
		// chapter and segment reads: an org or team run is subscribed by its
		// audience, which the server takes in teamId; a user-owned run is the
		// caller's own, selected by runKind, whatever team it was billed to
		const userOwned = Boolean(owner) && !owner!.startsWith('=org/') && !owner!.startsWith('=team/');
		const scope = userOwned ? '' : owner || teamId;
		return {
			projectId,
			source,
			...(scope ? { teamId: scope } : {}),
			...(!scope && runKind === 'deploy' ? { runKind } : {}),
			...(version !== undefined ? { version } : {}),
		};
	}

	/**
	 * Take one of the client's events when it is this stream's.
	 *
	 * The connection carries every subscription's events, so the body must
	 * name this stream: its project and source, and its continuum. A scoped
	 * stream (a team's, an org's, or a deployment row's audience passed back)
	 * is that audience's deploy run, and a bare team id names that team's
	 * audience. A teamless stream is the caller's own run, dev unless
	 * `runKind` says deploy, and never a team's or an org's publication: the
	 * same connection carries those too when a team stream is open on the
	 * same project and source. A pinned stream takes only its version's
	 * events, and an unpinned one never a pinned run's. `ingest` then drops
	 * what carries no continuum stamp and what it already holds.
	 *
	 * @param message - An event message as the client received it.
	 */
	private hear(message: { event?: unknown; body?: unknown }): void {
		const body = message.body as Record<string, unknown> | undefined;
		if (this.closed || !body || typeof body !== 'object' || typeof message.event !== 'string') return;
		// The connection's feed is everyone's: the body must NAME this stream
		if (!this.isOwn(body, true)) return;
		this.ingest({ type: 'event', event: message.event, body } as LogEvent);
	}

	/**
	 * Whether an event body is this stream's: THE test, for both doors (the
	 * client's own feed through {@link hear}, a host's through
	 * {@link ingestLive}).
	 *
	 * A value an event carries as `null` reads as absent, in every field.
	 *
	 * @param body - The event body.
	 * @param named - True when the body must NAME the stream (the client's
	 *   feed carries every subscription's events). False for a host's feed,
	 *   which is already the stream's own: a stamp the body does not carry is
	 *   not tested, and one it does carry must agree, so an event of another
	 *   continuum of the same project and source is refused there too.
	 * @returns True when the event belongs to this stream.
	 */
	private isOwn(body: Record<string, unknown>, named: boolean): boolean {
		const { projectId, source, teamId, runKind, owner, version } = this.stream;
		const project = body.project_id ?? body.projectId ?? undefined;
		const bodySource = body.source ?? undefined;
		if ((named || project !== undefined) && project !== projectId) return false;
		if ((named || bodySource !== undefined) && bodySource !== source) return false;

		// The continuum, as monitorScope() subscribes it. A deploy run's events
		// name the audience of its publication; a dev run's name none
		const userOwned = Boolean(owner) && !owner!.startsWith('=org/') && !owner!.startsWith('=team/');
		const scope = userOwned ? '' : owner || teamId;
		const audience = typeof body.audience === 'string' ? body.audience : '';
		const bodyKind = body.runKind ?? undefined;
		if (scope) {
			// The scope is an audience as a row carried it, or a bare team id
			const wanted = scope.startsWith('=') || scope.startsWith('@') ? scope : `=team/${scope}`;
			if ((named || bodyKind !== undefined) && bodyKind !== 'deploy') return false;
			if ((named || audience !== '') && audience !== wanted) return false;
		} else {
			if ((bodyKind === 'deploy') !== (runKind === 'deploy') && (named || bodyKind !== undefined)) return false;
			// The caller's own run is never a team's or an org's publication
			if (audience.startsWith('=team/') || audience.startsWith('=org/')) return false;
		}

		// A pinned run's stream is its own: the rung's published-version run
		// carries a version too, but never `pinned`. A server that stamps run
		// identity (it sends a `rung` with every task event) puts the version
		// on every copy of a published run's event, so on the client's feed a
		// body with a rung and NO version is another run's (a spec run on the
		// same connection) and is refused. A server that predates the stamps
		// sends neither, and the monitor's scope decides alone. A host's feed
		// is the stream's own and need not name it.
		const bodyVersion = body.version ?? undefined;
		if (version !== undefined) {
			if (bodyVersion === undefined) {
				if (named && body.rung !== undefined && body.rung !== null) return false;
			} else if (bodyVersion !== version || body.pinned !== true) {
				return false;
			}
		} else if (body.pinned === true) {
			return false;
		}
		return true;
	}

	// =========================================================================
	// TIMELINE
	// =========================================================================

	/**
	 * The stream's chapters (runs) — begin/end/outcome per run.
	 *
	 * @returns The chapters list (freshly fetched when the cache aged out).
	 */
	async getChapters(): Promise<LogChaptersResult['chapters']> {
		this.assertOpen();
		await this.refreshTimeline();
		this.assertOpen();
		return this.timeline?.chapters ?? [];
	}

	/** Fetch/refresh the timeline (chapters + segment spans) when stale. */
	private async refreshTimeline(force = false): Promise<void> {
		if (!force && this.timeline && this.catalogAskedAt > this.staleAt && Date.now() - this.timelineAt < TIMELINE_TTL_MS) return;
		// Two reads can be in flight at once (two transport calls, a bucket
		// split), and the slower answer may be the OLDER one: it is dropped,
		// so the catalog only ever moves forward. Its caller then reads the
		// newer catalog already stored.
		const asked = ++this.timelineAsked;
		const askedAt = ++this.clock;
		const reply = await this.client.log.chapters(this.stream);
		if (this.closed || asked < this.timelineStored) return;
		this.timelineStored = asked;
		this.timeline = reply;
		this.timelineAt = Date.now();
		this.catalogAskedAt = askedAt;
		this.catalogStoredAt = ++this.clock;
	}

	// =========================================================================
	// POSITION
	// =========================================================================

	/**
	 * Position the session. Subsequent `get*()` calls answer as of this
	 * position; `play()` continues from it.
	 *
	 * A seek only positions: it stops the current delivery at once (events
	 * that arrive meanwhile are kept), and nothing is delivered until the
	 * next `play()` or `show()`. A later transport call supersedes a seek
	 * still reading: it then positions nothing (see OWNERSHIP). Seeking before
	 * the first surviving segment span (for example, into a deleted or evicted
	 * range) succeeds without error or a truncation marker: seeded reads return
	 * empty state (`getStatus()` is `null`, `getConsole()` is `[]`,
	 * `getTraces()` has empty `open`/`closed` arrays) when no segments survive
	 * or when the first surviving segment starts a run, or that segment's
	 * opening keyframe state if it is a mid-run continuation.
	 *
	 * @param pos - Epoch seconds, or 'live' to pin to now.
	 */
	async seek(pos: LogPosition): Promise<void> {
		this.assertOpen();
		const generation = this.take();
		this.playing = false;
		await this.reach(pos, generation);
	}

	/**
	 * Take the transport: THE entry of every transport call (see OWNERSHIP).
	 *
	 * Bumps the generation, so whatever an earlier call still has in flight
	 * (a positioning read, a show before its snapshot, a play before its
	 * start) finds itself stale after its next await and stops; cancels a
	 * show's pending retry; and retires the delivery loop (its scheduled
	 * re-entry or read retry, and a pump parked on a fetch, which would
	 * otherwise resume against the old position and move the watermark or
	 * fire a stale callback). Direct delivery of arrivals ends with the
	 * loop that earned it: the next loop has its own walk to finish first
	 * (see LIVE ARRIVALS).
	 *
	 * @returns The generation the caller now owns.
	 */
	private take(): number {
		this.stopRetry();
		this.stopTimer();
		this.stopTailRead();
		this.pumpEpoch += 1;
		this.direct = false;
		this.generation += 1;
		return this.generation;
	}

	/**
	 * Position the session at `pos` for the call that owns `generation`.
	 *
	 * The position (pinned, base, watermark) is read first and COMMITTED in
	 * one step at the end, and only while `generation` is still the newest:
	 * a positioning that was still reading when any later transport call
	 * landed (a slow answer arriving late) commits nothing, so it can never
	 * move the position that call set or froze, replay or skip its events,
	 * or re-pin it to live.
	 *
	 * @param pos - Epoch seconds, or 'live' to pin to now.
	 * @param generation - The generation the calling transport call took.
	 * @returns True when the session was positioned; false when a later call (or a close) superseded this one.
	 */
	private async reach(pos: LogPosition, generation: number): Promise<boolean> {
		// A registration that FAILED earlier is asked for again here, and
		// waited for. One still on its way (the constructor's) is not: the
		// position does not depend on it, and whatever the wire carries
		// before the subscription lands is on disk (DISK FIRST)
		if (!this.monitorRegistered && !this.monitorPending) {
			await this.registerMonitor();
			if (generation !== this.generation || this.closed) return false;
		}
		await this.refreshTimeline(true);
		if (generation !== this.generation || this.closed) return false;

		const base = pos === 'live' ? Date.now() / 1000 : pos;
		// ONE span decides both what is read and where the watermark's floor
		// is. A catalog stored while the segment was being read may put the
		// position in another span (the recording rolled): the floor of the
		// new span over the events of the old one would call an event at or
		// before the position a "later" one. The position is resolved again
		// until the span it was read from is still the one that covers it.
		let span = this.coveringSpan(base);
		let seg: CachedSegment | null;
		for (;;) {
			seg = span?.id !== undefined ? await this.ensureSegment(span.id) : null;
			if (generation !== this.generation || this.closed) return false;
			// "Nothing there" asked before the catalog this position was read
			// from (another reader's fetch, joined) may predate the span's
			// events: with it, the floor would make events at or before the
			// position "later" ones. Asked again, once
			if (!seg && span?.id !== undefined && (this.emptyAt.get(span.id) ?? 0) < this.catalogStoredAt) {
				seg = await this.ensureSegment(span.id);
				if (generation !== this.generation || this.closed) return false;
			}
			const now = this.coveringSpan(base);
			if (now?.id === span?.id) break;
			span = now;
		}

		this.pinned = pos === 'live';
		this.basePos = base;
		// Everything before the covering segment is before the position, so
		// the watermark never falls below that segment's first seq minus one:
		// with no event of it at or before the position (a segment that just
		// rolled, a position before its first event) a watermark of 0 would
		// replay every earlier segment as "later events". The floor is the
		// CATALOG's (the covering span), so it holds even when that segment
		// could not be materialised (one that rolled and holds nothing yet)
		const floor = span?.seq;
		this.watermark = Math.max(typeof floor === 'number' ? floor - 1 : 0, this.lastSeqAtOrBefore(seg, pos === 'live' ? Number.POSITIVE_INFINITY : base));
		return true;
	}

	/** The current position (epoch seconds); rides the wall clock when live. */
	position(): number {
		return this.pinned ? Date.now() / 1000 : this.basePos;
	}

	// =========================================================================
	// SEEDED READS (state AS OF the position)
	// =========================================================================

	/**
	 * The full status snapshot at the position (pipeflow byPipe included).
	 *
	 * @returns The reconstructed status body, or null before the first status.
	 */
	async getStatus(): Promise<Record<string, unknown> | null> {
		this.assertOpen();
		const pos = this.position();
		const seg = await this.ensureCoveringSegment(pos);
		let status: Record<string, unknown> | null = null;
		const kfStatus = seg?.keyframe?.status;
		if (kfStatus && Object.keys(kfStatus).length > 0) status = { ...kfStatus };
		for (const ev of this.eventsThrough(seg, pos)) {
			status = foldStatusEvent(status, ev);
		}
		return status;
	}

	/**
	 * Console scrollback at the position (terminal semantics: the segment
	 * keyframe scrollback plus output printed since, last `n` lines).
	 *
	 * After a mid-run segment seal (16 MB or 24-hour backstop), the keyframe
	 * scrollback holds at most the trailing 2,000 lines, truncates lines to
	 * 400 characters without a marker, and normalizes line endings via Python's
	 * `splitlines()` (preserving blank lines as `''`). Use
	 * `client.log.read(stream, { types: ['output'] })` or `client.log.segment()`
	 * to avoid the keyframe scrollback limits across seals (individual output
	 * events remain subject to event-level recording truncation caps).
	 *
	 * @param n - Number of trailing lines wanted.
	 * @returns The last `n` console lines as of the position.
	 */
	async getConsole(n: number): Promise<string[]> {
		this.assertOpen();
		const pos = this.position();
		const seg = await this.ensureCoveringSegment(pos);
		const lines: string[] = [...(seg?.keyframe?.console?.lines ?? [])];
		for (const ev of this.eventsThrough(seg, pos)) {
			if (ev.event === 'output' && ev.body) {
				for (const line of String((ev.body as Record<string, unknown>).output ?? '').split('\n')) {
					if (line !== '') lines.push(line);
				}
			}
		}
		return lines.slice(-Math.max(0, n));
	}

	/**
	 * Trace state at the position: ALL in-flight traces plus the `n` most
	 * recently completed (the sliding recency window).
	 *
	 * @param n - Closed-window size; must be ≤ 50.
	 * @returns Open + recently-closed trace summaries.
	 */
	async getTraces(n: number): Promise<LogTracesResult> {
		this.assertOpen();
		if (n > MAX_TRACES) throw new Error(`getTraces: n must be <= ${MAX_TRACES}`);
		const pos = this.position();
		const seg = await this.ensureCoveringSegment(pos);
		const fold = this.foldTraces(seg, pos);
		const chapters = this.timeline?.chapters ?? [];
		if (fold.open.size > 0 && chapters.length > 0) {
			for (const [pid, entry] of [...fold.open.entries()]) {
				const ch = chapterForTrace(chapters, entry.beginSeq, entry.beginTime);
				if (ch && typeof ch.endTime === 'number' && pos >= ch.endTime) {
					fold.open.delete(pid);
					fold.closed.push({
						...entry,
						open: false,
						elapsed: entry.beginTime !== undefined && !fold.approxBegin.has(pid) ? Math.max(0, ch.endTime - entry.beginTime) : undefined,
					});
				}
			}
		}
		return { open: [...fold.open.values()], closed: fold.closed.slice(-Math.max(0, n)) };
	}

	/**
	 * One trace's complete event set (its call tree's raw material).
	 *
	 * IDENTITY CONTRACT: a trace is identified by its BEGIN event's continuum
	 * seq — monotonic and unique across normal runs, segment seals, and engine
	 * restarts (it may restart from 1 only after the stream is wiped with
	 * `delete(stream, { all: true })`). The flow events' `body.id`
	 * is a pipe SLOT, reused across requests, and cannot name a trace.
	 * Resolution is deterministic and position-independent: locate the
	 * segment containing the seq (the span table carries each segment's
	 * first seq), find the begin event, then collect that slot's events
	 * forward until its matching `end`, crossing segments and the live tail
	 * as needed. Fails when the seq has fallen below the retention horizon,
	 * or when no trace-begin event exists at that seq (a recycled slot id
	 * or a fold docId is NOT a trace identity).
	 *
	 * @param traceId - The trace's begin-event continuum seq.
	 * @returns Summary + every event of the trace, seq-ordered.
	 */
	async getTrace(traceId: number): Promise<LogTraceDetail> {
		this.assertOpen();
		await this.refreshTimeline();
		const spans = this.timeline?.segments ?? [];

		// 1. The segment containing the begin: last span with firstSeq <= seq.
		let beginSegId: number | undefined;
		for (const span of spans) {
			if (span.id !== undefined && typeof span.seq === 'number' && span.seq <= traceId) beginSegId = span.id;
		}
		if (beginSegId === undefined) {
			throw new Error(`getTrace: trace ${traceId} is below the retention horizon`);
		}

		// 2. Find the begin event and its slot. A cached copy of the ACTIVE
		// segment goes stale (fetched once; live growth normally rides the
		// tail) — when the seq lies beyond what we hold, re-extend from the
		// stored offset: the writer spools every line before broadcasting,
		// so the disk always has it.
		const beginSeg = await this.ensureSegment(beginSegId);
		if (beginSeg) {
			const last = beginSeg.events[beginSeg.events.length - 1];
			if ((last?.body.logSeq ?? 0) < traceId) await this.extendSegment(beginSeg);
		}
		const beginEvent = beginSeg ? beginSeg.events[firstSeqAbove(beginSeg.events, traceId - 1)] : undefined;
		const beginBody = beginEvent?.body as Record<string, unknown> | undefined;
		if (!beginSeg || !beginEvent || beginEvent.body.logSeq !== traceId || beginEvent.event !== 'apaevt_flow' || beginBody?.op !== 'begin') {
			// The bucket is the NEWEST segment: a begin not yet on disk (the
			// fetch raced the broadcast) is found there like anywhere else.
			const tailIdx = firstSeqAbove(this.live.events, traceId - 1);
			const tailBegin = this.live.events[tailIdx];
			const tailBody = tailBegin?.body as Record<string, unknown> | undefined;
			if (tailBegin && tailBegin.body.logSeq === traceId && tailBegin.event === 'apaevt_flow' && tailBody?.op === 'begin') {
				return this.collectTrace(traceId, tailBegin, tailBody, this.live.events, tailIdx, []);
			}
			throw new Error(`getTrace: no trace begins at seq ${traceId}`);
		}
		// 3. Walk forward from the begin, crossing later segments in id order.
		const laterSegs = spans.filter((span) => span.id !== undefined && span.id > beginSegId).map((span) => span.id as number);
		return this.collectTrace(traceId, beginEvent, beginBody, beginSeg.events, beginSeg.events.indexOf(beginEvent), laterSegs);
	}

	/**
	 * Collect one trace's events from its begin forward: the begin's own
	 * list, then later segments, then the live tail — stopping at the
	 * slot's matching `end` (an in-flight trace has no end yet; return
	 * what exists).
	 */
	private async collectTrace(
		traceId: number,
		beginEvent: LogEvent,
		beginBody: Record<string, unknown>,
		beginList: LogEvent[],
		beginIdx: number,
		laterSegIds: number[],
	): Promise<LogTraceDetail> {
		const slot = beginBody.id;
		// The request tree the begin belongs to: SSE lines correlate by it (a
		// slot is reused by the next request; a traceId never is)
		const tree = beginBody.traceId;
		const beginControlId = beginBody.controlId;

		// Chapter bounds for this trace: a trace belongs to one run (chapter)
		// and must never cross into a subsequent run even if the original run
		// crashed before emitting an end event or a run-end marker.
		const chapters = this.timeline?.chapters ?? [];
		let owningChapter: (typeof chapters)[number] | undefined;
		let nextChapterSeq: number | undefined;
		for (let chIdx = 0; chIdx < chapters.length; chIdx++) {
			const ch = chapters[chIdx];
			if (typeof ch.beginSeq === 'number' && ch.beginSeq <= traceId) {
				owningChapter = ch;
				const nxt = chapters[chIdx + 1]?.beginSeq;
				nextChapterSeq = typeof nxt === 'number' ? nxt : undefined;
			}
		}
		const chapterEndTime = typeof owningChapter?.endTime === 'number' ? owningChapter.endTime : undefined;

		const events: LogEvent[] = [];
		let stopped = false;
		let open = true;
		let endTime: number | undefined;
		let calls = 0;
		const consume = (list: LogEvent[], fromIdx: number): void => {
			for (let i = fromIdx; i < list.length && !stopped; i++) {
				const ev = list[i];
				const seq = ev.body.logSeq;
				if (seq < traceId) continue;
				if (nextChapterSeq !== undefined && seq >= nextChapterSeq) {
					stopped = true;
					open = false;
					if (endTime === undefined && chapterEndTime !== undefined) endTime = chapterEndTime;
					return;
				}
				const body = ev.body as Record<string, unknown> | undefined;
				if (!body) continue;
				if (seq > traceId && ev.event === 'apaevt_log_lifecycle') {
					const action = body.action;
					if (action === 'run-end' || action === 'run-begin') {
						stopped = true;
						open = false;
						if (action === 'run-end') endTime = ev.body.eventTime;
						else if (endTime === undefined && chapterEndTime !== undefined) endTime = chapterEndTime;
						return;
					}
				}
				// In multi-control streams, ignore events from a different control.
				const evControlId = body.controlId;
				if (beginControlId !== undefined && beginControlId !== null && evControlId !== undefined && evControlId !== null && evControlId !== beginControlId) {
					continue;
				}
				// The trace's events: its flow ops (slot = body.id) and the
				// node's SSE narration in the same request tree (body.traceId)
				const isFlow = ev.event === 'apaevt_flow' && body.id === slot;
				const isSse = ev.event === 'apaevt_sse' && tree !== undefined && body.traceId === tree;
				if (!isFlow && !isSse) continue;
				// A second begin on the same slot means the prior request ended
				// without emitting an end event; stop before stitching the next request.
				if (isFlow && seq > traceId && body.op === 'begin') {
					stopped = true;
					open = false;
					return;
				}
				// Seq-dedupe across sources (a tail copy may duplicate disk).
				if (events.length > 0 && events[events.length - 1].body.logSeq >= seq) continue;
				events.push(ev);
				if (isFlow && body.op === 'enter') calls += 1;
				if (isFlow && body.op === 'end') {
					stopped = true;
					open = false;
					endTime = ev.body.eventTime;
				}
			}
		};
		const spanFirstSeq = new Map<number, number>();
		for (const span of this.timeline?.segments ?? []) {
			if (span.id !== undefined && typeof span.seq === 'number') spanFirstSeq.set(span.id, span.seq);
		}
		consume(beginList, beginIdx);
		for (const segId of laterSegIds) {
			if (stopped) break;
			const firstSeq = spanFirstSeq.get(segId);
			if (nextChapterSeq !== undefined && firstSeq !== undefined && firstSeq >= nextChapterSeq) break;
			const seg = await this.ensureSegment(segId);
			if (seg) consume(seg.events, 0);
		}
		if (!stopped) consume(this.live.events, 0);

		if (open && chapterEndTime !== undefined) {
			open = false;
			if (endTime === undefined) endTime = chapterEndTime;
		}

		const summary: LogTraceSummary = {
			id: traceId,
			doc: (beginBody.component as string | undefined) ?? ((beginBody.pipes as string[] | undefined)?.[0] ?? undefined),
			beginTime: beginEvent.body.eventTime,
			...(endTime !== undefined ? { elapsed: Math.max(0, endTime - beginEvent.body.eventTime) } : {}),
			calls,
			open,
		};
		return { summary, events };
	}

	// =========================================================================
	// TRANSPORT
	// =========================================================================

	/**
	 * Stream reconstructed events to `cb`, in order, strictly after the seed
	 * watermark, paced by `speed`. Auto-pins to live on catching the wall
	 * clock; while pinned, delivery follows event arrival.
	 *
	 * @param pos - Optional position to seek first (number | 'live').
	 * @param speed - 0 = as fast as possible; 0.25/1/10 = time-scaled.
	 * @param cb - Receives `{ event }` items.
	 */
	async play(pos: LogPosition | undefined, speed: number, cb: LogPlayCallback): Promise<void> {
		this.assertOpen();
		// Either form takes the transport (see OWNERSHIP): whatever an earlier
		// call still has in flight is superseded, a positionless resume
		// included, so a late answer never moves the position this play
		// delivers from.
		const generation = this.take();
		if (pos === undefined) {
			// A resume: the position and the watermark stay as they are, and
			// THE delivery loop restarts with this callback and speed (a shown
			// stream stays one: it still goes live where its recording ends)
			this.startDelivery(speed, cb);
			return;
		}
		// With a position it is the seed-then-stream protocol: the current
		// delivery stops at once, so an event that arrives while the position
		// is being read is kept for THIS play and never reaches the callback
		// it replaces. A later call that lands meanwhile owns the transport:
		// this play then starts nothing.
		this.playing = false;
		if (!(await this.reach(pos, generation))) return;
		// It pauses where a completed recording ends
		this.keepWatching = false;
		this.startDelivery(speed, cb);
	}

	/**
	 * Show this time, and play forward: the whole protocol in one call.
	 *
	 * Positions the session at `pos`, delivers ONE snapshot of the state there
	 * (`{ snapshot }`), then every later event (`{ event }`) in order, paced by
	 * `speed`, rolling into live when it catches the wall clock. It works
	 * whether or not a log exists at the position:
	 *
	 * - a stream that has never logged, or a position before its first run,
	 *   gives a snapshot with a null status and then the first run's events
	 *   when one starts;
	 * - a position between two runs gives the state the earlier run ended
	 *   in, then the next run's events when the playback clock reaches them;
	 * - where `play()` pauses at the end of a completed recording, a shown
	 *   stream goes live there, and the next run is delivered as it starts;
	 * - a server that cannot be reached yet is tried again every second,
	 *   and the snapshot arrives once it answers. Nothing is delivered
	 *   before the snapshot, and live events that arrive meanwhile are kept
	 *   and delivered after it, in order;
	 * - a read that fails AFTER the snapshot (the connection dropped) is
	 *   made again every second from the last event delivered: delivery
	 *   resumes there, with no second snapshot.
	 *
	 * Any later transport call (`seek()`, `show()`, `play()`, `pause()`,
	 * `closeEventStream()`) replaces this one: nothing of it reaches its
	 * callback afterwards (see OWNERSHIP).
	 *
	 * @param pos - Epoch seconds, or 'live' for now.
	 * @param speed - 0 = as fast as possible; 0.25/1/10 = time-scaled.
	 * @param cb - Receives one `{ snapshot }`, then `{ event }` items.
	 * @returns When the position was reached and delivery started, or the first attempt failed and a retry is pending.
	 */
	async show(pos: LogPosition, speed: number, cb: LogShowCallback): Promise<void> {
		this.assertOpen();
		const generation = this.take();
		// The current delivery stops at once: nothing of it reaches the new
		// callback, and what arrives meanwhile is kept for this show
		this.playing = false;
		await this.showFrom(generation, pos, speed, cb);
	}

	/**
	 * One attempt of a `show()`: reach the position, deliver its snapshot and start delivery; on failure, try again later.
	 *
	 * @param generation - The generation the show took; a retry keeps it.
	 * @param pos - The position to show.
	 * @param speed - The playback speed.
	 * @param cb - The show callback.
	 */
	private async showFrom(generation: number, pos: LogPosition, speed: number, cb: LogShowCallback): Promise<void> {
		let status: Record<string, unknown> | null;
		try {
			// A call that landed later owns the session now: this show ends without touching it
			if (!(await this.reach(pos, generation))) return;
			status = await this.getStatus();
		} catch {
			// The position could not be read (the server is not reachable yet):
			// nothing is delivered, arrivals are kept, and the attempt repeats
			if (generation !== this.generation || this.closed) return;
			this.retryTimer = setTimeout(() => {
				this.retryTimer = null;
				void this.showFrom(generation, pos, speed, cb);
			}, SHOW_RETRY_MS);
			return;
		}
		if (generation !== this.generation || this.closed) return;
		// The session is a shown stream from here, before the snapshot: a
		// handler that pauses it leaves a stream the next play() still
		// follows past the end of its recording
		this.keepWatching = true;
		this.deliver(cb, { snapshot: { position: this.position(), status } });
		// The snapshot handler may have replaced this show (a re-show, a pause, a close)
		if (generation !== this.generation || this.closed) return;
		this.startDelivery(speed, cb);
	}

	/**
	 * Start THE delivery loop at the current position, retiring any other.
	 *
	 * @param speed - The playback speed.
	 * @param cb - Receives the `{ event }` items.
	 */
	private startDelivery(speed: number, cb: LogPlayCallback): void {
		this.speed = speed;
		this.callback = cb;
		this.playing = true;
		// A new loop has its whole walk ahead of it: arrivals wait in the
		// bucket until it runs out (see LIVE ARRIVALS)
		this.direct = false;
		// Exactly ONE delivery loop: a replay of play() (resume, speed change)
		// retires any pump still awaiting a fetch via the epoch guard.
		this.stopTimer();
		this.pumpEpoch += 1;
		void this.pump(this.pumpEpoch);
	}

	/**
	 * Freeze the position (unpins live; a later play resumes from here).
	 *
	 * Frozen means frozen: a show, play or seek still reaching a position
	 * when the pause lands is superseded, so its late answer never moves
	 * the position afterwards (nor starts delivery, nor re-pins to live);
	 * a show's pending retry and a delivery read's retry are dropped too.
	 */
	pause(): void {
		this.take();
		this.basePos = this.position();
		this.pinned = false;
		this.playing = false;
	}

	/**
	 * Feed one live event from the host's subscription. It is delivered to
	 * the callback immediately only when the delivery loop has nothing left
	 * to deliver AND it is the very next event (arrival then paces live
	 * delivery); otherwise it is retained and the loop delivers it in its
	 * turn (see LIVE ARRIVALS and DISK FIRST).
	 *
	 * A host's feed is the stream's own, so a body need not name the stream;
	 * but a stamp it does carry must agree with it (its project, source, run
	 * kind, audience, version): an event of another continuum is refused
	 * here as it is on the client's own feed.
	 *
	 * @param msg - A stamped event message from the live feed.
	 */
	ingestLive(msg: LogEvent): void {
		const body = msg?.body as Record<string, unknown> | undefined;
		if (this.closed || !body || typeof body !== 'object' || !this.isOwn(body, false)) return;
		this.ingest(msg);
	}

	/**
	 * Take one event that IS this stream's (see {@link isOwn}) into the bucket.
	 *
	 * @param msg - The event, from either door.
	 */
	private ingest(msg: LogEvent): void {
		// The continuum stamps live in the BODY — the only place they exist
		// (the DAP header seq is this connection's protocol counter,
		// meaningless here). An event without body stamps is not a stamped
		// task event; drop it.
		const stamps = msg.body as Record<string, unknown> | undefined;
		const seq = stamps?.logSeq;
		const eventTime = stamps?.eventTime;
		// A seq is a whole number (the continuum counts events): anything
		// else is not a continuum stamp, in either SDK
		if (this.closed || typeof seq !== 'number' || !Number.isInteger(seq) || typeof eventTime !== 'number' || !Number.isFinite(eventTime)) return;
		// A duplicate of something already bucketed: nothing new.
		const last = this.live.events[this.live.events.length - 1];
		if (seq <= (last?.body.logSeq ?? 0)) return;
		this.live.events.push(msg);
		this.liveBytes += JSON.stringify(msg).length;
		this.arrivals.set(msg, ++this.clock);
		// LIVE MODE: deliver the arrival directly — the wire is ordered, so
		// arrival order IS delivery order. Only once the delivery loop has
		// handed over (`direct`): while it still walks, paces or waits to
		// read again, the disk may hold events before this one, and the loop
		// delivers both in order when it reaches the bucket.
		if (this.direct && this.playing && this.callback && seq > this.watermark) {
			if (seq === this.watermark + 1) {
				this.watermark = seq;
				this.deliver(this.callback, { event: msg });
				// The callback may have taken the transport; when it did not,
				// a run that just ended still owes its recorded-only marker
				if (this.direct) this.armTailRead(msg);
			} else {
				// DISK FIRST: the wire skipped a seq, so the disk may hold what
				// it did not carry (events sent while the connection was down,
				// the log-only run markers). Back to the loop, which reads the
				// disk up to this arrival and then delivers it from the bucket.
				this.catchUp(false);
			}
		}
		// Size backstop: past the threshold, split the bucket against a
		// fresh catalog (async — arrivals keep landing while it runs).
		if (this.liveBytes > LIVE_BUCKET_SPLIT_BYTES && !this.reconciling) {
			this.reconciling = true;
			void this.splitLiveBucket();
		}
	}

	/**
	 * Hand one item to a consumer's callback, and survive it.
	 *
	 * A callback that throws (or returns a promise that rejects) is the
	 * consumer's failure, not the stream's: it is reported once through the
	 * client's debug channel (`debugMessage`), and delivery goes on with the
	 * next event. The item counts as delivered: the watermark is already
	 * past it, so it is neither lost to a stalled loop nor delivered twice.
	 *
	 * @param cb - The consumer's callback.
	 * @param item - The item to hand it.
	 */
	private deliver<T>(cb: (item: T) => void, item: T): void {
		const report = (error: unknown): void => {
			// Best effort, the wording included: the debug channel ends in
			// the caller's own `onDebugMessage`, and a thrown value need not
			// even convert to a string (`Object.create(null)`). Neither may
			// stop the stream the report says goes on
			try {
				const text = `LogEventStream: the callback failed on an item and delivery goes on: ${error instanceof Error ? error.message : String(error)}`;
				const debug = (this.client as { debugMessage?: (message: string) => void }).debugMessage;
				if (typeof debug === 'function') debug.call(this.client, text);
				else console.log(text);
			} catch {
				// Nothing to tell it with
			}
		};
		try {
			const outcome = cb(item) as unknown;
			if (outcome instanceof Promise) outcome.catch(report);
		} catch (error) {
			report(error);
		}
	}

	/**
	 * Leave direct delivery and go back to the delivery loop (DISK FIRST).
	 *
	 * The loop reads the disk from the delivered watermark, delivers what it
	 * finds and what the bucket holds, in order, and hands over to direct
	 * delivery again. Arrivals meanwhile wait in the bucket. The disk reads
	 * a gap asks for are paced wherever they are made, by the loop itself
	 * (see {@link paceGapRead}): the first at once, the next no sooner than
	 * `CATCH_UP_MS` after it.
	 *
	 * The stream is LIVE here, so the playback clock is now: a paced
	 * playback (speed > 0) measures each event's wait from it. Left where
	 * the hand-over put it, the first event after ten quiet minutes would
	 * be held back ten minutes.
	 *
	 * @param fresh - True when the catalog in hand cannot be trusted to list what was recorded since (the connection came back; a run just ended): it is read again, by this loop or by the one already under way.
	 */
	private catchUp(fresh: boolean): void {
		// Said to whoever reads next, a loop already under way included: its
		// own hand-over reads the catalog and walks again when it changed. A
		// reconnect that lands while a loop is walking must not be lost with
		// the early return below (the segment that opened while the
		// connection was down would never be read)
		if (fresh && !this.closed) this.staleAt = ++this.clock;
		if (!this.direct || !this.playing || this.closed || !this.callback) return;
		this.direct = false;
		this.basePos = this.position();
		this.stopTimer();
		this.stopTailRead();
		this.pumpEpoch += 1;
		void this.pump(this.pumpEpoch);
	}

	/**
	 * After a run's end was delivered: read the disk once more, a moment later.
	 *
	 * The server records the run-end marker AFTER the last event it sends
	 * (the task's end), and never sends the marker. No later arrival reveals
	 * it, so without this a live stream would deliver it only with the next
	 * run or the next reconnect. One read, `TAIL_READ_MS` after the hand-over
	 * that follows the end; a marker not there yet is found by whichever of
	 * those comes first, as before.
	 *
	 * @param delivered - The event just delivered, when there is one (the pump calls with none at its hand-over).
	 */
	private armTailRead(delivered?: LogEvent): void {
		if (delivered && delivered.event === 'apaevt_task' && (delivered.body as Record<string, unknown>).action === 'end') this.tailDue = true;
		if (!this.tailDue || !this.direct || this.tailTimer !== null) return;
		this.tailTimer = setTimeout(() => {
			this.tailTimer = null;
			this.tailDue = false;
			this.catchUp(true);
		}, TAIL_READ_MS);
	}

	/** Drop a pending tail read. */
	private stopTailRead(): void {
		if (this.tailTimer !== null) {
			clearTimeout(this.tailTimer);
			this.tailTimer = null;
		}
	}

	/** Dispose the session (stops playback, clears caches). A second call does nothing. */
	closeEventStream(): void {
		if (this.closed) return;
		// Release this session's monitor registration (refcounted) — the key
		// must match the registration's exactly, scope included, so both go
		// through monitorScope(). Only a registration the client HOLDS (one
		// that failed took no count, and one still on its way hands its own
		// back when it lands: registerMonitor), and once: any other release
		// would take a count that belongs to another holder of the key.
		if (this.monitorRegistered) {
			this.monitorRegistered = false;
			void this.client.removeMonitor(this.monitorScope(), ['all']).catch(() => undefined);
		}
		this.unsubscribe?.();
		this.unsubscribe = null;
		this.unsubscribeConnected?.();
		this.unsubscribeConnected = null;
		this.take();
		this.playing = false;
		this.cache.clear();
		this.emptyAt.clear();
		this.live.events = [];
		this.liveBytes = 0;
		this.closed = true;
	}

	/**
	 * Size-triggered bucket SPLIT: reload the catalog and drop the prefix
	 * the server provably holds — anything with seq below the ACTIVE
	 * segment's first seq lives in a sealed, cataloged segment and is
	 * fetchable as a real segment. The retained suffix is at most the
	 * active segment's worth of events.
	 */
	private async splitLiveBucket(): Promise<void> {
		try {
			await this.refreshTimeline(true);
			if (this.closed) return;
			const spans = this.timeline?.segments ?? [];
			const cutoff = spans.length ? spans[spans.length - 1].seq : undefined;
			if (typeof cutoff !== 'number') return;
			this.dropLiveBucketPrefix(cutoff - 1);
		} catch {
			// A failed catalog read leaves the bucket as-is; the next arrival
			// past the threshold retries.
		} finally {
			this.reconciling = false;
		}
	}

	/** Split operation: drop bucket events with seq <= coveredSeq. */
	private dropLiveBucketPrefix(coveredSeq: number): void {
		const events = this.live.events;
		const from = firstSeqAbove(events, coveredSeq);
		if (from === 0) return;
		this.live.events = events.slice(from);
		this.liveBytes = this.live.events.reduce((sum, event) => sum + JSON.stringify(event).length, 0);
	}

	// =========================================================================
	// PUMP (the delivery loop)
	// =========================================================================

	/** Deliver the next due event(s); reschedule or pin as appropriate. */
	private async pump(epoch: number): Promise<void> {
		if (epoch !== this.pumpEpoch || !this.playing || this.closed || !this.callback) return;

		let delivered = 0;
		for (;;) {
			if (epoch !== this.pumpEpoch || !this.playing || this.closed) return;
			let next: LogEvent | null;
			try {
				next = await this.nextEvent(epoch);
			} catch {
				// A read failed mid-delivery (the connection dropped): the same
				// read is made again later, from the delivered watermark
				this.retryDelivery(epoch);
				return;
			}
			if (epoch !== this.pumpEpoch || !this.playing || this.closed) return;
			if (next === null) {
				// The history walk ran out of buckets. A still-writing stream
				// means we caught the wall clock: flip to LIVE MODE — from
				// here arrivals deliver directly in ingestLive. A completed
				// stream simply ran out of disc: play() pauses at the end,
				// while a SHOWN stream (show()) goes live there too — nothing
				// recorded is left before now, so whatever comes next (a new
				// run) is an arrival, delivered as it lands.
				const walked = this.timelineStored;
				try {
					await this.refreshTimeline();
				} catch {
					this.retryDelivery(epoch);
					return;
				}
				if (epoch !== this.pumpEpoch || !this.playing || this.closed) return;
				// The read above (or another caller's meanwhile) stored a newer
				// catalog than the one the walk used: it may list a segment the
				// walk never saw. The walk goes on, over that catalog
				if (this.timelineStored !== walked) continue;
				if (this.timeline?.completed === false || this.keepWatching) {
					// An arrival that landed in the bucket during the awaits
					// above is delivered by the loop, in its turn and after
					// whatever the disk holds before it: the walk goes on
					if (firstSeqAbove(this.live.events, this.watermark) < this.live.events.length) continue;
					// THE hand-over: nothing is left to deliver, so from here an
					// arrival that is the very next event goes straight to the
					// callback. No await separates the checks above from these
					// lines, so no arrival falls into the seam.
					this.pinned = true;
					this.basePos = Date.now() / 1000;
					this.direct = true;
					// A run whose end the loop just delivered still owes its marker
					this.armTailRead();
				} else {
					this.pause();
				}
				return;
			}

			const eventTime = next.body.eventTime;
			if (this.speed > 0) {
				const delayMs = Math.max(0, ((eventTime - this.basePos) / this.speed) * 1000);
				if (delayMs > 4) {
					// A timer waits at most MAX_TIMER_MS: a longer delay (a long
					// gap between runs at a slow speed) fires at once in a
					// JavaScript runtime. The wait is taken in pieces, and the
					// playback clock moves by the piece waited
					const waitMs = Math.min(delayMs, MAX_TIMER_MS);
					const reached = waitMs < delayMs ? this.basePos + (waitMs / 1000) * this.speed : eventTime;
					this.timer = setTimeout(() => {
						// Advance the playback clock past the wait so the
						// re-entered pump computes a zero delay and delivers —
						// without this the same event reschedules the same
						// wait forever and timed playback stalls. Guarded:
						// a retired epoch must not touch the live clock.
						if (epoch === this.pumpEpoch && this.playing) {
							this.basePos = Math.max(this.basePos, reached);
						}
						void this.pump(epoch);
					}, waitMs);
					return;
				}
			}

			this.watermark = next.body.logSeq;
			this.basePos = Math.max(this.basePos, eventTime);
			if (next.event === 'apaevt_task' && (next.body as Record<string, unknown>).action === 'end') this.tailDue = true;
			this.deliver(this.callback, { event: next });
			// The callback may have taken the transport (a pause, a re-show)
			if (epoch !== this.pumpEpoch || !this.playing || this.closed || !this.callback) return;

			// At speed 0, yield to the event loop between batches so a huge
			// catch-up cannot starve the host.
			if (this.speed === 0 && ++delivered % FLAT_OUT_BATCH === 0) {
				this.timer = setTimeout(() => void this.pump(epoch), 0);
				return;
			}
		}
	}

	/**
	 * Re-enter the delivery loop after a failed read, while it is still THE loop.
	 *
	 * The watermark only moves when an event is delivered, so the retry
	 * resumes exactly where delivery stopped: nothing is skipped, nothing is
	 * delivered twice, and no second snapshot is sent. A replacement (a new
	 * show, play or seek), a pause or a close cancels the pending retry with
	 * the timer or retires it by its epoch.
	 *
	 * @param epoch - The delivery loop the failed read belonged to.
	 */
	private retryDelivery(epoch: number): void {
		if (epoch !== this.pumpEpoch || !this.playing || this.closed) return;
		// The retry reads the catalog again first: a segment that failed
		// because it is gone (trimmed) is no longer listed, and the walk
		// passes it instead of asking for it every second for ever
		this.staleAt = ++this.clock;
		this.timer = setTimeout(() => void this.pump(epoch), SHOW_RETRY_MS);
	}

	/**
	 * The next undelivered event (seq > watermark), reading forward as needed.
	 *
	 * 1. The recording, in CATALOG order, from the span that holds
	 *    watermark + 1. The cache only saves a fetch; it never decides the
	 *    order: a session that showed live (the newest segment cached) and
	 *    was then shown an earlier position holds segments with a hole
	 *    between them, and walking the cache would jump the hole. A segment
	 *    whose cached copy ran out is read again where it may hold more
	 *    (see {@link mayHoldMore}).
	 * 2. The live bucket, last. Its next event is delivered at once when it
	 *    is the very next seq. Across a gap it is delivered only on the
	 *    evidence of THIS walk (DISK FIRST): the catalog the walk used was
	 *    asked for after that event arrived, no newer catalog was stored
	 *    while it walked, and the last segment was read after the event
	 *    arrived. Otherwise the stale part is read again and the walk
	 *    repeated, so whatever was recorded before the event is delivered
	 *    before it. Those reads are paced (see {@link paceGapRead}).
	 *
	 * @param epoch - The delivery loop asking; a loop replaced while it waited its pacing out gets null and stops.
	 * @returns The event, or null when nothing is left on disk or in the bucket.
	 */
	private async nextEvent(epoch: number): Promise<LogEvent | null> {
		// One pacing wait per call, however many reads the gap then takes
		let paced = false;
		const gapRead = async (): Promise<boolean> => {
			if (paced) return true;
			paced = true;
			return this.paceGapRead(epoch);
		};

		// A loop that was replaced, paused or closed while it awaited a read
		// asks for nothing more (the loop itself tests the same after this
		// returns; here it keeps a retired walk from starting new reads)
		const retired = (): boolean => epoch !== this.pumpEpoch || !this.playing || this.closed;

		for (;;) {
			await this.refreshTimeline();
			if (retired()) return null;
			// The catalog THIS walk uses: which answer it is, and when it was
			// asked for. Another caller (a bucket split, a host's getChapters)
			// may store a newer one while the walk awaits; the gap below is
			// judged against the one the walk actually used
			const walked = this.timelineStored;
			const walkedAskedAt = this.catalogAskedAt;
			// When this walk began: an empty answer for the last span asked
			// before it was not this walk's read
			const walkStartedAt = ++this.clock;
			const spans = (this.timeline?.segments ?? []).filter((span) => span.id !== undefined);
			let from = 0;
			for (let i = 0; i < spans.length; i++) {
				const first = spans[i].seq;
				if (typeof first === 'number' && first <= this.watermark + 1) from = i;
			}
			// When the LAST segment was read (a catalog that lists none has
			// nothing to read, so nothing to miss)
			let lastCheckedAt = Number.POSITIVE_INFINITY;
			for (let i = from; i < spans.length; i++) {
				const segId = spans[i].id as number;
				let seg = await this.ensureSegment(segId);
				if (retired()) return null;
				// An empty answer for a span the catalog shows FOLLOWED by
				// another has a time too. Asked before that catalog was stored
				// (a fetch another reader had on its way), it may predate the
				// span's events: the walk would pass them, and they would be
				// below the watermark for good. It is asked again, once: the
				// new answer is later than the catalog
				// The LAST span the same way, against the start of this walk: an
				// older "nothing there" there would hand over with a recorded
				// event still unread, until the next gap or reconnect
				const emptyBefore = i < spans.length - 1 ? this.catalogStoredAt : walkStartedAt;
				if (!seg && (this.emptyAt.get(segId) ?? 0) < emptyBefore) {
					seg = await this.ensureSegment(segId);
					if (retired()) return null;
				}
				if (!seg) {
					// A span whose segment holds nothing (trimmed, or not
					// written yet) has nothing to deliver. For the LAST span
					// that answer is still a read of the disk, with a time: one
					// asked before the bucket's event arrived proves nothing
					// about what was recorded before it
					if (i === spans.length - 1) lastCheckedAt = this.emptyAt.get(segId) ?? 0;
					continue;
				}
				let idx = firstSeqAbove(seg.events, this.watermark);
				const more = idx >= seg.events.length ? this.mayHoldMore(seg, spans[i + 1]?.seq) : false;
				if (more) {
					if (more === 'gap' && !(await gapRead())) return null;
					await this.extendSegment(seg, retired);
					if (retired()) return null;
					idx = firstSeqAbove(seg.events, this.watermark);
				}
				if (i === spans.length - 1) lastCheckedAt = seg.checkedAt;
				if (idx < seg.events.length) {
					// Touch on serve: the segment being played must stay
					// most-recently-used, never the LRU victim
					this.touch(seg);
					return seg.events[idx];
				}
			}

			const tail = this.bucketNext();
			if (tail !== null && tail.body.logSeq === this.watermark + 1) return tail;
			// Nothing next in the bucket, or a gap before it. A newer catalog
			// stored during the walk may list a segment this walk never saw:
			// walk that one
			if (this.timelineStored !== walked) continue;
			if (tail === null) return null;
			const arrivedAt = this.arrivals.get(tail) ?? 0;
			if (walkedAskedAt > arrivedAt && lastCheckedAt > arrivedAt) return tail;
			if (!(await gapRead())) return null;
			// The catalog predates the arrival: read it again. (When only the
			// last segment does, the next walk reads it: mayHoldMore.)
			if (walkedAskedAt <= arrivedAt) await this.refreshTimeline(true);
		}
	}

	/**
	 * Wait out the pacing of the disk reads a gap asks for (see `CATCH_UP_MS`).
	 *
	 * @param epoch - The delivery loop asking.
	 * @returns True when the read may be made; false when the loop was replaced (or stopped) while it waited.
	 */
	private async paceGapRead(epoch: number): Promise<boolean> {
		const wait = this.caughtUpAt + CATCH_UP_MS - Date.now();
		if (wait > 0) await new Promise<void>((resolve) => setTimeout(resolve, wait));
		if (epoch !== this.pumpEpoch || !this.playing || this.closed) return false;
		this.caughtUpAt = Date.now();
		return true;
	}

	/** The bucket's next undelivered event, or null. */
	private bucketNext(): LogEvent | null {
		const idx = firstSeqAbove(this.live.events, this.watermark);
		return idx < this.live.events.length ? this.live.events[idx] : null;
	}

	/**
	 * Whether the disk may hold more of a segment than its cached copy, which ran out.
	 *
	 * - A segment FOLLOWED by another in the catalog is sealed. Its copy is
	 *   short only when it was read while it was still being written: it
	 *   ends before the next span's first seq and was read before the
	 *   catalog in hand arrived.
	 * - The LAST segment grows. With nothing waiting in the bucket it is
	 *   read again every time (that read is how recorded events the wire
	 *   never carried are found). With the very next seq waiting in the
	 *   bucket nothing can lie between, and it is not read. With a bucket
	 *   event waiting across a gap, only what was recorded BEFORE that
	 *   event matters, and the server records an event before it sends it:
	 *   a read asked after it arrived has it all.
	 *
	 * @param seg - The cached segment, with nothing left above the watermark.
	 * @param nextFirstSeq - The first seq of the span after it, when there is one.
	 * @returns False when the copy is complete; `'grow'` when it should be read again from where it ends; `'gap'` when that read is asked for by a gap in the arrivals (and is therefore paced).
	 */
	private mayHoldMore(seg: CachedSegment, nextFirstSeq: number | undefined): false | 'grow' | 'gap' {
		if (typeof nextFirstSeq === 'number') {
			const lastSeq = seg.events[seg.events.length - 1]?.body.logSeq ?? 0;
			return lastSeq < nextFirstSeq - 1 && seg.checkedAt < this.catalogStoredAt ? 'grow' : false;
		}
		const tail = this.bucketNext();
		if (tail === null) return 'grow';
		if (tail.body.logSeq === this.watermark + 1) return false;
		return seg.checkedAt < (this.arrivals.get(tail) ?? 0) ? 'gap' : false;
	}

	// =========================================================================
	// SEGMENT MATERIALIZATION (internals — storage stays invisible)
	// =========================================================================

	/**
	 * The catalog span that covers `pos`: the last one that starts at or
	 * before it, the first one for a position before them all.
	 *
	 * @param pos - Epoch seconds.
	 * @returns The span, or undefined when the catalog in hand lists none.
	 */
	private coveringSpan(pos: number): LogChaptersResult['segments'][number] | undefined {
		const spans = (this.timeline?.segments ?? []).filter((span) => span.id !== undefined);
		let covering = spans[0];
		for (const span of spans) {
			if ((span.startTime ?? 0) <= pos) covering = span;
		}
		return covering;
	}

	/** Ensure the segment covering `pos` is cached; return it. */
	private async ensureCoveringSegment(pos: number): Promise<CachedSegment | null> {
		await this.refreshTimeline();
		const coveringId = this.coveringSpan(pos)?.id;
		if (coveringId === undefined) return null;
		return this.ensureSegment(coveringId);
	}

	/**
	 * Move a segment to most-recently-used (Map order IS the LRU order).
	 *
	 * Only a segment the cache still holds: one evicted while its reader
	 * awaited a read is served from the reader's own reference, and is not
	 * put back.
	 */
	private touch(seg: CachedSegment): void {
		if (this.cache.get(seg.id) !== seg) return;
		this.cache.delete(seg.id);
		this.cache.set(seg.id, seg);
	}

	/**
	 * Fetch + decode one segment (all chunks) into the cache (LRU-capped).
	 *
	 * ONE fetch per segment at a time: two callers that both miss the cache
	 * (the delivery loop and a `getTrace`, a retired loop and its
	 * replacement) await the same fetch and get the same object.
	 */
	private ensureSegment(segId: number): Promise<CachedSegment | null> {
		const cached = this.cache.get(segId);
		if (cached) {
			this.touch(cached);
			return Promise.resolve(cached);
		}
		const pending = this.loading.get(segId);
		if (pending) return pending;

		const fetching = (async (): Promise<CachedSegment | null> => {
			const decoder = new SegmentDecoder();
			const seg: CachedSegment = { id: segId, keyframe: null, events: [], decoder, nextOffset: 0, final: false, checkedAt: 0 };
			await this.extendSegment(seg);
			if (seg.keyframe === null && seg.events.length === 0 && seg.final) {
				// Nothing there. WHEN that was read is kept: the walk needs
				// it for the last span (see nextEvent)
				if (!this.closed) this.emptyAt.set(segId, seg.checkedAt);
				return null;
			}
			this.emptyAt.delete(segId);
			// Closed while it was fetched: nothing is cached for a dead session
			if (this.closed) return seg;
			this.cache.set(segId, seg);
			// LRU eviction: drop from the front of the Map until under the cap
			// (evicted segments re-materialize with one raw fetch).
			while (this.cache.size > MAX_RESIDENT_SEGMENTS) {
				const oldestId = this.cache.keys().next().value as number;
				this.cache.delete(oldestId);
			}
			return seg;
		})().finally(() => {
			this.loading.delete(segId);
		});
		this.loading.set(segId, fetching);
		return fetching;
	}

	/**
	 * Continue fetching a segment from its stored offset (active growth).
	 *
	 * ONE read per segment at a time. Two reads from the same offset would
	 * both append what they got: the events twice, out of order for the
	 * seq-ordered search, and doubled console lines and traces.
	 *
	 * And every caller gets a read ASKED AFTER ITS CALL. A read already in
	 * flight was asked before this caller needed one, so it may predate
	 * what the caller is looking for (an event recorded since; the last
	 * event of a segment the catalog now shows as sealed). The caller waits
	 * that read out and then makes its own, or joins one a later caller
	 * started meanwhile. Joined blindly, the walk could pass a sealed
	 * segment on a read made before its last event was written, and that
	 * event would be below the watermark for good.
	 */
	private async extendSegment(seg: CachedSegment, retired?: () => boolean): Promise<void> {
		const earlier = seg.extending;
		if (earlier) {
			// Its failure is its own caller's; this one reads again
			await earlier.catch(() => undefined);
			// A walk retired while it waited (closed, paused, replaced) asks
			// for nothing of its own
			if (retired?.()) return;
			if (seg.extending) return seg.extending;
		}
		const reading = this.readSegment(seg).finally(() => {
			if (seg.extending === reading) seg.extending = null;
		});
		seg.extending = reading;
		return reading;
	}

	/** One read of a segment from where its copy ends (see {@link extendSegment}). */
	private async readSegment(seg: CachedSegment): Promise<void> {
		// The clock when this read is ASKED, kept only once it succeeded
		const askedAt = ++this.clock;
		let offset = seg.nextOffset ?? 0;
		for (;;) {
			const chunk = await this.client.log.segment(this.stream, seg.id, { offset });
			if (chunk.data) {
				const parsed = parseSegmentChunk(chunk.data, seg.decoder);
				if (parsed.keyframe) seg.keyframe = parsed.keyframe;
				for (const ev of parsed.events) {
					if (ev.body.logSeq > this.maxDiskSeq) this.maxDiskSeq = ev.body.logSeq;
					seg.events.push(ev);
				}
			}
			seg.final = chunk.final;
			seg.nextOffset = chunk.nextOffset ?? chunk.size;
			if (chunk.final || chunk.nextOffset === null) break;
			offset = chunk.nextOffset;
		}
		seg.checkedAt = askedAt;
		// Disk coverage advanced: split the bucket's now-covered prefix out —
		// the same operation as the size-triggered catalog split.
		this.dropLiveBucketPrefix(this.maxDiskSeq);
	}

	// =========================================================================
	// FOLDS (state-at-position, keyframe + interior)
	// =========================================================================

	/** All events of `seg` plus the live bucket, with eventTime ≤ pos, in order. */
	private eventsThrough(seg: CachedSegment | null, pos: number): LogEvent[] {
		const events = seg ? seg.events.filter((e) => e.body.eventTime <= pos) : [];
		// The bucket is the stream's newest segment — it participates in the
		// fold exactly like disk events (dedupe is structural: the bucket
		// holds only seqs beyond maxDiskSeq).
		const lastDisk = events[events.length - 1]?.body.logSeq ?? 0;
		for (const ev of this.live.events) {
			if (ev.body.eventTime <= pos && ev.body.logSeq > lastDisk) events.push(ev);
		}
		return events;
	}

	/** Fold open/closed trace state from the keyframe + interior ≤ pos. */
	private foldTraces(
		seg: CachedSegment | null,
		pos: number,
	): { open: Map<number | string, LogTraceSummary>; closed: LogTraceSummary[]; approxBegin: Set<number | string> } {
		const open = new Map<number | string, LogTraceSummary>();
		const closed: LogTraceSummary[] = [];
		// Keys whose beginTime fell back to a frame's enterTime (an old keyframe without beginTime): no elapsed
		const approxBegin = new Set<number | string>();

		for (const trace of seg?.keyframe?.openTraces ?? []) {
			if (!open.has(trace.id)) {
				open.set(trace.id, {
					id: trace.id,
					...(typeof trace.beginSeq === 'number' ? { beginSeq: trace.beginSeq } : {}),
					doc: trace.doc,
					beginTime: trace.beginTime,
					...(typeof trace.calls === 'number' ? { calls: trace.calls } : {}),
					open: true,
					touched: trace.touched ? [...trace.touched] : undefined,
				});
			}
		}
		for (const frame of seg?.keyframe?.openFrames ?? []) {
			if (!open.has(frame.id)) {
				// The trace's begin, which the writer keeps on each open frame; an old keyframe has only the frame's enter
				const beginSeq = typeof frame.beginSeq === 'number' ? frame.beginSeq : frame.enterSeq;
				const hasBeginTime = typeof frame.beginTime === 'number';
				open.set(frame.id, {
					id: frame.id,
					...(typeof beginSeq === 'number' ? { beginSeq } : {}),
					doc: frame.doc,
					beginTime: hasBeginTime ? frame.beginTime : frame.enterTime,
					...(typeof frame.calls === 'number' ? { calls: frame.calls } : {}),
					open: true,
					touched: frame.touched ? [...frame.touched] : undefined,
				});
				if (!hasBeginTime) approxBegin.add(frame.id);
			}
		}
		for (const done of seg?.keyframe?.closedRecent ?? []) {
			closed.push({
				id: done.id,
				...(typeof done.beginSeq === 'number' ? { beginSeq: done.beginSeq } : {}),
				doc: done.doc,
				beginTime: done.beginTime,
				elapsed: done.elapsed,
				calls: done.calls,
				open: false,
				touched: done.touched,
			});
		}

		for (const ev of this.eventsThrough(seg, pos)) {
			if (!ev.body) continue;
			const body = ev.body as Record<string, unknown>;
			if (ev.event === 'apaevt_sse') {
				const tracked = open.get(body.pipeId as number | string);
				if (tracked && seg) {
					if (!tracked.touched) tracked.touched = [];
					if (!tracked.touched.includes(seg.id)) tracked.touched.push(seg.id);
				}
				continue;
			}
			if (ev.event === 'apaevt_log_lifecycle') {
				const action = body.action;
				if (action === 'run-begin') {
					open.clear();
					closed.length = 0;
					approxBegin.clear();
				} else if (action === 'run-end') {
					const endTime = ev.body.eventTime;
					for (const [openKey, entry] of open.entries()) {
						closed.push({
							...entry,
							open: false,
							elapsed: entry.beginTime !== undefined && !approxBegin.has(openKey) ? Math.max(0, endTime - entry.beginTime) : undefined,
						});
					}
					open.clear();
					approxBegin.clear();
				}
				continue;
			}
			if (ev.event !== 'apaevt_flow') continue;
			const pid = body.id as number | string;
			const controlId = body.controlId;
			const hasControl = controlId !== undefined && controlId !== null;
			let key: number | string = hasControl ? `${String(controlId)}\0${String(pid)}` : pid;
			const op = body.op;
			// An interior event proves this trace touches the covering
			// segment — the keyframe's touched list predates it.
			let tracked = open.get(key);
			if (!tracked && hasControl) {
				tracked = open.get(pid);
				if (tracked) key = pid;
			}
			if (tracked && seg) {
				if (!tracked.touched) tracked.touched = [];
				if (!tracked.touched.includes(seg.id)) tracked.touched.push(seg.id);
			}
			if (op === 'begin') {
				const beginKey: number | string = hasControl ? `${String(controlId)}\0${String(pid)}` : pid;
				if (tracked && key !== beginKey) {
					open.delete(key);
				}
				approxBegin.delete(key);
				approxBegin.delete(beginKey);
				open.set(beginKey, {
					id: pid,
					// The trace's PERMANENT identity — what getTrace resolves.
					beginSeq: ev.body.logSeq,
					doc: body.component as string | undefined,
					beginTime: ev.body.eventTime,
					calls: 0,
					open: true,
					touched: seg ? [seg.id] : [],
				});
			} else if (op === 'enter') {
				if (tracked) tracked.calls = (tracked.calls ?? 0) + 1;
			} else if (op === 'end') {
				const entry = open.get(key);
				open.delete(key);
				const wasApprox = approxBegin.delete(key);
				if (entry) {
					closed.push({
						...entry,
						open: false,
						elapsed: entry.beginTime !== undefined && !wasApprox ? Math.max(0, ev.body.eventTime - entry.beginTime) : undefined,
					});
				}
			}
		}
		return { open, closed, approxBegin };
	}

	/** Highest seq at-or-before `pos` in the segment (0 when none). */
	private lastSeqAtOrBefore(seg: CachedSegment | null, pos: number): number {
		let last = 0;
		for (const ev of this.eventsThrough(seg, pos)) {
			if (ev.body.logSeq > last) last = ev.body.logSeq;
		}
		return last;
	}

	/** Drop a pending show() retry. */
	private stopRetry(): void {
		if (this.retryTimer !== null) {
			clearTimeout(this.retryTimer);
			this.retryTimer = null;
		}
	}

	private stopTimer(): void {
		if (this.timer !== null) {
			clearTimeout(this.timer);
			this.timer = null;
		}
	}

	private assertOpen(): void {
		if (this.closed) throw new Error('LogEventStream is closed');
	}
}

// =============================================================================
// HELPERS
// =============================================================================

/** Return the chapter that owns a trace identified by `beginSeq` or `beginTime`. */
function chapterForTrace<T extends { beginSeq?: number; beginTime?: number; endTime?: number | null }>(
	chapters: T[],
	beginSeq: number | undefined,
	beginTime: number | undefined,
): T | undefined {
	let owner: T | undefined;
	if (typeof beginSeq === 'number') {
		for (const ch of chapters) {
			if (typeof ch.beginSeq === 'number' && ch.beginSeq <= beginSeq) owner = ch;
		}
		if (owner !== undefined) return owner;
	}
	if (typeof beginTime === 'number') {
		for (const ch of chapters) {
			if (typeof ch.beginTime === 'number' && ch.beginTime <= beginTime) owner = ch;
		}
	}
	return owner;
}

/** Index of the first event with body.logSeq > `afterSeq` (seq-ascending). */
function firstSeqAbove(events: LogEvent[], afterSeq: number): number {
	let lo = 0;
	let hi = events.length;
	while (lo < hi) {
		const mid = (lo + hi) >> 1;
		if (events[mid].body.logSeq <= afterSeq) lo = mid + 1;
		else hi = mid;
	}
	return lo;
}
