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
 * Run-log type definitions for the RocketRide TypeScript SDK.
 *
 * A task's run log is ONE continuous JSONL event stream per identity;
 * individual runs are chapters (tracks) inside it. Streams are addressed by
 * the plain identity pair (`projectId` + `source`) plus the SCOPE — never by
 * token. `teamId` present addresses that team's DEPLOY continuum (deploy
 * runs execute as the team and log into its tree — teammates with monitor
 * rights can watch/replay). Absent, the optional `runKind` selects the
 * caller's OWN continuum: the dev stream (default) or the caller's PERSONAL
 * (@me) deploy stream — deploy-kind but user-owned, the one case
 * teamId-presence cannot express.
 */

// =============================================================================
// LOG TYPES
// =============================================================================

/**
 * The two run kinds. Stamped on event bodies for client-side filtering,
 * and usable as the teamless-scope selector on LogStreamRef (the @me case).
 */
export type LogRunKind = 'dev' | 'deploy';

/** Identity addressing one run-log stream. */
export interface LogStreamRef {
	projectId: string;
	source: string;
	/**
	 * A team id addresses that team's deploy continuum; omitted = the
	 * caller's own stream (see runKind).
	 */
	teamId?: string;
	/**
	 * Teamless-scope selector: omitted/'dev' = the caller's dev stream;
	 * 'deploy' = the caller's personal (@me) deploy stream. Ignored when
	 * teamId is set (a team scope is always the deploy continuum).
	 */
	runKind?: LogRunKind;
	/**
	 * The run's owner as its task row carried it (`=user/<uid>`,
	 * `=team/<tid>`, `=org/<oid>`), passed back unchanged: the tree the
	 * run's log lives in, whatever team it was billed to. Wins over teamId.
	 */
	owner?: string;
	/** The pinned version of a pinned run (its stream is its own); omitted = the published version's. */
	version?: number;
}

/** One chapter (track) — a run inside the continuum. */
export interface LogChapter {
	/** Run start (epoch seconds). */
	beginTime: number;
	/** First continuum seq of the run. */
	beginSeq: number;
	/** Run end (epoch seconds); null while the run is live. */
	endTime?: number | null;
	/** 'ok' | 'error' | 'cancelled'; null while the run is live. */
	outcome?: string | null;
	/** The run's trace level (null/'none' = tracing off; absent on
	    chapters recorded before the stamp existed). */
	traceLevel?: string | null;
}

/** One activity span (segment time range) for the activity bar. */
export interface LogActivitySpan {
	/** Segment id — the raw segment fetch / DVR cache key. */
	id?: number;
	/** First continuum seq recorded in this segment. */
	seq?: number;
	startTime?: number | null;
	endTime?: number | null;
	/** A run begins within this span. */
	chapterStart: boolean;
}

/** Response of `client.log.chapters()` — the whole timeline in one read. */
export interface LogChaptersResult {
	chapters: LogChapter[];
	segments: LogActivitySpan[];
	/** Retained-window start (the horizon), epoch seconds. */
	startTime?: number | null;
	/** Latest activity, epoch seconds. */
	endTime?: number | null;
	/** First seq still retained after ring/age eviction. */
	horizonSeq: number;
	/** True when no run is currently writing the stream. */
	completed: boolean;
}

/** A source identity with no scope — what `client.log.streams()` looks up. */
export type LogStreamIdentity = Pick<LogStreamRef, 'projectId' | 'source'>;

/** One stream as `client.log.streams()` lists it: its scope plus the chapters body. */
export interface LogStreamEntry extends LogChaptersResult {
	/** '' = your own tree. */
	teamId: string;
	teamName: string;
	runKind: LogRunKind;
	/**
	 * Who owns the runs: 'user' (dev or @me deploy) or 'team'. Matches TASK_CONTROL.owner_kind.
	 * An org-owned stream (the org rung, C.35) arrives as 'org', which this union cannot name:
	 * the shell contract re-exports it and is append-only, so the union stays as frozen. Read
	 * `owner` (`=org/<oid>`) to tell an org stream.
	 */
	ownerKind: 'user' | 'team';
	/** The owner string to pass back as `LogStreamRef.owner`. */
	owner: string;
	/**
	 * A pinned version's continuum (C.36): the version to pass back as
	 * `LogStreamRef.version`. Absent on the published version's continuum.
	 */
	version?: number;
}

/** Response of `client.log.streams()`; never-logged scopes are absent. */
export interface LogStreamsResult {
	streams: LogStreamEntry[];
}

/** Range/paging options for `client.log.read()`. */
export interface LogReadParams {
	/** Inclusive seq lower bound. */
	fromSeq?: number;
	/** Inclusive seq upper bound. */
	toSeq?: number;
	/** Inclusive eventTime lower bound (epoch seconds). */
	fromTime?: number;
	/** Inclusive eventTime upper bound (epoch seconds); omit for "to now". */
	toTime?: number;
	/** Read up to and including this segment id. */
	toSegment?: number;
	/** Continuation seq from a previous page's `nextSeq`. */
	cursor?: number;
	/** Page limit (server clamps to its maximum). */
	maxEvents?: number;
	/** Page byte limit (server clamps to its maximum). */
	maxBytes?: number;
	/** Server-side event-type filter (e.g. ['output'] for the Log page). */
	types?: string[];
}

/**
 * The body of a stamped task event — the COMPLETE task-scoped record.
 *
 * The continuum stamps live here, beside the project_id/source identity the
 * server stamps at its forward choke point. The DAP envelope around this
 * body is pure protocol (its `seq` is per-connection bookkeeping,
 * meaningless to the continuum) and carries nothing of ours.
 */
export interface LogEventBody {
	/** Continuum emission time (epoch seconds, float), stamped at engine ingress. */
	eventTime: number;
	/** Continuum sequence — catalog-seeded, strictly monotonic per stream. */
	logSeq: number;
	[key: string]: unknown;
}

/**
 * One logged event — a stamped DAP event message line.
 *
 * There is ONE representation of the stamps: the body. Legacy v2 segments
 * (which carried the stamps at the header) are canonicalized into the body
 * at decode (see log-codec normalizeStamps), so consumers never read a
 * top-level stamp.
 */
export interface LogEvent {
	type: 'event';
	event: string;
	body: LogEventBody;
	[key: string]: unknown;
}

/** Response of `client.log.read()`. */
export interface LogReadResult {
	events: LogEvent[];
	/** Present when paged: pass as `cursor` to continue. */
	nextSeq?: number;
	/** Present when the request reached below the retention horizon. */
	truncatedAtSeq?: number;
}

/** Response of `client.log.delete()`. */
export interface LogDeleteResult {
	deletedSegments: number;
}

/** A position on the continuum: epoch seconds, or 'live' (pinned to now). */
export type LogPosition = number | 'live';

/** One trace (document) summary at the session position. */
export interface LogTraceSummary {
	/**
	 * Display id. For fold summaries this is the pipe SLOT (reused across
	 * requests); for getTrace results it is the begin seq. Always pass
	 * {@link beginSeq} (or a begin event's seq) to `getTrace` — that is the
	 * trace's permanent identity.
	 */
	id: number | string;
	/** The trace's begin-event continuum seq — its PERMANENT identity. */
	beginSeq?: number;
	/** Document/object name (the trace's display name). */
	doc?: string;
	/** Run start of this trace (epoch seconds). */
	beginTime?: number;
	/** Seconds from begin to close (closed traces only). */
	elapsed?: number;
	/** Number of component calls seen. */
	calls?: number;
	/** True while the trace is still in flight at the position. */
	open: boolean;
	/** Segment ids containing this trace's events (sparse expand list). */
	touched?: number[];
}

/** Response of `LogEventStream.getTraces()` — state at the position. */
export interface LogTracesResult {
	/** ALL in-flight traces at the position (bounded by real concurrency). */
	open: LogTraceSummary[];
	/** The most recently completed traces before the position (≤ n). */
	closed: LogTraceSummary[];
}

/** Response of `LogEventStream.getTrace()` — one trace's full event set. */
export interface LogTraceDetail {
	summary: LogTraceSummary;
	/** Every event belonging to this trace, seq-ordered, fully reconstructed. */
	events: LogEvent[];
}

/**
 * One component call of a trace, as `flowCalls()` pairs it from `apaevt_flow` enter and leave events.
 *
 * Every key is always present; a value the events did not carry is null.
 */
export interface FlowCall {
	/** The pipe slot (the flow body's `id`); null when the event has none. */
	pipe: number | null;
	/** The component called, as the pipeline names it (e.g. `llm_openai_1`). */
	component: string;
	/** The lane, or `invoke` (a control call, such as an agent's model or tool call). */
	lane: string;
	/** The invoke's type, e.g. `IInvokeLLM.Ask` (`full` trace level only). */
	type: string | null;
	/** When the call was entered (epoch seconds). */
	start: number;
	/** When the call was left (epoch seconds); null while it is open. */
	end: number | null;
	/** `end - start`; null while the call is open. */
	seconds: number | null;
	/** `continue`, `skip` or `error`; null while the call is open, or when its leave was cut for size (`truncated`). */
	result: string | null;
	/** The error text of a call whose result is `error`. */
	error: string | null;
	/**
	 * The token use an invoke's answer reports (an agent's model calls: `input`, `output`,
	 * `cache_read`, `cache_creation`, `model`; with `calls` and `breakdown` when it made several
	 * model calls). `full` trace level only. Always null for a pipeline's own LLM node on a lane:
	 * its tokens ride on the answers lane, in the next component's enter.
	 */
	tokens: Record<string, unknown> | null;
	/**
	 * True when the server cut the call's trace data for size (the run log cuts an event over
	 * 64 KB, the live stream a payload over 1 MB), so `type` and `tokens` may be missing.
	 */
	truncated: boolean;
}

/** Items delivered to the `play()` callback. */
export interface LogPlayItem {
	/** One reconstructed event, delivered in seq order. */
	event: LogEvent;
}

/** The `play()` callback. */
export type LogPlayCallback = (item: LogPlayItem) => void;

/**
 * The state of a stream as of one position: what a view shows for that
 * moment before any later event arrives.
 */
export interface LogSnapshot {
	/** The position shown (epoch seconds; the wall clock for `'live'`). */
	position: number;
	/**
	 * The full task-status snapshot at the position. Null when the stream
	 * holds none there: it has never logged, or the position is before the
	 * first status of the first run.
	 */
	status: Record<string, unknown> | null;
}

/**
 * Items delivered to the `show()` callback: exactly ONE snapshot first (the
 * state at the position shown), then every later event in order.
 */
export type LogShowItem = { snapshot: LogSnapshot; event?: undefined } | { event: LogEvent; snapshot?: undefined };

/** The `show()` callback. */
export type LogShowCallback = (item: LogShowItem) => void;

/** Options for `client.log.segment()`. */
export interface LogSegmentParams {
	/** Byte offset to continue from (0 = segment start). */
	offset?: number;
	/** Chunk ceiling in bytes (clamped by the server; 0/omitted = server default). */
	maxBytes?: number;
}

/**
 * Response of `client.log.segment()` — one whole-line-aligned chunk of a
 * segment's raw JSONL. Repeat with `nextOffset` until `final`.
 */
export interface LogSegmentResult {
	/** Segment id within the stream. */
	segment: number;
	/** Byte offset this chunk starts at. */
	offset: number;
	/** Raw JSONL text — every chunk ends on a line boundary, parse standalone. */
	data: string;
	/** Total segment size in bytes (grows while the segment is active). */
	size: number;
	/** Pass back as `offset` to continue; null when exhausted. */
	nextOffset: number | null;
	/** True when this chunk reached the end of the segment. */
	final: boolean;
}
