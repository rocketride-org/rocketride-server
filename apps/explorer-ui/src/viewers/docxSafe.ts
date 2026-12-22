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
// DOCX SAFE — a Word document rendered with nothing in it that can run
// =============================================================================
//
// docx-preview writes into the page itself, and a stored document is anybody's.
// Three things of the document reach the page as code:
//   - a hyperlink's target becomes an href, whatever its scheme;
//   - a symbol's character code (<w:sym w:char>) is written with innerHTML;
//   - an embedded HTML part (altChunk) becomes a same-origin iframe's srcdoc.
// Each is taken out of the parsed document BEFORE it is rendered: the last two
// run with no click, and a link must never be live, not even for a moment.
// =============================================================================

import { parseAsync, renderDocument } from 'docx-preview';
import type { Options } from 'docx-preview';
import { isSafeLink } from './safeLink';

const RENDER_OPTIONS: Partial<Options> = {
	inWrapper: true,
	ignoreWidth: false,
	ignoreHeight: true,
	renderAltChunks: false,
};

/** A symbol's character code: hex digits only. */
const SYMBOL_CODE = /^[0-9a-f]{1,6}$/i;

/** The replacement character, shown for a symbol whose code is not one. */
const UNKNOWN_SYMBOL = 'FFFD';

/** The parts of docx-preview's parsed document read here (it types the whole as `any`). */
interface DocxElement {
	type?: string;
	char?: string;
	children?: DocxElement[];
}
interface DocxPart {
	/** The document part's content. */
	body?: DocxElement;
	/** A header's or footer's content. */
	rootElement?: DocxElement;
	/** The footnotes or endnotes. */
	notes?: DocxElement[];
	/** The comments. */
	comments?: DocxElement[];
	rels?: { target?: string; targetMode?: string }[];
}

/**
 * Takes out of a parsed document what docx-preview would write to the page as code.
 *
 * @param parts - The document's parts; changed in place.
 */
export function disarmDocx(parts: DocxPart[]): void {
	for (const part of parts) {
		// Step 1: an unsafe link has no target left to become an href (docx-preview reads only External ones)
		if (part.rels) part.rels = part.rels.filter((rel) => rel.targetMode !== 'External' || isSafeLink(rel.target));

		// Step 2: a symbol's code is a character code or the replacement character
		const pending: DocxElement[] = [part.body, part.rootElement, ...(part.notes ?? []), ...(part.comments ?? [])].filter((el): el is DocxElement => !!el);
		for (let el = pending.pop(); el; el = pending.pop()) {
			if (el.type === 'symbol' && !SYMBOL_CODE.test(el.char ?? '')) el.char = UNKNOWN_SYMBOL;
			for (const child of el.children ?? []) if (child) pending.push(child);
		}
	}
}

/**
 * Renders a stored .docx into a container.
 *
 * @param data - The file's bytes.
 * @param container - The element it is written to, replacing what it holds.
 */
export async function renderDocx(data: ArrayBuffer, container: HTMLElement): Promise<void> {
	const doc = await parseAsync(data, RENDER_OPTIONS);
	disarmDocx(doc.parts);
	await renderDocument(doc, container, undefined, RENDER_OPTIONS);
	// A link with no target is written as href="", which would reload the app: it is plain text
	for (const link of container.querySelectorAll('a[href=""]')) link.removeAttribute('href');
}
