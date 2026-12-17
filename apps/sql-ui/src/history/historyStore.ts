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
// HISTORY STORE — per-connection statement history (App + Sidebar shared state)
// =============================================================================
//
// The app's one shared explorer history store
// (shared/explorer/history/historyStore.ts, whose header explains when it may
// write). SQL keeps its entries under the `sql.history` workspace preference
// and its recording switches under `sql.historyRecording`, with the statement
// text in each entry's `sql` field and the approved bounds.
// =============================================================================

import { DEFAULT_HISTORY_LIMITS, MAX_HISTORY_BAG_CHARS, createHistoryStore, historyEntryReader } from 'shared/explorer';
import type { HistoryEntry } from './types';
import { subscribeRuns } from './runEvents';

const store = createHistoryStore<HistoryEntry>({
	historyKey: 'sql.history',
	recordingKey: 'sql.historyRecording',
	textField: 'sql',
	readEntry: historyEntryReader<HistoryEntry>('sql'),
	limits: DEFAULT_HISTORY_LIMITS,
	maxBagChars: MAX_HISTORY_BAG_CHARS,
	subscribeRuns,
});

/** Attach the shell's preference accessor (ref-counted); returns detach. */
export const attachPrefs = store.attachPrefs;
/** Forget one entry. */
export const removeEntry = store.removeEntry;
/** Flip one entry's pinned state. */
export const togglePin = store.togglePin;
/** Set (or clear) one entry's note. */
export const setNote = store.setNote;
/** Forget every entry for one connection, pinned entries included. */
export const clearForKey = store.clearForKey;
/** Turn recording on or off for one connection. */
export const setRecording = store.setRecording;
/** Subscribe to one connection's history. */
export const useHistory = store.useHistory;
/** Subscribe to one connection's recording switch (default on). */
export const useRecording = store.useRecording;
/** Mounts the store's access to workspace preferences; renders nothing. */
export const HistoryPrefsBridge = store.HistoryPrefsBridge;
