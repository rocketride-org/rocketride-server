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
// SERVER STRIP — the server's own trimming of a declared path
// =============================================================================
//
// PURE: no Node imports, so the app scan (`app-pack/scan.ts`) and the pipeline
// store block (`pipe-store.ts`, also read in the browser) share the one rule.
// =============================================================================

/**
 * The characters python's `str.strip()` removes, which is the SERVER's own normalization: it strips
 * the declaration before it validates or looks anything up (`_safe_asset_rel`). Written out,
 * because JavaScript's `trim()` is NOT that set and differs in BOTH directions:
 *
 *   U+FEFF          is JS whitespace and is NOT python whitespace
 *   U+001C-U+001F   are python whitespace and are NOT JS whitespace
 *   U+0085          is python whitespace and is NOT JS whitespace
 *
 * So `trim()` removed a byte-order mark the server keeps: verify looked up a name the server never
 * reads, found the file and passed an asset that is skipped at publish. And it left a U+001C the
 * server strips, so the character rule of the app scan refused a declaration the server carries without
 * complaint. A regex over `\s` is no fix -- `\s` carries U+FEFF too -- so the set is spelled out,
 * as code points, and read by `serverStrip` below rather than by a pattern.
 */
const SERVER_STRIP_SET = new Set<number>([0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000]);

/**
 * That set removed from BOTH ENDS, each end read ONCE -- `str.strip()`'s own job.
 *
 * It was a regex, `/^[set]+|[set]+$/g`, and the trailing alternative is quadratic: with no anchor
 * at the start, the engine tries it at every position, and each interior whitespace character is
 * the start of another run that is scanned to the end before it fails. Measured by the review at
 * 2 s for 32,768 interior spaces, against 0.14 ms for a trailing-only run -- and this is called on
 * every manifest string a workspace scan reads, not only on a verify. The set is unchanged, so
 * U+FEFF is still KEPT (python does not strip it) and U+001C-U+001F are still stripped.
 *
 * Every member is a single UTF-16 code unit in the BMP and none is a surrogate, so reading code
 * units rather than code points cannot split a character of the set or match half of another.
 *
 * @param text - The declaration as the manifest spells it.
 * @returns It without the leading and trailing run of that set.
 */
export function serverStrip(text: string): string {
	let start = 0;
	let end = text.length;
	while (start < end && SERVER_STRIP_SET.has(text.charCodeAt(start))) start += 1;
	while (end > start && SERVER_STRIP_SET.has(text.charCodeAt(end - 1))) end -= 1;
	return text.slice(start, end);
}
