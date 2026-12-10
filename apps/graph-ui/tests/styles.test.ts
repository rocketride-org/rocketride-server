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
// LABEL STYLES — the `graph.styles` pref: survives a reload, refuses past a cap
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_CAPTION_CHARS, MAX_STYLED_LABELS, MAX_STYLES_CONNECTION_CHARS, STYLES_PREF, editStyles, stylesFor } from '../src/userData/styles';
import { prefsFile } from './prefsFile';

const KEY = 'acme.movies:neo4j_1';

/** One connection's label styles as a freshly loaded realm reads them. */
const reloaded = (file: ReturnType<typeof prefsFile>, key = KEY) => ({ ...stylesFor(file.realm().getPref(STYLES_PREF), key) });

describe('label styles', () => {
	it('survives a reload: set field by field, cleared, and reset', () => {
		const file = prefsFile();
		const here = file.realm();
		const there = file.realm();
		assert.equal(editStyles(here, KEY, { action: 'set', label: 'Person', patch: { slot: 2 } }), null);
		assert.equal(editStyles(there, KEY, { action: 'set', label: 'Person', patch: { size: 'L', caption: 'name' } }), null);
		assert.equal(editStyles(there, 'other:age_1', { action: 'set', label: 'Movie', patch: { size: 'S' } }), null);
		assert.deepEqual(reloaded(file), { Person: { slot: 2, size: 'L', caption: 'name' } });

		assert.equal(editStyles(here, KEY, { action: 'set', label: 'Person', patch: { slot: null, size: null } }), null);
		assert.deepEqual(reloaded(file), { Person: { caption: 'name' } });
		assert.equal(editStyles(here, KEY, { action: 'set', label: 'Person', patch: { caption: null } }), null);
		assert.deepEqual(reloaded(file), {});

		editStyles(here, KEY, { action: 'set', label: 'Person', patch: { slot: 0 } });
		assert.equal(editStyles(here, KEY, { action: 'reset' }), null);
		assert.deepEqual(reloaded(file), {});
		assert.deepEqual(reloaded(file, 'other:age_1'), { Movie: { size: 'S' } });
	});

	it('refuses a value past its cap with a sentence and writes nothing', () => {
		const prefs = prefsFile().realm();
		const long = 'c'.repeat(MAX_CAPTION_CHARS + 1);
		assert.equal(editStyles(prefs, KEY, { action: 'set', label: 'Person', patch: { caption: long } }), `Not saved: a caption holds at most ${MAX_CAPTION_CHARS} characters.`);
		assert.match(editStyles(prefs, KEY, { action: 'set', label: 'Person', patch: { slot: 99 } }) ?? '', /^Not saved: /);
		assert.equal(prefs.getPref(STYLES_PREF), undefined);

		for (let i = 0; i < MAX_STYLED_LABELS; i++) editStyles(prefs, KEY, { action: 'set', label: `L${i}`, patch: { size: 'S' } });
		assert.match(editStyles(prefs, KEY, { action: 'set', label: 'One more', patch: { size: 'S' } }) ?? '', /^Not saved: this connection already styles 100 labels/);
		// A label already styled can still change.
		assert.equal(editStyles(prefs, KEY, { action: 'set', label: 'L0', patch: { size: 'M' } }), null);
	});

	it('counts toward the per-connection cap only labels the drawer can show', () => {
		const unreadable = Object.fromEntries(Array.from({ length: MAX_STYLED_LABELS }, (_, i) => [`U${i}`, { slot: 7 }]));
		const prefs = prefsFile({ [STYLES_PREF]: { [KEY]: { labels: unreadable, future: 1 } } }).realm();
		assert.equal(editStyles(prefs, KEY, { action: 'set', label: 'Person', patch: { slot: 1 } }), null);
		assert.deepEqual({ ...stylesFor(prefs.getPref(STYLES_PREF), KEY) }, { Person: { slot: 1 } });
		// An edit keeps what a newer build wrote: other labels, a label's unknown fields, fields beside labels.
		assert.equal(editStyles(prefs, KEY, { action: 'set', label: 'U1', patch: { size: 'S' } }), null);
		assert.deepEqual((prefs.getPref(STYLES_PREF) as Record<string, unknown>)[KEY], { labels: { ...unreadable, Person: { slot: 1 }, U1: { slot: 7, size: 'S' } }, future: 1 });

		const many = Object.fromEntries(Array.from({ length: MAX_STYLED_LABELS + 2 }, (_, i) => [`L${i}`, { size: 'S' }]));
		const full = prefsFile({ 'graph.styles': { [KEY]: { labels: many } } }).realm();
		assert.equal(editStyles(full, KEY, { action: 'set', label: 'Person', patch: { slot: 1 } }), 'Not saved: this connection styles 102 labels, past the 100 shown. Clear the style of 3 to style another.');
		editStyles(full, KEY, { action: 'set', label: 'L0', patch: { size: null } });
		assert.equal(editStyles(full, KEY, { action: 'set', label: 'Person', patch: { slot: 1 } }), 'Not saved: this connection styles 101 labels, past the 100 shown. Clear the style of 2 to style another.');
	});

	it('caps the size of what this drawer shows, so clearing or resetting there always frees space', () => {
		// Stored data no drawer here shows (unreadable fields, another connection's labels) never blocks a style.
		const big = Object.fromEntries(Array.from({ length: 100 }, (_, i) => [`L${i}${'n'.repeat(400)}`, { caption: 'c'.repeat(MAX_CAPTION_CHARS) }]));
		const prefs = prefsFile({ [STYLES_PREF]: { [KEY]: { labels: { Old: { future: 'y'.repeat(70000) } } }, 'old-address:n': { labels: big }, c2: { labels: big } } }).realm();
		assert.equal(editStyles(prefs, KEY, { action: 'set', label: 'Person', patch: { slot: 1 } }), null);

		// Over this connection's cap: a change that does not grow it is written, one that grows it is refused.
		assert.ok(JSON.stringify(stylesFor(prefs.getPref(STYLES_PREF), 'c2')).length > MAX_STYLES_CONNECTION_CHARS);
		const [first, second] = Object.keys(big);
		assert.equal(editStyles(prefs, 'c2', { action: 'set', label: first, patch: { caption: null } }), null);
		assert.equal(editStyles(prefs, 'c2', { action: 'set', label: second, patch: { slot: 1 } }), "Not saved: this connection's styles are full (64 KB). Clear a label's style or reset styles to free space.");
		assert.equal(editStyles(prefs, 'c2', { action: 'reset' }), null);
		assert.equal(editStyles(prefs, 'c2', { action: 'set', label: second, patch: { slot: 1 } }), null);
	});

	it('reads a missing or malformed pref safely, and a label named like a prototype key as a label', () => {
		assert.deepEqual({ ...stylesFor(undefined, KEY) }, {});
		assert.deepEqual({ ...stylesFor({ [KEY]: { labels: { A: { slot: 'red', size: 'XL', caption: 7 }, B: { slot: 1, extra: true } } } }, KEY) }, { B: { slot: 1 } });
		const many = Object.fromEntries(Array.from({ length: MAX_STYLED_LABELS + 50 }, (_, i) => [`L${i}`, { slot: 1 }]));
		assert.equal(Object.keys(stylesFor({ [KEY]: { labels: many } }, KEY)).length, MAX_STYLED_LABELS);

		const file = prefsFile();
		assert.equal(editStyles(file.realm(), KEY, { action: 'set', label: '__proto__', patch: { slot: 1 } }), null);
		const styles = stylesFor(file.realm().getPref(STYLES_PREF), KEY);
		assert.deepEqual(Object.keys(styles), ['__proto__']);
		assert.deepEqual(styles['__proto__'], { slot: 1 });
		assert.equal(stylesFor(file.realm().getPref(STYLES_PREF), KEY).toString, undefined);
		assert.equal(({} as Record<string, unknown>).slot, undefined);
	});
});
