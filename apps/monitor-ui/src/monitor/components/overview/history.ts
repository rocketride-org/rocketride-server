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

/** The numbers one sample reads. A null is a number the page could not see at that moment. */
export interface IOverviewReading {
	/** Pipes open (null before the engine map arrived). */
	pipes: number | null;
	/** Requests completed, summed over every task shown (null before the engine map arrived). */
	completed: number | null;
	/** CPU percent summed over the engines whose figures the viewer is sent (null when none). */
	cpu: number | null;
	/** Memory MB summed over the same engines (null when none). */
	memory: number | null;
	/** Connections open. */
	connections: number;
}

/** One sample: a reading and when it was taken. */
export interface IOverviewSample extends IOverviewReading {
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
	const sample: IOverviewSample = { ...reader(), at };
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
 * about a minute earlier, per minute. A total that went down (tasks left the
 * map) counts as no completions, never as a negative rate.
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
