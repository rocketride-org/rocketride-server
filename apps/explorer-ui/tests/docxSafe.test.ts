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

// The Word viewer over a real .docx and docx-preview itself, in jsdom: nothing a
// stored document holds becomes a script link, injected markup or a live frame,
// and what it holds is laid out only in a frame whose policy loads nothing remote.

import assert from 'node:assert/strict';
import { before, test } from 'node:test';
import { JSDOM } from 'jsdom';

import { isSafeLink } from '../src/viewers/safeLink';

// =============================================================================
// FIXTURES
// =============================================================================

const W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"';
const REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships';

/** Targets that must never become a link, however the scheme is spelled. */
const UNSAFE = ['javascript:alert(1)', 'JaVaScRiPt:alert(1)', ' javascript:alert(1)', 'java&#9;script:alert(1)', 'java&#10;script:alert(1)', '&#9;javascript:alert(1)', 'vbscript:x', 'data:text/html,x', 'file:///etc/hosts', 'blob:http://x/1', '/settings', 'page.html'];
const SAFE = ['https://example.test/ok', 'HTTP://example.test/ok', 'mailto:a@example.test'];

/** A <w:sym> code that closes the character reference and adds an element. */
const HOSTILE_SYMBOL = '41;&lt;img src=x onerror=alert(1)&gt;';

const text = (value: string): string => `<w:r><w:t>${value}</w:t></w:r>`;
const link = (id: string): string => `<w:hyperlink r:id="${id}">${text(id)}</w:hyperlink>`;
const symbol = (code: string): string => `<w:r><w:sym w:font="Symbol" w:char="${code}"/></w:r>`;
const p = (...runs: string[]): string => `<w:p>${runs.join('')}</w:p>`;

/** A zip entry's checksum (node:zlib has crc32 only from 20.15). */
function crc32(data: Uint8Array): number {
	let crc = ~0;
	for (const byte of data) {
		crc ^= byte;
		for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
	}
	return ~crc >>> 0;
}

/** A stored (uncompressed) zip of text files. */
function zip(files: Record<string, string>): ArrayBuffer {
	const local: Buffer[] = [];
	const central: Buffer[] = [];
	let offset = 0;
	for (const [name, content] of Object.entries(files)) {
		const data = Buffer.from(content);
		const nameBytes = Buffer.from(name);
		const fields = Buffer.alloc(26);
		fields.writeUInt16LE(20, 0);
		fields.writeUInt32LE(crc32(data), 10);
		fields.writeUInt32LE(data.length, 14);
		fields.writeUInt32LE(data.length, 18);
		fields.writeUInt16LE(nameBytes.length, 22);
		const tail = Buffer.alloc(14);
		tail.writeUInt32LE(offset, 10);
		const entry = Buffer.concat([Buffer.from('PK\x03\x04', 'latin1'), fields, nameBytes, data]);
		central.push(Buffer.concat([Buffer.from('PK\x01\x02\x14\x00', 'latin1'), fields, tail, nameBytes]));
		local.push(entry);
		offset += entry.length;
	}
	const directory = Buffer.concat(central);
	const end = Buffer.alloc(18);
	end.writeUInt16LE(local.length, 4);
	end.writeUInt16LE(local.length, 6);
	end.writeUInt32LE(directory.length, 8);
	end.writeUInt32LE(offset, 12);
	return new Uint8Array(Buffer.concat([...local, directory, Buffer.from('PK\x05\x06', 'latin1'), end])).buffer;
}

const rels = (entries: string[]): string => `<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">${entries.join('')}</Relationships>`;
const part = (id: string, type: string, target: string): string => `<Relationship Id="${id}" Type="${REL}/${type}" Target="${target}"/>`;

/** A document whose body, table, header, footer and notes hold links and symbols, and which embeds an HTML part. */
function hostileDocx(): ArrayBuffer {
	const targets = [...UNSAFE.map((target, i) => [`bad${i}`, target]), ...SAFE.map((target, i) => [`ok${i}`, target])];
	const ids = targets.map(([id]) => id!);
	const everything = p(...ids.map(link), symbol('41'), symbol(HOSTILE_SYMBOL));
	return zip({
		'[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
		'_rels/.rels': rels([part('d', 'officeDocument', 'word/document.xml')]),
		'word/document.xml':
			`<w:document ${W}><w:body>${everything}<w:tbl><w:tr><w:tc>${everything}</w:tc></w:tr></w:tbl>` +
			`${p(`<w:hyperlink w:anchor="mark">${text('inside')}</w:hyperlink>`)}` +
			`${p('<w:r><w:footnoteReference w:id="7"/></w:r>', '<w:r><w:endnoteReference w:id="8"/></w:r>')}<w:altChunk r:id="html"/>` +
			'<w:sectPr><w:headerReference w:type="default" r:id="head"/><w:footerReference w:type="default" r:id="foot"/></w:sectPr></w:body></w:document>',
		'word/_rels/document.xml.rels': rels([
			...targets.map(([id, target]) => `<Relationship Id="${id}" Type="${REL}/hyperlink" Target="${target}" TargetMode="External"/>`),
			part('head', 'header', 'header1.xml'),
			part('foot', 'footer', 'footer1.xml'),
			part('fn', 'footnotes', 'footnotes.xml'),
			part('en', 'endnotes', 'endnotes.xml'),
			part('html', 'aFChunk', 'chunk.html'),
		]),
		'word/header1.xml': `<w:hdr ${W}>${everything}</w:hdr>`,
		'word/footer1.xml': `<w:ftr ${W}>${everything}</w:ftr>`,
		'word/footnotes.xml': `<w:footnotes ${W}><w:footnote w:id="7">${everything}</w:footnote></w:footnotes>`,
		'word/endnotes.xml': `<w:endnotes ${W}><w:endnote w:id="8">${everything}</w:endnote></w:endnotes>`,
		'word/chunk.html': '<script>alert(1)</script>',
	});
}

const TRACKER = 'http://tracker.test/pixel';

/** A document whose styles name a remote address, and whose color and font name try to end the element they are written in. */
function trackingDocx(): ArrayBuffer {
	const color = `red;background:url(${TRACKER})}&lt;/style&gt;&lt;link rel=preconnect href=${TRACKER}&gt;`;
	return zip({
		'[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
		'_rels/.rels': rels([part('d', 'officeDocument', 'word/document.xml')]),
		'word/document.xml': `<w:document ${W}><w:body>${p(`<w:r><w:rPr><w:rFonts w:ascii="x;background:url(${TRACKER})"/></w:rPr><w:t>words</w:t></w:r>`)}</w:body></w:document>`,
		'word/_rels/document.xml.rels': rels([part('st', 'styles', 'styles.xml'), part('th', 'theme', 'theme1.xml'), part('ft', 'fontTable', 'fontTable.xml')]),
		'word/styles.xml': `<w:styles ${W}><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:rPr><w:rFonts w:ascii="x;background:url(${TRACKER})"/></w:rPr></w:style></w:styles>`,
		'word/theme1.xml': `<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:themeElements><a:clrScheme name="x"><a:dk1><a:srgbClr val="${color}"/></a:dk1></a:clrScheme><a:fontScheme name="x"><a:majorFont><a:latin typeface="${color}"/></a:majorFont><a:minorFont><a:latin typeface="x"/></a:minorFont></a:fontScheme></a:themeElements></a:theme>`,
		'word/fontTable.xml': `<w:fonts ${W}><w:font w:name="--&gt;&lt;img src=${TRACKER}&gt;"><w:embedRegular r:id="f" w:fontKey="{00000000-0000-0000-0000-000000000000}"/></w:font></w:fonts>`,
		'word/_rels/fontTable.xml.rels': rels([part('f', 'font', 'font1.odttf')]),
		'word/font1.odttf': 'x'.repeat(64),
	});
}

/** A rendered page as a browser reads it back. */
const parsed = (page: string): Document => new window.DOMParser().parseFromString(page, 'text/html');

// docx-preview reads the page's globals when it is called
before(() => {
	const { window } = new JSDOM('<!doctype html><body></body>', { url: 'http://app.test/' });
	for (const name of ['window', 'document', 'DOMParser', 'XMLSerializer', 'FileReader', 'Blob', 'Node', 'DocumentFragment'] as const) {
		Object.defineProperty(globalThis, name, { value: name === 'window' ? window : window[name], configurable: true });
	}
});

/** Every element of a container that could run or load something. */
const active = (container: HTMLElement): string[] => [...container.querySelectorAll('img, script, iframe, object, embed')].map((el) => el.tagName);
const hrefs = (container: HTMLElement): (string | null)[] => [...container.querySelectorAll('a')].map((a) => a.getAttribute('href'));

// =============================================================================
// TESTS
// =============================================================================

test('the fixture is real: docx-preview alone writes the script links, the injected image and the frame', async () => {
	const { renderAsync } = await import('docx-preview');
	const container = document.createElement('div');
	await renderAsync(hostileDocx(), container);
	assert.ok(hrefs(container).filter((href) => href === 'javascript:alert(1)').length >= 6, 'body, table, header, footer and both notes');
	assert.ok(active(container).includes('IMG'));
	assert.ok(active(container).includes('IFRAME'));
});

test('a rendered document holds no unsafe link, no injected element and no frame, in the body, header, footer or notes', async () => {
	const { renderDocx } = await import('../src/viewers/docxSafe');
	// Every href ever set while it renders, so a link that was unsafe only for a moment is caught too
	const seen: string[] = [];
	let container!: HTMLElement;
	const proto = window.HTMLAnchorElement.prototype;
	const own = Object.getOwnPropertyDescriptor(proto, 'href')!;
	Object.defineProperty(proto, 'href', {
		...own,
		set(value: string) {
			seen.push(value);
			own.set!.call(this, value);
		},
	});
	try {
		container = parsed(await renderDocx(hostileDocx())).body;
	} finally {
		Object.defineProperty(proto, 'href', own);
	}

	assert.deepEqual([...new Set(seen)].sort(), ['', '#mark', ...SAFE].sort());
	assert.deepEqual([...new Set(hrefs(container))].sort(), ['#mark', ...SAFE, null].sort());
	assert.deepEqual(active(container), []);
	// The words stay, and so do the ordinary symbol and the replaced one, in each of the six places
	const shown = container.textContent ?? '';
	assert.equal(shown.split('bad0').length - 1, 6);
	assert.equal(shown.split('A\uFFFD').length - 1, 6);
});

test('a remote address in the CSS a document writes stays under a policy that loads nothing remote, and no name in it ends its element', async () => {
	const { renderDocx, DOCX_SANDBOX } = await import('../src/viewers/docxSafe');
	const page = await renderDocx(trackingDocx());
	const { head, body } = parsed(page);

	// The fixture is real: the address reached a style sheet
	assert.ok([...body.querySelectorAll('style')].some((sheet) => sheet.textContent!.includes(TRACKER)), 'in a style sheet');
	// The policy stands before anything of the document, and grants no address
	assert.equal(head.children[1]!.getAttribute('http-equiv'), 'Content-Security-Policy');
	assert.equal(head.children[1]!.getAttribute('content'), "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:");
	// A drawing is shown whole: docx-preview never gets to size it here
	assert.match(head.querySelector('style')!.textContent!, /svg\{overflow:visible\}/);
	assert.equal(DOCX_SANDBOX.includes('allow-scripts') || DOCX_SANDBOX.includes('allow-same-origin'), false);
	// Neither the "</style>" of a color nor the "-->" of a font's name made an element when the page was read back
	assert.deepEqual([...body.querySelectorAll('link, meta, img')].map((el) => el.outerHTML), []);
});

test('isSafeLink: http(s) and mailto only, read as a browser reads the scheme', () => {
	for (const target of [...SAFE, ' https://example.test/']) assert.equal(isSafeLink(target), true, target);
	for (const target of ['javascript:x', 'java\tscript:x', '\u0001javascript:x', 'JAVASCRIPT:x', 'data:,x', '//example.test', '/x', '', undefined, null]) assert.equal(isSafeLink(target), false, String(target));
});
