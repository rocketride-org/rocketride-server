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
// A stored workbook is anybody's: a pipeline's output lands in storage, and a
// workbook read from an HTML or rich source carries cell markup that SheetJS
// passes through (`cell.h`). DOMPurify's default config keeps <img src>,
// <picture>/<source srcset>, <video poster> and the like, so opening such a
// file loaded a remote URL with no click: a way to tell a third party who
// opened it, or to carry what a prompt-injected pipeline saw out in the URL
// (R267). The table is the whole content, so only table markup and inline text
// formatting survive, and a link only to http(s) or mailto.
// =============================================================================

import DOMPurify from 'dompurify';
import type { Config } from 'dompurify';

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
	ALLOWED_URI_REGEXP: /^(?:https?|mailto):/i,
	// DOMPurify holds every attribute that is not URI-safe to ALLOWED_URI_REGEXP,
	// so a span count ("2") would be dropped; these carry numbers, never a URL
	ADD_URI_SAFE_ATTR: ['colspan', 'rowspan', 'span'],
};

/**
 * A sheet's HTML (`XLSX.utils.sheet_to_html`) with nothing left that fetches.
 *
 * @param rawHtml - SheetJS's HTML for one sheet.
 * @param purifier - The DOMPurify instance; the page's own by default.
 * @returns The sanitized HTML.
 */
export function sanitizeSheetHtml(rawHtml: string, purifier: ISheetPurifier = DOMPurify): string {
	return String(purifier.sanitize(rawHtml, SHEET_PURIFY_CONFIG));
}
