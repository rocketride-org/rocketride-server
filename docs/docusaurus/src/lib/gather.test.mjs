import { describe, it, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdtemp, rm, mkdir, writeFile, readFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Buffer } from 'node:buffer';

const require = createRequire(import.meta.url);
const { pageDescription, nodeDescription, stampLastUpdate, stampSourcePath, pngSize, sizeExampleImages, gather, assertNoUnexpectedPlaceholders, EXPECTED_PLACEHOLDERS, withProviderIds, rewriteExampleRefs } = require('../../scripts/lib/gather.js');

describe('pageDescription', () => {
	it('uses the same paragraph finder as the meta description', () => {
		assert.equal(pageDescription('# T\n\n![Logo](/logo.png)\n\nProse here.\n'), 'Prose here.');
		assert.equal(pageDescription('# T\n\n````md\n```\ncode\n```\n````\n\nProse here.\n'), 'Prose here.');
		assert.equal(pageDescription('# T\n\nUse `<!--` to open a comment.\n'), 'Use <!-- to open a comment.');
	});

	it('prefers a front-matter description when the page declares one', () => {
		const md = '---\ntitle: Hi\ndescription: Declared up front.\n---\n\n# Hi\n\nProse instead.\n';
		assert.equal(pageDescription(md), 'Declared up front.');
	});

	// A block scalar's value is the indented run beneath it; the bare '>' or '|'
	// indicator must never become the description.
	it('reads a folded block-scalar description', () => {
		const md = '---\ntitle: T\ndescription: >\n  Folded across\n  two lines.\n---\n\n# T\n\nProse.\n';
		assert.equal(pageDescription(md), 'Folded across two lines.');
	});

	it('reads a literal block-scalar description', () => {
		const md = '---\ntitle: T\ndescription: |\n  Literal block.\n---\n\n# T\n\nProse.\n';
		assert.equal(pageDescription(md), 'Literal block.');
	});

	it('reads a chomped block-scalar description', () => {
		const md = '---\ntitle: T\ndescription: >-\n  Stripped fold.\n---\n\n# T\n\nProse.\n';
		assert.equal(pageDescription(md), 'Stripped fold.');
	});

	it('strips surrounding quotes from an inline description', () => {
		assert.equal(pageDescription('---\ntitle: T\ndescription: "Quoted."\n---\n\n# T\n\nProse.\n'), 'Quoted.');
	});

	it('falls back to the first prose paragraph (as the meta description does), skipping the heading', () => {
		const md = '---\ntitle: Hi\n---\n\n# Hi\n\nA pipeline is a graph. More after the stop.\n';
		assert.equal(pageDescription(md), 'A pipeline is a graph. More after the stop.');
	});

	it('skips MDX imports and JSX to reach the prose', () => {
		const md = "---\ntitle: Q\n---\n\nimport { Foo } from 'react-icons';\n\n<Foo />\n\n# Q\n\nPick the path that suits you.\n";
		assert.equal(pageDescription(md), 'Pick the path that suits you.');
	});

	it('strips inline links and emphasis from the extracted sentence', () => {
		const md = '# T\n\nSee the [engine](/concepts/engine) and **run** it.\n';
		assert.equal(pageDescription(md), 'See the engine and run it.');
	});

	it('ignores an HTML comment, even over several lines, before the first paragraph', () => {
		const md = '---\ntitle: T\n---\n\n<!-- note to editors\nstill the note -->\n\n# T\n\nThe real first paragraph.\n';
		assert.equal(pageDescription(md), 'The real first paragraph.');
	});

	it('keeps a fenced code block that contains an HTML comment opener from swallowing the prose', () => {
		const md = '# T\n\n```html\n<!-- example\n```\n\nThe real first paragraph.\n\n<!-- later note -->\n';
		assert.equal(pageDescription(md), 'The real first paragraph.');
	});

	it('keeps inline code that contains an HTML comment opener from swallowing the prose', () => {
		const md = '# T\n\nWrite `<!--` to open a comment.\n\nMore text.\n\n<!-- later note -->\n';
		assert.equal(pageDescription(md), 'Write <!-- to open a comment.');
	});

	it('does not let a fence marker inside a comment open a code block', () => {
		const md = '# T\n\n<!--\n```\n-->\n\nThe real first paragraph.\n';
		assert.equal(pageDescription(md), 'The real first paragraph.');
	});

	it('does not treat an escaped backtick as the start of inline code', () => {
		const md = '# T\n\nWhat is \\`? <!-- note --> Use the `client`.\n';
		assert.equal(pageDescription(md).includes('note'), false);
	});

	it('removes a real multi-line comment before the first paragraph and keeps a later fenced opener', () => {
		const md = '# T\n\n<!-- first line\nsecond line -->\n\nThe real first paragraph.\n\n```html\n<!-- example\n```\n';
		assert.equal(pageDescription(md), 'The real first paragraph.');
	});

	it('closes a fence on a CRLF line ending so a later comment is still removed', () => {
		const md = '# T\r\n\r\n```js\r\ncode();\r\n```\r\n\r\nAfter <!-- hidden --> the block.\r\n';
		const out = pageDescription(md);
		assert.equal(out.includes('hidden'), false);
		assert.equal(out, 'After the block.');
	});

	it('does not let a backtick in a heading pair with one in a later paragraph', () => {
		const md = '# Heading `\n\nThe <!-- hidden note --> real paragraph.\n\nUse `client`.\n';
		const out = pageDescription(md);
		assert.equal(out.includes('hidden note'), false);
		assert.ok(out.includes('The ') && out.includes(' real paragraph.'));
	});

	it('keeps a code span that crosses a line break inside one paragraph', () => {
		assert.equal(pageDescription('# T\n\na `x <!--\ny` b\n'), 'a x <!-- y b');
	});

	it('returns an empty string when the page has no leading prose', () => {
		assert.equal(pageDescription('---\ntitle: T\n---\n\n# T\n\n```js\ncode();\n```\n'), '');
	});
});

describe('nodeDescription', () => {
	const readme = '# webhook\n\nA source-node directory offering HTTP intake and browser chat.\n\n## What it does\n';
	it('uses the README summary for a node whose first service does not stand for it', () => {
		assert.equal(nodeDescription('webhook', readme, 'A web-based chat experience.'), 'A source-node directory offering HTTP intake and browser chat.');
	});
	it('keeps the first service description for any other node', () => {
		assert.equal(nodeDescription('llm_openai', '# llm_openai\n\nSummary.\n', 'From services.'), 'From services.');
	});
	it('falls back to the service description when the README has no summary', () => {
		assert.equal(nodeDescription('webhook', '# webhook\n\n## What it does\n', 'From services.'), 'From services.');
	});
});

describe('withProviderIds', () => {
	it('puts one provider ID after the H1 and summary, keeping the summary first', () => {
		const md = '# llm_x\n\nA node that answers questions.\n\n## Lanes\n';
		const out = withProviderIds(md, [{ id: 'llm_x', title: 'X' }]);
		assert.equal(out, '# llm_x\n\nA node that answers questions.\n\nProvider ID in a `.pipe` file: `llm_x`\n\n## Lanes\n');
		assert.equal(pageDescription(out), 'A node that answers questions.');
	});

	it('lists several provider IDs with their service titles', () => {
		const out = withProviderIds('---\ntitle: T\n---\n# t\n\nSummary.\n', [
			{ id: 'chat', title: 'Chat' },
			{ id: 'webhook', title: '' },
		]);
		assert.equal(out, '---\ntitle: T\n---\n# t\n\nSummary.\n\nProvider IDs in a `.pipe` file:\n\n- `chat` (Chat)\n- `webhook`\n\n');
	});

	it('leaves the README alone when the node registers no provider ID', () => {
		assert.equal(withProviderIds('# t\n\nSummary.\n', []), '# t\n\nSummary.\n');
	});
	it('keeps a wrapped summary line that starts with inline code inside the summary', () => {
		const md = '# memory_x\n\nA node that keeps values by\n`session_id`. Pick it for state.\n\n## About\n';
		const out = withProviderIds(md, [{ id: 'memory_x', title: 'X' }]);
		assert.equal(
			out,
			'# memory_x\n\nA node that keeps values by\n`session_id`. Pick it for state.\n\nProvider ID in a `.pipe` file: `memory_x`\n\n## About\n',
		);
	});
	it('still stops the summary at a code fence', () => {
		const md = '# t\n\nSummary.\n```json\n{}\n```\n';
		const out = withProviderIds(md, [{ id: 't', title: '' }]);
		assert.equal(out, '# t\n\nSummary.\n\nProvider ID in a `.pipe` file: `t`\n\n```json\n{}\n```\n');
	});
});

describe('stampLastUpdate', () => {
	const D = '2026-07-16';

	it('merges into an existing front-matter block', () => {
		const out = stampLastUpdate('---\ntitle: Hi\n---\n\n# Body\n', D);
		assert.match(out, /^---\ntitle: Hi\nlast_update:\n {2}date: 2026-07-16\n---\n/);
	});

	it('creates a front-matter block when the page has none', () => {
		const out = stampLastUpdate('# Body\n', D);
		assert.match(out, /^---\nlast_update:\n {2}date: 2026-07-16\n---\n\n# Body\n$/);
	});

	// Regression: startsWith('---\n') was false on a CRLF checkout, so a SECOND
	// front-matter block was prepended and `title` fell out into the body.
	it('merges into CRLF front matter rather than prepending a second block', () => {
		const out = stampLastUpdate('---\r\ntitle: Hi\r\n---\r\n\r\n# Body\r\n', D);
		assert.equal((out.match(/^---\r?$/gm) || []).length, 2, 'exactly one front-matter block');
		assert.match(out, /title: Hi/);
		assert.match(out, /date: 2026-07-16/);
		// title must still be inside the front matter, not stranded in the body.
		const fm = /^---\r?\n([\s\S]*?)\r?\n---/.exec(out)[1];
		assert.match(fm, /title: Hi/);
	});

	// The guard reads the front matter only: a `last_update:` line in the body
	// (a YAML code sample) must not cost the page its sitemap date.
	it('stamps a page whose body merely mentions last_update', () => {
		const md = '---\ntitle: T\n---\n\n# T\n\n```yaml\nlast_update:\n  date: 2020-01-01\n```\n';
		assert.match(stampLastUpdate(md, D), /date: 2026-07-16/);
	});

	it('is a no-op when the date is null or a date is already declared', () => {
		assert.equal(stampLastUpdate('# B\n', null), '# B\n');
		const already = '---\nlast_update:\n  date: 2020-01-01\n---\n\n# B\n';
		assert.equal(stampLastUpdate(already, D), already);
	});

	it('does not treat a body horizontal rule as the front-matter close', () => {
		const out = stampLastUpdate('---\ntitle: Hi\n---\n\n# Body\n\n---\n\nmore\n', D);
		const fm = /^---\r?\n([\s\S]*?)\r?\n---/.exec(out)[1];
		assert.match(fm, /last_update/);
		assert.match(fm, /title: Hi/);
	});
});

// The placeholder gate is the guardrail that makes doc moves safe: a doc id is
// the public URL, so a spine id and a file path drifting apart silently
// publishes a "coming soon" page instead of failing.
describe('assertNoUnexpectedPlaceholders', () => {
	const page = (id, extra = {}) => ({ id, route: `/${id}`, title: id, ...extra });

	it('throws for an unexpected placeholder, naming the id and the likely cause', () => {
		const manifest = [page('product/quickstart'), page('product/operate/cloud', { placeholder: true })];
		assert.throws(
			() => assertNoUnexpectedPlaceholders(manifest),
			(err) => {
				assert.match(err.message, /product\/operate\/cloud/);
				assert.match(err.message, /spine/i);
				assert.doesNotMatch(err.message, /quickstart/);
				return true;
			}
		);
	});

	it('names every offender, not just the first', () => {
		const manifest = [page('a/one', { placeholder: true }), page('b/two', { placeholder: true })];
		assert.throws(() => assertNoUnexpectedPlaceholders(manifest), /a\/one[\s\S]*b\/two/);
	});

	it('passes an allowlisted id so intentional stubs need no wholesale opt-out', () => {
		const manifest = [page('product/operate/cloud', { placeholder: true })];
		assert.doesNotThrow(() => assertNoUnexpectedPlaceholders(manifest, ['product/operate/cloud']));
	});

	// Emitted only when the node corpus produced no pages at all (docs-only
	// checkout), which the "Staged N nodes" count already reports — not a desync.
	it('tolerates the structural nodes/example placeholder', () => {
		assert.doesNotThrow(() => assertNoUnexpectedPlaceholders([page('nodes/example', { placeholder: true, node: 'example' })]));
	});

	it('passes a manifest with no placeholder at all', () => {
		assert.doesNotThrow(() => assertNoUnexpectedPlaceholders([page('index'), page('nodes/llm_anthropic')]));
	});

	// A growing allowlist is the failure mode this gate exists to prevent. The
	// content pass (claude/tasks/docs-stub-pages) filled every stub; only the
	// build-time release-notes placeholder legitimately remains.
	it('allowlists only the build-time release-notes placeholder', () => {
		assert.deepEqual(EXPECTED_PLACEHOLDERS, ['support/release-notes']);
	});
});

// gather() itself is exercised end-to-end (not stubbed) against a temp
// project, mirroring llms.test.mjs's temp-project pattern. discoverContributors()
// reads the real (in-process) module registry, but docs:test runs this file via
// a fresh `node --test` subprocess that never calls registry.discover(), so the
// registry is empty here and only the DOCS_ROOT_MOUNTS contributors we're adding
// are exercised — the test stays isolated from the real repo's package mounts.
describe('gather — top-level docs/ root mounts', () => {
	let root;
	let projectRoot;
	let contentDir;
	let manifest;

	before(async () => {
		root = await mkdtemp(path.join(os.tmpdir(), 'rr-gather-'));
		projectRoot = path.join(root, 'project');
		contentDir = path.join(root, 'content');
		const staticDir = path.join(root, 'static');
		await mkdir(path.join(projectRoot, 'docs/public/typescript'), { recursive: true });
		await writeFile(path.join(projectRoot, 'docs/public/typescript/index.md'), '# TypeScript SDK\n\nThe TypeScript client library.\n');
		await writeFile(path.join(projectRoot, 'docs/public/typescript/README.md'), '# Package README\n\nExport source for docs:export, never a site page.\n');
		await writeFile(path.join(projectRoot, 'server.json'), '{"name":"io.example/server","version":"1.2.3"}\n');
		manifest = await gather({ projectRoot, contentStaticDir: path.join(root, 'no-such-static-dir'), contentDir, staticDir });
	});

	after(async () => {
		await rm(root, { recursive: true, force: true });
	});

	it('stages a page for the clients/typescript mount sourced from index.md', async () => {
		const staged = await readFile(path.join(contentDir, 'clients', 'typescript.md'), 'utf8');
		assert.match(staged, /The TypeScript client library\./);
		const entry = manifest.find((m) => m.id === 'clients/typescript');
		assert.ok(entry, 'manifest entry for clients/typescript');
		assert.equal(entry.route, '/clients/typescript');
	});

	it('writes the MCP server card as a copy of the root server.json', async () => {
		const card = await readFile(path.join(root, 'static', '.well-known', 'mcp', 'server-card.json'), 'utf8');
		const serverJson = await readFile(path.join(projectRoot, 'server.json'), 'utf8');
		assert.equal(card, serverJson);
	});

	it('stages no page or route for README.md', async () => {
		// A regressed gather would stage README.md at clients/typescript.md
		// (docIdFor collapses README to the mount id) — the same path the
		// legitimate index.md page occupies — so assert on the staged page's
		// content, not on a clients/typescript/README.md path gather could
		// never produce.
		const staged = await readFile(path.join(contentDir, 'clients', 'typescript.md'), 'utf8');
		assert.doesNotMatch(staged, /Export source for docs:export/, 'README.md content not staged as the mount page');
		const entry = manifest.find((m) => m.source && m.source.endsWith('README.md'));
		assert.equal(entry, undefined, 'no manifest entry sourced from README.md');
	});
});

describe('stampSourcePath', () => {
	// A file inside the repo, so the path comes out repo-relative.
	const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..', 'docs', 'public', 'x.md');
	const REL = 'docs/public/x.md';

	it('creates a front-matter block when the page has none', () => {
		assert.equal(stampSourcePath('# Body\n', SRC), `---\nsource_path: ${REL}\n---\n\n# Body\n`);
	});

	it('merges into an existing front-matter block', () => {
		assert.equal(stampSourcePath('---\ntitle: Hi\n---\n\n# Body\n', SRC), `---\ntitle: Hi\nsource_path: ${REL}\n---\n\n# Body\n`);
	});

	it('is a no-op when the page already declares source_path', () => {
		const already = '---\nsource_path: elsewhere.md\n---\n\n# Body\n';
		assert.equal(stampSourcePath(already, SRC), already);
	});
});

describe('pngSize and sizeExampleImages', () => {
	const repoRoot = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', '..');
	const rawBase = 'https://raw.githubusercontent.com/rocketride-org/rocketride-server/develop';
	const badgeUrl = 'https://img.shields.io/badge/example.pipe-Download-41b6e6?style=for-the-badge';
	let dir;
	let nodeRel;

	// A PNG header is enough: 8-byte signature, then the IHDR chunk with width and height.
	function tinyPng(width, height) {
		const buf = Buffer.alloc(33);
		Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]).copy(buf, 0);
		buf.writeUInt32BE(13, 8);
		buf.write('IHDR', 12, 'latin1');
		buf.writeUInt32BE(width, 16);
		buf.writeUInt32BE(height, 20);
		return buf;
	}

	before(async () => {
		// Inside the checkout (in the ignored .docusaurus folder), so the path relative to it stays relative:
		// on Windows os.tmpdir() can be on another drive, where path.relative returns an absolute path
		const scratch = path.join(repoRoot, 'docs', 'docusaurus', '.docusaurus');
		await mkdir(scratch, { recursive: true });
		dir = await mkdtemp(path.join(scratch, 'rr-png-'));
		nodeRel = path.relative(repoRoot, dir).split(path.sep).join('/');
		await writeFile(path.join(dir, 'example.png'), tinyPng(640, 480));
		await writeFile(path.join(dir, 'notpng.png'), Buffer.from('not a png file at all, just text'));
	});

	after(async () => {
		await rm(dir, { recursive: true, force: true });
	});

	it('reads width and height from the PNG header', () => {
		assert.deepEqual(pngSize(path.join(dir, 'example.png')), { width: 640, height: 480 });
	});

	it('returns null for a missing file or a file that is not a PNG', () => {
		assert.equal(pngSize(path.join(dir, 'missing.png')), null);
		assert.equal(pngSize(path.join(dir, 'notpng.png')), null);
	});

	it('adds width and height to the example image and the Download badge', () => {
		const body = `![Example](${rawBase}/${nodeRel}/example.png)\n\n![Download](${badgeUrl})\n`;
		const out = sizeExampleImages(body, nodeRel);
		assert.ok(out.includes(`<img src="${rawBase}/${nodeRel}/example.png" alt="Example" width="640" height="480" />`));
		assert.ok(out.includes(`<img src="${badgeUrl}" alt="Download" width="212" height="28" />`));
	});

	it('leaves the screenshot as markdown when the PNG is missing, but still sizes the badge', () => {
		const rel = `${nodeRel}/nowhere`;
		const body = `![Example](${rawBase}/${rel}/example.png)\n\n![Download](${badgeUrl})\n`;
		const out = sizeExampleImages(body, rel);
		assert.ok(out.includes(`![Example](${rawBase}/${rel}/example.png)`));
		assert.ok(out.includes('width="212" height="28"'));
	});
});

describe('rewriteExampleRefs', () => {
	const nodeRel = 'nodes/src/nodes/tool_guild';

	it('rewrites relative repo-root .pipe links to GitHub blob URLs instead of leaving relative asset paths', () => {
		const md = 'Example: [`examples/guild-agent.pipe`](../../../../examples/guild-agent.pipe)\n';
		const out = rewriteExampleRefs(md, nodeRel);
		assert.equal(
			out,
			'Example: [`examples/guild-agent.pipe`](https://github.com/rocketride-org/rocketride-server/blob/develop/examples/guild-agent.pipe)\n'
		);
	});

	it('rewrites bare example.png and example.pipe refs and leaves markdown links or out-of-repo paths untouched', () => {
		const md = [
			'![img](example.png)',
			'[pipe](example.pipe)',
			'[doc](../other/README.md)',
			'[dir](../v1.0/)',
			'[outside](../../../../../outside.pipe)',
			'[pinned](../../../../examples/guild-agent.pipe?plain=1#L10)',
			'<img src="../core/icon.svg" />',
		].join('\n');
		const out = rewriteExampleRefs(md, nodeRel);
		assert.match(out, /https:\/\/raw\.githubusercontent\.com\/rocketride-org\/rocketride-server\/develop\/nodes\/src\/nodes\/tool_guild\/example\.png/);
		assert.match(out, /https:\/\/github\.com\/rocketride-org\/rocketride-server\/blob\/develop\/nodes\/src\/nodes\/tool_guild\/example\.pipe/);
		assert.match(out, /\[doc\]\(\.\.\/other\/README\.md\)/);
		assert.match(out, /\[dir\]\(\.\.\/v1\.0\/\)/);
		assert.match(out, /\[outside\]\(\.\.\/\.\.\/\.\.\/\.\.\/\.\.\/outside\.pipe\)/);
		assert.match(out, /\[pinned\]\(https:\/\/github\.com\/rocketride-org\/rocketride-server\/blob\/develop\/examples\/guild-agent\.pipe\?plain=1#L10\)/);
		assert.match(out, /src="https:\/\/raw\.githubusercontent\.com\/rocketride-org\/rocketride-server\/develop\/nodes\/src\/nodes\/core\/icon\.svg"/);
	});
});
