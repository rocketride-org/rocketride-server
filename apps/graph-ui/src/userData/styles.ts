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
// GRAPH — LABEL STYLES (per connection, in workspace prefs)
// =============================================================================
//
// Stored under the prefs key `graph.styles` as a map from endpoint key to
// `{ labels: { [label]: { slot?, size?, caption? } } }`. Edits follow
// savedQueries.ts: read the key now, apply ONE change, write it back, so
// another realm's choices survive; two writes at the same instant can still
// race (last writer wins). A change past a bound is refused with a sentence
// and writes nothing. Label names come from the database, so a label named
// `__proto__` or `constructor` is kept as an own entry of a map with no
// prototype. Fields this build does not know are kept as stored; a label
// with none it can read is not shown. Every bound, the size cap included,
// counts only what this connection's drawer shows, so clearing a label or
// resetting there always frees space; unreadable fields and other
// connections' labels (orphaned ones too) never count. The key and the field
// names must never be renamed.
// =============================================================================

import type { IPrefsApi } from 'shell';

/** Prefs key holding every connection's label styles. */
export const STYLES_PREF = 'graph.styles';

/** The colours a label can take, by slot: the shell's chart colour tokens. */
export const LABEL_COLORS = [
	{ name: 'Blue', cssVar: '--rr-chart-blue' },
	{ name: 'Green', cssVar: '--rr-chart-green' },
	{ name: 'Red', cssVar: '--rr-chart-red' },
	{ name: 'Orange', cssVar: '--rr-chart-orange' },
	{ name: 'Purple', cssVar: '--rr-chart-purple' },
	{ name: 'Yellow', cssVar: '--rr-chart-yellow' },
] as const;

/** A node's drawn size. */
export type LabelSize = 'S' | 'M' | 'L';

/** The sizes, smallest first. */
export const LABEL_SIZES: readonly LabelSize[] = ['S', 'M', 'L'];

/** Labels one connection styles. */
export const MAX_STYLED_LABELS = 100;

/** Characters of caption (a property name) one label holds. */
export const MAX_CAPTION_CHARS = 256;

/** Characters one connection's shown styles may take, as JSON. */
export const MAX_STYLES_CONNECTION_CHARS = 64 * 1024;

/** One label's choices; an unset field follows the default. */
export interface LabelStyle {
	/** Index into {@link LABEL_COLORS}. */
	slot?: number;
	size?: LabelSize;
	/** The property shown as the node's caption. */
	caption?: string;
}

/** One change to a connection's styles: `set` sets the fields a patch names and clears those given as null. */
export type StyleEdit =
	| { action: 'set'; label: string; patch: { [K in keyof LabelStyle]?: LabelStyle[K] | null } }
	| { action: 'reset' };

type Bag = Record<string, unknown>;

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const isSlot = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 0 && (value as number) < LABEL_COLORS.length;
const isSize = (value: unknown): value is LabelSize => LABEL_SIZES.includes(value as LabelSize);
const isCaption = (value: unknown): value is string => typeof value === 'string' && value !== '' && value.length <= MAX_CAPTION_CHARS;

/** An own member of a parsed object, never an inherited one. */
const own = (record: Record<string, unknown>, key: string): unknown => (Object.hasOwn(record, key) ? record[key] : undefined);

/** The fields of one stored label this build can read (empty when none). */
function readStyle(value: unknown): LabelStyle {
	const style: LabelStyle = {};
	if (!isObject(value)) return style;
	if (isSlot(value.slot)) style.slot = value.slot;
	if (isSize(value.size)) style.size = value.size;
	if (isCaption(value.caption)) style.caption = value.caption;
	return style;
}

/** Whether the drawer shows a stored label: it has a field this build reads. */
const isShown = (value: unknown): boolean => Object.keys(readStyle(value)).length > 0;

/**
 * One connection's label styles, valid fields only, for at most
 * {@link MAX_STYLED_LABELS} labels. Never throws.
 *
 * @param stored - The pref's value.
 * @param key - The connection's endpoint key.
 * @returns Label to style, in a map with no prototype (empty when none).
 */
export function stylesFor(stored: unknown, key: string): Record<string, LabelStyle> {
	const out: Record<string, LabelStyle> = Object.create(null);
	const entry = isObject(stored) ? own(stored, key) : undefined;
	const labels = isObject(entry) ? own(entry, 'labels') : undefined;
	if (!isObject(labels)) return out;
	let count = 0;
	for (const [label, value] of Object.entries(labels)) {
		if (count >= MAX_STYLED_LABELS) break;
		const style = readStyle(value);
		if (Object.keys(style).length > 0) {
			out[label] = style;
			count++;
		}
	}
	return out;
}

/**
 * Apply one edit to a stored map. The map given is not changed.
 *
 * @param bag - The map as stored.
 * @param key - The connection's endpoint key.
 * @param edit - The edit.
 * @returns The new map, or the sentence saying why nothing changed.
 */
function applyEdit(bag: Bag, key: string, edit: StyleEdit): Bag | string {
	const result: Bag = { ...bag };
	if (edit.action === 'reset') {
		delete result[key];
		return result;
	}
	const { label, patch } = edit;
	if (label === '') return 'Not saved: name the label to style.';
	if (patch.slot != null && !isSlot(patch.slot)) return 'Not saved: Graph Explorer has no such colour.';
	if (patch.size != null && !isSize(patch.size)) return 'Not saved: a size is S, M or L.';
	if (patch.caption != null && patch.caption.length > MAX_CAPTION_CHARS) return `Not saved: a caption holds at most ${MAX_CAPTION_CHARS} characters.`;

	const current = own(bag, key);
	const stored: Bag = isObject(current) ? current : {};
	const labels: Bag = Object.assign(Object.create(null), isObject(stored.labels) ? stored.labels : {});
	const before = own(labels, label);
	const next: Bag = { ...(isObject(before) ? before : {}) };
	for (const [field, value] of Object.entries(patch)) {
		if (value == null || value === '') delete next[field];
		else next[field] = value;
	}
	// Only labels the drawer can show count, and only a label this edit would newly show is refused.
	const shown = Object.values(labels).filter(isShown).length;
	if (!isShown(before) && isShown(next) && shown >= MAX_STYLED_LABELS) {
		if (shown === MAX_STYLED_LABELS) return `Not saved: this connection already styles ${MAX_STYLED_LABELS} labels. Reset a label to style another.`;
		return `Not saved: this connection styles ${shown} labels, past the ${MAX_STYLED_LABELS} shown. Clear the style of ${shown - MAX_STYLED_LABELS + 1} to style another.`;
	}
	if (Object.keys(next).length > 0) labels[label] = next;
	else delete labels[label];

	if (Object.keys(labels).length > 0) result[key] = { ...stored, labels };
	else delete result[key];
	// Sized as the drawer shows it; only a change that grows it is refused, so a full connection can still be cleared.
	const size = JSON.stringify(stylesFor(result, key)).length;
	if (size > MAX_STYLES_CONNECTION_CHARS && size > JSON.stringify(stylesFor(bag, key)).length) {
		return `Not saved: this connection's styles are full (${MAX_STYLES_CONNECTION_CHARS / 1024} KB). Clear a label's style or reset styles to free space.`;
	}
	return result;
}

/**
 * Apply one edit through the prefs: read the key now, change one label (or
 * reset the connection), write it back. A refused edit writes nothing.
 *
 * @param prefs - The workspace prefs accessor.
 * @param key - The connection's endpoint key.
 * @param edit - The edit.
 * @returns Null when written, else the sentence saying why not.
 */
export function editStyles(prefs: IPrefsApi, key: string, edit: StyleEdit): string | null {
	const stored = prefs.getPref(STYLES_PREF);
	const next = applyEdit(isObject(stored) ? stored : {}, key, edit);
	if (typeof next === 'string') return next;
	prefs.setPref(STYLES_PREF, next);
	return null;
}
