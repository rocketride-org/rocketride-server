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
// SQL SPLIT — unit tests for the multi-statement scanner
// =============================================================================
//
// The contract under test: a `;` separates statements ONLY in code. Every
// dialect difference the scanner claims (MySQL `#` comments, PostgreSQL nested
// block comments and dollar-quoted bodies, ClickHouse having neither) is
// asserted here rather than assumed, because the node executes exactly one
// statement per call and a wrong split sends the wrong SQL to a database.
// =============================================================================

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import type { SqlDialect } from '../src/connect';
import { hasTopLevelKeyword, keywordSites, splitStatements, splitStatementsIn, statementAtOffset, stripSqlComments } from '../src/sql/split';

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Split and return just the statement texts.
 *
 * @param sql - The buffer.
 * @param dialect - The engine dialect (default 'unknown').
 * @returns The statement texts in order.
 */
function texts(sql: string, dialect: SqlDialect = 'unknown'): string[] {
	return splitStatements(sql, dialect).map((s) => s.sql);
}

// =============================================================================
// TABLE-DRIVEN SPLIT CASES
// =============================================================================

/** One splitter case: buffer in, statement texts out. */
interface ISplitCase {
	/** What the case pins down. */
	name: string;
	/** The buffer to split. */
	sql: string;
	/** Dialect to scan with. */
	dialect: SqlDialect;
	/** Expected statement texts. */
	expect: string[];
}

const CASES: ISplitCase[] = [
	{
		name: 'three statements across lines',
		sql: 'SELECT 1;\nUPDATE t SET a = 1;\nDELETE FROM t',
		dialect: 'unknown',
		expect: ['SELECT 1', 'UPDATE t SET a = 1', 'DELETE FROM t'],
	},
	{
		name: 'semicolon inside a single-quoted literal',
		sql: "SELECT 'a;b'; SELECT 2",
		dialect: 'unknown',
		expect: ["SELECT 'a;b'", 'SELECT 2'],
	},
	{
		name: 'doubled single quote escapes the delimiter',
		sql: "SELECT 'it''s; fine'; SELECT 2",
		dialect: 'unknown',
		expect: ["SELECT 'it''s; fine'", 'SELECT 2'],
	},
	{
		name: 'semicolon inside a double-quoted identifier',
		sql: 'SELECT "od;d" FROM t; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT "od;d" FROM t', 'SELECT 2'],
	},
	{
		name: 'semicolon inside a backtick identifier',
		sql: 'SELECT `we;ird` FROM t; SELECT 2',
		dialect: 'mysql',
		expect: ['SELECT `we;ird` FROM t', 'SELECT 2'],
	},
	{
		name: 'semicolon inside a line comment',
		sql: 'SELECT 1 -- ; not a split\n; SELECT 2',
		dialect: 'unknown',
		expect: ['SELECT 1 -- ; not a split', 'SELECT 2'],
	},
	{
		name: 'semicolon inside a block comment',
		sql: 'SELECT 1 /* ; not a split */; SELECT 2',
		dialect: 'unknown',
		expect: ['SELECT 1 /* ; not a split */', 'SELECT 2'],
	},
	{
		name: 'mysql # line comment hides a semicolon',
		sql: 'SELECT 1 # ; not a split\n; SELECT 2',
		dialect: 'mysql',
		expect: ['SELECT 1 # ; not a split', 'SELECT 2'],
	},
	{
		// MySQL requires whitespace after `--`; without it the dashes are
		// arithmetic and the semicolon still separates two statements.
		name: 'mysql needs whitespace after -- before it is a comment',
		sql: 'SELECT 1--2; SELECT 3',
		dialect: 'mysql',
		expect: ['SELECT 1--2', 'SELECT 3'],
	},
	{
		name: 'mysql honours -- when whitespace follows',
		sql: 'SELECT 1-- ; not a split\n; SELECT 2',
		dialect: 'mysql',
		expect: ['SELECT 1-- ; not a split', 'SELECT 2'],
	},
	{
		name: 'mysql -- at the very end of the buffer stays a comment',
		sql: 'SELECT 1--',
		dialect: 'mysql',
		expect: ['SELECT 1--'],
	},
	{
		// The same text on Postgres IS a comment, which is the whole point of
		// making the precondition dialect-specific.
		name: 'postgres takes a bare -- and hides the semicolon',
		sql: 'SELECT 1--2; SELECT 3',
		dialect: 'postgres',
		expect: ['SELECT 1--2; SELECT 3'],
	},
	{
		name: 'clickhouse has NO # comment — the semicolon splits',
		sql: 'SELECT 1 # ; x\n; SELECT 2',
		dialect: 'clickhouse',
		expect: ['SELECT 1 #', 'x', 'SELECT 2'],
	},
	{
		name: 'postgres nested block comment',
		sql: 'SELECT 1 /* outer /* inner ; */ still ; comment */; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT 1 /* outer /* inner ; */ still ; comment */', 'SELECT 2'],
	},
	{
		name: 'mysql does NOT nest block comments — the inner close ends it',
		sql: 'SELECT 1 /* outer /* inner */ ; SELECT 2',
		dialect: 'mysql',
		expect: ['SELECT 1 /* outer /* inner */', 'SELECT 2'],
	},
	{
		name: 'postgres dollar-quoted body keeps its semicolons',
		sql: "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ LANGUAGE plpgsql; SELECT 2",
		dialect: 'postgres',
		expect: ['CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ LANGUAGE plpgsql', 'SELECT 2'],
	},
	{
		name: 'postgres tagged dollar quote',
		sql: 'SELECT $body$ a; b $body$; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT $body$ a; b $body$', 'SELECT 2'],
	},
	{
		// `$` is a legal identifier character in PostgreSQL, so `foo$tag$` is
		// one identifier — reading it as a dollar quote would swallow the `;`.
		name: 'postgres dollar quote must not continue an identifier',
		sql: 'SELECT foo$tag$; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT foo$tag$', 'SELECT 2'],
	},
	{
		name: 'postgres positional parameter is not a dollar quote',
		sql: 'SELECT * FROM t WHERE a = $1; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT * FROM t WHERE a = $1', 'SELECT 2'],
	},
	{
		name: 'dollar quoting is postgres-only — mysql splits inside it',
		sql: 'SELECT $$ a; b $$; SELECT 2',
		dialect: 'mysql',
		expect: ['SELECT $$ a', 'b $$', 'SELECT 2'],
	},
	{
		// PostgreSQL: a dollar-quote tag "follows the same rules as an
		// unquoted identifier", and an identifier may begin with "letters
		// with diacritical marks and non-Latin letters".
		name: 'postgres dollar-quote tag with a diacritic',
		sql: 'DO $caf\u00e9$ BEGIN PERFORM 1; END $caf\u00e9$; SELECT 2',
		dialect: 'postgres',
		expect: ['DO $caf\u00e9$ BEGIN PERFORM 1; END $caf\u00e9$', 'SELECT 2'],
	},
	{
		// Outside the BMP: scanned as a surrogate pair, which the tag class
		// accepts without the `u` flag.
		name: 'postgres dollar-quote tag outside the BMP',
		sql: 'DO $\u{1d6fc}$ SELECT 1; SELECT 2 $\u{1d6fc}$; SELECT 3',
		dialect: 'postgres',
		expect: ['DO $\u{1d6fc}$ SELECT 1; SELECT 2 $\u{1d6fc}$', 'SELECT 3'],
	},
	{
		// An identifier cannot start with a digit, so this is the positional
		// parameter `$1` followed by ordinary text — nothing is quoted.
		name: 'postgres digit-first tag is not a dollar quote',
		sql: 'SELECT $1abc$ a; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT $1abc$ a', 'SELECT 2'],
	},
	{
		// The identifier `café` continues across the `$`, exactly as `foo$tag$`
		// does above; reading it as a quote would swallow the separator.
		name: 'postgres dollar quote must not continue a non-ASCII identifier',
		sql: 'SELECT caf\u00e9$tag$; SELECT 2',
		dialect: 'postgres',
		expect: ['SELECT caf\u00e9$tag$', 'SELECT 2'],
	},
	{
		name: 'mysql backslash escapes a quote inside a literal',
		sql: "SELECT 'a\\'; b'; SELECT 2",
		dialect: 'mysql',
		expect: ["SELECT 'a\\'; b'", 'SELECT 2'],
	},
	{
		name: 'clickhouse backslash escapes a quote inside a literal',
		sql: "SELECT 'a\\'; b'; SELECT 2",
		dialect: 'clickhouse',
		expect: ["SELECT 'a\\'; b'", 'SELECT 2'],
	},
	{
		name: 'postgres plain literal does NOT take a backslash escape',
		sql: "SELECT 'a\\', ';'; SELECT 2",
		dialect: 'postgres',
		expect: ["SELECT 'a\\', ';'", 'SELECT 2'],
	},
	{
		name: 'postgres E-string DOES take a backslash escape',
		sql: "SELECT E'a\\'; b'; SELECT 2",
		dialect: 'postgres',
		expect: ["SELECT E'a\\'; b'", 'SELECT 2'],
	},
	{
		name: 'unterminated string literal consumes the tail',
		sql: "SELECT 'oops; SELECT 2",
		dialect: 'unknown',
		expect: ["SELECT 'oops; SELECT 2"],
	},
	{
		name: 'unterminated block comment consumes the tail',
		sql: 'SELECT 1 /* oops; SELECT 2',
		dialect: 'unknown',
		expect: ['SELECT 1 /* oops; SELECT 2'],
	},
	{
		name: 'trailing comment after the last terminator is dropped',
		sql: 'SELECT 1; -- done',
		dialect: 'unknown',
		expect: ['SELECT 1'],
	},
	{
		name: 'leading comment attaches to the statement that follows',
		sql: '-- why\nSELECT 1;',
		dialect: 'unknown',
		expect: ['-- why\nSELECT 1'],
	},
];

describe('splitStatements', () => {
	for (const testCase of CASES) {
		it(`${testCase.dialect}: ${testCase.name}`, () => {
			assert.deepEqual(texts(testCase.sql, testCase.dialect), testCase.expect);
		});
	}

	it('reports contiguous zero-based indices', () => {
		const statements = splitStatements('SELECT 1;;SELECT 2;SELECT 3', 'unknown');
		assert.deepEqual(statements.map((s) => s.index), [0, 1, 2]);
	});

	it('offsets slice the original buffer back out', () => {
		const buffer = "  SELECT 'a;b' ;\n   UPDATE t SET x = 1  ";
		for (const statement of splitStatements(buffer, 'unknown')) {
			assert.equal(buffer.slice(statement.start, statement.end), statement.sql);
		}
	});

	it('reports one-based line ranges', () => {
		const buffer = 'SELECT 1;\n\nSELECT\n  2\n;\nSELECT 3';
		const statements = splitStatements(buffer, 'unknown');
		assert.deepEqual(statements.map((s) => [s.startLine, s.endLine]), [[1, 1], [3, 4], [6, 6]]);
	});
});

// =============================================================================
// STATEMENT AT OFFSET
// =============================================================================

describe('statementAtOffset', () => {
	const buffer = 'SELECT 1;\nUPDATE t SET a = 1;\nDELETE FROM t';

	it('returns null for a buffer with no statements', () => {
		assert.equal(statementAtOffset('   \n-- nothing', 3, 'unknown'), null);
	});

	it('finds the statement the cursor sits inside', () => {
		assert.equal(statementAtOffset(buffer, 12, 'unknown')?.sql, 'UPDATE t SET a = 1');
	});

	it('treats the caret at a statement start as inside it', () => {
		assert.equal(statementAtOffset(buffer, 10, 'unknown')?.sql, 'UPDATE t SET a = 1');
	});

	it('falls back to the preceding statement in the gap after a terminator', () => {
		assert.equal(statementAtOffset(buffer, 9, 'unknown')?.sql, 'SELECT 1');
	});

	it('falls back to the first statement before any statement text', () => {
		assert.equal(statementAtOffset('\n\nSELECT 1', 0, 'unknown')?.sql, 'SELECT 1');
	});
});

// =============================================================================
// COMMENT STRIPPING
// =============================================================================

describe('stripSqlComments', () => {
	it('blanks a line comment but keeps the code', () => {
		assert.equal(stripSqlComments('SELECT 1 -- note\nFROM t', 'unknown'), 'SELECT 1  \nFROM t');
	});

	it('keeps comment-looking text inside a literal', () => {
		assert.equal(stripSqlComments("SELECT '-- not a comment'", 'unknown'), "SELECT '-- not a comment'");
	});
});

// =============================================================================
// TOP-LEVEL KEYWORD SEARCH
// =============================================================================

describe('hasTopLevelKeyword', () => {
	it('finds a top-level WHERE', () => {
		assert.equal(hasTopLevelKeyword('DELETE FROM t WHERE id = 1', 'where', 'unknown'), true);
	});

	it('ignores a WHERE inside a string literal', () => {
		assert.equal(hasTopLevelKeyword("UPDATE t SET note = 'where is it'", 'where', 'unknown'), false);
	});

	it('ignores a WHERE that only occurs inside parentheses', () => {
		assert.equal(hasTopLevelKeyword('DELETE FROM t USING (SELECT id FROM u WHERE x) s', 'where', 'unknown'), false);
	});

	it('does not match a WHERE inside a longer word', () => {
		assert.equal(hasTopLevelKeyword('UPDATE t SET wherewithal = 1', 'where', 'unknown'), false);
	});

	it('does not match a word that continues with a non-ASCII letter', () => {
		// The identifier class decides where a word ends, and it reaches past
		// ASCII; `\b` does not, and would end the word at the `\u00e9`.
		assert.equal(hasTopLevelKeyword('DELETE FROM t where\u00e9', 'where', 'unknown'), false);
		assert.equal(hasTopLevelKeyword('DELETE FROM t \u00e9where', 'where', 'unknown'), false);
		assert.equal(hasTopLevelKeyword('DELETE FROM t caf\u00e9where_x', 'where', 'unknown'), false);
	});
});

// =============================================================================
// KEYWORD SITES
// =============================================================================
//
// Where each keyword sits, which is all the pattern check needs to tell an
// outer verb from a locking clause: the FIRST leader at depth 0 is the verb a
// WITH chain carries, and a mutation only belongs to a CTE body when it OPENS
// that body.
// =============================================================================

describe('keywordSites', () => {
	it('reports depth 0 for a leading keyword', () => {
		const sites = keywordSites('DELETE FROM t WHERE id = 1', ['delete'], 'unknown');
		assert.deepEqual(sites, [{ keyword: 'delete', index: 0, depth: 0, group: -1 }]);
	});

	it('counts depth through nesting', () => {
		const sites = keywordSites('SELECT (SELECT (SELECT 1 WHERE x))', ['where'], 'unknown');
		assert.deepEqual(sites.map((site) => site.depth), [2]);
	});

	it('orders sites by position, not by the order of the keywords', () => {
		const sites = keywordSites(
			'WITH u AS (UPDATE a SET x = 1), d AS (DELETE FROM b) SELECT 1',
			['delete', 'update', 'select'],
			'unknown',
		);
		assert.deepEqual(sites.map((site) => site.keyword), ['update', 'delete', 'select']);
	});

	it('gives sibling groups different identities at the same depth', () => {
		// Depth alone would call these one body; they are two CTEs.
		const sql = 'WITH u AS (UPDATE a SET x = 1), d AS (DELETE FROM b) SELECT 1';
		const sites = keywordSites(sql, ['update', 'delete'], 'unknown');
		assert.deepEqual(sites.map((site) => site.group), [sql.indexOf('(UPDATE') , sql.indexOf('(DELETE')]);
		assert.deepEqual(sites.map((site) => site.depth), [1, 1]);
	});

	it('groups a keyword by its innermost enclosing parenthesis', () => {
		const sql = 'WITH a AS (WITH b AS (SELECT 1) DELETE FROM t) SELECT 1';
		const sites = keywordSites(sql, ['select', 'delete'], 'unknown');
		assert.deepEqual(
			sites.map((site) => [site.keyword, site.depth, site.group]),
			[['select', 2, sql.indexOf('(SELECT')], ['delete', 1, sql.indexOf('(WITH')], ['select', 0, -1]],
		);
	});

	it('reopens a group identity after a sibling group closes', () => {
		const sql = 'SELECT (1) FROM t WHERE x IN (SELECT 1)';
		const sites = keywordSites(sql, ['where'], 'unknown');
		assert.deepEqual(sites.map((site) => [site.depth, site.group]), [[0, -1]]);
	});

	it('reports every occurrence of the same keyword', () => {
		const sites = keywordSites('DELETE FROM t WHERE id IN (SELECT id FROM u WHERE x)', ['where'], 'unknown');
		assert.deepEqual(sites.map((site) => site.depth), [0, 1]);
	});
});

// =============================================================================
// SPLITTING A SELECTION
// =============================================================================

describe('splitStatementsIn', () => {
	const buffer = 'SELECT 1;\nUPDATE t SET a = 1;\nDELETE FROM t';

	it('splits a selection that holds two statements', () => {
		// Selects "UPDATE t SET a = 1;\nDELETE FROM t".
		const out = splitStatementsIn(buffer, 10, buffer.length, 'unknown');
		assert.deepEqual(out.map((s) => s.sql), ['UPDATE t SET a = 1', 'DELETE FROM t']);
	});

	it('reports offsets in the whole buffer, not the slice', () => {
		const out = splitStatementsIn(buffer, 10, buffer.length, 'unknown');
		for (const statement of out) {
			assert.equal(buffer.slice(statement.start, statement.end), statement.sql);
		}
	});

	it('reports line numbers of the whole buffer', () => {
		const out = splitStatementsIn(buffer, 10, buffer.length, 'unknown');
		assert.deepEqual(out.map((s) => [s.startLine, s.endLine]), [[2, 2], [3, 3]]);
	});
});
