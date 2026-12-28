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
//
// The document's own CSS is written too (style sheets and style attributes),
// and a url() in it would tell a remote server who opened the file and when.
// CSS has too many spellings to filter, so the rendered document is never laid
// out in the page: it is built in an element outside it, then handed over as a
// page of its own for a sandboxed frame, whose policy loads nothing remote.
// =============================================================================

import { parseAsync, renderDocument } from 'docx-preview';
import type { Options } from 'docx-preview';
import { isSafeLink } from './safeLink';

const RENDER_OPTIONS: Partial<Options> = {
	inWrapper: true,
	ignoreWidth: false,
	ignoreHeight: true,
	renderAltChunks: false,
	// Pictures and fonts travel inside the page: the frame can reach no blob of the app's
	useBase64URL: true,
};

/** What the frame's page may load: its own style sheets, and the pictures and fonts it carries. */
const POLICY = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:";

/** The frame's sandbox: no script, no access to the app; a link opens a tab of its own. */
export const DOCX_SANDBOX = 'allow-popups allow-popups-to-escape-sandbox';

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
 * Renders a stored .docx as a page for a frame's `srcdoc`, under {@link DOCX_SANDBOX}.
 *
 * @param data - The file's bytes.
 * @returns The page's HTML.
 */
export async function renderDocx(data: ArrayBuffer): Promise<string> {
	const doc = await parseAsync(data, RENDER_OPTIONS);
	disarmDocx(doc.parts);

	// Step 1: rendered into an element the page never holds, so its CSS is never applied here
	const container = document.createElement('div');
	await renderDocument(doc, container, undefined, RENDER_OPTIONS);

	for (const link of container.querySelectorAll('a')) {
		// Step 2: a link with no target is written as href="", which would load the app: it is plain text.
		// One inside the document stays in the frame; any other opens a tab that knows nothing of the app
		const href = link.getAttribute('href');
		if (!href) link.removeAttribute('href');
		else if (href.startsWith('#')) link.target = '_self';
		else {
			link.target = '_blank';
			link.rel = 'noopener noreferrer';
		}
	}
	// Step 3: a style sheet's text cannot close its element when the page is read back (in CSS `\/` is `/`)
	for (const sheet of container.querySelectorAll('style')) sheet.textContent = (sheet.textContent ?? '').replace(/<\//g, '<\\/');

	// Comments go: docx-preview puts font names in them, and "-->" in a name would end one early
	const comments = document.createNodeIterator(container, 128 /* NodeFilter.SHOW_COMMENT */);
	for (let node = comments.nextNode(); node; node = comments.nextNode()) node.parentNode?.removeChild(node);

	// Step 4: the policy comes first; the base keeps "#mark" in this page, not the app's. A drawing (VML) is
	// shown whole: docx-preview sizes its <svg> a frame later, by measuring it in the page, which it is never in
	return (
		`<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${POLICY}">` +
		'<meta http-equiv="x-dns-prefetch-control" content="off"><base href="about:srcdoc"><style>body{margin:0;background:#fff}svg{overflow:visible}</style></head>' +
		`<body>${container.innerHTML}</body></html>`
	);
}
