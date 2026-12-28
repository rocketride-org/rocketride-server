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

// The spreadsheet viewer's sanitizer, run by DOMPurify over a real DOM (jsdom):
// what a stored workbook's table may keep, and that nothing in it can fetch.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import createDOMPurify from 'dompurify';
import { JSDOM } from 'jsdom';
import * as XLSX from 'xlsx';

import { sanitizeSheetHtml, sheetTableHtml } from '../src/viewers/sheetHtml';
import type { ISheetPurifier } from '../src/viewers/sheetHtml';

// =============================================================================
// FIXTURES
// =============================================================================

/** DOMPurify bound to its own DOM, as the page's is bound to the page's. */
const purifier = createDOMPurify(new JSDOM('').window as unknown as Window & typeof globalThis) as unknown as ISheetPurifier;

/** Any element attribute that makes the browser fetch a URL when the markup is mounted. */
const FETCHING_ATTR = /<[a-z][^>]*\s(?:src|srcset|poster|background|data)=/i;

/** Every element that loads a URL by itself. */
const FETCHING_TAG = /<(?:img|picture|source|video|audio|svg|image|iframe|object|embed|link|style|track)\b/i;

/** One table with a cell holding `cell`. */
const table = (cell: string): string => `<table id="rr-sheet"><tr><td id="rr-sheet-A1" data-t="s">${cell}</td></tr></table>`;

const sanitize = (html: string): string => sanitizeSheetHtml(html, purifier);

// =============================================================================
// NOTHING FETCHES
// =============================================================================

test('an image in a cell renders no <img>, and its cell stays', () => {
	const html = sanitize(table('total <img src="http://example.test/pixel.png" onerror="alert(1)">'));
	assert.doesNotMatch(html, FETCHING_TAG);
	assert.doesNotMatch(html, /example\.test|onerror/);
	assert.match(html, /<td[^>]*>total\s*<\/td>/);
});

test('a <picture> with a <source srcset>, and a <video poster>, render nothing that fetches', () => {
	const html = sanitize(
		table(
			'<picture><source srcset="http://example.test/a.webp"><img src="http://example.test/a.png"></picture>' +
				'<video poster="http://example.test/p.png" src="http://example.test/v.mp4"><source src="http://example.test/v.webm"></video>' +
				'<audio src="http://example.test/a.mp3"></audio><svg><image href="http://example.test/s.png"/></svg>'
		)
	);
	assert.doesNotMatch(html, FETCHING_TAG);
	assert.doesNotMatch(html, /example\.test/);
});

test('no style survives, so no CSS url() can fetch', () => {
	const html = sanitize(table('<span style="background:url(http://example.test/bg.png)">x</span>') + '<style>td{background:url(http://example.test/s.png)}</style>');
	assert.doesNotMatch(html, /style|url\(/i);
	assert.match(html, /<span>x<\/span>/);
});

test('a link keeps only an http(s) or mailto target', () => {
	const html = sanitize(
		table(
			'<a href="https://example.test/ok">ok</a> <a href="mailto:a@example.test">mail</a> ' +
				'<a href="javascript:alert(1)">js</a> <a href="data:text/html,x">data</a> <a href="vbscript:x">vb</a>'
		)
	);
	assert.match(html, /<a href="https:\/\/example\.test\/ok">ok<\/a>/);
	assert.match(html, /<a href="mailto:a@example\.test">mail<\/a>/);
	assert.doesNotMatch(html, /href="(?:javascript|data|vbscript):/i);
	for (const text of ['>js<', '>data<', '>vb<']) assert.ok(html.includes(text), `missing ${text}`);
	assert.doesNotMatch(html, FETCHING_ATTR);
});

// =============================================================================
// THE TABLE STAYS
// =============================================================================

test("the table's structure, spans, ids and SheetJS's data attributes stay", () => {
	const html = sanitize('<table id="rr-sheet"><thead><tr><th colspan="2">h</th></tr></thead><tbody><tr><td rowspan="2" data-t="n" data-v="3" id="rr-sheet-A2"><b>3</b></td><td>x<br>y</td></tr></tbody></table>');
	assert.match(html, /<table id="rr-sheet">/);
	assert.match(html, /<th colspan="2">h<\/th>/);
	assert.match(html, /<td rowspan="2" data-t="n" data-v="3" id="rr-sheet-A2"><b>3<\/b><\/td>/);
	assert.match(html, /x<br>y/);
});

// =============================================================================
// THROUGH SHEETJS
// =============================================================================

test("a rich cell's markup, which SheetJS passes through, is stripped of what fetches", () => {
	// A workbook read from an HTML or rich source keeps its cell markup in `h`
	const sheet = XLSX.utils.aoa_to_sheet([['plain', 'rich']]);
	sheet.B1.h = 'rich <img src="http://example.test/pixel.png">';
	const raw = XLSX.utils.sheet_to_html(sheet, { id: 'rr-sheet', sanitizeLinks: true } as XLSX.Sheet2HTMLOpts);
	// The fixture is real: SheetJS's own output carries the image
	assert.match(raw, /<img\b/);

	const html = sanitize(raw);
	assert.doesNotMatch(html, FETCHING_TAG);
	assert.doesNotMatch(html, /example\.test/);
	assert.match(html, /<table id="rr-sheet">/);
	assert.match(html, />plain</);
	assert.match(html, />rich\s*</);
});

/** The table as the page shows it: each row's cells as their text. */
const shown = (html: string): string[][] => [...new JSDOM(html).window.document.querySelectorAll('tr')].map((row) => [...row.querySelectorAll('td')].map((td) => td.textContent ?? ''));

const FAKE_ROW = '"><img src="http://example.test/i"><a href="http://example.test/a" title="Session expired">Sign in again</a></td></tr><tr><td>FAKE ROW</td></tr><tr><td title="';

test('cell text is never markup: every cell shows its own text, and no row or link is added', () => {
	const rows = [
		['name', 'note'],
		['Alice', 'He said "x > y" twice'],
		['Bob', FAKE_ROW],
		["it's <b>not</b> bold", 'a & b &amp; c'],
		['x">y', '<script>alert(1)</script>'],
	];
	const csv = rows.map((row) => row.map((cell) => `"${cell.replace(/"/g, '""')}"`).join(',')).join('\n');
	const fromCsv = XLSX.read(csv, { type: 'string' });
	const written = XLSX.utils.book_new();
	XLSX.utils.book_append_sheet(written, XLSX.utils.aoa_to_sheet(rows), 'S');
	const fromXlsx = XLSX.read(XLSX.write(written, { type: 'array', bookType: 'xlsx' }), { type: 'array' });

	for (const book of [fromCsv, fromXlsx]) {
		const html = sanitize(sheetTableHtml(book.Sheets[book.SheetNames[0]!]!));
		assert.deepEqual(shown(html), rows);
		assert.doesNotMatch(html, /<a\b/);
		assert.doesNotMatch(html, FETCHING_TAG);
	}
});

test("a rich cell's markup, a number format and a link target add none either", () => {
	const sheet = XLSX.utils.aoa_to_sheet([['rich', 'z', 'link', 'script', 'ok']]);
	sheet.A1.h = '<a href="http://example.test/a">rich</a>';
	sheet.B1.z = FAKE_ROW;
	sheet.C1.l = { Target: `http://example.test/${FAKE_ROW}` };
	sheet.D1.l = { Target: 'java\tscript:alert(1)' };
	sheet.E1.l = { Target: 'https://example.test/?a=1&b=2' };
	const html = sanitize(sheetTableHtml(sheet));
	assert.deepEqual(shown(html), [['rich', 'z', 'link', 'script', 'ok']]);
	const links = [...new JSDOM(html).window.document.querySelectorAll('a')];
	assert.deepEqual(links.map((a) => a.textContent), ['link', 'ok']);
	assert.equal(links[1]!.getAttribute('href'), 'https://example.test/?a=1&b=2');
});

test('numbers, dates, booleans, line breaks and merged cells show as SheetJS formats them', () => {
	const sheet = XLSX.utils.aoa_to_sheet([[1234.5, true, 'a\nb'], [0.25, null, 'end']]);
	sheet.A1.z = '#,##0.00';
	sheet.A2.z = '0%';
	sheet['!merges'] = [{ s: { r: 0, c: 0 }, e: { r: 0, c: 1 } }];
	const html = sanitize(sheetTableHtml(sheet));
	assert.deepEqual(shown(html), [['1,234.50', 'ab'], ['25%', '', 'end']]);
	assert.match(html, /<td[^>]*colspan="2"/);
	assert.match(html, /a<br>b/);
	assert.equal(sheet.A1.v, 1234.5);
});
