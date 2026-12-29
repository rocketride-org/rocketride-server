// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OVERVIEW HISTORY — the last 30 minutes of the pulse numbers, kept in the browser
// =============================================================================
//
// The server sends no history, so the Overview samples the numbers it already
// has: every SAMPLE_MS a local timer reads the current props (through the
// reader the mounted page registers) and keeps the reading. NOTHING HERE
// TALKS TO THE SERVER: the timer only reads values already on the page.
//
// Module-level, as useEngineMap keeps its map: the samples survive page
// switches (the timer runs only while an Overview is mounted, so time away
// shows as a gap, not as invented values), but not a change of the signed-in
// account: the shell signs in again without reloading the page, and the
// CPU and memory figures are the last account's to see.
// =============================================================================

import { useEffect, useSyncExternalStore } from 'react';
import { ConnectionManager, useLatest } from 'shell';
import { watchAccount } from '../../useEngineMap';

// =============================================================================
// CONSTANTS
// =============================================================================

/** How often a sample is taken (ms). */
export const SAMPLE_MS = 5000;

/** How far back samples are kept (ms). */
export const HISTORY_MS = 30 * 60 * 1000;

/** The window a completion rate is measured over (ms). */
const RATE_WINDOW_MS = 60 * 1000;

// =============================================================================
// TYPES
// =============================================================================

/** The numbers one sample holds. A null is a number the page could not see at that moment. */
export interface IOverviewNumbers {
	/** Pipes open (null before the engine map arrived). */
	pipes: number | null;
	/**
	 * Requests completed since this history began, by every task that was on
	 * the map meanwhile (null before the engine map arrived). It only ever
	 * grows: a task that ends takes nothing away ({@link countCompletions}).
	 */
	completed: number | null;
	/** CPU percent summed over the engines whose figures the viewer is sent (null when none). */
	cpu: number | null;
	/** Memory MB summed over the same engines (null when none). */
	memory: number | null;
	/** Connections open. */
	connections: number;
}

/** What the page reads for one sample: the numbers, with the completions as each task's own count. */
export interface IOverviewReading extends Omit<IOverviewNumbers, 'completed'> {
	/** Each task's completed requests by control id, as the map has them now (null before the engine map arrived). */
	completedByTask: Record<string, number> | null;
}

/** One sample: the numbers and when they were read. */
export interface IOverviewSample extends IOverviewNumbers {
	/** When it was taken (epoch ms). */
	at: number;
}

/** One point of a series: a time and a value. */
export interface ISeriesPoint {
	/** Epoch ms. */
	at: number;
	/** The value. */
	value: number;
}

// =============================================================================
// MODULE-LEVEL STORE
// =============================================================================

let _samples: IOverviewSample[] = [];
/** The completions counted so far, and each task's count at the last sample that saw the map. */
let _completions: ICompletionCount | null = null;
const _listeners = new Set<() => void>();

/** The readers of the mounted Overviews (the newest is read), and the one timer that reads it. */
const _readers: (() => IOverviewReading)[] = [];
let _timer: ReturnType<typeof setInterval> | null = null;

/** Whether the account watch is on: from the first reader for the life of the page, since the samples outlive every reader. */
let _watchingAccount = false;

/** Publish the samples to every consumer. */
function _emit(): void {
	_listeners.forEach((fn) => fn());
}

/** Take one sample now, and drop the ones older than {@link HISTORY_MS}. */
function _sample(): void {
	const reader = _readers[_readers.length - 1];
	if (!reader) return;
	const at = Date.now();
	const { completedByTask, ...numbers } = reader();
	if (completedByTask) _completions = countCompletions(_completions, completedByTask);
	const sample: IOverviewSample = { ...numbers, completed: completedByTask ? (_completions?.total ?? 0) : null, at };
	const kept = _samples.filter((row) => at - row.at <= HISTORY_MS);
	_samples = [...kept, sample];
	_emit();
}

/**
 * Register a reader: the timer starts with the first one, and a first sample
 * is taken at once when the last one is older than {@link SAMPLE_MS}.
 * {@link useOverviewHistory} registers the mounted page's; exported so the
 * store can be driven without rendering.
 *
 * @param reader - Reads the page's current numbers.
 * @returns Unregisters it; the timer stops with the last one.
 */
export function registerOverviewReader(reader: () => IOverviewReading): () => void {
	if (!_watchingAccount) {
		_watchingAccount = true;
		watchAccount(ConnectionManager.getInstance(), () => {
			_samples = [];
			_completions = null;
			_emit();
		});
	}
	_readers.push(reader);
	const last = _samples[_samples.length - 1];
	if (!last || Date.now() - last.at >= SAMPLE_MS) _sample();
	if (!_timer) _timer = setInterval(_sample, SAMPLE_MS);
	return () => {
		const index = _readers.indexOf(reader);
		if (index >= 0) _readers.splice(index, 1);
		if (_readers.length === 0 && _timer) {
			clearInterval(_timer);
			_timer = null;
		}
	};
}

// =============================================================================
// HOOK
// =============================================================================

/**
 * The pulse numbers' recent history, sampled in the browser.
 *
 * @param read - Reads the current numbers from the page's props; called by the timer.
 * @returns The samples, oldest first.
 */
export function useOverviewHistory(read: () => IOverviewReading): IOverviewSample[] {
	const latest = useLatest(read);

	useEffect(() => registerOverviewReader(() => latest.current()), [latest]);

	return useSyncExternalStore((cb) => {
		_listeners.add(cb);
		return () => _listeners.delete(cb);
	}, overviewSamples);
}

/**
 * The samples kept, as {@link useOverviewHistory} reads them.
 *
 * @returns The samples, oldest first.
 */
export function overviewSamples(): IOverviewSample[] {
	return _samples;
}

// =============================================================================
// COMPLETIONS
// =============================================================================

/** The completions counted so far, and what each task had completed when they were last counted. */
export interface ICompletionCount {
	/** Requests completed since the count began. */
	total: number;
	/** Each task's completed requests at the last count, by control id. */
	byTask: Record<string, number>;
}

/**
 * Add the requests completed since the last count.
 *
 * The map gives each task's own total. Summing those over the tasks on the
 * map goes DOWN whenever a task ends, so a rate taken from that sum read far
 * too low, or zero, on a server whose tasks come and go. Counted here is
 * what each task completed since it was last seen: a task seen for the first
 * time after the count began started meanwhile, so all it has completed
 * counts; one whose total went down was restarted, and counts from zero. A
 * task's last few requests, completed after the last sample that saw it,
 * are not counted: the map no longer carries the task.
 *
 * @param before - The count so far, or null to begin: the tasks there now are the starting point and add nothing.
 * @param byTask - Each task's completed requests now, by control id.
 * @returns The new count.
 */
export function countCompletions(before: ICompletionCount | null, byTask: Record<string, number>): ICompletionCount {
	if (before === null) return { total: 0, byTask: { ...byTask } };
	let total = before.total;
	for (const [id, completed] of Object.entries(byTask)) {
		const last = before.byTask[id] ?? 0;
		total += completed >= last ? completed - last : completed;
	}
	return { total, byTask: { ...byTask } };
}

// =============================================================================
// SERIES
// =============================================================================

/**
 * One number's series: the samples where it was seen.
 *
 * @param samples - The samples.
 * @param pick - Reads the number off a sample.
 * @returns The points, oldest first.
 */
export function seriesOf(samples: readonly IOverviewSample[], pick: (sample: IOverviewSample) => number | null): ISeriesPoint[] {
	const points: ISeriesPoint[] = [];
	for (const sample of samples) {
		const value = pick(sample);
		if (value != null && Number.isFinite(value)) points.push({ at: sample.at, value });
	}
	return points;
}

/**
 * Completions per minute: at each sample, the completions since the sample
 * about a minute earlier, per minute. The samples' total only grows
 * ({@link countCompletions}); a total that went down counts as no
 * completions, never as a negative rate.
 *
 * @param samples - The samples.
 * @returns The rate series; empty until two samples carry a total.
 */
export function completionRate(samples: readonly IOverviewSample[]): ISeriesPoint[] {
	const totals = seriesOf(samples, (sample) => sample.completed);
	const points: ISeriesPoint[] = [];
	let from = 0;
	for (let i = 1; i < totals.length; i++) {
		// The earliest earlier sample inside the window, else the one just before
		while (from < i - 1 && totals[i].at - totals[from].at > RATE_WINDOW_MS) from += 1;
		const start = totals[from];
		const minutes = (totals[i].at - start.at) / 60000;
		if (minutes <= 0) continue;
		points.push({ at: totals[i].at, value: Math.max(0, totals[i].value - start.value) / minutes });
	}
	return points;
}
