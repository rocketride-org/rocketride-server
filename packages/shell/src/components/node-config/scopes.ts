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
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// =============================================================================
// SCOPES — what a connection allows for one setting: the one comparison (pure)
// =============================================================================
//
// A connection holds a map from a node setting's name to what it allows there:
//
//   { model: '*' }                         every choice, including ones added later
//   { model: ['claude-haiku-4-5'] }        these choices
//   { database: ['sales', 'logs-*'] }      these text values; one holding *, ?, [ or ] is a pattern
//   { size: { min: 1, max: 8 } }           a range of numbers
//
// A setting absent from the map allows nothing. {@link allows} answers as the
// server's `ai.common.scopes.allows` answers, case for case: the node form
// offers with it, the node's connection check refuses with it, and the
// connection list counts with it.
//
// A pattern is matched over the name's characters by a table of the
// pattern's parts against the name's positions: its time is the product of
// the two lengths (each at most 256), whatever the pattern holds.
// =============================================================================

// =============================================================================
// Constants
// =============================================================================

/** What a `choice` setting's entry holds to allow every choice, including ones added later. */
export const ALL = '*';

/** The characters reserved for patterns: an entry holding one is always a pattern. */
const PATTERN_CHARS = new Set(['*', '?', '[', ']']);

/** What a class may list: the characters a bucket's, a container's or a collection's name holds. */
const CLASS_MEMBERS = new Set('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._$');

/** The kinds a range in a class stays within. */
const RANGE_KINDS = ['abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '0123456789'];

// =============================================================================
// Types
// =============================================================================

/** How a setting's value is read: whether it is one URL path segment. */
export interface IScopeReading {
	/**
	 * The setting's value is one URL path segment (its service declares the
	 * scope `"segment": true`): a pattern admits no value holding `/`. False
	 * (a model id): `*` matches across `/`. Absent: true, as the server's
	 * own default.
	 */
	segment?: boolean;
}

/** One part of a pattern: a literal character, `*`, `?`, or a class. */
type Token = { kind: 'lit'; char: string } | { kind: 'any' } | { kind: 'one' } | { kind: 'class'; negated: boolean; members: ReadonlySet<string> };

// =============================================================================
// Text values
// =============================================================================

/**
 * Whether a character is a control character (below space, or DEL).
 *
 * @param char - One character.
 * @returns True when it is one.
 */
function isControl(char: string): boolean {
	const code = char.charCodeAt(0);
	return code < 0x20 || code === 0x7f;
}

/**
 * Whether a text value is one a connection may list and a node may give: not
 * empty, not `.` or `..`, and holding no `\`, `%` or control character; on a
 * path segment, no `/`, `#` or `;` either (a client that formats its path
 * unquoted would send only what comes before one; a `?` writes a pattern, so no
 * value a node gives holds one either).
 *
 * @param value - The value.
 * @param reading - How the setting's value is read.
 * @returns True when it keeps the rule.
 */
export function textValueOk(value: unknown, reading: IScopeReading = {}): boolean {
	if (typeof value !== 'string' || value.length === 0 || value === '.' || value === '..') return false;
	const segment = reading.segment !== false;
	return ![...value].some((char) => char === '\\' || char === '%' || (segment && SEGMENT_ENDS.has(char)) || isControl(char));
}

/** The characters a path segment's value never holds: the separator, and what ends a path for an unquoted client. */
const SEGMENT_ENDS = new Set(['/', '#', ';']);

// =============================================================================
// Patterns
// =============================================================================

/**
 * Whether a text holds `*`, `?`, `[` or `]`: a pattern in a connection's
 * list, refused as a node's value.
 *
 * @param text - A connection's entry, or a node's value.
 * @returns True when it holds a pattern character.
 */
export function isScopePattern(text: string): boolean {
	return [...text].some((char) => PATTERN_CHARS.has(char));
}

/**
 * A pattern read into its parts, or why it is not one.
 *
 * @param pattern - The pattern.
 * @returns The tokens, or the reason as a phrase.
 */
function tokensOf(pattern: string): Token[] | string {
	const tokens: Token[] = [];
	const chars = [...pattern];
	let at = 0;
	while (at < chars.length) {
		const char = chars[at];
		if (char === '*') {
			if (tokens.length === 0 || tokens[tokens.length - 1].kind !== 'any') tokens.push({ kind: 'any' });
			at += 1;
		} else if (char === '?') {
			tokens.push({ kind: 'one' });
			at += 1;
		} else if (char === ']') {
			return 'a "]" closes no class';
		} else if (char === '[') {
			const end = chars.indexOf(']', at + 1);
			if (end < 0) return 'a "[" opens a class it never closes';
			let body = chars.slice(at + 1, end);
			const negated = body[0] === '!';
			if (negated) body = body.slice(1);
			if (body.length === 0) return 'a class lists nothing';
			if (body.includes('[')) return 'a class holds a "["';
			if (!body.every((member) => CLASS_MEMBERS.has(member))) return 'a class lists a character no name holds (letters, digits, "-", ".", "_" or "$")';
			const members = new Set<string>();
			let index = 0;
			while (index < body.length) {
				if (index + 2 < body.length && body[index + 1] === '-') {
					const low = body[index];
					const high = body[index + 2];
					const kind = RANGE_KINDS.find((candidate) => candidate.includes(low));
					if (!kind || !kind.includes(high)) return 'a range runs between two letters of one case or two digits only';
					if (kind.indexOf(low) > kind.indexOf(high)) return 'a range runs backwards';
					for (const member of kind.slice(kind.indexOf(low), kind.indexOf(high) + 1)) members.add(member);
					index += 3;
				} else {
					members.add(body[index]);
					index += 1;
				}
			}
			tokens.push({ kind: 'class', negated, members });
			at = end + 1;
		} else {
			tokens.push({ kind: 'lit', char });
			at += 1;
		}
	}
	return tokens;
}

/**
 * Why a connection's entry written as a pattern is not one, as a phrase; null when it is.
 *
 * @param pattern - The entry.
 * @returns The reason (`a "[" opens a class it never closes`), or null.
 */
export function scopePatternProblem(pattern: string): string | null {
	const tokens = tokensOf(pattern);
	return typeof tokens === 'string' ? tokens : null;
}

/**
 * Whether one character of a name is taken by one single-character part.
 *
 * @param token - The part (a literal, `?` or a class).
 * @param char - The character.
 * @param segment - The name is one path segment: `?` and a negated class never take `/`.
 * @returns True when taken.
 */
function takes(token: Token, char: string, segment: boolean): boolean {
	if (token.kind === 'lit') return token.char === char;
	if (token.kind === 'one') return !(segment && char === '/');
	if (token.kind === 'class') return token.negated ? !token.members.has(char) && !(segment && char === '/') : token.members.has(char);
	return false;
}

/**
 * Whether a name (a bucket, a collection, a model id) is one a pattern names:
 * a whole match. `*` is any run of characters (on a path segment, none of them
 * `/`), `?` one character, `[abc]` / `[a-z]` one of those listed and `[!x]`
 * one not listed. A pattern that is not one matches nothing.
 *
 * @param pattern - The pattern (`logs-*`).
 * @param name - The name, as a node asks for it.
 * @param reading - How the setting's value is read.
 * @returns True when the pattern names it.
 */
export function patternMatches(pattern: string, name: string, reading: IScopeReading = {}): boolean {
	const tokens = tokensOf(pattern);
	if (typeof tokens === 'string') return false;
	const segment = reading.segment !== false;
	const chars = [...name];
	// A pattern of one star names every name of at least one character
	if (tokens.length === 1 && tokens[0].kind === 'any') return chars.length > 0 && !(segment && chars.includes('/'));
	// reach[j]: the first j characters are matched by the parts read so far
	let reach = chars.map(() => false);
	reach = [true, ...reach];
	for (const token of tokens) {
		const next = new Array<boolean>(chars.length + 1).fill(false);
		if (token.kind === 'any') {
			for (let j = 0; j <= chars.length; j++) {
				next[j] = reach[j] || (j > 0 && next[j - 1] && !(segment && chars[j - 1] === '/'));
			}
		} else {
			for (let j = 1; j <= chars.length; j++) next[j] = reach[j - 1] && takes(token, chars[j - 1], segment);
		}
		reach = next;
	}
	return reach[chars.length];
}

// =============================================================================
// The comparison
// =============================================================================

/**
 * Whether a value is a number: a finite number, never a boolean.
 *
 * @param value - The value.
 * @returns True when it is one.
 */
function isNumber(value: unknown): value is number {
	return typeof value === 'number' && Number.isFinite(value);
}

/**
 * The `[min, max]` of a range entry, or null when the entry is no range.
 *
 * @param allowed - The entry.
 * @returns The bounds.
 */
export function rangeOf(allowed: unknown): [number, number] | null {
	if (allowed === null || typeof allowed !== 'object' || Array.isArray(allowed)) return null;
	const keys = Object.keys(allowed);
	if (keys.length !== 2 || !keys.includes('min') || !keys.includes('max')) return null;
	const { min, max } = allowed as { min: unknown; max: unknown };
	if (!isNumber(min) || !isNumber(max) || min > max) return null;
	return [min, max];
}

/**
 * A single value as the text a list holds it by: text as it is, a boolean as
 * `true` / `false`, a number as written.
 *
 * @param value - The value.
 * @returns The text; null for anything else.
 */
function textOf(value: unknown): string | null {
	if (typeof value === 'string') return value;
	if (typeof value === 'boolean') return value ? 'true' : 'false';
	if (isNumber(value)) return String(value);
	return null;
}

/**
 * {@link allows} for one value, never a list of them.
 *
 * @param allowed - The entry.
 * @param value - One value.
 * @param reading - How the setting's value is read.
 * @returns True when admitted.
 */
function allowsOne(allowed: unknown, value: unknown, reading: IScopeReading): boolean {
	// Every choice, including ones added later
	if (allowed === ALL) return value !== undefined && value !== null && value !== '';
	// A range admits a number within it
	const bounds = rangeOf(allowed);
	if (bounds) return isNumber(value) && bounds[0] <= value && value <= bounds[1];
	if (!Array.isArray(allowed)) return false;
	const text = textOf(value);
	if (!text) return false;
	// An entry that is no pattern admits exactly its own text: a choice's value may hold "/"
	if (allowed.some((entry) => typeof entry === 'string' && entry === text && !isScopePattern(entry))) return true;
	// A pattern admits only a text value its setting's rule keeps, holding no pattern character itself
	if (!textValueOk(text, reading) || isScopePattern(text)) return false;
	return allowed.some((entry) => typeof entry === 'string' && isScopePattern(entry) && patternMatches(entry, text, reading));
}

/**
 * Whether what a connection allows for one setting admits a value: the one
 * comparison, as the server and the node make it.
 *
 * - `'*'` admits every value but an empty one;
 * - a list admits a value equal to one of its entries that is no pattern,
 *   and a text value its setting's rule keeps ({@link textValueOk}) and
 *   holding no pattern character, when a pattern entry matches it;
 * - a range `{ min, max }` admits a number within it;
 * - anything else, an absent entry included, admits nothing.
 *
 * A value that is a list (an array setting) is admitted when it holds at
 * least one value and every one is.
 *
 * @param allowed - The map's entry for the setting, or undefined when it has none.
 * @param value - The value a node gives the setting.
 * @param reading - How the setting's value is read.
 * @returns True when admitted.
 */
export function allows(allowed: unknown, value: unknown, reading: IScopeReading = {}): boolean {
	if (value === undefined || value === null || allowed === undefined || allowed === null) return false;
	if (Array.isArray(value)) return value.length > 0 && value.every((member) => allowsOne(allowed, member, reading));
	return allowsOne(allowed, value, reading);
}

/**
 * The one value an entry allows, when it allows exactly one exact value: a
 * one-entry list whose entry is no pattern, or a range whose ends are equal.
 *
 * @param allowed - The map's entry for a setting, or undefined.
 * @returns The value, or null.
 */
export function only(allowed: unknown): string | number | null {
	if (Array.isArray(allowed) && allowed.length === 1) {
		const entry = allowed[0];
		return typeof entry === 'string' && entry.length > 0 && !isScopePattern(entry) ? entry : null;
	}
	const bounds = rangeOf(allowed);
	return bounds && bounds[0] === bounds[1] ? bounds[0] : null;
}

/**
 * Whether an entry allows any value at all: every choice, a list holding an
 * entry, or a range. As the server's start reads it for a setting a node
 * stores no value for.
 *
 * @param allowed - The map's entry for a setting, or undefined.
 * @returns False for an absent entry, an empty list, or anything else.
 */
export function allowsSome(allowed: unknown): boolean {
	if (allowed === ALL) return true;
	if (Array.isArray(allowed)) return allowed.some((entry) => typeof entry === 'string' && entry.length > 0);
	return rangeOf(allowed) !== null;
}

/**
 * The exact values a list entry holds, when it holds no pattern: what a text
 * setting's dropdown offers. Null for `'*'`, a range, an absent entry, or a
 * list holding a pattern (the setting then stays a text box).
 *
 * @param allowed - The map's entry for a setting.
 * @returns The values, or null.
 */
export function exactValues(allowed: unknown): string[] | null {
	if (!Array.isArray(allowed)) return null;
	const values = allowed.filter((entry): entry is string => typeof entry === 'string');
	return values.some(isScopePattern) ? null : values;
}
