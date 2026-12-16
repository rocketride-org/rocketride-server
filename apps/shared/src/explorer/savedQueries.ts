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
// EXPLORER — SAVED QUERIES (named query text per connection, in workspace prefs)
// =============================================================================
//
// Each app stores under its own prefs key a map from endpoint key to a list,
// newest first, and names the entry field that holds the text. A prefs write
// replaces the whole key, so every edit re-reads the key and applies ONE
// change to what it finds: another realm's entries survive, and an entry
// another realm deleted is not brought back. Two writes at the same instant
// can still race (last writer wins). Each write is read back, so a write
// dropped where no prefs provider is mounted is reported, never announced as
// saved. Nothing stored is trimmed: a save past a bound is refused with a
// sentence, and a read applies the same bounds to what it shows. Only
// entries the drawer shows count toward the count cap, so a delete there
// always frees a place; entries this build cannot read are kept as stored.
// The keys and the entry fields must never be renamed: that would orphan
// every user's saved queries.
// =============================================================================

import type { IPrefsApi } from 'shell';
import { isRecord } from './pipe/results';

/** Saved queries one connection keeps. */
export const MAX_SAVED_QUERIES = 50;

/** Characters of query text one saved query holds. */
export const MAX_SAVED_TEXT_CHARS = 16 * 1024;

/** Characters of name one saved query holds. */
export const MAX_SAVED_NAME_CHARS = 120;

/** Characters saved queries may take as JSON, counted as {@link SavedQueriesOptions.sizeAcross} says. */
export const MAX_SAVED_BAG_CHARS = 256 * 1024;

/** One saved query; `F` is the app's text field. Every field is persisted under this name. */
export type SavedQuery<F extends string> = { id: string; name: string; at: number } & Record<F, string>;

/** One change to a connection's saved queries. */
export type SavedQueryEdit<F extends string> = { action: 'add'; query: SavedQuery<F> } | { action: 'rename'; id: string; name: string } | { action: 'remove'; id: string };

/** What an app passes to its store. */
export interface SavedQueriesOptions<F extends string> {
	/** Prefs key holding every connection's saved queries, e.g. `sql.savedQueries`. */
	prefKey: string;
	/** The entry field holding the text, e.g. `sql`. */
	textField: F;
	/** What the editor holds, as the sentences name it, e.g. `statement`. */
	noun: string;
	/** The line comment marker a suggested name skips, e.g. `--`. */
	comment: string;
	/**
	 * What the size cap counts: what this connection's drawer shows (a delete
	 * there always frees space), or the whole stored map across connections.
	 */
	sizeAcross: 'connection' | 'all';
}

/** One app's saved-queries store. */
export interface ISavedQueriesStore<F extends string> {
	readonly prefKey: string;
	readonly textField: F;
	readonly noun: string;
	/** One connection's saved queries within the bounds a save keeps, newest first. Never throws. */
	savedQueriesFor(stored: unknown, key: string): SavedQuery<F>[];
	/** Apply one edit through the prefs: null when written and read back, else the sentence saying why not. */
	editSavedQueries(prefs: IPrefsApi, key: string, edit: SavedQueryEdit<F>): string | null;
	/** A new saved query with a fresh id. */
	newSavedQuery(name: string, text: string, at?: number): SavedQuery<F>;
	/** The name the save field starts with: the first line with text (a leading comment's text), cut to 60 characters. */
	suggestQueryName(text: string): string;
}

/** A stored map: per connection a list that may hold entries this build cannot read. */
type StoredBag = Record<string, unknown>;

/** How a dropped write is worded, per edit. */
const NOT_KEPT: Record<SavedQueryEdit<string>['action'], string> = { add: 'Not saved', rename: 'Not renamed', remove: 'Not deleted' };

/**
 * A name on one plain line: white space runs become one space, and control
 * characters and direction overrides are dropped.
 *
 * @param name - What the user typed.
 * @returns The cleaned name (possibly empty).
 */
function plainName(name: string): string {
	const unsafe = (code: number): boolean => code < 0x20 || (code >= 0x7f && code <= 0x9f) || code === 0x200e || code === 0x200f || (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069);
	return Array.from(name.replace(/\s+/g, ' '))
		.filter((char) => !unsafe(char.codePointAt(0) ?? 0))
		.join('')
		.trim();
}

/**
 * Build one app's saved-queries store.
 *
 * @param options - {@link SavedQueriesOptions}.
 * @returns The store.
 */
export function createSavedQueriesStore<F extends string>(options: SavedQueriesOptions<F>): ISavedQueriesStore<F> {
	const { prefKey, textField, noun, comment, sizeAcross } = options;
	const entry = (id: string, name: string, text: string, at: number): SavedQuery<F> => ({ id, name, [textField]: text, at }) as SavedQuery<F>;

	const isSavedQuery = (value: unknown): value is SavedQuery<F> => isRecord(value) && typeof value.id === 'string' && value.id !== '' && typeof value.name === 'string' && typeof value[textField] === 'string' && typeof value.at === 'number';

	// An entry the drawer can show: a saved query whose text is within the cap.
	const isShown = (value: unknown): value is SavedQuery<F> => isSavedQuery(value) && value[textField].length <= MAX_SAVED_TEXT_CHARS;

	const savedQueriesFor = (stored: unknown, key: string): SavedQuery<F>[] => {
		const list = isRecord(stored) ? stored[key] : undefined;
		if (!Array.isArray(list)) return [];
		return list
			.filter(isShown)
			.slice(0, MAX_SAVED_QUERIES)
			.map((query) => ({ ...query, name: Array.from(plainName(query.name)).slice(0, MAX_SAVED_NAME_CHARS).join('') || 'Untitled query' }));
	};

	// One edit applied to a stored map (which is not changed): the new map, or why nothing changed.
	const applyEdit = (bag: StoredBag, key: string, edit: SavedQueryEdit<F>): StoredBag | string => {
		const list: unknown[] = Array.isArray(bag[key]) ? (bag[key] as unknown[]) : [];
		const hasId = (value: unknown, id: string): boolean => isRecord(value) && value.id === id;
		let next: unknown[];
		if (edit.action === 'remove') {
			next = list.filter((value) => !hasId(value, edit.id));
		} else if (edit.action === 'rename') {
			const name = plainName(edit.name);
			if (name === '') return 'Not renamed: give the query a name.';
			if (name.length > MAX_SAVED_NAME_CHARS) return `Not renamed: a name holds at most ${MAX_SAVED_NAME_CHARS} characters.`;
			if (!list.some((value) => isSavedQuery(value) && value.id === edit.id)) return 'Not renamed: the query no longer exists.';
			next = list.map((value) => (hasId(value, edit.id) ? { ...(value as object), name } : value));
		} else {
			const name = plainName(edit.query.name);
			const text = edit.query[textField];
			if (name === '') return 'Not saved: give the query a name.';
			if (name.length > MAX_SAVED_NAME_CHARS) return `Not saved: a name holds at most ${MAX_SAVED_NAME_CHARS} characters.`;
			if (text.trim() === '') return `Not saved: the editor holds no ${noun}.`;
			if (text.length > MAX_SAVED_TEXT_CHARS) {
				return `Not saved: a saved query holds at most ${MAX_SAVED_TEXT_CHARS.toLocaleString('en-US')} characters, and this one has ${text.length.toLocaleString('en-US')}.`;
			}
			// Only entries the drawer can show count, so each delete there frees a place.
			const shown = list.filter(isShown).length;
			if (shown > MAX_SAVED_QUERIES) {
				return `Not saved: this connection keeps ${shown} saved queries, past the ${MAX_SAVED_QUERIES} shown. Delete ${shown - MAX_SAVED_QUERIES + 1} to save another.`;
			}
			if (shown === MAX_SAVED_QUERIES) {
				return `Not saved: this connection already keeps ${MAX_SAVED_QUERIES} saved queries. Delete one to save another.`;
			}
			next = [entry(edit.query.id, name, text, edit.query.at), ...list];
		}
		const result: StoredBag = { ...bag, [key]: next };
		if (next.length === 0) delete result[key];
		// Only a change that grows the counted size is refused, so a full list can still be tidied.
		const sized = (map: StoredBag): number => JSON.stringify(sizeAcross === 'all' ? map : savedQueriesFor(map, key)).length;
		const size = sized(result);
		if (size > MAX_SAVED_BAG_CHARS && size > sized(bag)) {
			const cap = MAX_SAVED_BAG_CHARS / 1024;
			if (sizeAcross === 'all') return `Not saved: saved queries are full (${cap} KB across all connections). Delete some to save more.`;
			return `${edit.action === 'rename' ? 'Not renamed' : 'Not saved'}: this connection's saved queries are full (${cap} KB). Delete some to save more.`;
		}
		return result;
	};

	const editSavedQueries = (prefs: IPrefsApi, key: string, edit: SavedQueryEdit<F>): string | null => {
		const stored = prefs.getPref(prefKey);
		const next = applyEdit(isRecord(stored) ? stored : {}, key, edit);
		if (typeof next === 'string') return next;
		prefs.setPref(prefKey, next);
		// Where no prefs provider is mounted the write is dropped: say so.
		const kept = prefs.getPref(prefKey);
		if (JSON.stringify(isRecord(kept) ? kept[key] : undefined) === JSON.stringify(next[key])) return null;
		return `${NOT_KEPT[edit.action]}: preferences are not available here.`;
	};

	const newSavedQuery = (name: string, text: string, at: number = Date.now()): SavedQuery<F> => entry(`${at.toString(36)}-${Math.random().toString(36).slice(2, 10)}`, name, text, at);

	const suggestQueryName = (text: string): string => {
		for (const raw of text.split('\n')) {
			const trimmed = raw.trim();
			const line = trimmed.startsWith(comment) ? trimmed.slice(comment.length).trimStart() : trimmed;
			if (line !== '') return Array.from(line).slice(0, 60).join('');
		}
		return 'Untitled query';
	};

	return { prefKey, textField, noun, savedQueriesFor, editSavedQueries, newSavedQuery, suggestQueryName };
}
