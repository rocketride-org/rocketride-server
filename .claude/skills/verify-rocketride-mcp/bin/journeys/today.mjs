// Journeys that run on today's server: runs isolation, the rights matrix, publishing, and the
// README rule's detector. They go through ops.mjs so they keep working after piece 2.
import fs from 'node:fs';
import path from 'node:path';
import { run } from '../lib/proc.mjs';
import { cleanEnv, engineOf } from '../lib/launch.mjs';
import { echoPipe } from './context.mjs';
import { opsFor } from './ops.mjs';

const text = (r) => JSON.stringify(r?.body ?? '');

async function sessions(ctx, names) {
	const out = {};
	for (const name of names) {
		const session = await ctx.as(name);
		out[name] = opsFor(ctx, session, ctx.surfaces.saas);
	}
	return out;
}

export async function runsIsolation(ctx) {
	const op = await sessions(ctx, ['alice', 'bob', 'carol']);
	const once = await op.alice('run', { pipeline: echoPipe('rrv once'), inputs: 'hello from alice' });
	ctx.check('alice runs a pipe and gets its output', !once.error && text(once).includes('hello from alice'), once.body?.result?.text ?? once.message);

	const held = await op.alice('run', { pipeline: echoPipe('rrv held'), ttl: 300 });
	const address = held.body?.address;
	ctx.check('alice starts a run that stays open', !held.error && address, address ?? held.message);

	const denied = /Access denied: not your control/;
	for (const [who, why] of [['carol', 'another org'], ['bob', 'same org, another team']]) {
		for (const [name, args] of [['monitor', { address, timeout: 1 }], ['send', { address, input: 'intruder' }], ['terminate', { address }]]) {
			const r = await op[who](name, args);
			ctx.check(`${who} (${why}) cannot ${name} alice's run`, r.error && denied.test(r.message), r.message);
		}
	}
	const mon = await op.alice('monitor', { address, timeout: 1 });
	ctx.check('alice monitors her own run', !mon.error && mon.body?.terminal === false, mon.body?.state_label ?? mon.message);
	const sent = await op.alice('send', { address, input: 'second message' });
	ctx.check('alice sends to her own run and reads the output', !sent.error && text(sent).includes('second message'), text(sent).slice(0, 200));
	const term = await op.alice('terminate', { address });
	ctx.check('alice terminates her own run', !term.error, term.message || 'terminated');

	const marker = `rrv-${crypto.randomUUID()}`;
	const [seed] = await ctx.sdk('alice', [{ method: 'fs_write_string', args: ['rrv/isolation.txt', marker] }]);
	ctx.check('alice has a file in her store (seeded through the SDK; no MCP tool writes the store today)', seed.ok, seed.error ?? 'rrv/isolation.txt');
	const mine = await op.alice('storeRead', { path: 'rrv/isolation.txt' });
	ctx.check('alice reads her store file through MCP', !mine.error && text(mine).includes(marker), text(mine).slice(0, 160));
	for (const who of ['bob', 'carol']) {
		const r = await op[who]('storeRead', { path: 'rrv/isolation.txt' });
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
export async function rightsUnchanged(ctx) {
	const op = await sessions(ctx, ['alice', 'bob', 'carol', 'alice_alpha']);
	const dev = ctx.fixtures.orgs.A.developerId;
	const deployed = {};
	const cell = (who, what, r, expect, rule) => {
		const ok = expect === 'allow' ? !r.error : r.error && rule.test(r.message);
		ctx.check(`${who} ${what}: ${expect}`, ok, r.error ? r.message : 'allowed');
		return r;
	};
	const add = async (who, target, expect, rule) => {
		const pipe = echoPipe(`rrv ${who} ${target}`);
		const r = cell(who, `deploys to ${target}`, await op[who]('deployAdd', { pipeline: pipe, deploy_to: target, comment: 'rrv rights' }), expect, rule);
		return { project: `${dev}.${pipe.project_id}`, r };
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

	const pub = echoPipe('rrv alice @public');
	deployed.public = `${dev}.${pub.project_id}`;
	cell('alice', 'deploys a new version (no target)', await op.alice('deployAdd', { pipeline: pub, comment: 'rrv public' }), 'allow');
	const [submit] = await ctx.sdk('alice', [{ method: 'submit_app', args: [deployed.public, 1] }]);
	ctx.check('alice submits the version for review (SDK)', submit.ok, submit.error ?? 'submitted');
	const [approve] = await ctx.sdk('root', [{ command: 'rrext_app', args: { subcommand: 'admin_approve', appId: deployed.public, version: 1 } }]);
	ctx.check('root (sys.app) approves it (SDK)', approve.ok, approve.error ?? 'approved');
	cell('alice', 'publishes the reviewed version to @public', await op.alice('deployToTeam', { project_id: deployed.public, version: 1, team_id: '@public' }), 'allow');

	const list = async (who) => {
		const r = await op[who]('deployList', {});
		const read = !r.error && Array.isArray(r.body?.deployments);
		ctx.check(`${who} reads deploy_list`, read, r.error ? r.message : `${r.body?.deployments?.length} listed`);
		return read ? r.body.deployments.map((d) => d.projectId) : [];
	};
	const lists = { alice: await list('alice'), bob: await list('bob'), carol: await list('carol'), alice_alpha: await list('alice_alpha') };
	ctx.write('deploy-lists.json', { deployed, lists });
	const sees = (who, key, expect) => ctx.check(`${who} ${expect ? 'sees' : 'does not see'} alice's ${key} deployment in deploy_list`, lists[who].includes(deployed[key]) === expect, lists[who].length + ' listed');
	sees('alice', 'me', true);
	sees('alice', 'alpha', true);
	sees('alice', 'org', true);
	sees('bob', 'org', true);
	sees('bob', 'alpha', false);
	sees('bob', 'me', false);
	sees('alice_alpha', 'alpha', true);
	ctx.check('alice_alpha does not see the Beta deployment in deploy_list', !lists.alice_alpha.includes(deployed.beta), lists.alice_alpha.length + ' listed');
	ctx.check('carol sees none of org A in deploy_list', !lists.carol.some((p) => p.startsWith(`${dev}.`)), lists.carol.length + ' listed');

	const teamOf = (key) => (key === 'org' ? `=org/${ctx.fixtures.orgs.A.orgId}` : `=team/${ctx.fixtures.orgs.A.teams.alpha.teamId}`);
	cell('carol', "reads the status of alice's @org deployment", await op.carol('deployStatus', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.namespace);
	cell('carol', "lists the versions of alice's @org deployment", await op.carol('deployVersions', { project_id: deployed.org }), 'deny', DENY.namespace);
	cell('carol', "removes alice's @org deployment", await op.carol('deployRemove', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.namespace);
	cell('carol', "removes alice's @public deployment", await op.carol('deployRemove', { project_id: deployed.public, team_id: '@public' }), 'deny', DENY.namespace);
	cell('bob', "reads the status of alice's @Alpha deployment", await op.bob('deployStatus', { project_id: deployed.alpha, team_id: teamOf('alpha') }), 'deny', DENY.noTeam);
	cell('bob', "disables alice's @org deployment", await op.bob('deployDisable', { project_id: deployed.org, team_id: teamOf('org') }), 'deny', DENY.orgAdmins);
	cell('alice', 'reads the status of her own @org deployment', await op.alice('deployStatus', { project_id: deployed.org, team_id: teamOf('org') }), 'allow');
}

function writeReadmePipe(dir, name, readme, developerId) {
	fs.mkdirSync(dir, { recursive: true });
	const pipe = echoPipe(name);
	fs.writeFileSync(path.join(dir, 'echo.pipe'), JSON.stringify(pipe, null, 2));
	if (readme !== null) fs.writeFileSync(path.join(dir, 'README.md'), readme);
	return { file: path.join(dir, 'echo.pipe'), project: `${developerId}.${pipe.project_id}` };
}

export async function publishStillWorks(ctx) {
	const dev = ctx.fixtures.orgs.A.developerId;
	const readme = '# RRV echo\n\nEchoes its text input back. Published by verify-rocketride-mcp.\n';
	const sdkPipe = writeReadmePipe(path.join(ctx.scratch, 'sdk'), 'rrv readme sdk', readme, dev);
	const [viaSdk] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [sdkPipe.file], kwargs: { deploy_to: '@Alpha', comment: 'rrv publish sdk' } }]);
	ctx.check('SDK deploy.add_pipe publishes a pipe with its README to @Alpha', viaSdk.ok, viaSdk.error ?? 'published');

	const cliPipe = writeReadmePipe(path.join(ctx.scratch, 'cli'), 'rrv readme cli', readme, dev);
	const cli = await run({
		cmd: engineOf(ctx.worktree),
		args: ['-m', 'rocketride.cli.main', 'deploy', 'add', cliPipe.file, '--deploy-to', '@Alpha', '--comment', 'rrv publish cli'],
		cwd: path.join(ctx.worktree, 'dist', 'server'),
		env: cleanEnv({ ROCKETRIDE_DEPLOY_URI: `http://127.0.0.1:${ctx.state.ports.saas}`, ROCKETRIDE_DEPLOY_APIKEY: ctx.token('alice') }),
		logFile: path.join(ctx.dir, 'cli-deploy-add.log'),
	});
	ctx.check('CLI `rocketride deploy add <pipe> --deploy-to @Alpha` publishes it', cli.code === 0, `exit ${cli.code}; see ${ctx.rel}/cli-deploy-add.log`);

	const op = opsFor(ctx, await ctx.as('alice'), ctx.surfaces.saas);
	for (const [route, p] of [['SDK', sdkPipe], ['CLI', cliPipe]]) {
		const v = await op('deployVersions', { project_id: p.project });
		const manifest = JSON.stringify(v.body ?? {});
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
