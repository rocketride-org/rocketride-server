// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// GRAPH — QUERY HISTORY (every finished run per connection, in workspace prefs)
// =============================================================================
//
// The shared history store (shared/explorer history/) with Graph's keys:
// entries under `graph.history`, a map from endpoint key to a list, newest
// first, and the per-connection recording switch under
// `graph.historyRecording`, written only when a user flips it. The runner's
// `record` hook emits each finished run; the store keeps it unless recording
// is off. Cypher is stored as typed, literal values included, never its
// results. Bounds: 100 entries, 8,192 characters of Cypher and 1,024 of error
// per entry, 256 KiB for the whole key; past them the oldest unpinned entries
// are dropped and long text is cut and marked, so a run is never refused.
// Every write re-reads the key and merges per entry, so another realm's runs
// survive. The keys and the entry fields must never be renamed: that would
// orphan every user's history.
// =============================================================================

import { DEFAULT_HISTORY_LIMITS, MAX_HISTORY_BAG_CHARS, createHistoryStore, createRunEvents, historyEntryReader } from 'shared/explorer';
import type { HistoryEntryBase, IHistoryStore } from 'shared/explorer';
import type { GraphSession } from '../connect';
import { graphRunHooks } from '../graph/runConfig';
import type { IGraphRun } from '../graph/runConfig';

/** Prefs key holding every connection's history. */
export const HISTORY_PREF = 'graph.history';

/** Prefs key holding the per-connection recording switch. */
export const HISTORY_RECORDING_PREF = 'graph.historyRecording';

/** One Cypher run on one connection. Every field is persisted under this name. */
export interface GraphHistoryEntry extends HistoryEntryBase<'read'> {
	/** The Cypher as typed (cut when `truncated`). */
	cypher: string;
}

/**
 * A history store and the run bus it records from.
 *
 * @returns The store and its emitter; the app builds one.
 */
export function createGraphHistory(): { store: IHistoryStore<GraphHistoryEntry>; emitRun: (key: string, entry: GraphHistoryEntry) => void } {
	const { emitRun, subscribeRuns } = createRunEvents<GraphHistoryEntry>();
	const store = createHistoryStore<GraphHistoryEntry>({
		historyKey: HISTORY_PREF,
		recordingKey: HISTORY_RECORDING_PREF,
		textField: 'cypher',
		readEntry: historyEntryReader<GraphHistoryEntry>('cypher'),
		limits: DEFAULT_HISTORY_LIMITS,
		maxBagChars: MAX_HISTORY_BAG_CHARS,
		subscribeRuns,
	});
	return { store, emitRun };
}

const history = createGraphHistory();

/** Announce that one run finished on one connection. */
export const emitRun = history.emitRun;
/** Subscribe to one connection's history, newest first. */
export const useHistory = history.store.useHistory;
/** Subscribe to one connection's recording switch (default on). */
export const useRecording = history.store.useRecording;
/** Turn recording on or off for one connection. */
export const setRecording = history.store.setRecording;
/** Forget one entry. */
export const removeEntry = history.store.removeEntry;
/** Forget every entry for one connection. */
export const clearForKey = history.store.clearForKey;
/** Mounts the store's access to workspace prefs; renders nothing. */
export const HistoryPrefsBridge = history.store.HistoryPrefsBridge;

/**
 * The entry a finished run is kept as: its Cypher and how it ended, never the reply.
 *
 * @param run - The finished run.
 * @param now - Epoch ms now.
 * @returns The entry.
 */
export function toHistoryEntry(run: IGraphRun, now = Date.now()): GraphHistoryEntry {
	const outcome: GraphHistoryEntry['outcome'] = run.outcome === 'rows' || run.outcome === 'abandoned' ? run.outcome : 'error';
	const limit = run.reply?.row_limit;
	return {
		id: `${now.toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
		cypher: run.cypher,
		at: now - (run.ms ?? 0),
		ms: run.ms ?? 0,
		outcome,
		...(outcome === 'rows' ? { rows: run.rowCount ?? 0 } : {}),
		...(outcome === 'rows' && typeof limit === 'number' ? { limit } : {}),
		...(outcome === 'error' && run.error ? { error: run.error } : {}),
		kind: 'read',
	};
}

/**
 * The runner hooks for one connection, recording each finished run into its history.
 *
 * @param session - The endpoint's session, or null while not connected.
 * @param key - The endpoint key the runs are recorded under.
 * @param emit - The run bus ({@link emitRun} in the app).
 * @returns The hooks.
 */
export function recordedRunHooks(session: Pick<GraphSession, 'readQuery'> | null, key: string, emit: (key: string, entry: GraphHistoryEntry) => void) {
	return { ...graphRunHooks(session), record: (run: IGraphRun) => emit(key, toHistoryEntry(run)) };
}

/**
 * How an entry ended, in a few words.
 *
 * @param entry - The entry.
 * @returns Text such as `3 rows (limit 1,000)`.
 */
export function entrySummary(entry: GraphHistoryEntry): string {
	switch (entry.outcome) {
		case 'rows':
			return `${(entry.rows ?? 0).toLocaleString('en-US')} ${entry.rows === 1 ? 'row' : 'rows'}${entry.limit !== undefined ? ` (limit ${entry.limit.toLocaleString('en-US')})` : ''}`;
		case 'abandoned':
			return 'stopped waiting; the node may have finished it';
		default:
			return entry.error ? `failed: ${entry.error.split('\n')[0]}` : 'failed';
	}
}

/**
 * Why an entry's Cypher is not the query that ran, or null when it is.
 *
 * @param entry - The entry.
 * @returns The sentence, or null.
 */
export function historyCutText(entry: GraphHistoryEntry): string | null {
	return entry.truncated ? `Stored Cypher was cut at ${DEFAULT_HISTORY_LIMITS.maxTextChars.toLocaleString('en-US')} characters; the rest was not kept.` : null;
}
