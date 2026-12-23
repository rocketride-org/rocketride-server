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
// GRAPH — WHERE A FAILED QUERY WENT WRONG (pure)
// =============================================================================
//
// Reads the line and column out of the error text read_query returns, so the
// editor can mark the place and put the caret there:
//
//   Neo4j     `... (line 1, column 10 (offset: 9))`, one-based.
//   AGE       `Cypher syntax error: line 1:9 ...` (the translator's parser),
//             only for a syntax error; the column is zero-based and counts
//             code points (Python ANTLR), so an emoji is one column.
//   FalkorDB  4.22: `errMsg: ... line: 1, column: 10, offset: 9 errCtx: ...`,
//             one-based.
//             6.x: `Unexpected clause following RETURN, errCtx: ..., pos 25`, or
//             `Invalid input at pos: 9 at char @`: a zero-based count of UTF-8
//             bytes into the text FalkorDB received (not into `errCtx:`, which
//             may be cut), at the refused character or at the end of the last
//             token read, so the fault is the next token. That text is the
//             query: the editor sends no params, which would put a
//             `CYPHER name=value ` header before it.
//             Its other sentences are not read: they stop after the fault
//             (`SKIP specified value ...`), count to the start of the string
//             (`Invalid unicode escape ...`), or name no position.
//
// A text without its engine's form names no position, and nothing is marked.
// =============================================================================

import type { CypherDialect } from '../connect/types';

/** A one-based line and column. */
export interface IPosition {
	line: number;
	column: number;
}

/** A failure placed in the query text; line and column are the caret's. */
export interface IFailureLocation extends IPosition {
	/** Offset of the first marked character. */
	start: number;
	/** Offset one past the last marked character. */
	end: number;
	/** Offset of the caret: the start of the mark, or the end of the query when the failure is there. */
	caret: number;
}

const NEO4J_POSITION = /\(line (\d+), column (\d+)(?: \(offset: \d+\))?\)/;
const AGE_POSITION = /\bline (\d+):(\d+)\b/;
const FALKORDB_POSITION = /\bline: (\d+), column: (\d+), offset: \d+/;

/** FalkorDB 6.x: the byte offset is the first or the second group. */
const FALKORDB_OFFSET = /^Invalid input at pos: (\d+) at char |^(?:Invalid input|Unexpected clause)[\s\S]*, pos (\d+)/;

/** What FalkorDB steps over between tokens (it refuses other blanks, such as U+00A0). */
const FALKORDB_GAP = /^(?:[ \t\r\n]|\/\/[^\n]*|\/\*[\s\S]*?\*\/)*/;

/** Past this a number is not a position, so a hostile text cannot make a huge offset. */
const MAX_COORDINATE = 1_000_000;

/** A character of a name or keyword, for marking the whole word at a position. */
const WORD_CHAR = /[\p{ID_Continue}$]/u;

/**
 * A one-based position from captured numbers, or null when they are not one.
 *
 * @param line - The captured line.
 * @param column - The column, already one-based.
 * @returns The position, or null.
 */
function position(line: string, column: number): IPosition | null {
	const l = Number(line);
	if (!Number.isInteger(l) || l < 1 || l > MAX_COORDINATE || !Number.isInteger(column) || column < 1 || column > MAX_COORDINATE) return null;
	return { line: l, column };
}

/**
 * The position an engine's error text names.
 *
 * @param text - The error text.
 * @param dialect - The engine that wrote it.
 * @returns One-based line and column, or null when the text names none.
 */
export function failurePosition(text: string, dialect: CypherDialect): IPosition | null {
	if (dialect === 'neo4j') {
		const match = NEO4J_POSITION.exec(text);
		return match ? position(match[1], Number(match[2])) : null;
	}
	if (dialect === 'falkordb') {
		// Only what comes before `errCtx:`, which echoes the user's own query.
		const match = FALKORDB_POSITION.exec(text.split(' errCtx:')[0]);
		return match ? position(match[1], Number(match[2])) : null;
	}
	const match = AGE_POSITION.exec(text);
	return match ? position(match[1], Number(match[2]) + 1) : null;
}

/**
 * Offsets at which each line of a text starts (Monaco's text ends lines with LF or CRLF).
 *
 * @param text - The text.
 * @returns Ascending line starts; the first is 0.
 */
function lineStartsOf(text: string): number[] {
	const starts = [0];
	for (let i = 0; i < text.length; i++) if (text[i] === '\n') starts.push(i + 1);
	return starts;
}

/**
 * The offset a column lands on, counting from a line start.
 *
 * @param text - The text.
 * @param from - Offset of the line start.
 * @param steps - Columns to move (the one-based column less one).
 * @param codePoints - Whether a column is a code point rather than a UTF-16 unit.
 * @returns The offset, which may be past the end of the text.
 */
function columnOffset(text: string, from: number, steps: number, codePoints: boolean): number {
	if (!codePoints) return from + steps;
	let at = from;
	for (let n = 0; n < steps && at < text.length; n++) at += (text.codePointAt(at) ?? 0) > 0xffff ? 2 : 1;
	return at;
}

/**
 * The offset of the token a FalkorDB 6.x error stopped before.
 *
 * @param query - The query FalkorDB ran.
 * @param text - The error text.
 * @returns The offset, or null when the text names none.
 */
function falkordbOffset(query: string, text: string): number | null {
	const match = FALKORDB_OFFSET.exec(text);
	if (!match) return null;
	const read = new TextEncoder().encode(query).slice(0, Number(match[1] ?? match[2]));
	const at = new TextDecoder().decode(read).length;
	return at + (FALKORDB_GAP.exec(query.slice(at))?.[0].length ?? 0);
}

/**
 * The word around an offset, or the one character there when it is not part of a word.
 *
 * @param text - The text.
 * @param at - An offset inside it.
 * @returns Start and end offsets.
 */
function wordAt(text: string, at: number): [number, number] {
	if (!WORD_CHAR.test(text[at])) return [at, at + 1];
	let start = at;
	let end = at + 1;
	while (start > 0 && WORD_CHAR.test(text[start - 1])) start--;
	while (end < text.length && WORD_CHAR.test(text[end])) end++;
	return [start, end];
}

/**
 * Place a failure in the query text that was sent: the characters to mark, and
 * where the caret goes, with its line and column. A failure at the end of the
 * query (an unfinished one) puts the caret there and marks the last word.
 *
 * @param query - The text sent to read_query.
 * @param text - The error text it returned.
 * @param dialect - The engine.
 * @returns The location, or null when the text names no position or the query is blank.
 */
export function locateFailure(query: string, text: string, dialect: CypherDialect): IFailureLocation | null {
	// The node strips the query before it runs it, so the engine counts from the first non-blank character.
	const from = query.length - query.trimStart().length;
	const own = query.trim();
	if (!own) return null;
	const at = failurePosition(text, dialect);
	let within = dialect === 'falkordb' ? falkordbOffset(own, text) : null;
	if (at) {
		const lines = lineStartsOf(own);
		// A line past the last, or a column past the end, is the end of the query.
		within = at.line > lines.length ? own.length : Math.min(own.length, columnOffset(own, lines[at.line - 1], at.column - 1, dialect === 'age'));
	}
	if (within === null) return null;
	const atEnd = within >= own.length;
	const [start, end] = wordAt(own, atEnd ? own.length - 1 : within);
	const caret = from + (atEnd ? own.length : start);
	// Only the text before the caret: a line break at the caret belongs to the line it ends.
	const before = lineStartsOf(query.slice(0, caret));
	return { line: before.length, column: caret - before[before.length - 1] + 1, start: from + start, end: from + end, caret };
}

/** A failure to mark in the editor: offsets into its text, and the sentence shown on hover. */
export interface IFailureMark {
	start: number;
	end: number;
	caret: number;
	message: string;
}

/**
 * The mark for a failed run. Its offsets point into the text that was sent, so
 * there is none once the editor text has changed.
 *
 * @param at - Where the failure is in the sent text, or null.
 * @param sent - The text sent to read_query.
 * @param current - The editor text when the answer came.
 * @param message - The error text, shown on hover.
 * @returns The mark, or null.
 */
export function failureMark(at: IFailureLocation | null, sent: string, current: string, message: string): IFailureMark | null {
	return at && current === sent ? { start: at.start, end: at.end, caret: at.caret, message } : null;
}

/**
 * The offsets a mark covers in a text, at least one character and none past
 * the end, and the caret's offset.
 *
 * @param mark - The mark.
 * @param length - Length of the editor text.
 * @returns Start, end and caret offsets.
 */
export function markRange(mark: IFailureMark, length: number): [number, number, number] {
	return [Math.min(mark.start, length), Math.min(Math.max(mark.end, mark.start + 1), length), Math.min(mark.caret, length)];
}
