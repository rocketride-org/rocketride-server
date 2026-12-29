import { describe, it, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import links from '../../scripts/lib/links.js';

const { checkSite, loadRedirects, pageLinks } = links;

function write(root, rel, body) {
	const file = path.join(root, rel);
	fs.mkdirSync(path.dirname(file), { recursive: true });
	fs.writeFileSync(file, body);
}

describe('pageLinks', () => {
	it('keeps internal links, resolves relative ones and drops external ones', () => {
		const html = '<a href="/a/">a</a><a href="b/#x">b</a><a href="https://x.dev">x</a><a href="mailto:a@b.c">m</a><a href="#top">t</a>';
		assert.deepEqual(
			pageLinks(html, '/docs/').map((l) => [l.path, l.fragment]),
			[
				['/a/', ''],
				['/docs/b/', 'x'],
				['/docs/', 'top'],
			]
		);
	});
});

describe('checkSite', () => {
	let root;
	before(() => {
		root = fs.mkdtempSync(path.join(os.tmpdir(), 'links-'));
		write(root, 'index.html', '<a href="/guide/#setup">ok</a><a href="/guide/#gone">anchor</a><a href="/missing/">bad</a><a href="/files/x.pipe/">slash</a>');
		write(root, 'guide/index.html', '<h2 id="setup">Setup</h2><a href="/files/x.pipe">file</a>');
		write(root, 'files/x.pipe', '{}');
		write(root, 'old.md/index.html', '<meta http-equiv="refresh" content="0; url=/guide/"><a href="/nowhere/">x</a>');
	});
	after(() => fs.rmSync(root, { recursive: true, force: true }));

	it('reports broken links and a file link with a trailing slash', () => {
		const { errors } = checkSite({ siteDir: root });
		assert.deepEqual(errors.sort(), ['/: broken link /files/x.pipe/', '/: broken link /missing/']);
	});

	it('checks that every redirect old URL has a page', () => {
		const redirects = [
			{ from: ['/old.md'], to: '/guide' },
			{ from: '/never-built', to: '/guide' },
		];
		const { errors } = checkSite({ siteDir: root, redirects });
		assert.ok(errors.includes('redirect /never-built -> /guide: no page at /never-built'));
		assert.ok(!errors.some((e) => e.startsWith('redirect /old.md -> /guide')));
	});
});

describe('loadRedirects', () => {
	it('loads the site redirect map, including the dead node and SDK URLs from RR-117', () => {
		const file = path.join(path.dirname(fileURLToPath(import.meta.url)), '../../redirects.ts');
		const from = loadRedirects(file).flatMap((item) => [].concat(item.from));
		for (const url of ['/nodes/response_answers', '/nodes/ai_agent', '/nodes/chat', '/nodes/agent', '/developers/python-sdk']) {
			assert.ok(from.includes(url), `${url} has no redirect`);
		}
	});
});
