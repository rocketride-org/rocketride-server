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
// SHEET HTML — a workbook's table, sanitized so nothing in it can fetch
// =============================================================================
//
// A stored workbook is anybody's: a pipeline's output lands in storage. SheetJS
// writes a cell's value, number format, link target and rich text (`cell.h`)
// into its HTML as they stand, so a quote or a tag in a cell became markup:
// `sheetTableHtml` gives it escaped text only. DOMPurify's default config keeps <img src>,
// <picture>/<source srcset>, <video poster> and the like, so opening such a
// file loaded a remote URL with no click: a way to tell a third party who
// opened it, or to carry what a prompt-injected pipeline saw out in the URL.
// The table is the whole content, so only table markup and inline text
// formatting survive, and a link only to http(s) or mailto.
// =============================================================================

import DOMPurify from 'dompurify';
import type { Config } from 'dompurify';
import * as XLSX from 'xlsx';
import { isSafeLink, SAFE_LINK_SCHEME } from './safeLink';

/** The one part of DOMPurify this module uses, so a test can hand in an instance bound to its own DOM. */
export interface ISheetPurifier {
	sanitize(dirty: string, config: Config): string | TrustedHTML | DocumentFragment | Node;
}

/**
 * What a sheet's HTML may keep: the table, inline text formatting and links.
 * No element that loads a URL (img, picture, source, video, audio, svg,
 * iframe, object, embed, link, style) and no `style` attribute (CSS url()).
 * `data-*` attributes stay (SheetJS writes the cell type and value there).
 */
export const SHEET_PURIFY_CONFIG: Config = {
	ALLOWED_TAGS: ['table', 'caption', 'colgroup', 'col', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'a', 'span', 'br', 'b', 'strong', 'i', 'em', 'u', 's', 'sub', 'sup'],
	ALLOWED_ATTR: ['id', 'colspan', 'rowspan', 'span', 'href', 'title'],
	ALLOWED_URI_REGEXP: SAFE_LINK_SCHEME,
	// DOMPurify holds every attribute that is not URI-safe to ALLOWED_URI_REGEXP,
	// so a span count ("2") would be dropped; these carry numbers, never a URL
	ADD_URI_SAFE_ATTR: ['colspan', 'rowspan', 'span'],
};

const HTML_ESCAPES: Record<string, string> = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

/** Text as HTML that shows exactly it, in an element or a quoted attribute. */
const escapeHtml = (text: string): string => text.replace(/[&<>"']/g, (char) => HTML_ESCAPES[char]!);

/**
 * A sheet as an HTML table whose cells hold their displayed text and nothing else.
 *
 * SheetJS lays the table out (merges, empty cells) from a copy in which every
 * string it would write is already escaped, so no cell can add markup. A rich
 * cell shows its text without its inline styling.
 *
 * @param sheet - The worksheet; not changed.
 * @returns The table's HTML.
 */
export function sheetTableHtml(sheet: XLSX.WorkSheet): string {
	const safe: XLSX.WorkSheet = {};
	for (const [ref, cell] of Object.entries(sheet) as [string, XLSX.CellObject][]) {
		if (ref.startsWith('!')) {
			safe[ref] = cell;
			continue;
		}
		const text = cell.v == null ? '' : String(XLSX.utils.format_cell(cell) ?? '');
		const target = cell.l?.Target;
		safe[ref] = {
			t: 's',
			v: '',
			w: '',
			h: escapeHtml(text).replace(/\n/g, '<br>'),
			...(isSafeLink(target) && { l: { Target: escapeHtml(target) } }),
		} satisfies XLSX.CellObject;
	}
	return XLSX.utils.sheet_to_html(safe, { id: 'rr-sheet' });
}

/**
 * A sheet's HTML (`sheetTableHtml`) with nothing left that fetches.
 *
 * @param rawHtml - SheetJS's HTML for one sheet.
 * @param purifier - The DOMPurify instance; the page's own by default.
 * @returns The sanitized HTML.
 */
export function sanitizeSheetHtml(rawHtml: string, purifier: ISheetPurifier = DOMPurify): string {
	return String(purifier.sanitize(rawHtml, SHEET_PURIFY_CONFIG));
}
