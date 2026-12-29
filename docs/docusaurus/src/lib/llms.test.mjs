import { describe, it, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, rm, mkdir, writeFile, readFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import llms from '../../scripts/lib/llms.js';
import spine from '../../scripts/lib/spine.js';

const { buildIndex, SITE_URL, START_IDS } = llms;
const { allDocIds } = spine;

describe('buildIndex', () => {
	let contentDir;
	let staticDir;

	before(async () => {
		const root = await mkdtemp(path.join(os.tmpdir(), 'rr-llms-'));
		contentDir = path.join(root, 'content');
		staticDir = path.join(root, 'static');
		await mkdir(contentDir, { recursive: true });
		await mkdir(staticDir, { recursive: true });

		await writeFile(path.join(root, 'qs.md'), 'QS BODY');
		await writeFile(path.join(root, 'ca.md'), 'CA BODY');

		const manifest = [
			{ id: 'quickstart', route: '/quickstart', title: 'Quickstart', mdSibling: '/quickstart.md', source: path.join(root, 'qs.md') },
			{ id: 'quickstart/coding-agents', route: '/quickstart/coding-agents', title: 'Coding agents', mdSibling: '/quickstart/coding-agents.md', source: path.join(root, 'ca.md') },
			{ id: 'concepts/pipelines', route: '/concepts/pipelines', title: 'Pipelines', mdSibling: '/concepts/pipelines.md', description: 'A pipeline is a directed graph of nodes.' },
			{ id: 'nodes/webhook', route: '/nodes/webhook', title: 'webhook', mdSibling: '/nodes/webhook.md', node: 'webhook' },
		];
		await writeFile(path.join(contentDir, '.manifest.json'), JSON.stringify(manifest));

		await buildIndex({ contentDir, staticDir });
	});

	after(async () => {
		await rm(path.dirname(contentDir), { recursive: true, force: true });
	});

	it('writes the node catalog landing page listing node entries', async () => {
		const catalog = await readFile(path.join(contentDir, 'nodes', 'index.md'), 'utf8');
		assert.match(catalog, /slug: \/nodes/);
		assert.match(catalog, /\[webhook\]\(\/nodes\/webhook\)/);
	});

	it('writes llms.txt grouping pages under their spine sections', async () => {
		const index = await readFile(path.join(staticDir, 'llms.txt'), 'utf8');
		assert.match(index, /^# RocketRide Documentation/m);
		assert.match(index, /## Get Started/);
		assert.match(index, /## Concepts/);
		// Links are absolute (the llms.txt format specifies URLs) and carry the
		// manifest description when the page has one.
		assert.match(index, /\[Pipelines\]\(https:\/\/docs\.rocketride\.ai\/concepts\/pipelines\.md\): A pipeline is a directed graph of nodes\./);
		// An entry without a description degrades to a bare link, no trailing colon.
		assert.match(index, /\[Quickstart\]\(https:\/\/docs\.rocketride\.ai\/quickstart\.md\)\n/);
		// Get Started section precedes Concepts (spine order)
		assert.ok(index.indexOf('## Get Started') < index.indexOf('## Concepts'));
	});

	it('opens llms.txt with the definition, the about paragraph and the when-to-use list', async () => {
		const index = await readFile(path.join(staticDir, 'llms.txt'), 'utf8');
		const firstSection = index.indexOf('\n## ');
		const header = index.slice(0, firstSection);
		assert.match(header, /^> RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C\+\+, for companies and pro-builders building durable AI at production scale\./m);
		assert.match(header, /^MIT licensed\. /m);
		// The list is free-form text before the first section: llms.txt reads every
		// H2 as a list of links, so it must not have a heading of its own.
		assert.match(header, /^Use RocketRide when:$/m);
		assert.ok(!/^## When to use/m.test(index));
	});

	it('names the hosted MCP command, the rr_ key, the client variable and the address before the first section', async () => {
		const index = await readFile(path.join(staticDir, 'llms.txt'), 'utf8');
		const header = index.slice(0, index.indexOf('\n## '));
		assert.match(header, /^Connect:$/m);
		assert.match(header, /claude mcp add --transport http rocketride --scope user https:\/\/api\.rocketride\.ai\/mcp/);
		assert.match(header, /Authorization: Bearer rr_/);
		assert.match(header, /`ROCKETRIDE_APIKEY` is the client variable/);
		assert.match(header, /reads its own key from `RR_APIKEY`/);
		assert.match(header, /https:\/\/api\.rocketride\.ai`/);
		const full = await readFile(path.join(staticDir, 'llms-full.txt'), 'utf8');
		const fullHeader = full.slice(0, full.indexOf('\n---\n'));
		assert.match(fullHeader, /^Connect:$/m);
		assert.match(fullHeader, /claude mcp add --transport http rocketride --scope user https:\/\/api\.rocketride\.ai\/mcp/);
		assert.match(fullHeader, /Authorization: Bearer rr_/);
		assert.match(fullHeader, /`ROCKETRIDE_APIKEY` is the client variable/);
	});

	it('lists the official identifiers and the agent entry points in llms.txt', async () => {
		const index = await readFile(path.join(staticDir, 'llms.txt'), 'utf8');
		assert.match(index, /github\.com\/rocketride-org\/rocketride-server/);
		assert.match(index, /pip install rocketride/);
		assert.match(index, /rocketride\.io/);
		assert.match(index, /llms-start\.txt/);
		assert.match(index, /https:\/\/docs\.rocketride\.ai\/auth\.md/);
	});

	it('keeps every llms-start.txt id in the spine', () => {
		// A renamed page would otherwise vanish from the bundle without notice.
		// examples/agent-templates arrives with PR #3821; delete it from PENDING once that lands.
		const PENDING = new Set(['examples/agent-templates']);
		const ids = new Set(allDocIds());
		const missing = START_IDS.filter((id) => !ids.has(id) && !PENDING.has(id));
		assert.deepEqual(missing, []);
	});

	it('writes llms-start.txt with only the curated pages', async () => {
		const start = await readFile(path.join(staticDir, 'llms-start.txt'), 'utf8');
		assert.match(start, /^# RocketRide Documentation/m);
		// A lost or emptied curated list must fail here: both pages appear, in list order.
		assert.match(start, /CA BODY/);
		assert.match(start, /QS BODY/);
		assert.ok(start.indexOf('Route: /quickstart/coding-agents') < start.indexOf('Route: /quickstart\n'));
		// Pages outside the curated list (the node catalog, concepts/pipelines) stay out.
		assert.ok(!/Route: \/nodes/.test(start));
		assert.ok(!/Route: \/concepts\/pipelines/.test(start));
	});

	it('writes llms-full.txt with the generated node catalog inlined', async () => {
		const full = await readFile(path.join(staticDir, 'llms-full.txt'), 'utf8');
		assert.match(full, /^# RocketRide Documentation/m);
		assert.match(full, /Route: \/nodes/);
	});

	describe('published .md copies', () => {
		let root;
		let content;
		let stat;
		let twinPath;

		before(async () => {
			root = await mkdtemp(path.join(os.tmpdir(), 'rr-llms-twin-'));
			content = path.join(root, 'content');
			stat = path.join(root, 'static');
			await mkdir(content, { recursive: true });
			await mkdir(stat, { recursive: true });
			const raw = '---\ntitle: Guide\n---\n\nimport Tabs from "@theme/Tabs";\n\n# Guide\n\nBody text.\n';
			const source = path.join(content, 'guide.mdx');
			await writeFile(source, raw);
			await writeFile(path.join(content, '.manifest.json'), JSON.stringify([{ id: 'guide', route: '/guide', title: 'Guide', mdSibling: '/guide.md', source }]));
			twinPath = path.join(stat, 'guide.md');
			await writeFile(twinPath, raw);
			await buildIndex({ contentDir: content, staticDir: stat });
		});

		after(async () => {
			await rm(root, { recursive: true, force: true });
		});

		it('rewrites a raw copy to start with the index line and drop front matter', async () => {
			const twin = await readFile(twinPath, 'utf8');
			assert.ok(twin.startsWith(`> Documentation index for agents: ${SITE_URL}/llms.txt\n`));
			assert.doesNotMatch(twin, /^---$/m);
			assert.doesNotMatch(twin, /title: Guide/);
			assert.match(twin, /Body text\./);
		});

		it('drops import lines from entries whose source is .mdx', async () => {
			const twin = await readFile(twinPath, 'utf8');
			assert.doesNotMatch(twin, /^import /m);
		});

		it('does not add the index line twice on a second run', async () => {
			const first = await readFile(twinPath, 'utf8');
			await buildIndex({ contentDir: content, staticDir: stat });
			const second = await readFile(twinPath, 'utf8');
			assert.equal(second, first);
			assert.equal(second.split('> Documentation index for agents').length - 1, 1);
		});

		it('cleans the page section inside llms-full.txt', async () => {
			const full = await readFile(path.join(stat, 'llms-full.txt'), 'utf8');
			assert.match(full, /Route: \/guide/);
			assert.match(full, /Body text\./);
			assert.doesNotMatch(full, /^import /m);
			assert.doesNotMatch(full, /title: Guide/);
		});
	});

	describe('a fenced example inside a blockquote', () => {
		const example = '> ~~~jsx\n> <Widget />\n> ~~~';
		let root;
		let stat;

		before(async () => {
			root = await mkdtemp(path.join(os.tmpdir(), 'rr-llms-quote-'));
			const content = path.join(root, 'content');
			stat = path.join(root, 'static');
			await mkdir(content, { recursive: true });
			await mkdir(stat, { recursive: true });
			const raw = `---\ntitle: Widgets\n---\n\nimport Widget from "@site/src/Widget";\n\nRender it like this:\n\n${example}\n\n<Widget />\n`;
			const source = path.join(content, 'widgets.mdx');
			await writeFile(source, raw);
			await writeFile(path.join(content, '.manifest.json'), JSON.stringify([{ id: 'widgets', route: '/widgets', title: 'Widgets', mdSibling: '/widgets.md', source }]));
			await writeFile(path.join(stat, 'widgets.md'), raw);
			await buildIndex({ contentDir: content, staticDir: stat });
		});

		after(async () => {
			await rm(root, { recursive: true, force: true });
		});

		it('keeps the complete example in the published .md copy', async () => {
			const twin = await readFile(path.join(stat, 'widgets.md'), 'utf8');
			assert.ok(twin.includes(`Render it like this:\n\n${example}\n`));
			assert.equal(twin.split('<Widget />').length - 1, 1); // the tag outside the example is still dropped
		});

		it('keeps the complete example in llms-full.txt', async () => {
			const full = await readFile(path.join(stat, 'llms-full.txt'), 'utf8');
			assert.ok(full.includes(`Render it like this:\n\n${example}\n`));
			assert.equal(full.split('<Widget />').length - 1, 1);
		});
	});
});

describe('buildIndex Start here section', () => {
	const agentEntry = { id: 'quickstart/coding-agents', route: '/quickstart/coding-agents', title: 'Use RocketRide from a coding agent', mdSibling: '/quickstart/coding-agents.md', description: 'x' };
	const others = [
		{ id: 'quickstart', route: '/quickstart', title: 'Quickstart', mdSibling: '/quickstart.md' },
		{ id: 'concepts/pipelines', route: '/concepts/pipelines', title: 'Pipelines', mdSibling: '/concepts/pipelines.md' },
	];

	async function indexFor(manifest) {
		const root = await mkdtemp(path.join(os.tmpdir(), 'rr-llms-start-'));
		try {
			const contentDir = path.join(root, 'content');
			const staticDir = path.join(root, 'static');
			await mkdir(contentDir, { recursive: true });
			await mkdir(staticDir, { recursive: true });
			await writeFile(path.join(contentDir, '.manifest.json'), JSON.stringify(manifest));
			await buildIndex({ contentDir, staticDir });
			return await readFile(path.join(staticDir, 'llms.txt'), 'utf8');
		} finally {
			await rm(root, { recursive: true, force: true });
		}
	}

	it('puts Start here before Get Started and lists the agent page exactly once', async () => {
		const index = await indexFor([...others, agentEntry]);
		assert.ok(index.includes('## Start here'));
		assert.ok(index.indexOf('## Start here') < index.indexOf('## Get Started'));
		assert.equal(index.split('/quickstart/coding-agents.md').length - 1, 1);
	});

	it('omits the Start here heading when the manifest has no agent entry', async () => {
		const index = await indexFor(others);
		assert.ok(!index.includes('## Start here'));
	});

	it('finds the agent start page among the spine doc ids', async () => {
		// Built from the real spine: if the start id in llms.js and the spine id drift apart, the section disappears.
		const manifest = allDocIds().map((id) => ({ id, route: `/${id}`, title: id, mdSibling: `/${id}.md` }));
		const index = await indexFor(manifest);
		assert.ok(index.includes('## Start here'), 'no spine id matches the start id in llms.js');
	});
});
