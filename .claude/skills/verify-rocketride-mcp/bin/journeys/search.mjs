// Search journeys. p05 finds a published pipe through the search tool and runs it from the hit.
// p07 drives the catalog command's search mode (piece 4c) and the search tool (piece 4e) as each
// fixture caller. p09 and p10 drive the engine's index updates (piece 4d) through real deploy
// changes and the re-index command.
import fs from 'node:fs';
import path from 'node:path';
import { cleanEnv, engineOf, saasEnv, searchPipes } from '../lib/launch.mjs';
import { instancePaths } from '../lib/instance.mjs';
import { run, sleep } from '../lib/proc.mjs';
import { echoPipe } from './context.mjs';
import { loadTable, opsFor } from './ops.mjs';
import { writeReadmePipe } from './today.mjs';

const PY = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'py');
const VECTOR_NODE = 'rocketride_vector_1';
// catalog_search.FUNCTIONS_AUDIENCE: the audience every function row is indexed under.
const FUNCTIONS = '@functions';
// How long an index update may take to show: its tries span about 31 s (search_index.ATTEMPTS, BACKOFF).
const UPDATE_WINDOW_MS = 90000;

// Polls test() until it returns a truthy value or the window ends; a throw counts as not yet.
async function until(test, { timeoutMs = UPDATE_WINDOW_MS, intervalMs = 2000 } = {}) {
	const end = Date.now() + timeoutMs;
	let last;
	for (;;) {
		try {
			last = await test();
			if (last) return { ok: true, value: last };
		} catch (e) {
			last = e.message;
		}
		if (Date.now() > end) return { ok: false, value: last };
		await sleep(intervalMs);
	}
}

// The index as RocketRide reads it through the index pipeline's vector node.
function indexOf(ctx, pipes) {
	const tool = async (name, input) => {
		const [r] = await ctx.sdk('rocketride', [{ method: 'tool', kwargs: { tool: name, address: pipes.index, node_id: VECTOR_NODE, input } }]);
		if (!r.ok) throw new Error(r.error);
		return r.result;
	};
	return {
		// A row's text, or null when the index holds no row with this id.
		text: async (id) => {
			const r = await tool('get', { object_id: id });
			return r?.success === false ? null : (r?.chunks ?? []).map((c) => c.content).join('\n');
		},
		ids: async (parent) => {
			const out = [];
			for (;;) {
				const r = await tool('list_documents', { parent, offset: out.length, limit: 1000 });
				out.push(...(r?.documents ?? []).map((d) => d.object_id));
				if (!r?.has_more || !(r?.documents ?? []).length) return out;
			}
		},
	};
}

// Whether the catalog command's search finds this pipe for this caller.
async function finds(ctx, who, query, pipe) {
	const [r] = await ctx.sdk(who, [{ command: 'rrext_public_catalog', args: { kind: 'search', query, count: 20 } }]);
	if (!r.ok) throw new Error(r.error);
	return (r.result?.results ?? []).some((hit) => hit.kind === 'pipe' && hit.pipe === pipe);
}

// Every audience holds one pipe whose README shares a word new to this run. The engine's index
// trigger is piece 4d, so the rows go straight into the index through index.pipe, as RocketRide.
// Each caller's search must return exactly what it can reach, in the list and in its count, through
// the catalog command and then through the search tool.
export async function searchVisibility(ctx) {
	const pipes = searchPipes(ctx.state, ctx.fixtures);
	if (!ctx.check('the instance deployed the search pipelines in RocketRide\'s org', pipes, pipes ? `${pipes.search}, ${pipes.index}` : 'the SaaS source has no apps/mcp-search')) return;
	const { A, B } = ctx.fixtures.orgs;
	const word = `rrv${crypto.randomUUID().slice(0, 8)}`;
	const sdk1 = async (who, method, args = [], kwargs = {}) => (await ctx.sdk(who, [{ method, args, kwargs }]))[0];
	const audience = {
		me: `=user/${ctx.fixtures.users.alice.userId}`,
		alpha: `=team/${A.teams.alpha.teamId}`,
		beta: `=team/${A.teams.beta.teamId}`,
		org: `=org/${A.orgId}`,
		off: `=org/${A.orgId}`,
		gamma: `=team/${B.teams.gamma.teamId}`,
		public: '@public',
	};
	const readme = (key) => `# RRV ${key}\n\nSorts ${word} ledgers for the ${key} audience. Published by verify-rocketride-mcp.\n`;

	const project = {};
	const publish = async (who, dev, key, target) => {
		const pipe = writeReadmePipe(path.join(ctx.scratch, key), `rrv search ${key}`, readme(key), dev);
		const r = await sdk1(who, 'deploy.add_pipe', [pipe.file], { deploy_to: target, comment: 'rrv search' });
		ctx.check(`${who} publishes "${key}" with its README to ${target ?? 'no audience yet'} (SDK)`, r.ok, r.error ?? `version ${r.result?.artifact?.version}`);
		project[key] = pipe.project;
	};
	await publish('alice', A.developerId, 'me', '@me');
	await publish('alice', A.developerId, 'alpha', '@Alpha');
	await publish('alice', A.developerId, 'org', '@org');
	await publish('alice', A.developerId, 'off', '@org');
	await publish('bob', A.developerId, 'beta', '@Beta');
	await publish('carol', B.developerId, 'gamma', '@Gamma');
	await publish('alice', A.developerId, 'public', null);
	const [submit] = await ctx.sdk('alice', [{ method: 'submit_app', args: [project.public, 1] }]);
	const [approve] = await ctx.sdk('root', [{ command: 'rrext_app', args: { subcommand: 'admin_approve', appId: project.public, version: 1 } }]);
	const toPublic = await opsFor(ctx, await ctx.as('alice'))('deploy.deploy', { project_id: project.public, version: 1, team_id: '@public' });
	ctx.check('alice\'s reviewed version goes live at @public (SDK review, MCP deploy.deploy)', submit.ok && approve.ok && !toPublic.error, submit.error ?? approve.error ?? toPublic.message ?? 'live');

	// One row per publication, a row for a pipe that no longer exists, and a function row.
	const gone = `${A.developerId}.${crypto.randomUUID()}`;
	const rows = [
		...Object.keys(audience).map((key) => ({ id: `pipe:${project[key]}|${audience[key]}`, parent: audience[key], text: readme(key) })),
		{ id: `pipe:${gone}|${audience.org}`, parent: audience.org, text: readme('gone') },
		{ id: 'function:fs_read', parent: FUNCTIONS, text: `fs_read: read a ${word} ledger file from your store.` },
	];
	const seeded = await ctx.sdk('rocketride', rows.map((row) => ({ method: 'submit', kwargs: { name: pipes.index, data: row.text, objinfo: { name: row.parent, objectId: row.id }, mimetype: 'text/plain' } })));
	ctx.check(`RocketRide indexes ${rows.length} rows through index.pipe (SDK submit by address)`, seeded.every((r) => r.ok), seeded.map((r) => r.error).filter(Boolean).join('; ') || 'indexed');
	const indexToken = seeded[0]?.result?.token;
	const indexed = async (parent) => {
		const r = await sdk1('rocketride', 'tool', [], { tool: 'list_documents', token: indexToken, node_id: VECTOR_NODE, input: { parent, offset: 0, limit: 1000 } });
		return (r.result?.documents ?? []).map((d) => d.object_id);
	};

	// Meaning search also finds earlier runs' near-identical READMEs on a kept instance. Those
	// hits must be pipes the caller reaches: each must be in the caller's own Catalog.
	const catalogOf = async (who) => {
		const out = new Set();
		for (let offset = 0; ; offset += 100) {
			const [r] = await ctx.sdk(who, [{ command: 'rrext_public_catalog', args: { kind: 'app', offset, limit: 100 } }]);
			for (const entry of r.result?.apps ?? []) if (entry.kind === 'pipe') out.add(entry.pipe);
			if (!r.ok || offset + 100 >= (r.result?.total ?? 0)) return out;
		}
	};
	// The catalog command through the SDK, or the search tool through MCP. A catalog pipe hit names
	// its address in `pipe`; a tool pipe hit in `name`. The tool's count is its list's length.
	const sessions = {};
	const ask = {
		catalog: async (who, args) => {
			const [r] = await ctx.sdk(who, [{ command: 'rrext_public_catalog', args: { kind: 'search', query: word, count: 20, ...args } }]);
			return { ok: r.ok, hits: r.result?.results ?? [], count: r.result?.count, match: r.result?.match, error: r.error };
		},
		tool: async (who, args) => {
			sessions[who] ??= await ctx.as(who);
			const r = await ctx.call(sessions[who], 'search', { query: word, count: 20, ...args });
			const hits = r.body?.results ?? [];
			return { ok: !r.error, hits, count: hits.length, error: r.error ? JSON.stringify(r.body).slice(0, 300) : undefined };
		},
	};
	const search = async (who, args = {}, via = 'catalog') => {
		const r = await ask[via](who, args);
		const addressOf = (hit) => hit.pipe ?? hit.name;
		const keyOf = (hit) => (hit.kind === 'function' ? (hit.name === 'fs_read' ? 'fs_read' : null) : Object.keys(project).find((k) => project[k] === addressOf(hit)));
		const found = r.hits.map((hit) => keyOf(hit) ?? addressOf(hit));
		const others = r.hits.filter((hit) => hit.kind === 'pipe' && !keyOf(hit)).map(addressOf);
		const catalog = others.length ? await catalogOf(who) : new Set();
		const stray = others.filter((pipe) => !catalog.has(pipe));
		const ours = r.hits.map(keyOf).filter(Boolean).sort();
		return { ...r, found, ours, others, stray };
	};
	const sees = async (who, expected, label = '', via = 'catalog') => {
		const r = await search(who, {}, via);
		const want = [...expected].sort();
		ctx.check(
			`${who}${label} finds exactly ${want.join(', ')} of this run's rows, any earlier pipe it finds is in its own Catalog, and the count is the list's length${via === 'tool' ? ' (MCP search)' : ''}`,
			r.ok && (via === 'tool' || r.match === 'hybrid') && JSON.stringify(r.ours) === JSON.stringify(want) && r.stray.length === 0 && r.count === r.found.length,
			r.error ?? `${r.match ?? 'tool'}: ${r.ours.join(', ')}; earlier pipes ${r.others.length} (outside its Catalog: ${r.stray.join(', ') || 'none'}); count ${r.count} of ${r.found.length}`,
		);
		return r;
	};

	const before = {
		alice: ['fs_read', 'me', 'alpha', 'beta', 'org', 'off', 'public'],
		bob: ['fs_read', 'beta', 'org', 'off', 'public'],
		carol: ['fs_read', 'gamma', 'public'],
		alice_alpha: ['fs_read', 'me', 'alpha', 'org', 'off', 'public'],
		root: ['fs_read', 'public'],
	};
	const results = {};
	for (const [who, expected] of Object.entries(before)) results[who] = await sees(who, expected);

	const three = await search('alice', { count: 3 });
	ctx.check('count 3 gives alice exactly 3 hits, each one she can reach', three.ok && three.count === 3 && three.found.length === 3 && three.ours.every((k) => before.alice.includes(k)) && three.stray.length === 0, three.error ?? `${three.found.join(', ')} (count ${three.count})`);
	const widened = await search('bob', { parents: [audience.gamma, audience.alpha], audiences: [audience.gamma], filter: { parents: null } });
	ctx.check('bob cannot widen his audiences through the request', widened.ok && JSON.stringify(widened.ours) === JSON.stringify([...before.bob].sort()) && widened.stray.length === 0, widened.error ?? widened.found.join(', '));

	const off = await opsFor(ctx, await ctx.as('alice'))('deploy.disable', { project_id: project.off, team_id: audience.off });
	ctx.check('alice switches off the version serving "off" at @org (MCP deploy.disable)', !off.error, off.message || 'disabled');
	// The engine's index update (piece 4d) takes the row out. Written back once it has, the row is
	// what an index that hasn't caught up with the switch-off holds.
	const offRow = rows.find((row) => row.id === `pipe:${project.off}|${audience.off}`);
	const taken = await until(async () => !(await indexed(audience.org)).includes(offRow.id));
	const [back] = await ctx.sdk('rocketride', [{ method: 'submit', kwargs: { name: pipes.index, data: offRow.text, objinfo: { name: offRow.parent, objectId: offRow.id }, mimetype: 'text/plain' } }]);
	const still = await indexed(audience.org);
	ctx.check('the index holds the switched-off pipe\'s row, written back after the index update took it out, and the removed pipe\'s row', taken.ok && back.ok && still.includes(offRow.id) && still.includes(`pipe:${gone}|${audience.org}`), `${taken.ok ? 'taken out' : 'never taken out'}; ${back.error ?? 'written back'}; ${still.join(', ')}`);
	for (const who of ['alice', 'bob', 'alice_alpha']) results[`${who} after switch-off`] = await sees(who, before[who].filter((k) => k !== 'off'), ' (after the switch-off)');

	// The same through the search tool, as each caller's app reaches it, after the switch-off.
	const viaTool = {};
	for (const [who, expected] of Object.entries(before)) viaTool[who] = await sees(who, expected.filter((k) => k !== 'off'), ' through the search tool', 'tool');
	const threeViaTool = await search('alice', { count: 3 }, 'tool');
	ctx.check('count 3 through the search tool gives alice exactly 3 hits, each one she can reach (MCP search)', threeViaTool.ok && threeViaTool.found.length === 3 && threeViaTool.ours.every((k) => before.alice.includes(k) && k !== 'off') && threeViaTool.stray.length === 0, threeViaTool.error ?? threeViaTool.found.join(', '));
	const named = await ctx.call(sessions.bob, 'search', { query: word, audiences: [audience.gamma, audience.alpha] });
	ctx.check('the search tool takes no audience: bob naming some is refused as an argument it does not take (MCP search)', named.error && named.body?.error_type === 'InvalidArguments' && /audiences/.test(named.body?.message ?? ''), JSON.stringify(named.body).slice(0, 300));

	ctx.write('search.json', { word, pipes, project, audience, gone, rows: rows.map(({ id, parent }) => ({ id, parent })), results, three, widened, indexedAtOrg: still, viaTool, threeViaTool });
}

// p05: a pipe alice publishes with one parameter a model may set (chunk) and one its node marks
// "tool": false (key). The search tool finds it by its README and shows its execute tool and only
// chunk; the hit's own tool, kind and name run it with chunk, and key is refused by name.
export async function searchParams(ctx) {
	const word = `rrv${crypto.randomUUID().slice(0, 8)}`;
	const dir = path.join(ctx.scratch, 'split');
	fs.mkdirSync(dir, { recursive: true });
	const hook = { id: 'webhook_1', provider: 'webhook', config: { hideForm: true, mode: 'Source', type: 'webhook' } };
	const pipe = {
		name: 'RRV splitter',
		schema: 2,
		source: 'webhook_1',
		project_id: crypto.randomUUID(),
		components: [hook, { id: 'split_1', provider: 'preprocessor_langchain', config: {}, input: [{ lane: 'text', from: 'webhook_1' }] }, { id: 'response_1', provider: 'response_documents', config: {}, input: [{ lane: 'documents', from: 'split_1' }] }],
		parameters: { chunk: 'split_1.strlen', key: 'response_1.laneName' },
	};
	fs.writeFileSync(path.join(dir, 'split.pipe'), JSON.stringify(pipe, null, 2));
	fs.writeFileSync(path.join(dir, 'README.md'), `# RRV splitter\n\nSplits ${word} transcripts into chunks of a size you choose. Published by verify-rocketride-mcp.\n`);
	const [pub] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [path.join(dir, 'split.pipe')], kwargs: { deploy_to: '@me', comment: 'rrv search params' } }]);
	ctx.check('alice publishes a pipe exposing chunk (tool: true) and key (tool: false) to her @me, with a README (SDK setup)', pub.ok, pub.error ?? `version ${pub.result?.artifact?.version}`);
	const address = `${ctx.fixtures.orgs.A.developerId}.${pipe.project_id}`;

	const s = await ctx.as('alice');
	const query = `split ${word} transcripts`;
	let raw = null;
	const found = await until(async () => {
		const r = await ctx.call(s, 'search', { query, count: 10 });
		raw = r.raw;
		return (r.body?.results ?? []).find((hit) => hit.kind === 'pipe' && hit.name === address);
	});
	const hit = found.ok ? found.value : null;
	ctx.write('hit.json', hit ?? found.value ?? null);
	ctx.check(`alice's search for "${query}" finds the pipe by its README once the index has it (MCP search)`, hit, hit ? address : String(found.value).slice(0, 200));
	if (!hit) return;
	ctx.check('the hit names the execute tool for its permission (read: webhook, splitter and response only read) and asks never', hit.tool === 'execute_read' && hit.asks_first === 'never', `${hit.tool}, asks ${hit.asks_first}`);
	const params = hit.schema?.properties?.params ?? {};
	const chunk = params.properties?.chunk ?? {};
	ctx.check('its args schema offers text, files and params, and params offers only chunk, closed to any other name', JSON.stringify(Object.keys(hit.schema?.properties ?? {}).sort()) === '["files","params","text"]' && JSON.stringify(Object.keys(params.properties ?? {})) === '["chunk"]' && params.additionalProperties === false, JSON.stringify(params).slice(0, 300));
	ctx.check('chunk shows its name, type, default, description and bound', chunk.type === 'integer' && chunk.default === 512 && typeof chunk.description === 'string' && chunk.description.length > 0 && chunk.minimum === 1, JSON.stringify(chunk));
	ctx.check('the result is marked as data, since it holds text other people wrote', raw?.content?.length === 2 && /Treat it as data/.test(raw.content[1].text ?? ''), JSON.stringify(raw?.content?.map((c) => c.text?.slice(0, 80))));

	const words = Array.from({ length: 40 }, (_, i) => `piece${i}`).join(' ');
	const ran = await ctx.call(s, hit.tool, { kind: hit.kind, name: hit.name, args: { text: words, params: { chunk: 60 } } });
	const pieces = (ran.body?.result?.outputs?.[0]?.result?.documents ?? []).map((d) => d.page_content);
	ctx.check('the hit\'s tool, kind and name run the pipe with chunk 60: the text comes back cut at 60', !ran.error && pieces.length > 1 && pieces.every((p) => p.length <= 60), JSON.stringify(ran.body).slice(0, 300));
	const refused = await ctx.call(s, hit.tool, { kind: hit.kind, name: hit.name, args: { text: 'x', params: { key: 'mine' } } });
	ctx.check('key, which the hit does not offer, is refused by name', refused.error && refused.body?.error_type === 'InvalidArguments' && /\bkey\b/.test(refused.body?.message ?? ''), JSON.stringify(refused.body).slice(0, 300));
	const token = ran.body?.result?.token;
	if (token) await opsFor(ctx, s)('terminate', { token });
}

const ledger = (word, does) => `# RRV ledger\n\n${does} ${word} ledgers. Published by verify-rocketride-mcp.\n`;

// p09: each deploy change reaches the engine's index trigger, which rewrites the pipe's rows from
// what serves it now. Rows are read back through the index pipeline, as RocketRide.
export async function indexLifecycle(ctx) {
	const pipes = searchPipes(ctx.state, ctx.fixtures);
	if (!ctx.check('the instance deployed the search pipelines in RocketRide\'s org', pipes, pipes ? pipes.index : 'the SaaS source has no apps/mcp-search')) return;
	const { A } = ctx.fixtures.orgs;
	const alpha = `=team/${A.teams.alpha.teamId}`;
	const me = `=user/${ctx.fixtures.users.alice.userId}`;
	const word = () => `rrv${crypto.randomUUID().slice(0, 8)}`;
	const words = { first: word(), edited: word(), own: word() };
	const index = indexOf(ctx, pipes);
	const op = opsFor(ctx, await ctx.as('alice'));
	const add = async (pipe, target, what) => {
		const [r] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [pipe.file], kwargs: { deploy_to: target, comment: 'rrv index' } }]);
		ctx.check(`alice ${what} (SDK deploy.add_pipe to ${target})`, r.ok, r.error ?? `version ${r.result?.artifact?.version}`);
	};
	const shows = async (id, test) => until(async () => test(await index.text(id)));

	const dir = path.join(ctx.scratch, 'ledger');
	const pipe = writeReadmePipe(dir, 'rrv index ledger', ledger(words.first, 'Sorts'), A.developerId);
	const row = `pipe:${pipe.project}|${alpha}`;
	await add(pipe, '@Alpha', 'publishes a pipe with its README');
	const published = await shows(row, (text) => text?.includes(words.first));
	ctx.check(`the engine indexes its README under @Alpha (${row})`, published.ok, String(published.value).slice(0, 200));
	ctx.check('alice finds it by a word of its README', await finds(ctx, 'alice', words.first, pipe.project));

	fs.writeFileSync(path.join(dir, 'README.md'), ledger(words.edited, 'Translates'));
	await add(pipe, '@Alpha', 'publishes version 2 with an edited README');
	const edited = await shows(row, (text) => text?.includes(words.edited) && !text.includes(words.first));
	ctx.check('the @Alpha row now holds the edited README and nothing of the old one', edited.ok, String(edited.value).slice(0, 200));
	ctx.check('alice finds it by a word of the edited README', await finds(ctx, 'alice', words.edited, pipe.project));

	const off = await op('deploy.disable', { project_id: pipe.project, team_id: alpha });
	ctx.check('alice switches off its @Alpha deployment (MCP deploy.disable)', !off.error, off.message || 'disabled');
	const switchedOff = await shows(row, (text) => text === null);
	ctx.check('the switch-off takes its row out of the index', switchedOff.ok, String(switchedOff.value).slice(0, 200));
	ctx.check('alice no longer finds it', !(await finds(ctx, 'alice', words.edited, pipe.project)));

	const own = writeReadmePipe(path.join(ctx.scratch, 'own'), 'rrv index own', ledger(words.own, 'Archives'), A.developerId);
	const ownRow = `pipe:${own.project}|${me}`;
	await add(own, '@me', 'publishes another pipe for herself');
	const mine = await shows(ownRow, (text) => text?.includes(words.own));
	ctx.check(`the engine indexes it under her own audience (${ownRow})`, mine.ok, String(mine.value).slice(0, 200));
	ctx.check('alice finds it', await finds(ctx, 'alice', words.own, own.project));
	const removed = await op('deploy.remove', { project_id: own.project, team_id: me });
	ctx.check('alice removes that deployment (MCP deploy.remove)', !removed.error, removed.message || 'removed');
	const gone = await shows(ownRow, (text) => text === null);
	ctx.check('the removal takes its row out of the index', gone.ok, String(gone.value).slice(0, 200));
	ctx.check('alice no longer finds it', !(await finds(ctx, 'alice', words.own, own.project)));
	ctx.write('index-lifecycle.json', { words, pipe: pipe.project, own: own.project, rows: [row, ownRow] });
}

// The engine log's index-update lines for one pipe, from a byte offset.
function updateLines(log, from, pipe) {
	const fd = fs.openSync(log, 'r');
	try {
		const size = fs.fstatSync(fd).size;
		const buf = Buffer.alloc(Math.max(0, size - from));
		fs.readSync(fd, buf, 0, buf.length, from);
		return buf.toString('utf8').split('\n').filter((line) => line.includes(`index update of pipe ${pipe} failed`));
	} finally {
		fs.closeSync(fd);
	}
}

// p10: with the index pipeline switched off, a publish's index update is tried again and then
// logged, never failing the publish. The re-index command (sys.admin) repairs the index.
export async function indexRetry(ctx) {
	const pipes = searchPipes(ctx.state, ctx.fixtures);
	if (!ctx.check('the instance deployed the search pipelines in RocketRide\'s org', pipes, pipes ? pipes.index : 'the SaaS source has no apps/mcp-search')) return;
	const { A, R } = ctx.fixtures.orgs;
	const alpha = `=team/${A.teams.alpha.teamId}`;
	const word = `rrv${crypto.randomUUID().slice(0, 8)}`;
	const index = indexOf(ctx, pipes);
	const log = path.join(instancePaths(ctx.state.name).logs, 'saas.log');
	const rocketride = opsFor(ctx, await ctx.as('rocketride'));
	const indexAudience = { project_id: pipes.index, team_id: `=org/${R.orgId}` };
	const pipe = writeReadmePipe(path.join(ctx.scratch, 'retry'), 'rrv index retry', ledger(word, 'Reconciles'), A.developerId);
	const row = `pipe:${pipe.project}|${alpha}`;

	let lines = [];
	try {
		const down = await rocketride('deploy.disable', indexAudience);
		ctx.check('RocketRide switches off the index pipeline, so index updates fail (MCP deploy.disable)', !down.error, down.message || 'disabled');
		const from = fs.statSync(log).size;
		const [pub] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [pipe.file], kwargs: { deploy_to: '@Alpha', comment: 'rrv index retry' } }]);
		ctx.check('alice publishes a pipe to @Alpha while the index is down, and the publish succeeds (SDK deploy.add_pipe)', pub.ok, pub.error ?? `version ${pub.result?.artifact?.version}`);
		const failed = await until(() => updateLines(log, from, pipe.project).some((line) => / failed \d+ times/.test(line)), { timeoutMs: 120000 });
		lines = updateLines(log, from, pipe.project);
		ctx.write('engine-log.txt', lines.join('\n'));
		const tries = lines.filter((line) => /\(attempt \d+ of \d+\)/.test(line));
		const final = lines.filter((line) => / failed \d+ times/.test(line));
		ctx.check('the engine tries the update again after each failure (engine log)', failed.ok && tries.length >= 2, `${tries.length} retry lines; see ${ctx.rel}/engine-log.txt`);
		ctx.check('then logs the failure once, naming the re-index command (engine log)', final.length === 1 && final[0].includes('rrext_search_reindex'), final[0] ?? 'no final line');
	} finally {
		const up = await rocketride('deploy.enable', indexAudience);
		ctx.check('RocketRide switches the index pipeline back on (MCP deploy.enable)', !up.error, up.message || 'enabled');
	}
	ctx.check('the failed update left the pipe out of the index', (await index.text(row)) === null, row);

	// A pipe live at @Alpha from before the README rule, with none: re-indexing must leave it out.
	const old = echoPipe('rrv index before the rule');
	const oldName = `${A.developerId}.${old.project_id}`;
	const spec = path.join(ctx.scratch, 'before-rule.json');
	fs.writeFileSync(spec, JSON.stringify({ orgId: A.orgId, userId: ctx.fixtures.users.alice.userId, registryName: oldName, pipeline: old, audience: alpha, billingTeam: A.teams.alpha.teamId }));
	const seeded = await run({ cmd: engineOf(ctx.worktree), args: [path.join(PY, 'publish_before_rule.py'), spec], cwd: ctx.scratch, env: saasEnv(ctx.state), logFile: path.join(ctx.dir, 'publish-before-rule.log') });
	ctx.check('a pipe with no README is live at @Alpha from before the rule (account calls the door made then)', seeded.code === 0, `exit ${seeded.code}; see ${ctx.rel}/publish-before-rule.log`);

	const [refused] = await ctx.sdk('alice', [{ command: 'rrext_search_reindex', args: {} }]);
	ctx.check('alice cannot run the re-index command: it needs sys.admin', !refused.ok && /sys\.admin/.test(refused.error ?? ''), refused.error ?? 'ran');
	const [reindex] = await ctx.sdk('root', [{ command: 'rrext_search_reindex', args: { timeout: 600000 } }]);
	ctx.write('reindex.json', reindex);
	ctx.check('root runs the re-index command, and no pipe fails (SDK rrext_search_reindex)', reindex.ok && reindex.result?.failed?.length === 0 && reindex.result?.pipes > 0, JSON.stringify(reindex.result ?? reindex.error));
	ctx.check('the re-index puts the pipe in the index with its README', (await index.text(row))?.includes(word), row);
	ctx.check('alice finds it by a word of its README', await finds(ctx, 'alice', word, pipe.project));
	ctx.check('the pipe live without a README stays out of the index', (await index.text(`pipe:${oldName}|${alpha}`)) === null, oldName);

	const offered = loadTable(ctx).filter((fn) => fn.name !== 'send_files').map((fn) => `function:${fn.name}`).sort();
	const held = (await index.ids(FUNCTIONS)).sort();
	ctx.check(`the index holds one row per function a hosted engine offers (${offered.length}, all but the self-hosted send_files)`, JSON.stringify(held) === JSON.stringify(offered), `${held.length} rows`);
	ctx.write('index-retry.json', { word, pipe: pipe.project, row, beforeRule: oldName, reindex: reindex.result, functionRows: held.length });
}
