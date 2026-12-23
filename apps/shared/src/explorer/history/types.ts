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
// HISTORY — TYPES (the record of one run the user made)
// =============================================================================
//
// Shared between an app's runner (which emits entries) and the history store
// (which keeps and persists them). Entries ride the app's server-side
// workspace preferences, so every field here ends up on disk: the run's text
// is stored AS TYPED, literal values included. Each app names the field that
// holds the text (SQL Explorer's is `sql`) and its own kinds.
// =============================================================================

/** How a run ended. */
export type HistoryOutcome = 'rows' | 'affected' | 'error' | 'abandoned';

/** The fields of one run on one connection, apart from its text. */
export interface HistoryEntryBase<K extends string = string> {
	/** Stable identity within the connection's list. */
	id: string;
	/** Unix ms the run started. */
	at: number;
	/** Round-trip milliseconds (tool call out and back, not database time), for an app that keeps it. */
	ms?: number;
	/** How the run ended, for an app that keeps it. */
	outcome?: HistoryOutcome;
	/** Rows returned, when the outcome is `rows`. */
	rows?: number;
	/**
	 * The row limit in force for this run, when one was applied. A row count
	 * without its limit is ambiguous: `1000 rows` could be the whole answer
	 * or the ceiling cutting it off, and those mean opposite things.
	 */
	limit?: number;
	/** Rows affected, when the outcome is `affected`. */
	affected?: number;
	/** Error text, when the outcome is `error` (stored bounded). */
	error?: string;
	/** The run's kind, as the app classifies it. */
	kind: K;
	/** Pinned entries survive trimming until only pinned entries remain. */
	pinned?: boolean;
	/** The user's own note on this entry. */
	note?: string;
	/** True when the text was cut to fit the per-entry bound. */
	truncated?: boolean;
}

/** The name of an entry's text field (a string-valued key of the entry). */
export type HistoryTextField<E> = { [P in keyof E]-?: E[P] extends string ? P : never }[keyof E] & string;

// =============================================================================
// READING STORED ENTRIES
// =============================================================================

/**
 * Builds the reader that narrows one persisted entry, dropping anything the
 * workspace file holds that is not a usable record. The file is long-lived
 * and hand-editable, so its contents are treated as untrusted input rather
 * than as our own types. A missing outcome reads as `rows` and a missing kind
 * as `other`; optional fields are kept only with the right type.
 *
 * @param textField - The entry's text field.
 * @returns The reader: the entry, or null when it cannot be used.
 */
export function historyEntryReader<E extends HistoryEntryBase>(textField: HistoryTextField<E>): (value: unknown) => E | null {
	return (value) => {
		if (!value || typeof value !== 'object') return null;
		const raw = value as Partial<HistoryEntryBase> & Record<string, unknown>;
		const text = raw[textField];
		if (typeof raw.id !== 'string' || typeof text !== 'string') return null;
		return {
			id: raw.id,
			[textField]: text,
			at: typeof raw.at === 'number' ? raw.at : 0,
			ms: typeof raw.ms === 'number' ? raw.ms : 0,
			outcome: raw.outcome ?? 'rows',
			kind: raw.kind ?? 'other',
			...(typeof raw.rows === 'number' ? { rows: raw.rows } : {}),
			...(typeof raw.limit === 'number' ? { limit: raw.limit } : {}),
			...(typeof raw.affected === 'number' ? { affected: raw.affected } : {}),
			...(typeof raw.error === 'string' ? { error: raw.error } : {}),
			...(raw.pinned ? { pinned: true } : {}),
			...(typeof raw.note === 'string' ? { note: raw.note } : {}),
			...(raw.truncated ? { truncated: true } : {}),
		} as unknown as E;
	};
}
