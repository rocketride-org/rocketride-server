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
// GRAPH — SAVED QUERIES (named Cypher per connection, in workspace prefs)
// =============================================================================
//
// Stored under the prefs key `graph.savedQueries` as a map from endpoint key to
// a list, newest first. A prefs write replaces the whole key, so every edit
// re-reads the key and applies ONE change to what it finds: another realm's
// entries survive, and an entry another realm deleted is not brought back.
// Two writes at the same instant can still race (last writer wins). Nothing
// stored is trimmed: a save past a bound is refused with a sentence, and a
// read applies the same bounds to what it shows. Every bound, the size cap
// included, counts only what this connection's drawer shows, so a delete
// there always frees space. Entries this build cannot read or does not show,
// and other connections' entries (orphaned ones too), are kept as stored and
// never count, so no data a user cannot reach can lock saving. The key and
// the entry fields must never be renamed: that would orphan every user's
// saved queries.
// =============================================================================

import type { IPrefsApi } from 'shell';

/** Prefs key holding every connection's saved queries. */
export const SAVED_QUERIES_PREF = 'graph.savedQueries';

/** Saved queries one connection keeps. */
export const MAX_SAVED_QUERIES = 50;

/** Characters of Cypher one saved query holds. */
export const MAX_SAVED_CYPHER_CHARS = 16 * 1024;

/** Characters of name one saved query holds. */
export const MAX_SAVED_NAME_CHARS = 120;

/** Characters one connection's shown saved queries may take, as JSON. */
export const MAX_SAVED_CONNECTION_CHARS = 256 * 1024;

/** One saved query. Every field is persisted under this name. */
export interface SavedQuery {
	/** Stable id, made where the query was first saved. */
	id: string;
	/** What the user called it. */
	name: string;
	/** The Cypher, as typed. */
	cypher: string;
	/** Epoch ms it was saved. */
	at: number;
}

/** One change to a connection's saved queries. */
export type SavedQueryEdit =
	| { action: 'add'; query: SavedQuery }
	| { action: 'rename'; id: string; name: string }
	| { action: 'remove'; id: string };

/** A stored map: per connection a list that may hold entries this build cannot read. */
type StoredBag = Record<string, unknown>;

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);

const isSavedQuery = (value: unknown): value is SavedQuery => isObject(value)
	&& typeof value.id === 'string' && value.id !== ''
	&& typeof value.name === 'string'
	&& typeof value.cypher === 'string'
	&& typeof value.at === 'number';

/** An entry the drawer can show: a saved query whose Cypher is within the cap. */
const isShown = (value: unknown): value is SavedQuery => isSavedQuery(value) && value.cypher.length <= MAX_SAVED_CYPHER_CHARS;

/**
 * A name on one plain line: white space runs become one space, and control
 * characters and direction overrides are dropped.
 *
 * @param name - What the user typed.
 * @returns The cleaned name (possibly empty).
 */
function plainName(name: string): string {
	const unsafe = (code: number): boolean => code < 0x20 || (code >= 0x7f && code <= 0x9f)
		|| code === 0x200e || code === 0x200f || (code >= 0x202a && code <= 0x202e) || (code >= 0x2066 && code <= 0x2069);
	return Array.from(name.replace(/\s+/g, ' ')).filter((char) => !unsafe(char.codePointAt(0) ?? 0)).join('').trim();
}

/**
 * One connection's saved queries, newest first, within the bounds a save
 * keeps: at most {@link MAX_SAVED_QUERIES}, names on one plain line and cut to
 * {@link MAX_SAVED_NAME_CHARS}. Never throws: an entry that is not a saved
 * query, or whose Cypher is over {@link MAX_SAVED_CYPHER_CHARS}, is not shown.
 *
 * @param stored - The pref's value.
 * @param key - The connection's endpoint key.
 * @returns The queries (empty when none).
 */
export function savedQueriesFor(stored: unknown, key: string): SavedQuery[] {
	const list = isObject(stored) ? stored[key] : undefined;
	if (!Array.isArray(list)) return [];
	return list
		.filter(isShown)
		.slice(0, MAX_SAVED_QUERIES)
		.map((entry) => ({ ...entry, name: Array.from(plainName(entry.name)).slice(0, MAX_SAVED_NAME_CHARS).join('') || 'Untitled query' }));
}

/**
 * Apply one edit to a stored map. The map given is not changed.
 *
 * @param bag - The map as stored.
 * @param key - The connection's endpoint key.
 * @param edit - The edit.
 * @returns The new map, or the sentence saying why nothing changed.
 */
function applyEdit(bag: StoredBag, key: string, edit: SavedQueryEdit): StoredBag | string {
	const list: unknown[] = Array.isArray(bag[key]) ? bag[key] as unknown[] : [];
	const hasId = (entry: unknown, id: string): boolean => isObject(entry) && entry.id === id;
	let next: unknown[];
	if (edit.action === 'remove') {
		next = list.filter((entry) => !hasId(entry, edit.id));
	} else if (edit.action === 'rename') {
		const name = plainName(edit.name);
		if (name === '') return 'Not renamed: give the query a name.';
		if (name.length > MAX_SAVED_NAME_CHARS) return `Not renamed: a name holds at most ${MAX_SAVED_NAME_CHARS} characters.`;
		if (!list.some((entry) => isSavedQuery(entry) && entry.id === edit.id)) return 'Not renamed: the query no longer exists.';
		next = list.map((entry) => (hasId(entry, edit.id) ? { ...(entry as object), name } : entry));
	} else {
		const name = plainName(edit.query.name);
		const { cypher } = edit.query;
		if (name === '') return 'Not saved: give the query a name.';
		if (name.length > MAX_SAVED_NAME_CHARS) return `Not saved: a name holds at most ${MAX_SAVED_NAME_CHARS} characters.`;
		if (cypher.trim() === '') return 'Not saved: the editor holds no query.';
		if (cypher.length > MAX_SAVED_CYPHER_CHARS) {
			return `Not saved: a saved query holds at most ${MAX_SAVED_CYPHER_CHARS.toLocaleString('en-US')} characters, and this one has ${cypher.length.toLocaleString('en-US')}.`;
		}
		// Only entries the drawer can show count, so each delete there frees a place.
		const shown = list.filter(isShown).length;
		if (shown > MAX_SAVED_QUERIES) {
			return `Not saved: this connection keeps ${shown} saved queries, past the ${MAX_SAVED_QUERIES} shown. Delete ${shown - MAX_SAVED_QUERIES + 1} to save another.`;
		}
		if (shown === MAX_SAVED_QUERIES) {
			return `Not saved: this connection already keeps ${MAX_SAVED_QUERIES} saved queries. Delete one to save another.`;
		}
		next = [{ id: edit.query.id, name, cypher, at: edit.query.at }, ...list];
	}
	const result: StoredBag = { ...bag, [key]: next };
	if (next.length === 0) delete result[key];
	// Sized as the drawer shows it; only a change that grows it is refused, so a full list can still be tidied.
	const size = JSON.stringify(savedQueriesFor(result, key)).length;
	if (size > MAX_SAVED_CONNECTION_CHARS && size > JSON.stringify(savedQueriesFor(bag, key)).length) {
		const verb = edit.action === 'rename' ? 'Not renamed' : 'Not saved';
		return `${verb}: this connection's saved queries are full (${MAX_SAVED_CONNECTION_CHARS / 1024} KB). Delete some to save more.`;
	}
	return result;
}

/**
 * Apply one edit through the prefs: read the key now, change one entry, write
 * it back. A refused edit writes nothing.
 *
 * @param prefs - The workspace prefs accessor.
 * @param key - The connection's endpoint key.
 * @param edit - The edit.
 * @returns Null when written, else the sentence saying why not.
 */
export function editSavedQueries(prefs: IPrefsApi, key: string, edit: SavedQueryEdit): string | null {
	const stored = prefs.getPref(SAVED_QUERIES_PREF);
	const next = applyEdit(isObject(stored) ? stored : {}, key, edit);
	if (typeof next === 'string') return next;
	prefs.setPref(SAVED_QUERIES_PREF, next);
	return null;
}

/**
 * A new saved query with a fresh id.
 *
 * @param name - Its name.
 * @param cypher - Its Cypher.
 * @param at - When it is saved (epoch ms).
 * @returns The query.
 */
export function newSavedQuery(name: string, cypher: string, at: number = Date.now()): SavedQuery {
	return { id: `${at.toString(36)}-${Math.random().toString(36).slice(2, 10)}`, name, cypher, at };
}

/**
 * The name the save field starts with: the first line with text (a leading
 * `//` comment's text when it is one), cut to 60 characters.
 *
 * @param cypher - The Cypher.
 * @returns The suggested name.
 */
export function suggestQueryName(cypher: string): string {
	for (const raw of cypher.split('\n')) {
		const line = raw.trim().replace(/^\/\/\s*/, '');
		if (line !== '') return Array.from(line).slice(0, 60).join('');
	}
	return 'Untitled query';
}
