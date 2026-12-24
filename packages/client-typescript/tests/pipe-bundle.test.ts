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

/**
 * The pipeline store block and the per-pipe packer (plan §9): one .pipe,
 * its declared readme and icon, and the files the README references.
 */

import { afterEach, beforeEach, describe, expect, it } from '@jest/globals';
import AdmZip from 'adm-zip';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { defaultStoreBlock, MAX_PIPE_BUNDLE_BYTES, MAX_PIPE_BUNDLE_FILES, packPipe, PIPE_ICON_SVG, pipeStoreFiles, scaffoldPipe, scanReadmeReferences, validateStoreBlock } from '../src/app-pack/index';
import { PLACEHOLDER_ICON_SVG } from '../src/app-scaffold/index';

let ws: string;

beforeEach(() => {
	ws = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-pipe-pack-'));
});

afterEach(() => {
	fs.rmSync(ws, { recursive: true, force: true });
});

/** Writes files under pipelines/<folder>/ and returns the folder. */
function folderOf(folder: string, files: Record<string, string | Buffer>): string {
	const abs = path.join(ws, 'pipelines', folder);
	fs.mkdirSync(abs, { recursive: true });
	for (const [rel, content] of Object.entries(files)) {
		const file = path.join(abs, rel);
		fs.mkdirSync(path.dirname(file), { recursive: true });
		fs.writeFileSync(file, content);
	}
	return abs;
}

/** A pipe JSON with the given store block (omitted when undefined). */
function pipeJson(store?: Record<string, unknown>): string {
	return JSON.stringify({ schema: 2, components: [], project_id: 'docBrain', name: 'Doc Brain', ...(store !== undefined ? { store } : {}) });
}

const STORE = { ...defaultStoreBlock(), tagline: 'Reads documents', icon: './icon.svg' };

/** The default block without its readme: what the packer adds when no README.md sits beside the pipe. */
function defaultBlockWithoutReadme(): Record<string, unknown> {
	const block: Record<string, unknown> = { ...defaultStoreBlock() };
	delete block.readme;
	return block;
}

describe('defaultStoreBlock', () => {
	it('names a README and no icon, a fresh object each call', () => {
		expect(defaultStoreBlock()).toEqual({ version: '1.0.0', tagline: '', categories: ['pipeline'], tags: [], readme: './README.md', links: {}, mode: 'free', billing: { plans: [] } });
		expect('icon' in defaultStoreBlock()).toBe(false);
		expect(defaultStoreBlock()).not.toBe(defaultStoreBlock());
		// The placeholder stays exported for a pipeline that wants one
		expect(PIPE_ICON_SVG).toBe(PLACEHOLDER_ICON_SVG);
	});
});

describe('validateStoreBlock', () => {
	it('accepts the default block and names an unknown key, a bad mode, a bad path', () => {
		expect(validateStoreBlock(defaultStoreBlock())).toEqual(defaultStoreBlock());
		expect(() => validateStoreBlock({ publisher: 'acme' })).toThrow(/unknown key "publisher"/);
		// The author's own version: major.minor.patch with an optional tag, nothing else
		for (const version of ['1.0.0', '0.3.12', '2.0.0-beta.1', '1.0.0-rc-1.0', '10.20.30-0a']) expect(validateStoreBlock({ version }).version).toBe(version);
		for (const version of ['1', '1.0', 'v1.0.0', '1.0.0.0', '', 7, null, '1.0.0\n', '01.0.0', '1.0.0-alpha..1', '1.0.0-01', '1.0.0-']) expect(() => validateStoreBlock({ version })).toThrow(/store\.version must be a version/);
		expect(() => validateStoreBlock({ mode: 'usage' })).toThrow(/store\.mode must be free, subscription, paywall/);
		expect(() => validateStoreBlock({ icon: '../x.svg' })).toThrow(/store\.icon must stay inside/);
		expect(() => validateStoreBlock({ readme: '/etc/README.md' })).toThrow(/store\.readme must be a path relative/);
		expect(() => validateStoreBlock({ tags: ['a', 1] })).toThrow(/store\.tags must be a list of strings/);
		expect(() => validateStoreBlock({ links: { docs: 1 } })).toThrow(/store\.links/);
		expect(() => validateStoreBlock({ billing: { plans: [{ amountCents: 'free' }] } })).toThrow(/amountCents/);
		expect(() => validateStoreBlock([])).toThrow(/must be a JSON object/);
	});

	it('normalises billing plans the way the app listing does', () => {
		const block = validateStoreBlock({ billing: { plans: [{ nickname: 'Pro', amountCents: '900', metadata: { seats: 3 }, extra: true }] } });
		expect(block.billing?.plans).toEqual([{ nickname: 'Pro', amountCents: 900, currency: 'usd', interval: 'month', metadata: { seats: 3 }, extra: true }]);
	});

	it("applies the server door's declared-path, mode and billing-shape rules", () => {
		// What the server refuses as written, the client refuses first
		expect(() => validateStoreBlock({ icon: 'a/../icon.svg' })).toThrow(/store\.icon must stay inside/);
		expect(validateStoreBlock({ readme: ' docs/README.md ' }).readme).toBe('docs/README.md');
		expect(() => validateStoreBlock({ mode: ['free'] })).toThrow(/store\.mode must be/);
		expect(() => validateStoreBlock({ billing: { plans: [], currency: 'usd' } })).toThrow(/store\.billing: unknown key "currency"/);
		expect(() => validateStoreBlock({ billing: { plans: [null] } })).toThrow(/store\.billing\.plans must be a list of plan objects/);
	});
});

describe('a declared path', () => {
	it("loses the spaces the server strips, which are not JavaScript's", () => {
		// The Python packer's test holds the same cases: `str.strip()` takes U+001C and U+0085, never U+FEFF
		for (const pad of ['\x1c', '\x1d', '\x1e', '\x1f', '\x85', '\u3000', '\t']) {
			expect(validateStoreBlock({ readme: `${pad}README.md${pad}`, icon: `icon.svg${pad}` })).toEqual({ readme: 'README.md', icon: 'icon.svg' });
			expect(() => validateStoreBlock({ readme: pad })).toThrow(/store\.readme must be a non-empty relative path/);
		}
		expect(validateStoreBlock({ readme: '\uFEFFREADME.md' })).toEqual({ readme: '\uFEFFREADME.md' });
		// Inside the path they are part of the name
		expect(validateStoreBlock({ readme: '\x85my\u3000 read me.md\x1c' })).toEqual({ readme: 'my\u3000 read me.md' });
	});
});

describe('scanReadmeReferences', () => {
	it('finds markdown images, links and HTML img in order, skipping URLs, anchors and code', () => {
		const md = [
			'# Doc Brain',
			'![flow](assets/flow.png "The flow")',
			'See [the guide](docs/guide.md#setup) and [the site](https://example.com/x.png).',
			'<img src="assets/shot%201.png?v=2" alt="shot"> <IMG SRC=\'assets/b.gif\'>',
			'<img alt="see src=\'x.png\'" src="y.png"> <img width=40 src=bare.png>',
			'[mail](mailto:a@b.c) [data](data:image/png;base64,AAAA) [proto](//cdn/x.png) [anchor](#top)',
			'![again](assets/flow.png)',
			'`![code](assets/nope.png)`',
			'```',
			'[fenced](assets/nope2.png)',
			'```',
		].join('\n');
		expect(scanReadmeReferences(md)).toEqual(['assets/flow.png', 'docs/guide.md', 'assets/shot 1.png', 'assets/b.gif', 'y.png', 'bare.png']);
	});

	it('decodes character references in an img src (the form a width edit writes); markdown destinations are read as written', () => {
		const md = '<img src="assets/a&amp;b.png"> <img src=\'c&#x26;d.png\'> <img src=e&#38;f.png> <img src="q&quot;.png"> ![m](assets/a&amp;b.png)';
		expect(scanReadmeReferences(md)).toEqual(['assets/a&b.png', 'c&d.png', 'e&f.png', 'q".png', 'assets/a&amp;b.png']);
		// One table across the TS SDK, the Python SDK and the pane: a name outside the five, or a legacy no-semicolon reference, stays as written.
		expect(scanReadmeReferences('<img src="assets/a&copy;.png"> <img src="assets/chart&notes.png">')).toEqual(['assets/a&copy;.png', 'assets/chart&notes.png']);
	});

	it('takes reference definitions, angle-delimited destinations with spaces and balanced parentheses, and skips tilde fences', () => {
		const md = [
			'![Diagram][figure] and [the paper][ref]',
			'',
			'[figure]: assets/diagram.png',
			'[ref]: <https://example.com/paper.pdf> "Paper"',
			'[shot]: <assets/diagram one.png>',
			'![Two](<assets/plot two.png> "Two")',
			'![Plot](assets/plot(1).png)',
			'~~~markdown',
			'[Example](example.png)',
			'~~~',
		].join('\n');
		expect(scanReadmeReferences(md)).toEqual(['assets/diagram.png', 'assets/diagram one.png', 'assets/plot two.png', 'assets/plot(1).png']);
	});

	it('resolves references against the README and lays them out relative to the pipe', () => {
		const files = pipeStoreFiles({ readme: './docs/README.md', icon: 'icon.svg' }, '![a](../images/a.png) ![b](./b.png)', 'docs/README.md');
		expect(files).toEqual({ declared: ['docs/README.md', 'icon.svg'], referenced: ['images/a.png', 'docs/b.png'] });
		expect(pipeStoreFiles(null, null, null)).toEqual({ declared: [], referenced: [] });
	});
});

/**
 * Whether this process can create a FILE symlink, settled once, here, at collection time.
 *
 * A file symlink needs SeCreateSymbolicLinkPrivilege on Windows, which a test process usually does
 * not hold, and a junction cannot stand in for a linked file: a junction links directories. So the
 * file-link case is genuinely unrunnable on an ordinary Windows checkout, and the honest way to say
 * so is a SKIP carrying its reason, which the summary shows. Deciding it here rather than inside
 * the case is what makes the skip visible: jest can skip a case it has not started, while a case
 * already running can only pass or fail -- which is why this one used to `return` early and be
 * counted among the passes.
 */
const FILE_SYMLINK_AVAILABLE = ((): boolean => {
	const probe = fs.mkdtempSync(path.join(os.tmpdir(), 'rr-pipe-symlink-probe-'));
	try {
		const target = path.join(probe, 'target');
		fs.writeFileSync(target, 'probe');
		fs.symlinkSync(target, path.join(probe, 'link'), 'file');
		return true;
	} catch {
		return false;
	} finally {
		fs.rmSync(probe, { recursive: true, force: true });
	}
})();

/** `it`, or `it.skip` with the reason in the title so the summary says why it did not run. */
const fileLinkCase = FILE_SYMLINK_AVAILABLE
	? { run: it, why: '' }
	: {
			run: it.skip,
			why: ' [SKIPPED: creating a file symlink needs SeCreateSymbolicLinkPrivilege, which this process does not hold]',
		};

describe('packPipe', () => {
	it('packs the pipe, the declared files and the referenced files, nothing else, deterministically', () => {
		const folder = folderOf('docBrain', {
			'docBrain.pipe': pipeJson(STORE),
			'README.md': '# Doc Brain\n![flow](assets/flow.png)\n<img src="assets/nested/deep.png">\n[guide](docs/guide.md)\n',
			'icon.svg': '<svg/>',
			'assets/flow.png': Buffer.from([1, 2, 3]),
			'assets/nested/deep.png': Buffer.from([4]),
			'docs/guide.md': '# Guide\n',
			'notes.txt': 'not packed',
			'assets/unused.png': Buffer.from([5]),
		});
		const packed = packPipe(path.join(folder, 'docBrain.pipe'));
		expect(packed.pipeline.name).toBe('Doc Brain');
		expect(packed.store?.tagline).toBe('Reads documents');
		expect(packed.warnings).toEqual([]);
		expect(packed.files).toEqual(['docBrain.pipe', 'README.md', 'assets/flow.png', 'assets/nested/deep.png', 'docs/guide.md', 'icon.svg']);
		// Read this way adm-zip lists the entries in its own order; the set is
		// what it confirms here, the order has its own case below
		const names = new AdmZip(Buffer.from(packed.data)).getEntries().map((e) => e.entryName);
		expect([...names].sort()).toEqual([...packed.files].sort());
		expect(Buffer.from(packPipe(path.join(folder, 'docBrain.pipe')).data).equals(Buffer.from(packed.data))).toBe(true);
	});

	it('refuses an integer it cannot read back exactly, rather than packing a rounded one', () => {
		// The zip carries the pipe's own bytes while the dict beside it is parsed from those
		// bytes, so a rounded literal would make the two describe different pipelines.
		const folder = folderOf('bigId', {
			'bigId.pipe': '{"schema": 2, "components": [], "name": "Big", "revision": 9007199254740993}',
			'README.md': '# Big\n',
			'icon.svg': '<svg/>',
		});

		expect(() => packPipe(path.join(folder, 'bigId.pipe'))).toThrow(/9007199254740993/);
		expect(() => packPipe(path.join(folder, 'bigId.pipe'))).toThrow(/bigId\.pipe/);

		// The controls: a value just inside the range still packs, and digits carried as a
		// string are untouched.
		const ok = folderOf('okId', {
			'okId.pipe': '{"schema": 2, "components": [], "name": "Ok", "revision": 9007199254740991, "ratio": 1.5e300}',
			'README.md': '# Ok\n',
			'icon.svg': '<svg/>',
		});
		expect(packPipe(path.join(ok, 'okId.pipe')).pipeline.revision).toBe(9007199254740991);

		const carried = folderOf('stringId', {
			'stringId.pipe': '{"schema": 2, "components": [], "name": "Str", "revision": "9007199254740993"}',
			'README.md': '# Str\n',
			'icon.svg': '<svg/>',
		});
		expect(packPipe(path.join(carried, 'stringId.pipe')).pipeline.revision).toBe('9007199254740993');
	});

	it('refuses a number it cannot read back, overflow and underflow alike', () => {
		// JSON.parse turns 1e400 into Infinity, and JSON.stringify writes that as null -- so the
		// dict beside the zip would say null where the pipe's bytes say 1e400. 1e-400 becomes 0
		// the same way. The Python client refuses both, so one file reads the same in each.
		for (const [name, literal] of [
			['overflow', '1e400'],
			['negative overflow', '-1e400'],
			['underflow', '1e-400'],
		] as const) {
			const folder = folderOf(`num-${name.replace(/ /g, '-')}`, {
				[`num-${name.replace(/ /g, '-')}.pipe`]: `{"schema": 2, "components": [], "name": "N", "ratio": ${literal}}`,
				'README.md': '# N\n',
				'icon.svg': '<svg/>',
			});
			expect(() => packPipe(path.join(folder, `num-${name.replace(/ /g, '-')}.pipe`))).toThrow(
				new RegExp(literal.replace(/[-]/g, '\-'))
			);
		}

		// The controls: the smallest normal double and a plain zero still pack, so this refuses
		// what it cannot read rather than everything with an exponent.
		const ok = folderOf('num-ok', {
			'num-ok.pipe': '{"schema": 2, "components": [], "name": "N", "tiny": 5e-324, "zero": 0e-9999, "ratio": 1.5e300}',
			'README.md': '# N\n',
			'icon.svg': '<svg/>',
		});
		expect(packPipe(path.join(ok, 'num-ok.pipe')).pipeline.tiny).toBe(5e-324);
	});

	it('preserves the layout of a nested README whose references climb to a sibling folder', () => {
		const folder = folderOf('docBrain', {
			'docBrain.pipe': pipeJson({ readme: 'docs/README.md' }),
			'docs/README.md': '![a](../images/a.png)',
			'images/a.png': Buffer.from([1]),
		});
		const packed = packPipe(path.join(folder, 'docBrain.pipe'));
		expect(packed.files).toEqual(['docBrain.pipe', 'docs/README.md', 'images/a.png']);
		// A block without an icon is the normal case: nothing to warn about
		expect(packed.warnings).toEqual([]);
	});

	it('packs two pipes in one folder independently, sharing the icon', () => {
		const folder = folderOf('shared', {
			'a.pipe': pipeJson({ icon: 'icon.svg' }),
			'b.pipe': pipeJson({ icon: 'icon.svg', readme: 'b.md' }),
			'b.md': '# B\n',
			'icon.svg': '<svg/>',
		});
		const a = packPipe(path.join(folder, 'a.pipe'));
		expect(a.files).toEqual(['a.pipe', 'icon.svg']);
		expect(a.warnings).toEqual(['store.readme is not declared, so the listing has no page']);
		expect(packPipe(path.join(folder, 'b.pipe')).files).toEqual(['b.pipe', 'b.md', 'icon.svg']);
	});

	it('adds the default block to a pipe without one, with the README that sits beside it', () => {
		const source = JSON.stringify({ schema: 2, components: [], project_id: 'bare' });
		const folder = folderOf('bare', {
			'bare.pipe': source,
			'README.md': '# Bare\n![flow](assets/flow.png)\n',
			'assets/flow.png': Buffer.from([1]),
			'icon.svg': '<svg/>',
		});
		const packed = packPipe(path.join(folder, 'bare.pipe'));
		const block = defaultStoreBlock();
		expect(packed.store).toEqual(block);
		// The README and what it references are packed as for an authored block; no icon is
		expect(packed.files).toEqual(['bare.pipe', 'README.md', 'assets/flow.png']);
		expect(packed.warnings).toEqual([]);
		// The zip's .pipe is the pipe plus the block as its last key: two-space JSON, a trailing newline
		const entry = new AdmZip(Buffer.from(packed.data)).readAsText('bare.pipe');
		expect(entry).toBe(`${JSON.stringify({ schema: 2, components: [], project_id: 'bare', store: block }, null, 2)}\n`);
		// The dict sent beside the zip is that pipe; only the dict has its display name filled (from the stem)
		expect(JSON.parse(entry).name).toBeUndefined();
		expect(packed.pipeline).toEqual({ ...JSON.parse(entry), name: 'bare' });
		// The file on disk is left as it is, and two packs are the same bytes
		expect(fs.readFileSync(path.join(folder, 'bare.pipe'), 'utf8')).toBe(source);
		expect(Buffer.from(packPipe(path.join(folder, 'bare.pipe')).data).equals(Buffer.from(packed.data))).toBe(true);
	});

	it('adds the default block without a readme when no README.md sits beside the pipe', () => {
		const folder = folderOf('lone', { 'lone.pipe': JSON.stringify({ schema: 2, components: [], name: 'Lone' }), 'icon.svg': '<svg/>' });
		const packed = packPipe(path.join(folder, 'lone.pipe'));
		const block = defaultBlockWithoutReadme();
		expect(packed.store).toEqual(block);
		expect(packed.files).toEqual(['lone.pipe']);
		expect(packed.warnings).toEqual(['store.readme is not declared, so the listing has no page']);
		const entry = JSON.parse(new AdmZip(Buffer.from(packed.data)).readAsText('lone.pipe'));
		expect(entry).toEqual({ schema: 2, components: [], name: 'Lone', store: block });
		expect(Object.keys(entry).pop()).toBe('store');
		expect(packed.pipeline).toEqual(entry);
		// A folder named README.md is not the file the block would name
		const dir = folderOf('dir', { 'dir.pipe': JSON.stringify({ schema: 2, components: [] }), 'README.md/notes.txt': 'x' });
		expect(packPipe(path.join(dir, 'dir.pipe')).store).toEqual(block);
	});

	it('packs a pipe that has a store block as its bytes on disk', () => {
		// Compact, oddly spaced JSON: an authored pipe is never re-serialized
		const source = '{"schema": 2, "components":[],  "project_id":"docBrain","name":"Doc Brain","store":{"tagline":"As written"}}';
		const folder = folderOf('raw', { 'raw.pipe': source, 'README.md': 'not declared, not packed' });
		const packed = packPipe(path.join(folder, 'raw.pipe'));
		expect(new AdmZip(Buffer.from(packed.data)).readFile('raw.pipe')?.equals(Buffer.from(source))).toBe(true);
		expect(packed.files).toEqual(['raw.pipe']);
		expect(packed.pipeline).toEqual(JSON.parse(source));
		expect(packed.store).toEqual({ tagline: 'As written' });
	});

	it('refuses invalid UTF-8 bytes in a pipe file', () => {
		const bad = Buffer.concat([Buffer.from('{"schema":2,"components":[],"name":"caf', 'ascii'), Buffer.from([0xe9]), Buffer.from('"}', 'ascii')]);
		const folder = folderOf('bad-utf8', { 'cafe.pipe': bad });
		expect(() => packPipe(path.join(folder, 'cafe.pipe'))).toThrow(/cafe\.pipe is not valid JSON:/);
	});

	it('refuses a missing declared file, a missing referenced file and an upward escape by name', () => {
		const declared = folderOf('d1', { 'd1.pipe': pipeJson({ icon: 'logo.png' }) });
		expect(() => packPipe(path.join(declared, 'd1.pipe'))).toThrow(/logo\.png does not exist beside the pipe/);
		const referenced = folderOf('d2', { 'd2.pipe': pipeJson({ readme: 'README.md' }), 'README.md': '![x](assets/missing.png)' });
		expect(() => packPipe(path.join(referenced, 'd2.pipe'))).toThrow(/assets\/missing\.png does not exist/);
		const escape = folderOf('d3', { 'd3.pipe': pipeJson({ readme: 'README.md' }), 'README.md': '![x](../secret.txt)' });
		fs.writeFileSync(path.join(ws, 'pipelines', 'secret.txt'), 'not yours');
		expect(() => packPipe(path.join(escape, 'd3.pipe'))).toThrow(/\.\.\/secret\.txt resolves outside/);
		// A sibling .pipe at the root would be a second artifact: the door takes exactly one
		const sibling = folderOf('d4', { 'd4.pipe': pipeJson({ readme: 'README.md' }), 'README.md': '[other](other.pipe)', 'other.pipe': '{}' });
		expect(() => packPipe(path.join(sibling, 'd4.pipe'))).toThrow(/other\.pipe is another pipeline at the root/);
	});

	fileLinkCase.run(`refuses a symlink whose real location leaves the pipe directory${fileLinkCase.why}`, () => {
		const folder = folderOf('link', { 'link.pipe': pipeJson({ readme: 'README.md' }) });
		const secret = path.join(ws, 'secret.txt');
		fs.writeFileSync(secret, 'not yours');
		fs.symlinkSync(secret, path.join(folder, 'README.md'), 'file');
		expect(() => packPipe(path.join(folder, 'link.pipe'))).toThrow(/README\.md resolves outside/);
	});

	it('refuses a file reached through a directory link that leaves the pipe directory', () => {
		// The same rule through a DIRECTORY link, which on Windows is a junction and needs no
		// privilege, so this half runs on an ordinary checkout where the symlink case above skips.
		// What the refusal rests on is `realpathSync`, which resolves a junction; a check written on
		// `lstat().isSymbolicLink()` would not have seen one, and would have packed the file outside.
		const folder = folderOf('junction', { 'junction.pipe': pipeJson({ readme: 'out/README.md' }) });
		const outside = path.join(ws, 'outside');
		fs.mkdirSync(outside, { recursive: true });
		fs.writeFileSync(path.join(outside, 'README.md'), 'not yours');
		// The type is used on Windows and ignored elsewhere, where this is a directory symlink
		fs.symlinkSync(outside, path.join(folder, 'out'), 'junction');
		expect(() => packPipe(path.join(folder, 'junction.pipe'))).toThrow(/out\/README\.md resolves outside/);
	});

	/** A pipe whose README holds these bytes, declared by its store block or found beside it; returns the pipe's path. */
	function readmeFolder(folder: string, readme: string | Buffer, files: Record<string, string | Buffer> = {}, declared = true): string {
		return path.join(folderOf(folder, { 'p.pipe': pipeJson(declared ? { readme: 'README.md' } : undefined), 'README.md': readme, ...files }), 'p.pipe');
	}

	it('reads a first-line definition behind one byte-order mark', () => {
		const readme = '\uFEFF[logo]: assets/a.png\r\n\r\n![a][logo]\r\n';
		const packed = packPipe(readmeFolder('mark', readme, { 'assets/a.png': '1' }));
		expect(packed.files).toEqual(['p.pipe', 'README.md', 'assets/a.png']);
		// The README travels as it is on disk, mark included
		expect(new AdmZip(Buffer.from(packed.data)).readFile('README.md')?.equals(Buffer.from(readme, 'utf8'))).toBe(true);
		// A file it names and that is missing is refused by name, as without the mark
		expect(() => packPipe(readmeFolder('missing', readme))).toThrow(/assets\/a\.png does not exist beside the pipe/);
		// Only one mark is no part of the text: after a second one the line defines nothing
		expect(packPipe(readmeFolder('twice', `\uFEFF${readme}`, { 'assets/a.png': '1' })).files).toEqual(['p.pipe', 'README.md']);
	});

	it('refuses a README that is not UTF-8 by name, declared or found beside the pipe', () => {
		const cases: Record<string, Buffer> = {
			latin1: Buffer.from('caf\u00e9 ![a](assets/\u00e9.png)', 'latin1'),
			cp1252: Buffer.from([0x93, 0x71, 0x94]),
			utf16le: Buffer.from('\uFEFF![a](a.png)', 'utf16le'),
			utf16be: Buffer.from('![a](a.png)', 'utf16le').swap16(),
			nul: Buffer.from('# Title\0'),
			cut: Buffer.from([0x61, 0xe2, 0x82]),
			halfPair: Buffer.from([0x61, 0xed, 0xa0, 0x80]),
			overlong: Buffer.from([0x61, 0xc0, 0xaf]),
		};
		for (const [name, readme] of Object.entries(cases)) {
			for (const declared of [true, false]) {
				// The Python packer and the web editor say the same sentence
				expect(() => packPipe(readmeFolder(`${name}-${declared}`, readme, {}, declared))).toThrow(new Error('README.md is not UTF-8 text: save it as UTF-8 and deploy again'));
			}
		}
	});

	it('takes any UTF-8 README and judges no other file', () => {
		for (const [n, text] of ['', 'caf\u00e9 \u{1F600}', 'a \uFFFD already in the text', 'end\x1a', 'a\rb\u2028c\u0085'].entries()) {
			const readme = `${text}\n\n[data](data.bin)`;
			const packed = packPipe(readmeFolder(`ok${n}`, readme, { 'data.bin': Buffer.from([0xff, 0, 0xfe]) }));
			expect(packed.files).toEqual(['p.pipe', 'README.md', 'data.bin']);
			const zip = new AdmZip(Buffer.from(packed.data));
			expect(zip.readFile('README.md')?.equals(Buffer.from(readme, 'utf8'))).toBe(true);
			expect(zip.readFile('data.bin')?.equals(Buffer.from([0xff, 0, 0xfe]))).toBe(true);
		}
	});

	it('writes the pipe first, then code-point order, with fixed dates', () => {
		// The Python packer's test holds the same list: one folder is one zip listing in both languages
		const names = ['\u{1F600}.png', '\uFF5E.png', '\u00e9.png', 'b.png', 'B.png', 'a-1.png', 'a1.png', 'Z/z.png'];
		const readme = names.map((name) => `![x](${name})`).join('\n');
		const file = readmeFolder('order', readme, Object.fromEntries(names.map((name) => [name, '1'])));
		const packed = packPipe(file);
		expect(packed.files).toEqual(['p.pipe', 'B.png', 'README.md', 'Z/z.png', 'a-1.png', 'a1.png', 'b.png', '\u00e9.png', '\uFF5E.png', '\u{1F600}.png']);
		// `noSort` reads the entries in the order the archive holds them
		const entries = new AdmZip(Buffer.from(packed.data), { noSort: true }).getEntries();
		expect(entries.map((entry) => entry.entryName)).toEqual(packed.files);
		for (const entry of entries) expect(entry.header.time).toEqual(new Date(1980, 0, 1, 0, 0, 0));
		expect(Buffer.from(packPipe(file).data).equals(Buffer.from(packed.data))).toBe(true);
	});

	it('refuses a non-pipe, invalid JSON, an invalid block and an oversized readme', () => {
		const folder = folderOf('bad', { 'bad.json': '{}', 'broken.pipe': '{', 'block.pipe': pipeJson({ mode: 'usage' }), 'big.pipe': pipeJson({ readme: 'big.md' }), 'big.md': 'x'.repeat(1024 * 1024 + 1) });
		expect(() => packPipe(path.join(folder, 'bad.json'))).toThrow(/is not a \.pipe file/);
		expect(() => packPipe(path.join(folder, 'broken.pipe'))).toThrow(/not valid JSON/);
		expect(() => packPipe(path.join(folder, 'block.pipe'))).toThrow(/store\.mode/);
		expect(() => packPipe(path.join(folder, 'big.pipe'))).toThrow(/big\.md exceeds/);
	});

	it('enforces the deploy door 2000-file and 100 MiB unpacked bundle caps', () => {
		// Entry-count cap: 1998 assets + README.md + .pipe = 2000 (allowed); +1 = 2001 (refused)
		const assetsOk = Array.from({ length: MAX_PIPE_BUNDLE_FILES - 2 }, (_, i) => `a/f${String(i).padStart(4, '0')}.bin`);
		const filesOk: Record<string, string | Buffer> = {
			'ok.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': assetsOk.map((rel) => `![f](${rel})`).join('\n'),
		};
		for (const rel of assetsOk) filesOk[rel] = Buffer.alloc(0);
		const folderOk = folderOf('cap-files-ok', filesOk);
		expect(packPipe(path.join(folderOk, 'ok.pipe')).files).toHaveLength(MAX_PIPE_BUNDLE_FILES);

		fs.writeFileSync(path.join(folderOk, 'a', 'extra.bin'), Buffer.alloc(0));
		fs.appendFileSync(path.join(folderOk, 'README.md'), '\n![f](a/extra.bin)');
		expect(() => packPipe(path.join(folderOk, 'ok.pipe'))).toThrow(new RegExp(`too many files \\(> ${MAX_PIPE_BUNDLE_FILES}\\)`));

		// Unpacked-byte cap: exact 100 MiB succeeds, 100 MiB + 1 byte is refused locally
		const tenMiB = 10 * 1024 * 1024;
		const bigDir = path.join(ws, 'pipelines', 'cap-bytes');
		fs.mkdirSync(path.join(bigDir, 'a'), { recursive: true });
		const pipeText = pipeJson({ readme: 'README.md' });
		fs.writeFileSync(path.join(bigDir, 'big.pipe'), pipeText);
		const names = Array.from({ length: 10 }, (_, i) => `a/z${i}.bin`);
		const readmeText = names.map((rel) => `![f](${rel})`).join('\n');
		fs.writeFileSync(path.join(bigDir, 'README.md'), readmeText);
		const exactLast = MAX_PIPE_BUNDLE_BYTES - Buffer.byteLength(pipeText, 'utf8') - Buffer.byteLength(readmeText, 'utf8') - 9 * tenMiB;
		for (let i = 0; i < names.length; i += 1) {
			const filePath = path.join(bigDir, names[i]);
			fs.writeFileSync(filePath, Buffer.alloc(0));
			fs.truncateSync(filePath, i < 9 ? tenMiB : exactLast);
		}
		expect(packPipe(path.join(bigDir, 'big.pipe')).files).toHaveLength(12);

		fs.appendFileSync(path.join(bigDir, names[names.length - 1]), Buffer.from([0]));
		expect(() => packPipe(path.join(bigDir, 'big.pipe'))).toThrow(new RegExp(`${MAX_PIPE_BUNDLE_BYTES}-byte unpacked limit`));
	});

	it('refuses README-linked and declared env/credentials files while allowing .env.example', () => {
		for (const [rel, pattern] of [
			['.env', /is a \.env file/],
			['.env.local', /is a \.env file/],
			['.envrc', /is a \.env file/],
			['sub/.env', /is a \.env file/],
			['.dev.vars', /is a credentials file/],
		] as const) {
			const folder = folderOf(`env-${rel.replace(/[^a-z0-9]/gi, '_')}`, {
				'env.pipe': pipeJson({ readme: 'README.md' }),
				'README.md': `[cfg](${rel})`,
				[rel]: 'SECRET=1',
			});
			expect(() => packPipe(path.join(folder, 'env.pipe'))).toThrow(pattern);
		}
		for (const key of ['readme', 'icon'] as const) {
			const folder = folderOf(`decl-${key}`, { 'p.pipe': pipeJson({ [key]: '.env' }), '.env': 'SECRET=1' });
			expect(() => packPipe(path.join(folder, 'p.pipe'))).toThrow(/\.env is a \.env file/);
		}
		const example = folderOf('example', {
			'p.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': '[tpl](.env.example)',
			'.env.example': 'KEY=',
		});
		expect(packPipe(path.join(example, 'p.pipe')).files).toContain('.env.example');
	});

	fileLinkCase.run(`refuses a symlink inside the pipe directory targeting .env${fileLinkCase.why}`, () => {
		const folder = folderOf('sym-env', {
			'p.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': '[n](notes.txt)',
			'.env': 'SECRET=1',
		});
		fs.symlinkSync(path.join(folder, '.env'), path.join(folder, 'notes.txt'), 'file');
		expect(() => packPipe(path.join(folder, 'p.pipe'))).toThrow(/\.env is a \.env file/);
	});

	it('refuses a token-bearing .npmrc and allows a token-free .npmrc', () => {
		const token = folderOf('npmrc-token', {
			'p.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': '[rc](.npmrc)',
			'.npmrc': '//registry.npmjs.org/:_authToken=npm_old\n',
		});
		expect(() => packPipe(path.join(token, 'p.pipe'))).toThrow(/\.npmrc holds a registry credential/);

		const clean = folderOf('npmrc-clean', {
			'p.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': '[rc](.npmrc)',
			'.npmrc': 'registry=https://registry.npmjs.org/\n//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n',
		});
		expect(packPipe(path.join(clean, 'p.pipe')).files).toContain('.npmrc');
	});

	fileLinkCase.run(`refuses a symlink inside the pipe directory targeting a token-bearing .npmrc${fileLinkCase.why}`, () => {
		const folder = folderOf('sym-npmrc', {
			'p.pipe': pipeJson({ readme: 'README.md' }),
			'README.md': '[n](notes.txt)',
			'.npmrc': '//registry.npmjs.org/:_authToken=npm_old\n',
		});
		fs.symlinkSync(path.join(folder, '.npmrc'), path.join(folder, 'notes.txt'), 'file');
		expect(() => packPipe(path.join(folder, 'p.pipe'))).toThrow(/\.npmrc holds a registry credential/);
	});
});

describe('scaffoldPipe', () => {
	it('writes the pipe with the default block, a README and assets/, and no icon', () => {
		const created = scaffoldPipe(ws, 'ingest', { name: 'Document ingest' });
		expect(created).toEqual({ folder: 'pipelines/ingest', pipePath: 'pipelines/ingest/ingest.pipe', files: ['pipelines/ingest/ingest.pipe', 'pipelines/ingest/README.md'] });
		const pipe = JSON.parse(fs.readFileSync(path.join(ws, 'pipelines', 'ingest', 'ingest.pipe'), 'utf8'));
		expect(pipe).toEqual({ components: [], schema: 2, project_id: 'ingest', name: 'Document ingest', description: '', store: defaultStoreBlock() });
		// No icon: the block names none and the folder holds none
		expect('icon' in pipe.store).toBe(false);
		expect(fs.readdirSync(path.join(ws, 'pipelines', 'ingest')).sort()).toEqual(['README.md', 'assets', 'ingest.pipe']);
		expect(fs.readFileSync(path.join(ws, 'pipelines', 'ingest', 'README.md'), 'utf8')).toMatch(/^# Document ingest\n[\s\S]*store listing/);
		expect(fs.statSync(path.join(ws, 'pipelines', 'ingest', 'assets')).isDirectory()).toBe(true);
		// The scaffold packs as-is: the block's declared file resolves
		const packed = packPipe(path.join(ws, created.pipePath));
		expect(packed.files).toEqual(['ingest.pipe', 'README.md']);
		expect(packed.warnings).toEqual([]);
	});

	it('writes an empty name as the id, as the Python scaffold does', () => {
		const created = scaffoldPipe(ws, 'ingest', { name: '' });
		expect(fs.readFileSync(path.join(ws, created.pipePath), 'utf8')).toContain('\n  "name": "ingest",\n');
		expect(fs.readFileSync(path.join(ws, 'pipelines', 'ingest', 'README.md'), 'utf8').startsWith('# ingest\n')).toBe(true);
	});

	it('refuses an invalid id and an existing pipe, and honours --dir', () => {
		expect(() => scaffoldPipe(ws, 'acme.ingest')).toThrow(/invalid/);
		scaffoldPipe(ws, 'ingest');
		expect(() => scaffoldPipe(ws, 'ingest')).toThrow(/already exists/);
		expect(scaffoldPipe(ws, 'ingest', { dir: 'flows' }).pipePath).toBe('flows/ingest/ingest.pipe');
	});

	it('never replaces an existing asset and stays inside the workspace', () => {
		// An existing README beside a new pipe is kept (two pipes may share a folder)
		const folder = path.join(ws, 'pipelines', 'shared');
		fs.mkdirSync(folder, { recursive: true });
		fs.writeFileSync(path.join(folder, 'README.md'), '# Mine\n');
		expect(() => scaffoldPipe(ws, 'shared')).toThrow(/"pipelines\/shared\/README\.md" already exists/);
		expect(fs.readFileSync(path.join(folder, 'README.md'), 'utf8')).toBe('# Mine\n');
		expect(fs.existsSync(path.join(folder, 'shared.pipe'))).toBe(false);
		// An icon already in the folder is no output of the scaffold: it is left as it is
		const branded = path.join(ws, 'pipelines', 'branded');
		fs.mkdirSync(branded, { recursive: true });
		fs.writeFileSync(path.join(branded, 'icon.svg'), '<svg id="mine"/>');
		expect(scaffoldPipe(ws, 'branded').files).toEqual(['pipelines/branded/branded.pipe', 'pipelines/branded/README.md']);
		expect(fs.readFileSync(path.join(branded, 'icon.svg'), 'utf8')).toBe('<svg id="mine"/>');
		// A dir outside the workspace is refused before any write
		expect(() => scaffoldPipe(path.join(ws, 'inner'), 'ingest', { dir: '../outside' })).toThrow(/must resolve to a folder inside the workspace/);
		expect(fs.existsSync(path.join(ws, 'outside'))).toBe(false);
	});
});
