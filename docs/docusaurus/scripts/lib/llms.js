/**
 * docs:index — generate the node catalog landing page and the LLM surface.
 *
 *   /nodes            generated catalog of every node page
 *   /llms.txt         per-section index with links to each page's .md sibling
 *   /llms-full.txt    full concatenation of every page's cleaned markdown
 *   /llms-start.txt   the same, for the few pages an agent needs to get started
 *
 * Consumes the manifest that docs:gather persists at <contentDir>/.manifest.json.
 */

const path = require('path');
const { exists, readFile, writeFileEnsure } = require('../../../../scripts/lib');
const { sections, sectionFor } = require('./spine');
const { cleanTwin, INDEX_LINE_PREFIX } = require('./twin');

const SITE_TITLE = 'RocketRide Documentation';
// Opening paragraph and "when to use" list at the top of llms.txt, for agents
// deciding whether RocketRide fits the task.
const SITE_ABOUT =
	'MIT licensed. Run the engine free on your own machine with Docker, the VS Code extension or a native ' +
	'download, or use RocketRide Cloud. Use it from MCP, the CLI, the Python or TypeScript SDK, ' +
	'or the VS Code extension.';
// How to connect, near the top of llms.txt: the hosted MCP command, the key
// format, the client variable and the address, so an agent can connect without
// opening another page. Keep in step with the coding-agents page.
const SITE_CONNECT = [
	'Connect:',
	'',
	'- Hosted MCP server: https://api.rocketride.ai/mcp. Sign in through your browser when your MCP client ' +
		'prompts you. If the client cannot open a browser, send a RocketRide API key (it starts with `rr_`) as ' +
		'`Authorization: Bearer rr_...`. Create the key on the API Keys page of the RocketRide web app.',
	'- Claude Code: run `/mcp` first and use the RocketRide claude.ai connector if it is listed. Otherwise ' +
		'`claude mcp add --transport http rocketride --scope user https://api.rocketride.ai/mcp`, then run `/mcp` to sign in.',
	'- `ROCKETRIDE_APIKEY` is the client variable: the CLI and the Python and TypeScript SDKs ' +
		'send it as the API key. ' +
		'An MCP client sends the key only in the `Authorization` header you configure for it. `ROCKETRIDE_URI` is the engine address: `https://api.rocketride.ai` for RocketRide Cloud ' +
		'or `ws://localhost:5565` for a local engine.',
	'- A self-hosted engine reads its own key from `RR_APIKEY`, not from `ROCKETRIDE_APIKEY`. Setup for Cursor, ' +
		'Codex and a local engine is on the page "RocketRide for coding agents".',
	'- Agent onboarding skill (connect and check, written for a coding agent): https://docs.rocketride.ai/agent-onboarding/SKILL.md',
];
const SITE_WHEN = [
	'Use RocketRide when:',
	'',
	'- You want to build, test and run agents and AI pipelines (LLM calls, RAG, document processing, OCR, ' +
		'PII anonymization) and take them to production.',
	'- You want one runtime you can self-host or run on RocketRide Cloud, used from MCP, the CLI, ' +
		'the Python and TypeScript SDKs, or your IDE.',
	'- You want to run CrewAI, LangChain, LlamaIndex or Deep Agent agents as nodes in one pipeline.',
	'- You want to build AI agents: an agent is a pipeline with an agent node (`agent_rocketride`, ' +
		'or a CrewAI, LangChain, LlamaIndex or Deep Agents node) wired to a model and tools, ' +
		'and agents can call other agents as tools. An `agent_rocketride` node also needs ' +
		'a memory node such as `memory_internal`.',
];
const SITE_DESC =
	'RocketRide is an open source AI meta-harness with an enterprise-grade runtime built on C++, ' +
	'for companies and pro-builders building durable AI at production scale.';
// Official identifiers, so an agent asked about RocketRide by name does not
// guess a look-alike org, repo, branch or package. Keep in step with the
// "Official identifiers" section of the coding-agents page.
const SITE_IDENTITY = [
	'Official identifiers (RocketRide is sometimes written "Rocket Ride"):',
	'',
	'- GitHub: https://github.com/rocketride-org/rocketride-server (organization rocketride-org, default branch develop).',
	'- Packages: `pip install rocketride` on PyPI (Python 3.10 or newer) and `npm install rocketride` on npm.',
	'- Domains: rocketride.ai (site), docs.rocketride.ai (docs), cloud.rocketride.ai (RocketRide Cloud), ' +
		'api.rocketride.ai/mcp (hosted MCP server).',
	'- The open source code lives only in rocketride-org. The domain rocketride.io is not ours.',
];
// How agents read this site. Every page has a Markdown twin; there is no
// content negotiation (the host is static), so the twin is addressed by URL.
const SITE_AGENTS = [
	'For agents:',
	'',
	'- Any page as markdown: drop the trailing slash from its URL and add `.md`, for example ' +
		'https://docs.rocketride.ai/quickstart.md. The home page is https://docs.rocketride.ai/index.md. ' +
		'The links below already point at the copies.',
	'- A smaller bundle of the pages needed to get started: https://docs.rocketride.ai/llms-start.txt. ' +
		'Every page in one file: https://docs.rocketride.ai/llms-full.txt (large).',
	'- Pricing for RocketRide Cloud: https://cloud.rocketride.ai/pricing.',
	'- Agent skills index: https://docs.rocketride.ai/.well-known/agent-skills/index.json.',
	'- How an agent gets and uses a credential: https://docs.rocketride.ai/auth.md.',
];
// Pages in llms-start.txt: quickstart, coding agents, concepts, connect/MCP,
// clients overview, the CLI and the agent templates. Ids missing from the
// manifest are skipped here; llms.test.mjs asserts each one exists in the spine.
const START_IDS = [
	'quickstart/coding-agents',
	'quickstart',
	'quickstart/cli',
	'concepts',
	'clients',
	'connect/mcp/http',
	'connect/cli',
	'examples/agent-templates',
];
// Absolute base for llms.txt links. The llms.txt format specifies URLs, and an
// agent that fetched the file on its own has no base to resolve against.
// Mirrors `url` in docusaurus.config.ts.
const SITE_URL = 'https://docs.rocketride.ai';

// The page written for coding agents. llms.txt lists it first, ahead of the
// spine sections, so an agent that reads only the top of the file lands on it.
const AGENT_START_ID = 'quickstart/coding-agents';

// One-line description per node type (category label from gather.js
// NODE_CATEGORIES). Used to annotate each heading in the catalog. A label with
// no entry falls back to a generic line.
const CATEGORY_DESCRIPTIONS = {
	Sources: 'Bring data into a pipeline: webhooks, chat, file and database readers, and cloud connectors.',
	LLMs: 'Call large language models for generation, chat, summarization, and reasoning across many providers.',
	'Vision & Image':
		'Analyze and transform images: vision models, OCR, thumbnails, cleanup, and accessibility descriptions.',
	Audio: 'Work with audio: transcription, text-to-speech, and playback.',
	Video: 'Process video: frame extraction, embeddings, and video understanding.',
	Text: 'Operate on text: summarization, extraction, named-entity recognition, and anonymization.',
	Embeddings: 'Turn text, images, or video into vectors for semantic search and retrieval.',
	Rerank: 'Reorder retrieved results by relevance to a query.',
	Search: 'Query external search providers and the web.',
	'Vector Stores': 'Store and query embeddings for retrieval: Qdrant, Pinecone, Milvus, Chroma, and more.',
	Databases: 'Read from and write to relational and graph databases.',
	Memory: 'Persist and recall conversational or working state across runs.',
	Agents: 'Autonomous nodes that plan and call tools to accomplish a goal.',
	Tools: 'Capabilities an agent or pipeline can invoke: HTTP, shell, code execution, and external APIs.',
	Preprocessors: 'Prepare and chunk data before embedding or model calls.',
	Data: 'Extract, shape, and route structured data within the pipeline.',
	Guardrails: 'Validate and constrain inputs and outputs for safety and policy.',
	Outputs: 'Send results out of the pipeline: responses, files, and external systems.',
	Infrastructure: 'Plumbing that supports execution rather than transforming data.',
	Other: 'Nodes that do not fall into a single category above.',
};

// The /nodes page's meta description (70 to 160 characters): the generated
// page has no source file to carry front matter, so it is set here.
const NODES_DESCRIPTION =
	'Reference for every RocketRide node: what a node is, how the engine loads and runs it, ' +
	'and the full catalog grouped by type.';

// Authored prose that frames the generated catalog. The node list itself is
// generated from the manifest so it never drifts from the shipped nodes.
const OVERVIEW_INTRO = [
	'Nodes are the building blocks of a RocketRide pipeline. A [pipeline](/concepts/pipelines)',
	'is a directed graph, and each node is one component that does one job: call a model,',
	'embed text, query a vector store, parse a document, or run a tool. You wire nodes',
	'together and the [engine](/concepts/runtime-engine) runs them.',
	'',
	'This page explains how a node is structured on disk and how the runtime loads and',
	'executes it, then catalogs every node that ships with the toolchain, grouped by type.',
	'For agents that loop, keep state between runs or wait for a person, see',
	'[Human approval and review loops](/guides/human-in-the-loop).',
].join('\n');

const ANATOMY_PROSE = [
	'## Anatomy of a node',
	'',
	'Each built-in node is a directory under `nodes/src/nodes/<name>/`. A node is its',
	'service manifest plus an implementation and its documentation:',
	'',
	'```',
	'nodes/src/nodes/llm_openai/',
	'  services.json     # the manifest: identity, class type, capabilities, config schema',
	'  IGlobal.py        # node-level lifecycle: config validation, dependency loading',
	'  IInstance.py      # per-instance behaviour: what the node does each invocation',
	'  *_client.py       # provider/client implementation detail',
	'  requirements.txt  # Python dependencies, installed on demand',
	'  <name>.svg        # canvas icon',
	"  README.md         # co-located documentation (rendered as this node's page)",
	'```',
	'',
	'The **`services.json`** manifest is the contract the engine reads. Its key fields:',
	'',
	'| Field | Purpose |',
	'| --- | --- |',
	'| `title` | Display name on the canvas and in this catalog. |',
	"| `protocol` | The node's URL scheme, e.g. `rocketride.llm_openai://`. |",
	'| `classType` | The kind of work the node does (`llm`, `store`, `tool`, …). ' +
		'Governs how it wires into the graph. |',
	'| `capabilities` | Flags that change engine behaviour, e.g. `invoke`. |',
	'| `register` | How the engine registers the node: `filter` (transforms data in the graph) ' +
		'or `endpoint` (an edge connector). |',
	'| `node` / `path` | The runtime (`python`) and module (`nodes.llm_openai`) the engine instantiates. |',
	'| `prefix` | Prefix swapped when converting between URLs and module paths. |',
	'| `description` | Prose shown in the editor. |',
	'| `config` | The configuration schema: the fields a pipeline author fills in. |',
	'',
	"A node's public contract is its `classType`, config schema, and the input/output",
	'lanes it supports. The [pipeline JSON reference](/reference/pipeline-reference) documents how a',
	'node is referenced from a `.pipe` file (`id`, `provider`, `config`, `input`).',
].join('\n');

const RUNTIME_PROSE = [
	'## How the runtime runs a node',
	'',
	'1. **Discovery & registration.** On startup the engine scans every `services*.json`',
	'   and registers a factory keyed by `protocol`/`prefix`. The `register` value decides',
	'   whether the node is a `filter` in the graph or an `endpoint` connector at its edge.',
	'2. **Instantiation.** When a pipeline references a provider, the engine instantiates',
	'   the implementation named by `node` and `path`. `IGlobal` runs once per node',
	'   definition (it validates `config` and loads `requirements.txt` on demand);',
	'   `IInstance` carries the per-invocation behaviour.',
	'3. **Wiring.** The `classType` determines how the node connects. Data nodes exchange',
	'   data through **lanes**; `agent`, `tool`, `llm`, and `memory` nodes participate in',
	'   **control** connections (see [Agents & tools](/concepts/agents-tools-skills)).',
	'4. **Execution.** The engine drives the graph from sources to targets, passing each',
	"   node's output along its lanes. `capabilities` flags toggle engine features such as",
	'   `invoke`. See the [execution model](/concepts/execution-model) for how data flows.',
	'',
	'Because behaviour lives in `provider` + `config`, swapping which model or store a',
	'pipeline uses is a config edit, not a code change.',
].join('\n');

/**
 * Escape a value for a Markdown table cell: collapse newlines to spaces and
 * escape pipe characters so a stray `|` or line break in a title/description
 * cannot break the column layout.
 * @param {unknown} value - raw cell value.
 * @return {string} a single-line, pipe-safe string.
 */
function tableCell(value) {
	return String(value ?? '')
		.replace(/\r?\n/g, ' ')
		.replace(/\|/g, '\\|')
		.trim();
}

/**
 * Render the generated node catalog page: authored framing prose followed by a
 * per-category Markdown table of every node (linked title + description).
 * @param {Array<object>} nodes - manifest node entries (title, route, description, category).
 * @return {string} the full Markdown document for the /nodes overview page.
 */
function nodeCatalogMarkdown(nodes) {
	// Title comes from front matter (theme renders it); no body H1 to avoid a
	// duplicate heading. Authored prose frames a catalog that is generated from
	// the manifest and grouped by category to match the sidebar dropdown.
	const lines = [
		'---',
		'title: "RocketRide nodes: models and tools"',
		'sidebar_label: Overview',
		`description: "${NODES_DESCRIPTION}"`,
		'slug: /nodes',
		'sidebar_position: 0',
		'---',
		'',
	];
	if (!nodes.length) {
		lines.push('_No node documentation has been migrated yet._', '');
		return lines.join('\n');
	}
	const groups = new Map(); // category label -> { order, items }
	for (const n of nodes) {
		const label = n.category || 'Other';
		if (!groups.has(label)) groups.set(label, { order: n.categoryOrder ?? 999, items: [] });
		groups.get(label).items.push(n);
	}
	const ordered = [...groups.entries()].sort((a, b) => a[1].order - b[1].order || a[0].localeCompare(b[0]));

	lines.push(OVERVIEW_INTRO, '');
	lines.push(ANATOMY_PROSE, '');
	lines.push(RUNTIME_PROSE, '');
	lines.push('## Node types', '');
	lines.push(
		`${nodes.length} nodes across ${ordered.length} types. Every node declares a`,
		'class type in its manifest; the catalog below is grouped by it.',
		''
	);
	for (const [label, group] of ordered) {
		lines.push(`### ${label}`, '');
		lines.push(CATEGORY_DESCRIPTIONS[label] || `${label} nodes.`, '');
		lines.push('| Node | Description |');
		lines.push('| --- | --- |');
		for (const n of group.items.sort((a, b) => a.title.localeCompare(b.title))) {
			lines.push(`| [${tableCell(n.title)}](${n.route}) | ${tableCell(n.description)} |`);
		}
		lines.push('');
	}
	return lines.join('\n');
}

/** Order manifest entries by spine section, then by route. */
function ordered(manifest) {
	const order = sections().map((s) => s.label);
	return [...manifest].sort((a, b) => {
		const sa = order.indexOf(sectionFor(a.id));
		const sb = order.indexOf(sectionFor(b.id));
		if (sa !== sb) return sa - sb;
		return a.route.localeCompare(b.route);
	});
}

function llmsIndex(manifest) {
	const lines = [
		`# ${SITE_TITLE}`,
		'',
		`> ${SITE_DESC}`,
		'',
		SITE_ABOUT,
		'',
		...SITE_CONNECT,
		'',
		...SITE_WHEN,
		'',
		...SITE_IDENTITY,
		'',
		...SITE_AGENTS,
		'',
	];
	const order = sections().map((s) => s.label);
	const bySection = new Map();
	const entryLine = (e) => `- [${e.title}](${SITE_URL}${e.mdSibling})${e.description ? `: ${e.description}` : ''}`;
	const start = manifest.find((e) => e.id === AGENT_START_ID);
	if (start) lines.push('## Start here', '', entryLine(start), '');
	for (const e of manifest) {
		if (e === start) continue;
		const sec = sectionFor(e.id);
		if (!bySection.has(sec)) bySection.set(sec, []);
		bySection.get(sec).push(e);
	}
	for (const label of [...order, 'Other']) {
		const entries = bySection.get(label);
		if (!entries || !entries.length) continue;
		lines.push(`## ${label}`, '');
		for (const e of entries.sort((a, b) => a.route.localeCompare(b.route))) {
			lines.push(entryLine(e));
		}
		lines.push('');
	}
	return lines.join('\n');
}

async function llmsFull(manifest, generated, onlyIds) {
	const parts = [
		`# ${SITE_TITLE}`,
		'',
		`> ${SITE_DESC}`,
		'',
		SITE_ABOUT,
		'',
		...SITE_CONNECT,
		'',
		...SITE_WHEN,
		'',
	];
	// A curated variant keeps the order of onlyIds, so the start page comes first.
	let list = ordered(manifest);
	if (onlyIds) {
		list = onlyIds.map((id) => manifest.find((e) => e.id === id)).filter(Boolean);
	}
	for (const e of list) {
		let content = generated.get(e.id);
		if (content == null && e.source && (await exists(e.source))) content = await readFile(e.source);
		if (content == null) continue;
		// The heading above already carries the title, so cleanTwin must not add it again.
		const clean = cleanTwin(String(content), { mdx: /\.mdx$/i.test(e.source || ''), addTitle: false });
		parts.push('', '---', '', `# ${e.title}`, '', `Route: ${e.route}`, '', clean.trim(), '');
	}
	return parts.join('\n');
}

/**
 * @param {object} args
 * @param {string} args.contentDir
 * @param {string} args.staticDir
 * @param {object} [args.task]
 */
async function buildIndex({ contentDir, staticDir, task }) {
	const manifestPath = path.join(contentDir, '.manifest.json');
	const manifest = (await exists(manifestPath)) ? JSON.parse(await readFile(manifestPath)) : [];

	// Generated content kept in memory so llms-full can include it.
	const generated = new Map();

	// Node catalog -> overwrite the gather placeholder + add to the manifest.
	const nodes = manifest.filter((e) => e.node);
	const catalog = nodeCatalogMarkdown(nodes);
	await writeFileEnsure(path.join(contentDir, 'nodes', 'index.md'), catalog);
	await writeFileEnsure(path.join(staticDir, 'nodes.md'), catalog);
	const withCatalog = manifest.filter((e) => e.id !== 'nodes');
	withCatalog.push({ id: 'nodes', route: '/nodes', title: 'Overview', mdSibling: '/nodes.md' });
	generated.set('nodes', catalog);

	// Rewrite every `.md` twin as clean markdown that points back at llms.txt.
	// docs:gather and docs:release-notes wrote them raw; doing it here covers
	// every writer (pages, node READMEs, placeholders, generated pages) once.
	for (const e of withCatalog) {
		const twin = path.join(staticDir, e.mdSibling);
		if (!(await exists(twin))) continue;
		const raw = await readFile(twin);
		if (raw.startsWith(INDEX_LINE_PREFIX)) continue; // already rewritten
		const mdx = /\.mdx$/i.test(e.source || '');
		await writeFileEnsure(twin, cleanTwin(raw, { mdx, indexUrl: `${SITE_URL}/llms.txt` }));
	}

	await writeFileEnsure(path.join(staticDir, 'llms.txt'), llmsIndex(withCatalog));
	await writeFileEnsure(path.join(staticDir, 'llms-full.txt'), await llmsFull(withCatalog, generated));
	await writeFileEnsure(path.join(staticDir, 'llms-start.txt'), await llmsFull(withCatalog, generated, START_IDS));

	if (task) task.output = `Indexed ${withCatalog.length} pages (${nodes.length} nodes)`;
}

module.exports = { buildIndex, SITE_URL, START_IDS };
