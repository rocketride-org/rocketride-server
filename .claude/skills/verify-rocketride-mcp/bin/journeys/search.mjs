// Search journeys. p07 drives the catalog command's search mode (piece 4c) as each fixture
// caller; the search tool's half arrives with piece 4e.
import path from 'node:path';
import { searchPipes } from '../lib/launch.mjs';
import { opsFor } from './ops.mjs';
import { writeReadmePipe } from './today.mjs';

const VECTOR_NODE = 'rocketride_vector_1';
// catalog_search.FUNCTIONS_AUDIENCE: the audience every function row is indexed under.
const FUNCTIONS = '@functions';

// Every audience holds one pipe whose README shares a word new to this run. The engine's index
// trigger is piece 4d, so the rows go straight into the index through index.pipe, as RocketRide.
// Each caller's search must return exactly what it can reach, in the list and in its count.
export async function searchVisibility(ctx, searchesPipes) {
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
	const search = async (who, args = {}) => {
		const [r] = await ctx.sdk(who, [{ command: 'rrext_public_catalog', args: { kind: 'search', query: word, count: 20, ...args } }]);
		const hits = r.result?.results ?? [];
		const keyOf = (hit) => (hit.kind === 'function' ? (hit.name === 'fs_read' ? 'fs_read' : null) : Object.keys(project).find((k) => project[k] === hit.pipe));
		const found = hits.map((hit) => keyOf(hit) ?? hit.pipe ?? hit.name);
		const others = hits.filter((hit) => hit.kind === 'pipe' && !keyOf(hit)).map((hit) => hit.pipe);
		const catalog = others.length ? await catalogOf(who) : new Set();
		const stray = others.filter((pipe) => !catalog.has(pipe));
		const ours = hits.map(keyOf).filter(Boolean).sort();
		return { ok: r.ok, found, ours, others, stray, count: r.result?.count, match: r.result?.match, error: r.error };
	};
	const sees = async (who, expected, label = '') => {
		const r = await search(who);
		const want = [...expected].sort();
		ctx.check(
			`${who}${label} finds exactly ${want.join(', ')} of this run's rows, any earlier pipe it finds is in its own Catalog, and the count is the list's length`,
			r.ok && r.match === 'hybrid' && JSON.stringify(r.ours) === JSON.stringify(want) && r.stray.length === 0 && r.count === r.found.length,
			r.error ?? `${r.match}: ${r.ours.join(', ')}; earlier pipes ${r.others.length} (outside its Catalog: ${r.stray.join(', ') || 'none'}); count ${r.count} of ${r.found.length}`,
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
	const still = await indexed(audience.org);
	ctx.check('the index still holds the row for "off": nothing re-indexed it', still.includes(`pipe:${project.off}|${audience.off}`) && still.includes(`pipe:${gone}|${audience.org}`), still.join(', '));
	for (const who of ['alice', 'bob', 'alice_alpha']) results[`${who} after switch-off`] = await sees(who, before[who].filter((k) => k !== 'off'), ' (after the switch-off)');

	ctx.write('search.json', { word, pipes, project, audience, gone, rows: rows.map(({ id, parent }) => ({ id, parent })), results, three, widened, indexedAtOrg: still });
	const tool = searchesPipes(ctx);
	if (tool) ctx.uncovered = `the search tool (piece 4e): ${tool}; these checks drive rrext_public_catalog through the SDK as each caller`;
	else ctx.check('the search tool half of p07 is written', false, 'tools/search.py now calls the catalog command; piece 4e writes this half from features/search.md');
}
