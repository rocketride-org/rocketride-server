// MIT License
//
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
// SECRET MARKERS — secret values in files, shown to the model as markers
// =============================================================================

/**
 * read_file and search_files show `«secret:<id>»` in place of each secret value, and write_file and
 * edit_file put the value back into a file that holds it, so the model can edit a file without ever seeing its keys. The id is
 * random, not derived from the value, and one value keeps one marker for the run so edit anchors keep
 * matching. The map lives in one `SecretMarkers` per run and never leaves the page.
 * Hidden: secret-named fields in JSON, YAML and `NAME=value` files, whatever `findSecrets` finds, and any
 * value this run already hid. A marker comes first so a read never shows `[redacted]`, which a write
 * would then save over the user's key. A write that would leave a hidden value where a read of the new
 * text would not hide it, such as under a key renamed to a plain one, is refused.
 * Not seen: base64 or split keys, YAML block scalars, multi-line quoted YAML values, YAML values nested
 * under a secret-named key, JSON after an unclosed quote on the same line, multi-line `NAME=value`
 * values, and TOML inline tables.
 */

import { findSecrets, holdsNoSecret, MARKERS, mergeSpans, replaceSpans, secretKind, unescapeJson, type SecretKind } from './common';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The shortest value hidden wherever it appears; a shorter one could be an ordinary word. */
const KNOWN_MIN_CHARS = 8;

/** The shortest all-letter value hidden wherever it appears. Dev passwords such as `postgres` and `changeme` are also words in node names, guides and answers. */
const KNOWN_MIN_WORD_CHARS = 16;

/** A character that is not a letter. A key has one; a word does not. */
const NOT_A_LETTER = /\P{L}/u;

/** The most places a note names before it says how many more there are. */
const NOTE_MAX_PLACES = 5;

/** Files whose secret-named JSON fields are hidden. */
const JSON_FILE = /\.(?:pipe|json)$/i;

/** Files whose secret-named YAML fields are hidden. */
const YAML_FILE = /\.ya?ml$/i;

/** A YAML `key: value` line, the key bare or quoted: group 2 is the key, group 3 the value and any comment. */
const YAML_FIELD = /^[ \t]*(?:-[ \t]+)?(["']?)([\w.-]+)\1[ \t]*:[ \t]+(\S.*?)[ \t]*$/gm;

/** Tags (`!!str`, `!secret`) and anchors (`&pw`) before a YAML value, each with the space after it. */
const YAML_PROPERTIES = /^(?:[!&]\S*[ \t]+)+/;

/**
 * Files whose secret-named `NAME=value` lines are hidden. A `.env` file never gets here: the file tools refuse
 * it. The templates committed beside one (`.env.example`, `.env.sample`, `.env.template`) are read, and a real
 * key left in one is hidden like any other.
 */
const KEY_VALUE_FILE = /(?:^|\/)\.env[^/]*$|\.(?:env|toml|ini|properties|sh)$/i;

/** `NAME=value` files a shell reads, where `$NAME` names another variable: the `.env` templates too. */
const SHELL_FILE = /(?:^|\/)\.env[^/]*$|\.(?:env|sh)$/i;

/** `.properties` files, where `#` starts a comment only at the start of a line. */
const PROPERTIES_FILE = /\.properties$/i;

/** TOML files, where a string may sit in triple quotes. */
const TOML_FILE = /\.toml$/i;

/** A `NAME=value` line, the name bare or quoted: group 2 is the name, group 3 the value and any comment. */
const KEY_VALUE_FIELD = /^[ \t]*(["']?)([\w.-]+)\1[ \t]*=[ \t]*(\S.*?)[ \t]*$/gm;

/** An `export` line: group 1 is everything after `export`. */
const EXPORT_LINE = /^[ \t]*export[ \t]+(.*)$/gm;

/** The start of an `export` word that sets a name: `NAME=` or `NAME =`. */
const EXPORT_SETS_NAME = /[\w.-]+[ \t]*=/;

/** `EXPORT_SETS_NAME` for the word right after `NAME= `, where a word that ends in `=` is a base64 value, not an empty assignment. */
const EXPORT_SETS_NAME_AFTER_SPACE = /[\w.-]+(?:[ \t]+=|=(?!=*(?:[ \t]|$)))/;

/** One shell word: quoted and unquoted parts with nothing between them. Read whole, it lets `plainOrQuoted` find the real closing quote past a `\"` or a `''`. A quote left open runs to the end of the line, as in a shell. */
const SHELL_WORD = /(?:"[^"]*"?|'[^']*'?|[^\s"']\S*)+/;

/** A `NAME=value` among an `export` line's words, the name bare or quoted: group 2 is the name, group 3 the value. Dotenv reads the rest of the line as the value, spaces after `=` too, and a shell reads each `NAME=value` word as its own assignment, so the value runs up to the next word that sets a name. Group 3 is empty when that word follows `NAME= ` (see `lineFields`). */
const EXPORT_FIELD = new RegExp(String.raw`(?<![^ \t])(["']?)([\w.-]+)\1[ \t]*=(?:[ \t]+(?!${EXPORT_SETS_NAME_AFTER_SPACE.source}))?((?:${SHELL_WORD.source}(?:[ \t]+(?!${EXPORT_SETS_NAME.source})${SHELL_WORD.source})*)?)`, 'g');

/** A value that only names a shell variable. */
const SHELL_REFERENCE = /^\$[A-Za-z_]\w*$/;

/** A TOML string in triple quotes that closes on the same line: group 1 is a basic string, where a backslash escapes the next character, group 2 a literal one. */
const TRIPLE_QUOTED = /^(?:"""((?:\\.|[^\\])*?)"""|'''(.*?)''')/;

/** How a YAML value starts when it is not one plain or quoted string: a block, a flow, an anchor, an alias, a tag or a comment. */
const YAML_NOT_SCALAR = /^[|>{[&*!#]/;

/** A JSON number, read from where it starts. */
const JSON_NUMBER = /-?\d[\d.eE+-]*/y;

// =============================================================================
// TYPES
// =============================================================================

/** One secret value in a text: where it is, and where the note says it sits. */
interface Found {
	start: number;
	/** Where it ends (exclusive). */
	end: number;
	/** A JSON path or a YAML key; empty when only the line number names it. */
	where: string;
}

/** One hidden value in the text a write saves: put back in place of its marker, or left in place by an edit around it. */
interface Placed {
	/** Where the value starts in the text being written. */
	start: number;
	/** Where it ends (exclusive). */
	end: number;
	/** The marker it stood for. */
	marker: string;
	/** The key it sits under in the file now, as a refusal names it. */
	where: string;
	/**
	 * Whether the file's text hides it now by itself (see `ownSpans`). One the file shows to the next run
	 * anyway, hidden now only because this run hid it in another file, is not the write's to keep hidden.
	 */
	guarded: boolean;
}

/** One open object or array while JSON text is scanned. */
interface Frame {
	array: boolean;
	/** Its path from the root; '' for the root. */
	path: string;
	/** What the secret-named key above it is named for, if there is one. */
	secret: SecretKind | null;
	/** The key being read: in an object, or in an array that holds a stray `"key":`. */
	key: string;
	/** The item being read (arrays). */
	index: number;
	/** Whether the next string is a key when no `:` follows it (objects): true after `{` and `,`. */
	expectKey: boolean;
}

// =============================================================================
// FINDING SECRET FIELDS
// =============================================================================

/** The path of the value a frame is reading now, such as `components[1].config.apikey`. */
function childPath(frame: Frame): string {
	if (frame.array) return `${frame.path}[${frame.index}]`;
	return frame.path ? `${frame.path}.${frame.key}` : frame.key;
}

/** The frame's current value's SecretKind, from its key and those above; a secret name beats a token name. */
function childSecret(frame: Frame): SecretKind | null {
	const own = frame.key ? secretKind(frame.key) : null;
	return frame.secret === 'secret' || own === 'secret' ? 'secret' : (frame.secret ?? own);
}

function nextNonSpace(text: string, from: number): string {
	for (let i = from; i < text.length; i++) {
		if (!/\s/.test(text[i])) return text[i];
	}
	return '';
}

/**
 * The secret values under secret-named keys in JSON text. The text is scanned, not parsed, so a file
 * mid-edit still counts and spans point into the text as written. A string followed by `:` is a key
 * whatever came before, so a missing comma above does not turn the next key into a value.
 */
function jsonFields(text: string): Found[] {
	const found: Found[] = [];
	const stack: Frame[] = [];
	for (let i = 0; i < text.length; i++) {
		const c = text[i];
		const top = stack[stack.length - 1];
		if (c === '{' || c === '[') {
			stack.push({ array: c === '[', path: top ? childPath(top) : '', secret: top ? childSecret(top) : null, key: '', index: 0, expectKey: c === '{' });
		} else if (c === '}' || c === ']') {
			stack.pop();
		} else if (c === ',' && top) {
			if (top.array) top.index += 1;
			top.key = '';
			top.expectKey = !top.array;
		} else if (c === ':' && top) {
			top.expectKey = false;
		} else if (c === '"') {
			// step: find the closing quote; JSON strings never hold a raw newline
			let end = i + 1;
			while (end < text.length && text[end] !== '"' && text[end] !== '\n') end += text[end] === '\\' ? 2 : 1;
			end = Math.min(end, text.length);
			const raw = text.slice(i + 1, end);
			if (top && (nextNonSpace(text, end + 1) === ':' || (!top.array && top.expectKey))) {
				top.key = unescapeJson(raw);
				top.expectKey = false;
			} else if (top) {
				const secret = childSecret(top);
				if (secret && !holdsNoSecret(unescapeJson(raw), secret)) found.push({ start: i + 1, end, where: childPath(top) });
			}
			i = end;
		} else if (top && (c === '-' || (c >= '0' && c <= '9'))) {
			// step: a number under a password or secret name is a secret too
			JSON_NUMBER.lastIndex = i;
			const number = JSON_NUMBER.exec(text)?.[0];
			if (!number) continue;
			const secret = childSecret(top);
			if (secret && !holdsNoSecret(number, secret)) found.push({ start: i, end: i + number.length, where: childPath(top) });
			i += number.length - 1;
		}
	}
	return found;
}

/**
 * Where a quoted YAML value closes (`rest.length` when it stays open). In double quotes a backslash
 * escapes the next character; in single quotes `''` is a quote.
 */
function yamlClose(rest: string): number {
	const quote = rest[0];
	let at = 1;
	while (at < rest.length) {
		if (quote === '"' && rest[at] === '\\') at += 2;
		else if (rest[at] !== quote) at += 1;
		else if (quote === "'" && rest[at + 1] === "'") at += 2;
		else return at;
	}
	return rest.length;
}

/**
 * The string a plain or quoted value holds.
 *
 * @param value - The value and anything after it on the line.
 * @param comments - Whether ` #` starts a comment after an unquoted value.
 * @param toml - Whether a string may sit in triple quotes.
 * @returns The string and where it starts in `value`.
 */
function plainOrQuoted(value: string, comments = true, toml = false): { text: string; offset: number } {
	const triple = toml ? TRIPLE_QUOTED.exec(value) : null;
	if (triple) return { text: triple[1] ?? triple[2], offset: 3 };
	if (value[0] === '"' || value[0] === "'") return { text: value.slice(1, yamlClose(value)), offset: 1 };
	// step: an unquoted value ends where a comment starts
	const comment = comments ? value.search(/\s#/) : -1;
	return { text: (comment < 0 ? value : value.slice(0, comment)).trimEnd(), offset: 0 };
}

/**
 * The plain or quoted string a YAML value holds, after any tag or anchor.
 *
 * @param rest - Everything after `key: ` on the line.
 * @returns The string and where it starts in `rest`; null for a block, flow, alias or comment, or a tag or anchor with nothing after it.
 */
function yamlScalar(rest: string): { text: string; offset: number } | null {
	const skip = YAML_PROPERTIES.exec(rest)?.[0].length ?? 0;
	const value = rest.slice(skip);
	if (YAML_NOT_SCALAR.test(value)) return null;
	const scalar = plainOrQuoted(value);
	return { text: scalar.text, offset: skip + scalar.offset };
}

/**
 * The secret values in text made of `key: value` (YAML) or `NAME=value`
 * lines: the value of each line whose key is secret-named.
 *
 * @param field - The line pattern: group 2 is the key, group 3 the value and any comment, empty for an `export` name a word that sets a name follows.
 * @param scalar - Reads the string a value holds, told whether white space comes before it; null when it holds none.
 * @returns Each value's span, named by its key.
 */
function lineFields(text: string, field: RegExp, scalar: (rest: string, spaced: boolean) => { text: string; offset: number } | null): Found[] {
	const found: Found[] = [];
	let open = -1;
	for (const m of text.matchAll(field)) {
		const [line, , key, rest] = m;
		const secret = secretKind(key);
		// step: `A= B=x` is an empty A and B=x to a shell, and A=`B=x` to dotenv. A's value counts where B's hides nothing, so B's stays its own.
		if (!rest) {
			if (secret) open = m.index;
			continue;
		}
		const from = open;
		open = -1;
		const value = secret ? scalar(rest, /[ \t]/.test(line[line.lastIndexOf(rest) - 1])) : null;
		if (!secret || !value || holdsNoSecret(value.text, secret)) {
			if (from >= 0) found.push(...lineFields(text.slice(from, m.index + line.length), KEY_VALUE_FIELD, scalar).map((span) => ({ ...span, start: from + span.start, end: from + span.end })));
			continue;
		}
		const start = m.index + line.lastIndexOf(rest) + value.offset;
		found.push({ start, end: start + value.text.length, where: key });
	}
	return found;
}

/**
 * The secret values in a `NAME=value` file: the value of each line whose name
 * is secret-named, and of each name an `export` line sets.
 *
 * @param path - The file's path; its name decides how `#` and `$NAME` read.
 */
function keyValueFields(path: string, text: string): Found[] {
	const scalar = (rest: string, spaced: boolean): { text: string; offset: number } | null => {
		// step: `NAME= # note` is an empty NAME and a comment, while `NAME=#x` sets `#x`
		if (spaced && rest[0] === '#' && !PROPERTIES_FILE.test(path)) return null;
		const value = plainOrQuoted(rest, !PROPERTIES_FILE.test(path), TOML_FILE.test(path));
		// step: in single quotes `$NAME` is text
		return SHELL_FILE.test(path) && rest[0] !== "'" && SHELL_REFERENCE.test(value.text) ? null : value;
	};
	const found = lineFields(text, KEY_VALUE_FIELD, scalar);
	for (const line of text.matchAll(EXPORT_LINE)) {
		const at = line.index + line[0].length - line[1].length;
		for (const field of lineFields(line[1], EXPORT_FIELD, scalar)) found.push({ ...field, start: at + field.start, end: at + field.end });
	}
	return found;
}

/** The line a position falls on, as `line N` counted from 1. */
function lineOf(text: string, at: number): string {
	let line = 1;
	for (let i = text.indexOf('\n'); i >= 0 && i < at; i = text.indexOf('\n', i + 1)) line += 1;
	return `line ${line}`;
}

/** How a refusal names a hidden value: by its key, or by its line when no key names it. Never the value. */
function whereOf(text: string, span: Found): string {
	return span.where ? `the value of ${span.where}` : `the value on ${lineOf(text, span.start)}`;
}

/**
 * The note a read ends with when it hid anything. It says the file holds the value in plain text: told
 * only that a marker stands in, the model took it for a stored secret and stopped telling the user to
 * move the key.
 */
function hiddenNote(places: string[]): string {
	const one = places.length === 1;
	const more = places.length > NOTE_MAX_PLACES ? `, and ${places.length - NOTE_MAX_PLACES} more` : '';
	const hidden = `${places.length} secret ${one ? 'value' : 'values'} hidden (${places.slice(0, NOTE_MAX_PLACES).join(', ')}${more}).`;
	const plain = one ? 'The file stores it in plain text; you see a marker in its place.' : 'The file stores them in plain text; you see a marker in place of each.';
	const keep = one ? 'Keep the marker as it is when you edit this file.' : 'Keep the markers as they are when you edit this file.';
	const move = one ? 'A key written in a file belongs in Agent Connections: tell the user to add it there as a connection, which a node uses by naming it in its config.' : 'Keys written in a file belong in Agent Connections: tell the user to add them there as connections, which a node uses by naming one in its config.';
	return `${hidden} ${plain} ${keep} ${move}`;
}

/** hiddenNote as a read ends with it, on its own last line in brackets; match it here so a rewording changes both. */
export const HIDDEN_NOTE_LINE = /\n\[\d+ secret values? hidden \([^\n]*\]$/;

/** A new marker id: 8 random hex characters. */
function randomId(): string {
	return [...crypto.getRandomValues(new Uint8Array(4))].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// =============================================================================
// SECRET MARKERS
// =============================================================================

/** The markers of one run: each secret value the file tools hid, and the marker that stands for it. */
export class SecretMarkers {
	/** The marker of each hidden value, by the value as the file holds it. */
	private readonly markers = new Map<string, string>();
	/** The value each marker stands for. */
	private readonly values = new Map<string, string>();

	/**
	 * Hides the secret values in a file's text. Run it on the whole file,
	 * before any window: a window could cut a value in half, and half a key
	 * no longer matches.
	 *
	 * @param path - The file's path; its name decides whether fields are read as JSON, YAML or `NAME=value` lines.
	 * @param text - The file's full text.
	 * @returns The text with markers, and the note for the end of a read ('' when nothing was hidden).
	 */
	hide(path: string, text: string): { text: string; note: string } {
		const spans = this.spans(path, text);
		if (spans.length === 0) return { text, note: '' };
		return {
			text: replaceSpans(text, spans, (value) => this.markerFor(value)),
			note: hiddenNote(spans.map((span) => span.where || lineOf(text, span.start))),
		};
	}

	/**
	 * Where an edit anchor matches the file as the model sees it. Matched against the real text, an anchor
	 * holding a guess at part of a value would tell the model if the guess is right. An anchor holding
	 * part of a marker matches nothing.
	 * @param anchor - The model's anchor, markers and all.
	 * @returns Each match as a span of `text`, in order, none overlapping.
	 */
	anchors(path: string, text: string, anchor: string): Array<{ start: number; end: number }> {
		// step: lay the text out as a read shows it, keeping where each marker sits in both
		const placed: Array<{ at: number; end: number; start: number; stop: number }> = [];
		let shown = '';
		let from = 0;
		for (const span of this.spans(path, text)) {
			shown += text.slice(from, span.start);
			const marker = this.markerFor(text.slice(span.start, span.end));
			placed.push({ at: shown.length, end: shown.length + marker.length, start: span.start, stop: span.end });
			shown += marker;
			from = span.end;
		}
		shown += text.slice(from);

		// step: a position outside every marker maps to the real text through the last marker before it
		const real = (at: number): number => {
			const before = placed.filter((p) => p.end <= at).pop();
			return before ? before.stop + (at - before.end) : at;
		};
		const matches: Array<{ start: number; end: number }> = [];
		for (let at = shown.indexOf(anchor); at >= 0; ) {
			const end = at + anchor.length;
			if (placed.some((p) => at < p.end && end > p.at && (at > p.at || end < p.end))) {
				at = shown.indexOf(anchor, at + 1);
				continue;
			}
			matches.push({ start: real(at), end: real(end) });
			at = shown.indexOf(anchor, end);
		}
		return matches;
	}

	/**
	 * Hides the values this run already hid that look like a key, wherever
	 * they appear: a save's note may quote the config the engine just
	 * validated, and a run's output or an error may quote a value too.
	 *
	 * @param text - A tool result, an error, or a card or answer the chat shows.
	 */
	hideKnown(text: string): string {
		const spans = this.known(text);
		return spans.length === 0 ? text : replaceSpans(text, spans, (value) => this.markerFor(value));
	}

	/**
	 * Whether a file's text holds a value a read would hide: a secret field, a key's shape, or a value this
	 * run already hid. The rename tool asks it, since a moved file would take the key where the model chose.
	 *
	 * @param path - The file's path; its name decides whether fields are read as JSON, YAML or `NAME=value` lines.
	 * @param text - The file's full text.
	 * @returns True when the text holds at least one such value.
	 */
	holds(path: string, text: string): boolean {
		return this.spans(path, text).length > 0;
	}

	/**
	 * Puts back the value of each marker, before a write. A marker goes back only into a file whose text
	 * now would show it, so a key read from one file never lands in another, such as app source. A whole
	 * file's content is also refused when a value would land where a read of that content would not hide
	 * it: renaming `API_KEY=<marker>` to `NOTE=<marker>` would show the key on a read in the next run,
	 * which hides by the text alone (see `refuseShown`).
	 * Whole content is the model's own text but for what its markers put back, so those values are the
	 * only hidden ones it can carry; a check on the old values' text anywhere in it would refuse a guess
	 * the model typed, and so tell it the guess was right.
	 *
	 * @param text - Content or an edit anchor from the model.
	 * @param path - The file being written.
	 * @param current - That file's text now; null for a new file.
	 * @param refuse - Makes the error for a marker that cannot go back, from the reason.
	 * @param fragment - True when `text` is part of the file (an edit's anchor or replacement): only its markers are checked, and `revealEdit` checks where the replacement lands.
	 */
	reveal(text: string, path: string, current: string | null, refuse: (why: string) => Error, fragment = false): string {
		const { out, placed } = this.place(text, path, current, refuse);
		if (!fragment) this.refuseShown(path, out, placed, refuse);
		return out;
	}

	/**
	 * Splices an edit's replacement, its markers put back, into each matched span of a file's text. The
	 * edit is refused when a value would land where a read of the new text would not hide it (see `reveal`),
	 * and when a value hidden now that the edit leaves in place would show after it: an anchor beside the
	 * value can rename its key (`API_KEY=` to `NOTE=`) or turn it into a `$NAME` or `${NAME}` the read keeps.
	 *
	 * @param path - The file being edited.
	 * @param text - That file's text now.
	 * @param spans - Where the anchor matched (see `anchors`), in order, none overlapping.
	 * @param replacement - The model's replacement, markers and all.
	 * @param refuse - Makes the error for a marker that cannot go back, from the reason.
	 * @returns The file's new text.
	 */
	revealEdit(path: string, text: string, spans: Array<{ start: number; end: number }>, replacement: string, refuse: (why: string) => Error): string {
		const { out, placed } = this.place(replacement, path, text, refuse);
		const landed: Placed[] = [];
		let updated = '';
		let from = 0;
		for (const span of spans) {
			updated += text.slice(from, span.start);
			for (const p of placed) landed.push({ ...p, start: updated.length + p.start, end: updated.length + p.end });
			updated += out;
			from = span.end;
		}
		updated += text.slice(from);

		// step: a value hidden now that no match touches stays in the new text, moved by what the matches before it changed.
		// An edit around it, such as `API_KEY=` to `NOTE=` or `API_KEY=` to `API_KEY=$`, must leave it hidden too.
		// A value inside a match is replaced; only what the replacement's markers put back stays, and `landed` holds that.
		// Anchors never cut a marker (see `anchors`), so a value is either inside a match or clear of every one
		const shift = (at: number): number => spans.reduce((moved, m) => (m.end <= at ? moved + out.length - (m.end - m.start) : moved), 0);
		const kept: Placed[] = [];
		for (const span of this.ownSpans(path, text)) {
			if (spans.some((m) => span.start < m.end && m.start < span.end)) continue;
			const moved = shift(span.start);
			kept.push({ start: span.start + moved, end: span.end + moved, marker: this.markerFor(text.slice(span.start, span.end)), where: whereOf(text, span), guarded: true });
		}
		this.refuseShown(path, updated, [...landed, ...kept], refuse);
		return updated;
	}

	/**
	 * Puts back the value of each marker in the model's text, when the file holds it now.
	 * @returns The text with values in place of markers, and where each value landed in it.
	 */
	private place(text: string, path: string, current: string | null, refuse: (why: string) => Error): { out: string; placed: Placed[] } {
		// step: each marker the file holds now, and the key it sits under there, for a refusal to name
		const held = new Map<string, string>();
		const guarded = new Set<string>();
		if (current !== null) {
			for (const span of this.spans(path, current)) {
				const marker = this.markerFor(current.slice(span.start, span.end));
				if (!held.has(marker)) held.set(marker, whereOf(current, span));
			}
			for (const span of this.ownSpans(path, current)) guarded.add(this.markerFor(current.slice(span.start, span.end)));
		}
		const placed: Placed[] = [];
		let out = '';
		let from = 0;
		for (const m of text.matchAll(MARKERS)) {
			const marker = m[0];
			const value = this.values.get(marker);
			if (value === undefined) throw refuse(`${marker} is not a marker from this run. Read the file again and keep its markers as they are.`);
			const where = held.get(marker);
			if (where === undefined) throw refuse(`${marker} stands for a key from another file. A marker can only go back into a file that already holds its value. Write no key here: tell the user to add it as a connection in Agent Connections, which a node uses by naming it in its config.`);
			out += text.slice(from, m.index);
			placed.push({ start: out.length, end: out.length + value.length, marker, where, guarded: guarded.has(marker) });
			out += value;
			from = m.index + marker.length;
		}
		return { out: out + text.slice(from), placed };
	}

	/**
	 * Refuses a write that leaves a hidden value where a read of the new text would show it, naming the
	 * marker and the key it came from, never the value. Hidden means hidden by the new text itself (see
	 * `ownSpans`): this run's memory of a value ends with the run, and the next run's read starts from the
	 * text alone, so `password:` renamed to `user:` over `Tr0ub4dor&3` is refused though this run would
	 * still hide the value.
	 *
	 * @param text - The file's new text, values in place.
	 * @param placed - Where each value put back, or left in place by an edit, sits in `text`.
	 */
	private refuseShown(path: string, text: string, placed: Placed[], refuse: (why: string) => Error): void {
		const checked = placed.filter((p) => p.guarded);
		if (checked.length === 0) return;
		const hidden = this.ownSpans(path, text);
		for (const p of checked) {
			if (hidden.some((span) => span.start <= p.start && p.end <= span.end)) continue;
			throw refuse(`${p.marker} (${p.where}) would land on ${lineOf(text, p.start)} of ${path} where a read would not hide it, so its key would show. Keep the marker under a secret-named field, as the file holds it now. To keep the key somewhere else, tell the user to add it as a connection in Agent Connections, which a node uses by naming it in its config.`);
		}
	}

	/** The marker of a value, made the first time the value is hidden. */
	private markerFor(value: string): string {
		let marker = this.markers.get(value);
		if (marker === undefined) {
			do {
				marker = `«secret:${randomId()}»`;
			} while (this.values.has(marker));
			this.markers.set(value, marker);
			this.values.set(marker, value);
		}
		return marker;
	}

	/**
	 * Where a file's text holds a secret value: its secret fields, what `findSecrets` finds, and values
	 * this run already hid. Found values are learned first, so a second copy of a key-like value with no
	 * field name or shape to give it away is hidden on the first read too.
	 * @returns The spans, in order, none overlapping.
	 */
	private spans(path: string, text: string): Found[] {
		const fields = JSON_FILE.test(path) ? jsonFields(text) : YAML_FILE.test(path) ? lineFields(text, YAML_FIELD, yamlScalar) : KEY_VALUE_FILE.test(path) ? keyValueFields(path, text) : [];
		const shapes = findSecrets(text).map(({ start, end }) => ({ start, end, where: '' }));
		const found = mergeSpans([...fields, ...shapes]);
		for (const span of found) this.markerFor(text.slice(span.start, span.end));
		return mergeSpans([...found, ...this.known(text)]);
	}

	/**
	 * Where a read in a new run would hide a secret value in a file's text: its secret fields, what
	 * `findSecrets` finds, and other copies of those values (see `spans`), but nothing this run remembers
	 * from another file. A write keeps a value hidden only when the new text hides it here.
	 * @returns The spans, in order, none overlapping.
	 */
	private ownSpans(path: string, text: string): Found[] {
		return new SecretMarkers().spans(path, text);
	}

	/** Spans of every value this run already hid that looks like a key (see KNOWN_MIN_CHARS), in order. */
	private known(text: string): Found[] {
		const found: Found[] = [];
		for (const value of this.markers.keys()) {
			if (value.length < KNOWN_MIN_CHARS || (value.length < KNOWN_MIN_WORD_CHARS && !NOT_A_LETTER.test(value))) continue;
			for (let at = text.indexOf(value); at >= 0; at = text.indexOf(value, at + value.length)) found.push({ start: at, end: at + value.length, where: '' });
		}
		return mergeSpans(found);
	}
}
