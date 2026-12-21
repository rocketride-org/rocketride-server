// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * useChapters — the chapters of one source's continuum, as a source section
 * holds them.
 *
 * The server's list is fetched when the stream is opened and then slowly
 * (every 30 seconds). Task begin/end announcements FIX UP the list held
 * directly: the begin carries the chapter's identity (eventTime = begin,
 * beginSeq = the run-begin marker's seq), so the bar shows the run at once.
 * It does not carry the run's trace level, which only the run-begin marker
 * and the server's chapter say, and the marker is written to the log only,
 * never sent live. So a begin for a run with no chapter held fetches the
 * list once, not only with the next slow refresh: one fetch per run, and
 * one begin's fetch at a time (a begin during it asks for one more after
 * it, since that answer can be from before the run's chapter was written).
 * The mount and the slow refresh fetch on their own, as before, so a fetch
 * that is never answered stops nothing.
 *
 * The fetches overlap, and an answer may come after a newer one: an answer
 * is merged only when it was asked for after the newest answer merged. And
 * an answer can be from before what the section has seen live since it was
 * asked for (the run's end): the merge keeps what was seen (mergeChapters).
 */

import { useCallback, useEffect, useRef, useState } from 'react';

import type { TaskChapter, TaskEventMessage, TaskTimeline } from './useTaskEvents';

/** Timeline refresh cadence (ms) — chapters are one small control-file read. */
export const TIMELINE_REFRESH_MS = 30_000;

/**
 * The server's chapters, with the local ones it has not caught up to yet.
 *
 * A locally synthesized chapter and the server's chapter for the SAME run
 * carry the same begin seq on a current server, and different ones on an
 * older one (task-begin event vs run-begin marker): a fetched chapter within
 * 2s of a local begin is the same run, or the bar draws two overlapping blocks.
 * Matched by time, a held chapter is one fetched chapter's only: the nearest.
 *
 * A fetched chapter never takes back what the section holds for that run: an
 * end it holds stays, with its outcome, until a fetched chapter brings an end
 * of its own, and a trace level it holds stays when the fetched chapter names
 * none (an absent key, not null). The answer may have been asked for before
 * the run's end was announced, and come after it.
 *
 * @param prev - The chapters held.
 * @param next - The server's.
 * @returns The chapters to hold.
 */
export function mergeChapters(prev: TaskTimeline | null, next: TaskTimeline): TaskTimeline {
	if (!prev) return next;
	const sameRun = (f: TaskChapter, c: TaskChapter) => f.beginSeq === c.beginSeq || Math.abs(f.beginTime - c.beginTime) < 2;
	// Only a chapter the server has under no seq can be its run by time (an older server)
	const seqs = new Set(next.chapters.map((f) => f.beginSeq));
	// One held chapter is one run's: matched by time, it is the nearest that no fetched chapter took before
	const taken = new Set<TaskChapter>();
	const byTime = (f: TaskChapter) => {
		const near = prev.chapters.filter((c) => !seqs.has(c.beginSeq) && !taken.has(c) && sameRun(f, c));
		const held = near.sort((a, b) => Math.abs(a.beginTime - f.beginTime) - Math.abs(b.beginTime - f.beginTime))[0];
		if (held !== undefined) taken.add(held);
		return held;
	};
	let changed = false;
	let endKept = false;
	const fetched = next.chapters.map((f) => {
		const held = prev.chapters.find((c) => c.beginSeq === f.beginSeq) ?? byTime(f);
		const keepEnd = held !== undefined && f.endTime == null && held.endTime != null;
		const keepLevel = held !== undefined && f.traceLevel === undefined && held.traceLevel !== undefined;
		if (!keepEnd && !keepLevel) return f;
		changed = true;
		endKept ||= keepEnd;
		return { ...f, ...(keepEnd ? { endTime: held.endTime, outcome: held.outcome ?? null } : {}), ...(keepLevel ? { traceLevel: held.traceLevel } : {}) };
	});
	const localNewer = prev.chapters.filter((c) => !next.chapters.some((f) => sameRun(f, c)));
	if (localNewer.length > 0) return { ...next, completed: false, chapters: [...fetched, ...localNewer] };
	if (!changed) return next;
	return { ...next, completed: next.completed || (endKept && prev.completed), chapters: fetched };
}

/**
 * The chapters of a stream: fetched, refreshed, and fixed up by the task's announcements.
 *
 * @param fetchTimeline - The stream's chapters fetch; null disables the timeline.
 * @param streamKey - The stream's identity: a new one refreshes for the new stream.
 * @returns The chapters held, and `announce` for each live apaevt_task event.
 */
export function useChapters(fetchTimeline: (() => Promise<TaskTimeline>) | null, streamKey: string): { timeline: TaskTimeline | null; announce: (message: TaskEventMessage) => void } {
	const [timeline, setTimeline] = useState<TaskTimeline | null>(null);
	const timelineRef = useRef(timeline);
	timelineRef.current = timeline;
	const fetchTimelineRef = useRef(fetchTimeline);
	fetchTimelineRef.current = fetchTimeline;

	// A fetch answered after the stream changed (or the section went) is dropped
	const generationRef = useRef(0);
	// Each fetch's number, and the number of the newest answer merged: an older answer is dropped
	const requestedRef = useRef(0);
	const mergedRef = useRef(0);
	const inFlightRef = useRef(false);
	const againRef = useRef(false);
	// The begins that fetched already: one fetch per run, also when the feed is replayed
	const askedRef = useRef(new Set<number>());

	/**
	 * One fetch of the chapters, merged into those held. An answer after a change of stream is dropped, and so is one
	 * asked for before the newest answer merged: fetches overlap, and their answers may come in another order.
	 */
	const fetchOnce = useCallback(async () => {
		const fetch = fetchTimelineRef.current;
		if (!fetch) return;
		const generation = generationRef.current;
		const asked = ++requestedRef.current;
		try {
			const next = await fetch();
			if (generation !== generationRef.current || asked < mergedRef.current) return;
			mergedRef.current = asked;
			setTimeline((prev) => mergeChapters(prev, next));
		} catch {
			// A never-logged stream (or transient error) keeps the last value.
		}
	}, []);

	/**
	 * For a begin: fetch now, or once more after the begin's fetch in flight.
	 * The mount and the slow refresh do not wait for it: a fetch that is never
	 * answered (a request has no time limit) stops no refresh.
	 */
	const fetchForBegin = useCallback(() => {
		if (inFlightRef.current) {
			againRef.current = true;
			return;
		}
		inFlightRef.current = true;
		void (async () => {
			do {
				againRef.current = false;
				await fetchOnce();
			} while (againRef.current);
			inFlightRef.current = false;
		})();
	}, [fetchOnce]);

	// Mount + slow reconciliation; a new stream starts again
	useEffect(() => {
		void fetchOnce();
		const timer = setInterval(() => void fetchOnce(), TIMELINE_REFRESH_MS); // from-develop: SourcePanel's slow refresh
		return () => {
			generationRef.current++;
			// A begin of the stream left behind asks for nothing more
			againRef.current = false;
			askedRef.current.clear();
			clearInterval(timer);
		};
	}, [streamKey, fetchOnce]);

	const announce = useCallback(
		(message: TaskEventMessage) => {
			if (message.event !== 'apaevt_task') return;
			const body = message.body as Record<string, unknown>;
			if (body.action === 'begin') {
				// The announcement carries the run-begin marker's seq — the
				// chapter's exact identity — so the local chapter joins the
				// server's list by equality (announcement seq is the
				// fallback for older servers).
				const announced = body.beginSeq;
				const stampedTrace = body.traceLevel;
				const begin: TaskChapter = {
					beginTime: message.body.eventTime,
					beginSeq: typeof announced === 'number' ? announced : message.body.logSeq,
					endTime: null,
					outcome: null,
					// Spread conditionally: an ABSENT key means "no stamp" and
					// must stay absent — null claims tracing OFF.
					...(typeof stampedTrace === 'string' ? { traceLevel: stampedTrace } : {}),
				};
				const held = timelineRef.current?.chapters.some((c) => c.beginSeq === begin.beginSeq) ?? false;
				setTimeline((prev) => {
					const base = prev ?? { chapters: [], segments: [], horizonSeq: 0, completed: false };
					if (base.chapters.some((c) => c.beginSeq === begin.beginSeq)) return prev;
					return { ...base, completed: false, chapters: [...base.chapters, begin] };
				});
				// Only a begin that names its chapter has one on the server (a
				// control that keeps no run log names none)
				if (typeof announced === 'number' && !held && !askedRef.current.has(announced)) {
					askedRef.current.add(announced);
					fetchForBegin();
				}
			} else if (body.action === 'end') {
				const endTime = message.body.eventTime;
				setTimeline((prev) => {
					if (!prev) return prev;
					const chapters = prev.chapters.map((c, i) => (i === prev.chapters.length - 1 && c.endTime == null ? { ...c, endTime } : c));
					return { ...prev, completed: true, chapters };
				});
			}
		},
		[fetchForBegin]
	);

	return { timeline, announce };
}
