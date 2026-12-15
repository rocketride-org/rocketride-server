// Journeys that ran on the server before the redesign and must keep passing: runs isolation, the
// rights matrix, publishing and the README rule. Function calls go through ops.mjs.
import fs from 'node:fs';
import path from 'node:path';
import { run } from '../lib/proc.mjs';
import { cleanEnv, engineOf, saasEnv } from '../lib/launch.mjs';
import { echoPipe } from './context.mjs';
import { opsFor } from './ops.mjs';

const PY = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'py');
const README = '# RRV echo\n\nEchoes its text input back. Published by verify-rocketride-mcp.\n';

const text = (r) => JSON.stringify(r?.body ?? '');

async function sessions(ctx, names) {
	const out = {};
	for (const name of names) out[name] = opsFor(ctx, await ctx.as(name));
	return out;
}

export async function runsIsolation(ctx) {
	const op = await sessions(ctx, ['alice', 'bob', 'carol']);
	const once = await op.alice('submit', { pipeline: echoPipe('rrv once'), data: 'hello from alice' });
	ctx.check('alice runs a pipe and gets its output', !once.error && text(once).includes('hello from alice'), JSON.stringify(once.result?.text ?? once.message));

	const held = await op.alice('use', { pipeline: echoPipe('rrv held'), ttl: 300 });
	const token = held.result?.token;
	ctx.check('alice starts a run that stays open', !held.error && token, token ?? held.message);

	const denied = /Access denied: not your control/;
	for (const [who, why] of [['carol', 'another org'], ['bob', 'same org, another team']]) {
		for (const [name, args] of [['get_task_status', { token }], ['send', { token, data: 'intruder' }], ['terminate', { token }]]) {
			const r = await op[who](name, args);
			ctx.check(`${who} (${why}) cannot ${name} alice's run`, r.error && denied.test(r.message), r.message);
		}
		// monitor answers every token the engine refuses as gone (piece 1), with nothing of the run in it.
		const mon = await op[who]('monitor', { token, timeout: 1 });
		const blind = !mon.error && mon.result?.reason === 'gone' && mon.result?.state === 'unknown' && Object.keys(mon.result?.status ?? {}).length === 0;
		ctx.check(`${who} (${why}) cannot monitor alice's run: it reads as gone, with no status`, blind || (mon.error && denied.test(mon.message)), text(mon).slice(0, 200));
	}
	const mon = await op.alice('monitor', { token, timeout: 1 });
	ctx.check('alice monitors her own run', !mon.error && mon.result?.state === 'running', `${mon.result?.state} (${mon.result?.reason})`);
	const sent = await op.alice('send', { token, data: 'second message' });
	ctx.check('alice sends to her own run and reads the output', !sent.error && text(sent).includes('second message'), text(sent).slice(0, 200));
	const term = await op.alice('terminate', { token });
	ctx.check('alice terminates her own run', !term.error, term.message || 'terminated');

	const marker = `rrv-${crypto.randomUUID()}`;
	const seed = await op.alice('fs_write', { path: 'rrv/isolation.txt', content: marker });
	ctx.check('alice writes a file in her store (execute_write fs_write)', !seed.error, seed.message || 'rrv/isolation.txt');
	const mine = await op.alice('fs_read', { path: 'rrv/isolation.txt' });
	ctx.check('alice reads her store file through MCP', !mine.error && text(mine).includes(marker), text(mine).slice(0, 160));
	for (const who of ['bob', 'carol']) {
		const r = await op[who]('fs_read', { path: 'rrv/isolation.txt' });
		ctx.check(`${who} cannot read alice's store file`, !text(r).includes(marker), r.message || text(r).slice(0, 160));
	}
}

const DENY = {
	notMember: /not a member of a team named/,
	orgAdmins: /org admins only/,
	namespace: /outside your developer namespace/,
	noTeam: /No membership in team/,
	unreviewed: /not approved for the store yet/,
};

// alice publishes to every audience; then each caller tries what the account check decides.
// A version goes live only with a README (piece 4f), so each caller adds a version with one through
// the SDK and points the target at it through MCP (execute_write deploy.deploy). The TypeScript
// client speaks 2025-11-25, so the @org and @public changes run unasked, as an older app's would.
export async function rightsUnchanged(ctx) {
	const op = await sessions(ctx, ['alice', 'bob', 'carol', 'alice_alpha']);
	const dev = ctx.fixtures.orgs.A.developerId;
	const deployed = {};
	const cell = (who, what, r, expect, rule) => {
		const ok = expect === 'allow' ? !r.error : r.error && rule.test(r.message);
		ctx.check(`${who} ${what}: ${expect}`, ok, r.error ? r.message : 'allowed');
		return r;
	};
	const draft = async (who, name) => {
		const pipe = writeReadmePipe(path.join(ctx.scratch, name.replace(/\W+/g, '-')), name, README, dev);
		const [r] = await ctx.sdk(who, [{ method: 'deploy.add_pipe', args: [pipe.file], kwargs: { comment: 'rrv rights' } }]);
		ctx.check(`${who} adds a version of "${name}" with its README (SDK)`, r.ok, r.error ?? `version ${r.result?.artifact?.version}`);
		return pipe.project;
	};
	const add = async (who, target, expect, rule) => {
		const project = await draft(who, `rrv ${who} ${target}`);
		cell(who, `deploys to ${target}`, await op[who]('deploy.deploy', { project_id: project, version: 1, team_id: target }), expect, rule);
		return { project };
	};

	deployed.me = (await add('alice', '@me', 'allow')).project;
	deployed.alpha = (await add('alice', '@Alpha', 'allow')).project;
	deployed.org = (await add('alice', '@org', 'allow')).project;
	await add('alice', '@public', 'deny', DENY.unreviewed);
	await add('bob', '@Alpha', 'deny', DENY.notMember);
	deployed.beta = (await add('bob', '@Beta', 'allow')).project;
	await add('bob', '@org', 'deny', DENY.orgAdmins);
	await add('alice_alpha', '@Beta', 'deny', DENY.notMember);
	await add('alice_alpha', '@Alpha', 'allow');

	deployed.public = await draft('alice', 'rrv alice @public');
	const [submit] = await ctx.sdk('alice', [{ method: 'submit_app', args: [deployed.public, 1] }]);
	ctx.check('alice submits the version for review (SDK)', submit.ok, submit.error ?? 'submitted');
	const [approve] = await ctx.sdk('root', [{ command: 'rrext_app', args: { subcommand: 'admin_approve', appId: deployed.public, version: 1 } }]);
	ctx.check('root (sys.app) approves it (SDK)', approve.ok, approve.error ?? 'approved');
	cell('alice', 'publishes the reviewed version to @public', await op.alice('deploy.deploy', { project_id: deployed.public, version: 1, team_id: '@public' }), 'allow');

	// Every page: an instance kept with --keep lists more than one result holds before the 40,000-character cut.
	const list = async (who) => {
		const rows = [];
		for (let page = 1; ; page++) {
			const r = await op[who]('deploy.list', { page, page_size: 20 });
			const got = r.error ? null : r.result?.rows;
			if (!Array.isArray(got)) {
				ctx.check(`${who} reads deploy.list`, false, r.message || JSON.stringify(r.body).slice(0, 200));
				return [];
			}
			rows.push(...got);
			if (!got.length || rows.length >= r.result.total) {
				ctx.check(`${who} reads deploy.list`, true, `${rows.length} of ${r.result.total} listed, ${page} pages`);
				return rows.map((d) => d.projectId);
			}
		}
	};
	const lists = { alice: await list('alice'), bob: await list('bob'), carol: await list('carol'), alice_alpha: await list('alice_alpha') };
	ctx.write('deploy-lists.json', { deployed, lists });
	const sees = (who, key, expect) => ctx.check(`${who} ${expect ? 'sees' : 'does not see'} alice's ${key} deployment in deploy.list`, lists[who].includes(deployed[key]) === expect, lists[who].length + ' listed');
	sees('alice', 'me', true);
	sees('alice', 'alpha', true);
	sees('alice', 'org', true);
	sees('bob', 'org', true);
	sees('bob', 'alpha', false);
	sees('bob', 'me', false);
	sees('alice_alpha', 'alpha', true);
	ctx.check('alice_alpha does not see the Beta deployment in deploy.list', !lists.alice_alpha.includes(deployed.beta), lists.alice_alpha.length + ' listed');
	ctx.check('carol sees none of org A in deploy.list', !lists.carol.some((p) => p.startsWith(`${dev}.`)), lists.carol.length + ' listed');

	const teamOf = (key) => (key === 'org' ? `=org/${ctx.fixtures.orgs.A.orgId}` : `=team/${ctx.fixtures.orgs.A.teams.alpha.teamId}`);
	cell('carol', "reads the status of alice's @org deployment", await op.carol('deploy.get', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.namespace);
	cell('carol', "lists the versions of alice's @org deployment", await op.carol('deploy.versions', { project_id: deployed.org }), 'deny', DENY.namespace);
	cell('carol', "removes alice's @org deployment", await op.carol('deploy.remove', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.namespace);
	cell('carol', "removes alice's @public deployment", await op.carol('deploy.remove', { project_id: deployed.public, team_id: '@public' }), 'deny', DENY.namespace);
	cell('bob', "reads the status of alice's @Alpha deployment", await op.bob('deploy.get', { project_id: deployed.alpha, team_id: teamOf('alpha') }), 'deny', DENY.noTeam);
	cell('bob', "disables alice's @org deployment", await op.bob('deploy.disable', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.orgAdmins);
	cell('alice', 'reads the status of her own @org deployment', await op.alice('deploy.get', { project_id: deployed.org, team_id: teamOf('org') }), 'allow');
}

export function writeReadmePipe(dir, name, readme, developerId) {
	fs.mkdirSync(dir, { recursive: true });
	const pipe = echoPipe(name);
	fs.writeFileSync(path.join(dir, 'echo.pipe'), JSON.stringify(pipe, null, 2));
	if (readme !== null) fs.writeFileSync(path.join(dir, 'README.md'), readme);
	return { file: path.join(dir, 'echo.pipe'), project: `${developerId}.${pipe.project_id}` };
}

export async function publishStillWorks(ctx) {
	const dev = ctx.fixtures.orgs.A.developerId;
	const sdkPipe = writeReadmePipe(path.join(ctx.scratch, 'sdk'), 'rrv readme sdk', README, dev);
	const [viaSdk] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [sdkPipe.file], kwargs: { deploy_to: '@Alpha', comment: 'rrv publish sdk' } }]);
	ctx.check('SDK deploy.add_pipe publishes a pipe with its README to @Alpha', viaSdk.ok, viaSdk.error ?? 'published');

	const cliPipe = writeReadmePipe(path.join(ctx.scratch, 'cli'), 'rrv readme cli', README, dev);
	const cli = await run({
		cmd: engineOf(ctx.worktree),
		args: ['-m', 'rocketride.cli.main', 'deploy', 'add', cliPipe.file, '--deploy-to', '@Alpha', '--comment', 'rrv publish cli'],
		cwd: path.join(ctx.worktree, 'dist', 'server'),
		env: cleanEnv({ ROCKETRIDE_DEPLOY_URI: `http://127.0.0.1:${ctx.state.ports.saas}`, ROCKETRIDE_DEPLOY_APIKEY: ctx.token('alice') }),
		logFile: path.join(ctx.dir, 'cli-deploy-add.log'),
	});
	ctx.check('CLI `rocketride deploy add <pipe> --deploy-to @Alpha` publishes it', cli.code === 0, `exit ${cli.code}; see ${ctx.rel}/cli-deploy-add.log`);

	const op = opsFor(ctx, await ctx.as('alice'));
	for (const [route, p] of [['SDK', sdkPipe], ['CLI', cliPipe]]) {
		const v = await op('deploy.versions', { project_id: p.project });
		const manifest = JSON.stringify(v.result ?? {});
		ctx.check(`the ${route}-published version names its README`, !v.error && /"readme":"[^"]+"/.test(manifest), manifest.match(/"readme":"[^"]*"/)?.[0] ?? v.message);
	}

	const py = ctx.suites?.find((s) => s.id === 'client-python');
	const server = ctx.suites?.find((s) => s.id === 'ai-quick');
	ctx.check('the SDK publish tests passed (client-python suite)', py?.ok, py ? `${py.counts.passed} passed, ${py.counts.failed} failed` : 'suites not run in this verify');
	ctx.check('the server publish tests passed (ai-quick suite)', server?.ok, server ? `${server.counts.passed} passed, ${server.counts.failed} failed` : 'suites not run in this verify');
	ctx.note('Not covered: the browser route. apps/rocket-ui packBundle.ts has no test, and this skill drives no browser UI. It stays a manual check.');
	ctx.uncovered = 'browser route: apps/rocket-ui packBundle.ts has no test and this skill drives no browser UI, so it stays manual';
}

// The README rule is built when a version without a README can no longer go live.
export async function readmeRuleBuilt(ctx) {
	const bare = writeReadmePipe(path.join(ctx.scratch, 'bare'), 'rrv no readme', null, ctx.fixtures.orgs.A.developerId);
	const [r] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [bare.file], kwargs: { deploy_to: '@me', comment: 'rrv readme rule probe' } }]);
	ctx.write('probe.json', r);
	if (r.ok) return 'a pipe with no README went live at @me (SDK deploy.add_pipe accepted it), so the README rule is not in place';
	if (/readme/i.test(r.error ?? '')) return null;
	throw new Error(`deploy.add_pipe without a README failed for another reason: ${r.error}`);
}

// A version without a real README goes live through neither door, for any audience, and the refusal
// says how to fix it. A pipe that went live before the rule stays live.
export async function readmeRule(ctx) {
	const dev = ctx.fixtures.orgs.A.developerId;
	const alpha = ctx.fixtures.orgs.A.teams.alpha.teamId;
	const op = opsFor(ctx, await ctx.as('alice'));
	const sdk = async (who, method, args, kwargs = {}) => (await ctx.sdk(who, [{ method, args, kwargs }]))[0];
	const fixes = (message) => /README/.test(message ?? '') && /"readme": "README\.md"/.test(message ?? '');

	const starter = `rrv_starter_${crypto.randomUUID().slice(0, 8)}`;
	const scaffold = await sdk('alice', 'deploy.create_pipe', [starter], { workspace_root: ctx.scratch, name: 'RRV starter' });
	ctx.check('`pipe new` (SDK deploy.create_pipe) scaffolds a pipe with the starter README', scaffold.ok, scaffold.error ?? JSON.stringify(scaffold.result?.files));
	const unreal = {
		'no README': writeReadmePipe(path.join(ctx.scratch, 'none'), 'rrv no readme', null, dev),
		'an empty README': writeReadmePipe(path.join(ctx.scratch, 'empty'), 'rrv empty readme', ' \n', dev),
		'the unchanged starter README': { file: path.join(ctx.scratch, 'pipelines', starter, `${starter}.pipe`), project: `${dev}.${starter}` },
	};

	for (const [what, pipe] of Object.entries(unreal)) {
		for (const target of ['@me', '@Alpha', '@org', '@public']) {
			const r = await sdk('alice', 'deploy.add_pipe', [pipe.file], { deploy_to: target, comment: 'rrv readme rule' });
			ctx.check(`adding a version with ${what} straight to ${target} is refused, saying how to fix it (SDK add_pipe)`, !r.ok && fixes(r.error), r.error ?? 'went live');
		}
	}
	const mcpAdd = await op('deploy.add', { pipeline: echoPipe('rrv mcp no readme'), deploy_to: '@me', comment: 'rrv readme rule' });
	ctx.check('adding a pipeline with no README straight to @me is refused, saying how to fix it (MCP deploy.add)', mcpAdd.error && fixes(mcpAdd.message), mcpAdd.message || 'went live');

	const versions = {};
	for (const [what, pipe] of Object.entries(unreal)) {
		const draft = await sdk('alice', 'deploy.add_pipe', [pipe.file], { comment: 'rrv readme rule draft' });
		versions[what] = draft.result?.artifact?.version;
		ctx.check(`a version with ${what} is still added as a draft, with no target (SDK add_pipe)`, draft.ok, draft.error ?? `version ${versions[what]}`);
		for (const target of ['@me', '@Alpha', '@org']) {
			const r = await op('deploy.deploy', { project_id: pipe.project, version: versions[what], team_id: target });
			ctx.check(`pointing ${target} at a version with ${what} is refused, saying how to fix it (MCP deploy.deploy)`, r.error && fixes(r.message), r.message || 'went live');
		}
	}
	const bare = unreal['no README'];
	const [submit] = await ctx.sdk('alice', [{ method: 'submit_app', args: [bare.project, versions['no README']] }]);
	const [approve] = await ctx.sdk('root', [{ command: 'rrext_app', args: { subcommand: 'admin_approve', appId: bare.project, version: versions['no README'] } }]);
	ctx.check('the version with no README is submitted and approved for the store (SDK)', submit.ok && approve.ok, submit.error ?? approve.error ?? 'approved');
	const pub = await op('deploy.deploy', { project_id: bare.project, version: versions['no README'], team_id: '@public' });
	ctx.check('pointing @public at the approved version with no README is refused, saying how to fix it (MCP deploy.deploy)', pub.error && fixes(pub.message), pub.message || 'went live');

	const real = writeReadmePipe(path.join(ctx.scratch, 'real'), 'rrv real readme', README, dev);
	for (const target of ['@me', '@org']) {
		const r = await sdk('alice', 'deploy.add_pipe', [real.file], { deploy_to: target, comment: 'rrv readme rule' });
		ctx.check(`a version with a real README goes live at ${target} (SDK add_pipe)`, r.ok, r.error ?? `version ${r.result?.artifact?.version}`);
	}
	const toAlpha = await op('deploy.deploy', { project_id: real.project, version: 1, team_id: '@Alpha' });
	ctx.check('pointing @Alpha at a version with a real README works (MCP deploy.deploy)', !toAlpha.error, toAlpha.message || 'deployed');

	const old = echoPipe('rrv live before the rule');
	const oldName = `${dev}.${old.project_id}`;
	const spec = path.join(ctx.scratch, 'before-rule.json');
	fs.writeFileSync(spec, JSON.stringify({ orgId: ctx.fixtures.orgs.A.orgId, userId: ctx.fixtures.users.alice.userId, registryName: oldName, pipeline: old, audience: `=team/${alpha}`, billingTeam: alpha }));
	const seeded = await run({ cmd: engineOf(ctx.worktree), args: [path.join(PY, 'publish_before_rule.py'), spec], cwd: ctx.scratch, env: saasEnv(ctx.state), logFile: path.join(ctx.dir, 'publish-before-rule.log') });
	ctx.check('a pipe with no README is live at @Alpha from before the rule (account calls the door made then)', seeded.code === 0, `exit ${seeded.code}; see ${ctx.rel}/publish-before-rule.log`);
	const status = await op('deploy.get', { project_id: oldName, team_id: `=team/${alpha}` });
	ctx.check('it is still enabled at @Alpha (MCP deploy.get)', !status.error && status.result?.state === 'enabled', status.result?.state ?? status.message);
	const ran = await sdk('alice', 'submit', [], { name: `@Alpha/${oldName}`, data: 'still live', mimetype: 'text/plain' });
	ctx.check('it still runs by address (SDK submit)', ran.ok && JSON.stringify(ran.result).includes('still live'), ran.error ?? JSON.stringify(ran.result).slice(0, 300));
	const repoint = await op('deploy.deploy', { project_id: oldName, version: 1, team_id: '@me' });
	ctx.check('pointing a new audience at it is refused, saying how to fix it (MCP deploy.deploy)', repoint.error && fixes(repoint.message), repoint.message || 'went live');
	ctx.note('Not covered here: "out of search". p10 checks that re-indexing leaves a pipe live without a README out of the index.');
}
