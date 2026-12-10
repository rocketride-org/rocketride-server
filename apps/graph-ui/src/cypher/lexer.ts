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
// CYPHER — LEXER
// =============================================================================
//
// A small, total lexer: it never throws, and every offset of the input belongs
// to exactly one token. `--` is two `-` tokens (a relationship pattern, not a
// comment); the only comments are `//` to the end of the line and `/* */`.
// Strings take backslash escapes; a doubled backtick inside a quoted name is a
// literal backtick. A string, comment or quoted name that never closes runs to
// the end and is flagged, so the editor knows the caret is inside it.
//
// No regular-expression lookbehind (the app's Safari 13 floor). This is a
// courtesy for the editor, NOT a security boundary: the node's read check is.
// =============================================================================

/** The kinds of token the lexer emits. */
export type TokenKind = 'space' | 'lineComment' | 'blockComment' | 'string' | 'backtick' | 'word' | 'number' | 'param' | 'semicolon' | 'punct';

/** One token and the offsets it occupies. */
export interface IToken {
	kind: TokenKind;
	/** The exact source text. */
	text: string;
	start: number;
	/** One past the last character. */
	end: number;
	/** True for a string, block comment or quoted name that never closed. */
	unterminated?: boolean;
}

const WORD_START = /^[\p{ID_Start}_]$/u;
const WORD_CONTINUE = /^[\p{ID_Continue}$\p{Join_Control}]$/u;
const SPACE = /^\s$/;

const isDigit = (ch: string | undefined): boolean => ch !== undefined && ch >= '0' && ch <= '9';

/**
 * The code point at `i`, a surrogate pair kept whole.
 *
 * @param src - The source text.
 * @param i - Offset of the first UTF-16 unit.
 * @returns One or two UTF-16 units.
 */
function codePointAt(src: string, i: number): string {
	const first = src.charCodeAt(i);
	if (first >= 0xd800 && first <= 0xdbff && i + 1 < src.length) {
		const second = src.charCodeAt(i + 1);
		if (second >= 0xdc00 && second <= 0xdfff) return src.slice(i, i + 2);
	}
	return src[i];
}

/**
 * Scan a quoted string or a backtick name from its opening quote.
 *
 * @param src - The source text.
 * @param start - Offset of the opening quote.
 * @returns The end offset and whether it closed.
 */
function scanQuoted(src: string, start: number): { end: number; closed: boolean } {
	const quote = src[start];
	let i = start + 1;
	while (i < src.length) {
		const ch = src[i];
		if (quote !== '`' && ch === '\\') {
			i += 2;
			continue;
		}
		if (ch === quote) {
			if (quote === '`' && src[i + 1] === '`') {
				i += 2;
				continue;
			}
			return { end: i + 1, closed: true };
		}
		i += 1;
	}
	return { end: src.length, closed: false };
}

/**
 * Scan a word from its first character.
 *
 * @param src - The source text.
 * @param start - Offset of the first character.
 * @returns The end offset.
 */
function scanWord(src: string, start: number): number {
	let i = start + codePointAt(src, start).length;
	while (i < src.length) {
		const ch = codePointAt(src, i);
		if (!WORD_CONTINUE.test(ch)) break;
		i += ch.length;
	}
	return i;
}

/**
 * Scan a number: digits, a fraction only when a digit follows the `.` (so the
 * `..` of `[*1..3]` stays punctuation), and word characters such as `e5` or `x1F`.
 *
 * @param src - The source text.
 * @param start - Offset of the first digit.
 * @returns The end offset.
 */
function scanNumber(src: string, start: number): number {
	let i = start;
	while (i < src.length && (isDigit(src[i]) || /^[A-Za-z_]$/.test(src[i]) || (src[i] === '.' && isDigit(src[i + 1])))) i += 1;
	return i;
}

/**
 * Tokenise Cypher text. Total: the tokens cover the input exactly.
 *
 * @param src - The Cypher text.
 * @returns Every token, whitespace and comments included.
 */
export function tokenize(src: string): IToken[] {
	const tokens: IToken[] = [];
	let i = 0;
	const push = (kind: TokenKind, end: number, unterminated = false): void => {
		const token: IToken = { kind, text: src.slice(i, end), start: i, end };
		if (unterminated) token.unterminated = true;
		tokens.push(token);
		i = end;
	};

	while (i < src.length) {
		const ch = src[i];
		const next = src[i + 1];
		if (SPACE.test(ch)) {
			let j = i + 1;
			while (j < src.length && SPACE.test(src[j])) j += 1;
			push('space', j);
		} else if (ch === '/' && next === '/') {
			let j = i + 2;
			while (j < src.length && src[j] !== '\n' && src[j] !== '\r') j += 1;
			push('lineComment', j);
		} else if (ch === '/' && next === '*') {
			const close = src.indexOf('*/', i + 2);
			if (close === -1) push('blockComment', src.length, true);
			else push('blockComment', close + 2);
		} else if (ch === "'" || ch === '"' || ch === '`') {
			const { end, closed } = scanQuoted(src, i);
			push(ch === '`' ? 'backtick' : 'string', end, !closed);
		} else if (ch === ';') {
			push('semicolon', i + 1);
		} else if (ch === '$' && next === '`') {
			const { end, closed } = scanQuoted(src, i + 1);
			push('param', end, !closed);
		} else if (ch === '$' && next !== undefined && (isDigit(next) || WORD_START.test(codePointAt(src, i + 1)))) {
			push('param', isDigit(next) ? scanNumber(src, i + 1) : scanWord(src, i + 1));
		} else if (isDigit(ch)) {
			push('number', scanNumber(src, i));
		} else if (WORD_START.test(codePointAt(src, i))) {
			push('word', scanWord(src, i));
		} else if (ch === '.' && next === '.') {
			push('punct', i + 2);
		} else {
			// Anything else (an operator, a bracket, a lone surrogate) is one punctuation token.
			push('punct', i + codePointAt(src, i).length);
		}
	}
	return tokens;
}

/**
 * The tokens that carry meaning: everything but whitespace and comments.
 *
 * @param tokens - The output of {@link tokenize}.
 * @returns The code tokens, in order.
 */
export function codeTokens(tokens: readonly IToken[]): IToken[] {
	return tokens.filter((t) => t.kind !== 'space' && t.kind !== 'lineComment' && t.kind !== 'blockComment');
}
