// One journey per promise in plan section 5 (claude/tasks/mcp-redesign/plan.md, "Promises").
// built(ctx) returns null when the feature exists, else the observed reason it does not.
// A journey whose feature exists but whose body is still `unwritten` fails: the piece that
// builds the feature writes the body from its features/*.md recipe in the same change.
import fs from 'node:fs';
import path from 'node:path';
import * as today from './today.mjs';
import * as redesign from './redesign.mjs';
import * as pipes from './pipes.mjs';
import * as search from './search.mjs';
import { conformance } from './conformance.mjs';
import * as system from './system.mjs';
import { uploads } from './uploads.mjs';

const REDESIGN = ['search', 'execute_read', 'execute_write', 'execute_destructive', 'upload_file'];

export const has = {
	surface: (ctx, engine = 'saas') =>
		ctx.surfaces[engine] === 'redesign'
			? null
			: `tools/list on the ${engine} engine is the ${ctx.surfaces[engine]} surface (${ctx.tools[engine].length} tools); ${REDESIGN.filter((t) => !ctx.tools[engine].includes(t)).join(', ')} not listed`,
	file: (ctx, rel) => (fs.existsSync(path.join(ctx.worktree, rel)) ? null : `${rel} does not exist`),
	text: (ctx, rel, needle, missing) => {
		const file = path.join(ctx.worktree, rel);
		return fs.existsSync(file) && fs.readFileSync(file, 'utf8').includes(needle) ? null : missing;
	},
	all: (...reasons) => reasons.filter(Boolean).join('; ') || null,
};

const unwritten = (piece, feature) => async (ctx) => {
	ctx.check('journey body written', false, `the feature is detected but this journey's body is not written; piece ${piece} writes it from features/${feature}`);
};

const TABLE = 'packages/client-common/operations.yaml';
const SEARCH = 'packages/ai/src/ai/modules/mcp/tools/search.py';
// Pipes in search arrive with piece 4e, when search calls the catalog command.
const searchesPipes = (c) => has.text(c, SEARCH, 'rrext_public_catalog', `${SEARCH} does not call the catalog command (rrext_public_catalog), so search finds no pipes yet`);
// Piece 6 makes the upload route write into the store with the Store's streaming writes.
// The catalog command's search mode (piece 4c): who may find which pipe.
const catalogSearches = (c) => has.file(c, 'packages/ai/src/ai/modules/task/catalog_search.py');
const uploadsToStore = (c) => has.text(c, 'packages/ai/src/ai/modules/mcp/apps.py', 'open_write', 'the upload route in apps.py does not write into the store (no open_write), so uploads still go into a run');

export const JOURNEYS = [
	{ id: 'p01-five-tools', feature: 'tools.md', pieces: '2', promise: 'Only the 5 tools are listed. An old tool name returns an error that points to `search`.', built: (c) => has.surface(c), run: redesign.fiveTools },
	{ id: 'p02-execute-split', feature: 'tools.md', pieces: '1, 2', promise: 'Each of the 120 functions runs only through the tool for its kind, except `deploy.run` and the calls that arm a schedule, which follow the deployed pipe\'s permission (p03). The wrong tool returns an error naming the right one.', built: (c) => has.all(has.surface(c), has.file(c, TABLE)), run: redesign.executeSplit },
	{ id: 'p03-pipe-permission', feature: 'pipes.md', pieces: '3, 5', promise: 'A pipe runs only through the execute tool for its permission, the most permissive of its nodes\'. A node with no permission counts as destructive. The wrong tool returns an error naming the right one, and a destructive pipe asks first.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/mcp/runs.py'), has.file(c, 'nodes/test/test_permission.py')), run: pipes.pipePermission },
	{ id: 'p04-node-permission', feature: 'pipes.md', pieces: '3', promise: 'Every node shipped with the engine declares its permission.', built: (c) => has.file(c, 'nodes/test/test_permission.py'), run: redesign.nodePermission },
	{ id: 'p05-search-params', feature: 'search.md', pieces: '3, 4e', promise: 'Search shows each pipe\'s execute tool and the parameters the model may set, with name, type, default and description. Any other parameter is refused.', built: (c) => has.all(has.surface(c), searchesPipes(c)), run: search.searchParams },
	{ id: 'p06-asks', feature: 'tools.md', pieces: '2', promise: 'Destructive calls, and changes at `@org` or `@public`, ask first in apps that support it. Declining stops the call.', built: (c) => has.all(has.surface(c), has.file(c, TABLE)), run: redesign.asks },
	{ id: 'p07-search-visibility', feature: 'search.md', pieces: '4c, 4e', promise: 'Search never returns a pipe the caller can\'t see, including in counts. That includes pipes outside a scoped API key and pipes that stopped serving after they were indexed.', built: (c) => has.all(has.surface(c), catalogSearches(c)), run: search.searchVisibility },
	{ id: 'p08-retrieval-scores', feature: 'search.md', pieces: 'out for now', promise: 'Search retrieval is scored each release: hit rate at 3, recall at 10, MRR and nDCG at 10, plus no-answer questions, across keyword, meaning and merged. A drop from the last release is flagged. Functions still rank in the top 3 with 10,000 pipes in the index.', built: (c) => has.all(has.surface(c), has.file(c, '.claude/skills/verify-rocketride-mcp/retrieval/functions.jsonl'), 'the release check runs on staging with 10,000 seeded pipes (build.md, "Out for now"); the local, preliminary scores are `rrv scores` (p08-local), not a journey'), run: unwritten('(not scheduled)', 'search.md') },
	{ id: 'p09-index-lifecycle', feature: 'search.md', pieces: '4d', promise: 'Publishing a pipe makes it findable. Editing its README updates it. Removing the pipe, or switching off the version that serves it, takes it out.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/task/search_index.py')), run: search.indexLifecycle },
	{ id: 'p10-index-retry', feature: 'search.md', pieces: '4d', promise: 'A publish that fails to index is retried, and a failure that persists is logged. A re-index command rebuilds the index.', built: (c) => has.file(c, 'packages/ai/src/ai/modules/task/search_index.py'), run: search.indexRetry },
	{ id: 'p11-monitor-events', feature: 'pipes.md', pieces: '1, 2', promise: '`monitor` reports a finished run from events, with no polling loop in our code.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/mcp/functions.py')), run: redesign.monitorEvents },
	{ id: 'p12-readme-rule', feature: 'publishing.md', pieces: '4f', promise: 'A pipe version without a real README can\'t go live. Pipes already live without one stay live but out of search.', built: today.readmeRuleBuilt, run: today.readmeRule },
	{ id: 'p13-pipe-by-address', feature: 'pipes.md', pieces: '5', promise: 'A pipe runs by address with text, stored files and its exposed parameters.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/mcp/runs.py')), run: pipes.pipeByAddress },
	{ id: 'p14-long-run', feature: 'pipes.md', pieces: '5', promise: 'A run longer than 45 seconds finishes in every app: as a task in Claude web, and through `monitor` and `fs_read` in ChatGPT.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/mcp/runs.py')), run: pipes.longRun },
	{ id: 'p15-uploads', feature: 'uploads.md', pieces: '6', promise: 'A file of up to 500 MB reaches the store through each route. Each link works once, for one hour, for one path. The dropper shows the saved path when the app already sent the file.', built: (c) => has.all(has.surface(c), has.file(c, 'packages/ai/src/ai/modules/mcp/tools/upload.py'), uploadsToStore(c)), run: uploads },
	{ id: 'p16-result-shapes', feature: 'tools.md', pieces: '2', promise: 'Results over 40,000 characters are cut, with instructions for getting the rest. Errors carry a hint, and argument errors include the schema. Untrusted content is marked.', built: (c) => has.all(has.surface(c), has.file(c, TABLE)), run: redesign.resultShapes },
	{ id: 'p17-call-log', feature: 'tools.md', pieces: '2', promise: 'Every call is logged with its user, team, tool and outcome.', built: (c) => has.all(has.surface(c), has.file(c, TABLE)), run: redesign.callLog },
	{ id: 'p18-runs-isolation', feature: 'rights.md', pieces: 'today', promise: 'One user, team or org can\'t reach another\'s runs.', built: () => null, run: today.runsIsolation },
	{ id: 'p19-conformance', feature: 'conformance.md', pieces: 'today', promise: 'The server passes the MCP conformance suite.', built: () => null, run: conformance },
	{ id: 'p20-real-apps', feature: 'conformance.md', pieces: 'out for now', promise: 'The server works end to end in real apps.', built: () => 'Manufact is out for now (build.md, "Out for now"), and hosted apps need a public address and sign-in, so they stay manual checks for Dylan (build.md, Proof)', run: unwritten('(not scheduled)', 'conformance.md') },
	{ id: 'p21-rights-unchanged', feature: 'rights.md', pieces: 'today', promise: 'Must not break: rights don\'t change. Anything the account check refused before, it still refuses.', built: () => null, run: today.rightsUnchanged },
	{ id: 'p22-self-hosted', feature: 'search.md', pieces: '2, 4e', promise: 'Must not break: self-hosted engines serve the same tools, with keyword search over functions and their own pipes.', built: (c) => has.all(has.surface(c, 'oss'), has.file(c, SEARCH)), run: redesign.selfHosted },
	{ id: 'p23-publish-still-works', feature: 'publishing.md', pieces: 'today', promise: 'Must not break: publishing a pipe with a README still works in the browser, CLI and SDK.', built: () => null, run: today.publishStillWorks },
];

// Not promises: checks that the system each later piece needs is really there.
export const SYSTEM_CHECKS = [
	{ id: 's1-dropper-host', feature: 'uploads.md', what: 'The dropper widget renders in an MCP Apps host (ext-apps AppBridge) from a real tool result, with screenshots', run: system.dropperHost },
	{ id: 's2-vector-store', feature: 'search.md', what: 'A SaaS pipeline embeds text with the local model and writes and reads pgvector through the broker', run: system.vectorStore },
];
