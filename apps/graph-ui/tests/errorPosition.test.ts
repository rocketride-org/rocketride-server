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
// ERROR POSITION — where a server error puts the caret
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { failureMark, failurePosition, locateFailure, markRange } from '../src/graph/errorPosition';

// read_query refuses a query whose brackets or strings do not close before an
// engine sees it, so the fixtures use a balanced query: `MATCH (n) RETRUN n`.

/** Neo4j's form (str() of the driver's error), hand-written. */
const NEO4J = '{code: Neo.ClientError.Statement.SyntaxError} {message: Invalid input \'RETRUN\': expected "RETURN" (line 1, column 11 (offset: 10))\n"MATCH (n) RETRUN n"\n           ^}';

/** FalkorDB 4.x's form, hand-written; its `errCtx:` echoes the query. */
const FALKOR = "errMsg: Invalid input 'R': expected RETURN line: 1, column: 11, offset: 10 errCtx: MATCH (n) RETRUN n errCtxOffset: 10";

/** What the AGE translator's vendored grammar reports: a zero-based column. */
const AGE = 'Cypher syntax error: line 1:10 no viable alternative at input \'MATCH (n) RETRUN\'';

describe('failurePosition', () => {
	it('reads each engine\'s form as a one-based line and column', () => {
		assert.deepEqual(failurePosition(NEO4J, 'neo4j'), { line: 1, column: 11 });
		assert.deepEqual(failurePosition(FALKOR, 'falkordb'), { line: 1, column: 11 });
		assert.deepEqual(failurePosition(AGE, 'age'), { line: 1, column: 11 });
	});

	it('does not read another engine\'s form', () => {
		assert.equal(failurePosition(NEO4J, 'age'), null);
		assert.equal(failurePosition(FALKOR, 'neo4j'), null);
		assert.equal(failurePosition(AGE, 'falkordb'), null);
	});

	it('ignores a position-looking phrase in FalkorDB\'s echo of the query', () => {
		assert.equal(failurePosition("errMsg: Invalid input errCtx: RETURN 'line: 1, column: 5, offset: 4'", 'falkordb'), null);
	});

	it('gives null for a text without a position, and for zero or absurd numbers', () => {
		assert.equal(failurePosition('read_query runs reads only; the query contains write or admin clauses: CREATE', 'neo4j'), null);
		assert.equal(failurePosition('', 'falkordb'), null);
		assert.equal(failurePosition('x (line 0, column 3 (offset: 1))', 'neo4j'), null);
		assert.equal(failurePosition('x (line 1, column 0 (offset: 1))', 'neo4j'), null);
		assert.equal(failurePosition('x (line 99999999999, column 3 (offset: 1))', 'neo4j'), null);
	});
});

describe('locateFailure', () => {
	it('marks the whole word at the position, with the caret at its start', () => {
		const query = 'MATCH (n) RETRUN n';
		for (const [text, dialect] of [[NEO4J, 'neo4j'], [FALKOR, 'falkordb'], [AGE, 'age']] as const) {
			const at = locateFailure(query, text, dialect);
			assert.ok(at, dialect);
			assert.equal(query.slice(at.start, at.end), 'RETRUN');
			assert.deepEqual([at.line, at.column], [1, 11]);
		}
	});

	it('reads an AGE column in code points, so an emoji before it does not shift the mark', () => {
		// The grammar reports 1:22 for this query: the emoji is one column.
		const query = "MATCH (n {name: '\u{1F600}'}) RETRUN n";
		const at = locateFailure(query, 'Cypher syntax error: line 1:22 no viable alternative at input', 'age');
		assert.ok(at);
		assert.equal(query.slice(at.start, at.end), 'RETRUN');
	});

	it('keeps a position on a line break on its own line', () => {
		// The grammar reports 1:18 for this query: the line break after `$`.
		const at = locateFailure('MATCH (n) RETURN $\nx', 'Cypher syntax error: line 1:18 no viable alternative at input', 'age');
		assert.deepEqual(at, { line: 1, column: 19, start: 18, end: 19, caret: 18 });
	});

	it('counts from the first non-blank character, as the node strips the query', () => {
		const query = '\n\n  MATCH (n) RETRUN n  \n';
		const at = locateFailure(query, NEO4J, 'neo4j');
		assert.ok(at);
		assert.equal(query.slice(at.start, at.end), 'RETRUN');
		assert.deepEqual([at.line, at.column], [3, 13]);
	});

	it('maps a later line of a multi-line query, CRLF included', () => {
		const query = 'MATCH (n)\r\nWHERE n.x = = 1\r\nRETURN n';
		const at = locateFailure(query, 'Invalid input \'=\' (line 2, column 13 (offset: 23))', 'neo4j');
		assert.ok(at);
		assert.equal(query.slice(at.start, at.end), '=');
		assert.deepEqual([at.line, at.column], [2, 13]);
	});

	it('puts a position at or past the end of the query at its end, marking the last word', () => {
		const query = 'MATCH (n';
		for (const text of ['x (line 1, column 40 (offset: 39))', 'x (line 9, column 1 (offset: 39))']) {
			const at = locateFailure(query, text, 'neo4j');
			assert.ok(at);
			assert.deepEqual([at.start, at.end, at.caret, at.line, at.column], [7, 8, 8, 1, 9]);
		}
		// The grammar reports 1:16 for an unfinished query: the end of the input.
		const sent = 'MATCH (n) RETURN';
		const at = locateFailure(sent, "Cypher syntax error: line 1:16 mismatched input '<EOF>'", 'age');
		assert.ok(at);
		assert.deepEqual([sent.slice(at.start, at.end), at.caret, at.column], ['RETURN', 16, 17]);
		const mark = failureMark(at, sent, sent, '');
		assert.ok(mark);
		assert.deepEqual(markRange(mark, sent.length), [10, 16, 16]);
	});

	it('gives null when the text names no position or the query is blank', () => {
		assert.equal(locateFailure('MATCH (n', 'Connection refused', 'neo4j'), null);
		assert.equal(locateFailure('   ', NEO4J, 'neo4j'), null);
	});
});

describe('the editor mark', () => {
	it('marks the located word and puts the caret at its start, only in the text that was sent', () => {
		const query = 'MATCH (n) RETRUN n';
		const mark = failureMark(locateFailure(query, NEO4J, 'neo4j'), query, query, NEO4J);
		assert.ok(mark);
		const [start, end] = markRange(mark, query.length);
		assert.equal(query.slice(start, end), 'RETRUN');
		assert.equal(failureMark(locateFailure(query, NEO4J, 'neo4j'), query, `${query} `, NEO4J), null);
		assert.equal(failureMark(null, query, query, 'Connection refused'), null);
	});

	it('covers at least one character and stays inside the text', () => {
		assert.deepEqual(markRange({ start: 3, end: 3, caret: 3, message: '' }, 10), [3, 4, 3]);
		assert.deepEqual(markRange({ start: 12, end: 14, caret: 12, message: '' }, 10), [10, 10, 10]);
	});
});
