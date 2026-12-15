// Journeys for running published pipes through the execute tools: permission routing (p03), a run
// by address with text, store files and parameters (p13), and a run past 45 seconds as an MCP task
// and through monitor and fs_read (p14). alice publishes every pipe to her @me with a README.
import fs from 'node:fs';
import path from 'node:path';
import { run } from '../lib/proc.mjs';
import { cleanEnv, engineOf } from '../lib/launch.mjs';
import { opsFor, toolFor } from './ops.mjs';

const PY = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'py');
const EXECUTE = ['execute_read', 'execute_write', 'execute_destructive'];
const TOOL = { read: 'execute_read', write: 'execute_write', destructive: 'execute_destructive' };
const NOT_YOURS = /unknown, expired, or not yours/;

const pipeCall = (name, args) => ({ kind: 'pipe', name, args });
const text = (r) => JSON.stringify(r?.body ?? r ?? '').slice(0, 400);
const hook = () => ({ id: 'webhook_1', provider: 'webhook', config: { hideForm: true, mode: 'Source', type: 'webhook' } });
const step = (id, provider, from, lane = 'text', config = {}) => ({ id, provider, config, input: [{ lane, from }] });
const echo = (from) => step('response_1', 'response', from, 'text', { lanes: [] });
const said = (output) => JSON.stringify(output?.result?.text ?? '');

// alice publishes a pipe with a README to her @me, or to each rung in `to` (SDK setup); its address.
async function publish(ctx, slug, title, components, parameters, { source = 'webhook_1', to = ['@me'] } = {}) {
	const dir = path.join(ctx.scratch, slug);
	fs.mkdirSync(dir, { recursive: true });
	const pipe = { name: title, schema: 2, source, project_id: crypto.randomUUID(), components, ...(parameters ? { parameters } : {}) };
	const file = path.join(dir, `${slug}.pipe`);
	fs.writeFileSync(file, JSON.stringify(pipe, null, 2));
	fs.writeFileSync(path.join(dir, 'README.md'), `# ${title}\n\nA pipe the pipe journeys run by its address. Published by verify-rocketride-mcp.\n`);
	for (const rung of to) {
		const [r] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [file], kwargs: { deploy_to: rung, comment: `rrv ${slug}` } }]);
		ctx.check(`alice publishes "${title}" to ${rung === '@me' ? 'her @me' : rung} (SDK setup)`, r.ok, r.error ?? `version ${r.result?.artifact?.version}`);
	}
	return `${ctx.fixtures.orgs.A.developerId}.${pipe.project_id}`;
}

// A node alice publishes herself (bin/py/sleep_node.py): no permission in its services.json, and it
// sleeps the seconds its text starts with ("sleep N ..."). A fresh name per journey, so no run of
// one version holds the node while another needs a second.
async function sleepNode(ctx) {
	const name = `rrvsleep${crypto.randomUUID().replace(/-/g, '').slice(0, 8)}`;
	const logFile = path.join(ctx.dir, 'sleep-node.log');
	const r = await run({
		cmd: engineOf(ctx.worktree),
		args: ['-I', path.join(PY, 'sleep_node.py'), `http://127.0.0.1:${ctx.state.ports.saas}`, ctx.fixtures.orgs.A.developerId, name],
		cwd: ctx.scratch,
		env: cleanEnv({ RRV_KEY: ctx.token('alice') }),
		logFile,
	});
	const node = JSON.parse(fs.readFileSync(logFile, 'utf8').match(/^RRV_NODE (.*)$/m)?.[1] ?? '{}');
	ctx.check('alice publishes her own node, whose services.json declares no permission, to her @me (SDK setup)', r.code === 0 && node.ok, node.error ?? `${node.node} v${node.version}`);
	return node.node;
}

async function stop(ctx, op, tokens) {
	for (const token of new Set(tokens.filter(Boolean))) {
		const r = await op('terminate', { token });
		ctx.note(`terminate ${token}: ${r.error ? r.message : 'stopped'}`);
	}
}

// A pipe runs only through the tool for its permission, the most of its nodes'; a node with no
// permission counts as destructive; the wrong tool names the right one; a destructive pipe asks,
// and its run's token takes no more input through send or chat, nor tool or database calls.
export async function pipePermission(ctx) {
	const s = await ctx.as('alice');
	const op = opsFor(ctx, s);
	const node = await sleepNode(ctx);
	const pipes = {
		read: await publish(ctx, 'echo', 'RRV read echo', [hook(), echo('webhook_1')]),
		write: await publish(ctx, 'store', 'RRV write to the store', [hook(), step('store_1', 'filestore', 'webhook_1'), step('response_1', 'response_json', 'store_1', 'json')]),
		destructive: await publish(ctx, 'unmarked', 'RRV unmarked node', [hook(), step('sleep_1', node, 'webhook_1'), echo('sleep_1')]),
	};
	const why = { read: 'webhook and response read', write: 'filestore writes', destructive: `${node} declares no permission and alice published it` };
	for (const [permission, address] of Object.entries(pipes)) {
		const seen = await op('interfaces', { address });
		ctx.check(`interfaces() names the pipe's permission ${permission} (${why[permission]})`, !seen.error && seen.result?.permission === permission, seen.error ? seen.message : `permission ${seen.result?.permission}`);
	}

	const tokens = [];
	for (const [permission, address] of Object.entries(pipes)) {
		const right = TOOL[permission];
		for (const tool of EXECUTE.filter((t) => t !== right)) {
			const r = await ctx.call(s, tool, pipeCall(address, { text: `rrv ${permission} via ${tool}` }));
			ctx.check(`the ${permission} pipe through ${tool} is refused, naming ${right}`, r.error && r.body?.error_type === 'WrongTool' && r.body?.tool === right && r.body?.message?.includes(right), text(r));
		}
		if (permission === 'destructive') continue;
		const r = await ctx.call(s, right, pipeCall(address, { text: `rrv ${permission} ran` }));
		const out = r.body?.result?.outputs?.[0];
		tokens.push(r.body?.result?.token);
		ctx.check(`the ${permission} pipe runs through ${right}`, !r.error && r.body?.result?.status === 'completed' && out?.input === 'text', text(r));
		if (permission === 'read') ctx.check('its answer echoes the text', said(out).includes('rrv read ran'), said(out));
		if (permission === 'write') {
			const written = out?.result?.json?.[0]?.path;
			const back = written ? await op('fs_read', { path: `.node-storage/${written}` }) : null;
			ctx.check('the write landed: the file the filestore node wrote holds the text (execute_read fs_read)', back && !back.error && back.result?.content?.includes('rrv write ran'), back ? (back.error ? back.message : back.result?.content) : text(r));
		}
	}

	const runs = async () => ((await op('get_tasks', {})).result ?? []).map((t) => t.address ?? '').filter((a) => a.startsWith(pipes.destructive));
	const chat = await op('chat', { token: pipes.destructive, question: { questions: [{ text: 'rrv chat' }] } });
	ctx.check('chat (execute_write) cannot reach the destructive pipe by its address: it points to kind "pipe"', chat.error && chat.body?.error_type === 'UsePipe', text(chat));
	const call = (answer) => ({ tool: 'execute_destructive', arguments: pipeCall(pipes.destructive, { text: `rrv ${answer}` }), answer });
	const [no] = await ctx.mrtr('alice', [call('decline')]);
	ctx.check('the destructive pipe asks first (2026-07-28 client), naming the pipe', no.asked?.length === 1 && no.asked[0].message.includes(pipes.destructive), no.asked?.[0]?.message ?? 'not asked');
	ctx.check('declining stops it with error_type Declined', no.body?.error_type === 'Declined', text(no));
	const after = await runs();
	ctx.check('no run of it started after the decline (execute_read get_tasks)', after.length === 0, JSON.stringify(after));
	const [yes] = await ctx.mrtr('alice', [call('accept')]);
	const token = yes.body?.result?.token;
	tokens.push(token);
	ctx.check('accepting runs it, and its answer echoes the text', yes.asked?.length === 1 && yes.body?.ok === true && said(yes.body?.result?.outputs?.[0]).includes('rrv accept'), text(yes));

	const fedFile = await op('fs_write', { path: 'rrv/fed.txt', content: 'rrv fed unasked' });
	ctx.check('alice puts rrv/fed.txt in her store (execute_write fs_write)', !fedFile.error, fedFile.message || 'written');
	const feeds = { send: { token, data: 'rrv fed unasked' }, chat: { token, question: { questions: [{ text: 'rrv fed unasked' }] } }, send_files: { token, files: ['rrv/fed.txt'] } };
	const hinted = [];
	for (const [name, args] of Object.entries(feeds)) {
		const r = await op(name, args);
		hinted.push(r.body?.hint?.match(/kind: "pipe", name: "([^"]+)"/)?.[1]);
		ctx.check(`${name} (execute_write) with the approved run's token is refused, naming the pipe on alice's @me and pointing to kind "pipe"`, r.error && r.body?.error_type === 'UsePipe' && r.body?.message?.includes(pipes.destructive) && hinted.at(-1) === `@me/${pipes.destructive}`, text(r));
	}
	const [again] = await ctx.mrtr('alice', [{ tool: 'execute_destructive', arguments: pipeCall(hinted[0] ?? pipes.destructive, { text: 'rrv joined' }), answer: 'accept' }]);
	ctx.check('kind "pipe" with the name the refusal gives joins the same run, asking first again', again.asked?.length === 1 && again.body?.ok === true && token && again.body?.result?.token === token, `${hinted[0]}: ${token} then ${text(again)}`);
	for (const [name, args] of Object.entries(acts(token, swapped(pipes.destructive)))) {
		const r = await op(name, args);
		ctx.check(`${name} (${toolFor(ctx, name)}, from an app that can't ask) with the approved run's token is refused, naming the pipe and pointing to kind "pipe" with @me`, r.error && r.body?.error_type === 'UsePipe' && r.body?.message?.includes(pipes.destructive) && r.body?.hint?.includes(`name: "@me/${pipes.destructive}"`), text(r));
	}
	const byAddress = await op('tool', { address: pipes.destructive, tool: 'execute', input: { sql: 'select 1' } });
	ctx.check(`tool (${toolFor(ctx, 'tool')}) with the pipe's address is refused and points to kind "pipe"`, byAddress.error && byAddress.body?.error_type === 'UsePipe' && byAddress.body?.hint?.includes('kind: "pipe"'), text(byAddress));

	const app = await deployApp(ctx, op, [hook(), step('sleep_1', node, 'webhook_1'), echo('sleep_1')]);
	const notAvailable = (r, named) => r.error && r.body?.error_type === 'NotAvailable' && r.message.includes("published app's pipes isn't available through MCP") && r.message.includes(named);
	for (const [name, args] of Object.entries({ use: { app: app.ref }, submit: { app: app.ref, data: 'rrv app unasked' } })) {
		const r = await op(name, args);
		ctx.check(`${name} (execute_write) with app, the app's own pipe, is refused: running published apps isn't available through MCP`, notAvailable(r, 'app'), text(r));
	}
	const appRuns = ((await op('get_tasks', {})).result ?? []).filter((t) => (t.address ?? '').startsWith(app.address));
	ctx.check("no run of the app's pipe started (execute_read get_tasks)", appRuns.length === 0, JSON.stringify(appRuns.map((t) => t.token)));
	const [started] = await ctx.sdk('alice', [{ method: 'use', kwargs: { app: app.ref } }]);
	const appToken = started.result?.token;
	tokens.push(appToken);
	ctx.check("alice starts the app's pipe outside MCP, as the app does (SDK use(app=...))", started.ok && appToken, started.error ?? appToken);
	const seen = await op('interfaces', { address: appToken });
	ctx.check('interfaces() of that run names the app version it was loaded from', seen.result?.rung === 'spec' && seen.result?.app?.appId === app.ref.appId && seen.result?.app?.version === app.ref.version, text(seen));
	const appFeeds = { send: { token: appToken, data: 'sleep 1 rrv fed unasked' }, chat: { token: appToken, question: { questions: [{ text: 'rrv fed unasked' }] } }, send_files: { token: appToken, files: ['rrv/fed.txt'] }, ...acts(appToken, swapped(app.address)) };
	for (const [name, args] of Object.entries(appFeeds)) {
		const r = await op(name, args);
		ctx.check(`${name} (${toolFor(ctx, name)}) with that run's token is refused, naming the app`, notAvailable(r, app.ref.appId), text(r));
	}

	const sqlPipe = sqlPipeline();
	const inline = await op('use', { pipeline: sqlPipe });
	const inlineToken = inline.result?.token;
	tokens.push(inlineToken);
	ctx.check('alice starts an inline pipeline with a rocketride_sql node on her @me database (execute_write use)', !inline.error && inlineToken, text(inline));
	const answered = {
		tool: (r) => r?.rows?.[0]?.one === 1,
		'database.query': (r) => r?.rows?.[0]?.one === 1,
		'database.transaction': (r) => r?.committed === true && r.results?.[0]?.rows?.[0]?.one === 1,
		'database.dialect': (r) => r === 'postgres',
		restart: () => true,
	};
	for (const [name, args] of Object.entries(acts(inlineToken, sqlPipe))) {
		const r = await op(name, args);
		ctx.check(`${name} (${toolFor(ctx, name)}) with that inline run's token still works on her database`, !r.error && answered[name](r.result), text(r));
	}
	await stop(ctx, op, tokens);
	await runNow(ctx, s, op);
}

// deploy.run starts a deployed pipe's source now, so it follows the pipe's permission as kind "pipe"
// does. Two scan pipes: the File Store source alone (read), and beside the file system tool
// (destructive), deployed at alice's @me and at Alpha.
async function runNow(ctx, s, op) {
	const scan = { id: 'source_1', provider: 'filestore_source', config: { parameters: { path: 'rrv-scan' } } };
	const files = { id: 'files_1', provider: 'tool_filesystem', config: {} };
	const read = await publish(ctx, 'scanread', 'RRV scan', [scan], undefined, { source: 'source_1' });
	const destructive = await publish(ctx, 'scanfiles', 'RRV scan beside the file tool', [scan, files], undefined, { source: 'source_1', to: ['@me', '@Alpha'] });
	const runNowOf = (address, team_id) => ({ kind: 'function', name: 'deploy.run', args: { project_id: address.split('.').at(-1), source_id: 'source_1', team_id } });

	const wrong = await ctx.call(s, 'execute_write', runNowOf(read, '@me'));
	ctx.check('deploy.run of the read pipe through execute_write is refused, naming execute_read', wrong.error && wrong.body?.error_type === 'WrongTool' && wrong.body?.tool === 'execute_read', text(wrong));
	const ran = await ctx.call(s, 'execute_read', runNowOf(read, '@me'));
	ctx.check('deploy.run of the read pipe runs through execute_read, unasked', !ran.error && ran.body?.result?.token, text(ran));
	await stop(ctx, op, [wrong.body?.result?.token, ran.body?.result?.token]);

	const runs = async () => ((await op('get_tasks', {})).result ?? []).filter((t) => (t.address ?? '').startsWith(destructive));
	for (const team_id of ['@me', '@Alpha']) {
		const call = (tool, answer) => ({ tool, arguments: runNowOf(destructive, team_id), answer });
		const [write, no] = await ctx.mrtr('alice', [call('execute_write', 'decline'), call('execute_destructive', 'decline')]);
		ctx.check(`deploy.run of the destructive pipe on ${team_id} through execute_write, from a client that declines every question, is refused unasked, naming execute_destructive`, write.body?.error_type === 'WrongTool' && write.body?.tool === 'execute_destructive' && !write.asked?.length, text(write));
		ctx.check(`deploy.run of it on ${team_id} through execute_destructive asks first, naming the pipe on that rung, and the decline stops it`, no.asked?.length === 1 && no.asked[0].message.includes(`${team_id}/${destructive}`) && no.body?.error_type === 'Declined', no.asked?.[0]?.message ?? text(no));
		const after = await runs();
		ctx.check(`no run of it started on ${team_id} (execute_read get_tasks)`, after.length === 0, JSON.stringify(after.map((t) => t.token)));
		const [yes] = await ctx.mrtr('alice', [call('execute_destructive', 'accept')]);
		ctx.check(`accepting starts it on ${team_id}`, yes.asked?.length === 1 && yes.body?.ok === true && yes.body?.result?.token, text(yes));
		await stop(ctx, op, [write.body?.result?.token, no.body?.result?.token, yes.body?.result?.token, ...after.map((t) => t.token)]);
	}
	const own = `=user/${ctx.fixtures.users.alice.userId}`;
	const [mine] = await ctx.mrtr('alice', [{ tool: 'execute_destructive', arguments: runNowOf(destructive, own), answer: 'decline' }]);
	ctx.check(`deploy.run of it on her own space as deploy.list names it (=user/<her id>) asks the same question as on @me`, mine.asked?.length === 1 && mine.asked[0].message.includes(`@me/${destructive}`) && mine.body?.error_type === 'Declined', mine.asked?.[0]?.message ?? text(mine));
	await schedules(ctx, s, op, read, destructive);
}

// A call that arms a schedule runs the deployed pipe later, unattended, so it runs through the more
// permissive of execute_write and the pipe's tool, and asks when the pipe is destructive. On the
// same two scan pipes at @Alpha; each step reads the deployment back with deploy.get.
async function schedules(ctx, s, op, read, destructive) {
	const project = (address) => address.split('.').at(-1);
	const fn = (name, args) => ({ kind: 'function', name, args });
	const get = async (address) => (await op('deploy.get', { project_id: project(address), team_id: '@Alpha' })).result ?? {};
	const armed = (dep) => dep.state === 'enabled' && Object.values(dep.schedules ?? {}).some((one) => one?.cron && !one.paused);
	const cron = '0 3 * * *';
	const at = (address, extra = {}) => ({ project_id: project(address), team_id: '@Alpha', ...extra });
	const arming = (address) => ({
		'deploy.set_schedule': at(address, { source_id: 'source_1', schedule: cron }),
		'deploy.resume_schedule': at(address, { source_id: 'source_1' }),
		'deploy.enable': at(address),
	});
	// Undo between steps through the SDK, so each step starts from a schedule that doesn't fire.
	const disarm = (address, how) => ctx.sdk('alice', [{ method: `deploy.${how}`, args: how === 'pause_schedule' ? [project(address), 'source_1', '@Alpha'] : [project(address), '@Alpha'] }]);

	const [readAt] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [path.join(ctx.scratch, 'scanread', 'scanread.pipe')], kwargs: { deploy_to: '@Alpha', comment: 'rrv scanread at Alpha' } }]);
	ctx.check('alice deploys the read scan pipe at @Alpha too (SDK setup)', readAt.ok, readAt.error ?? `version ${readAt.result?.artifact?.version}`);
	for (const [name, args] of Object.entries(arming(read))) {
		if (name === 'deploy.resume_schedule') await disarm(read, 'pause_schedule');
		if (name === 'deploy.enable') await disarm(read, 'disable');
		const r = await ctx.call(s, 'execute_write', fn(name, args));
		ctx.check(`${name} for the read pipe runs through execute_write, unasked, and its schedule fires (deploy.get)`, !r.error && armed(await get(read)), text(r));
	}
	await op('deploy.set_schedule', at(read, { source_id: 'source_1', schedule: null }));

	for (const [name, args] of Object.entries(arming(destructive))) {
		if (name === 'deploy.resume_schedule') await disarm(destructive, 'pause_schedule');
		if (name === 'deploy.enable') await disarm(destructive, 'disable');
		const call = (tool, answer) => ({ tool, arguments: fn(name, args), answer });
		const [write, no] = await ctx.mrtr('alice', [call('execute_write', 'decline'), call('execute_destructive', 'decline')]);
		ctx.check(`${name} for the destructive pipe through execute_write is refused unasked, naming execute_destructive`, write.body?.error_type === 'WrongTool' && write.body?.tool === 'execute_destructive' && !write.asked?.length, text(write));
		ctx.check(`${name} through execute_destructive asks first, naming the pipe at @Alpha and its schedule, and the decline stops it`, no.asked?.length === 1 && no.asked[0].message.includes(`@Alpha/${destructive}`) && no.asked[0].message.includes('schedule') && no.body?.error_type === 'Declined', no.asked?.[0]?.message ?? text(no));
		ctx.check(`after the decline no schedule of it fires (deploy.get)`, !armed(await get(destructive)), JSON.stringify(await get(destructive)));
		const [yes] = await ctx.mrtr('alice', [call('execute_destructive', 'accept')]);
		ctx.check(`accepting ${name} arms its schedule (deploy.get)`, yes.body?.ok === true && armed(await get(destructive)), text(yes));
	}

	const [v2] = await ctx.sdk('alice', [{ method: 'deploy.add_pipe', args: [path.join(ctx.scratch, 'scanfiles', 'scanfiles.pipe')], kwargs: { comment: 'rrv scanfiles v2' } }]);
	const version = v2.result?.artifact?.version;
	ctx.check('alice adds a new version of the destructive pipe, deployed nowhere (SDK setup)', v2.ok && version, v2.error ?? `version ${version}`);
	const moved = fn('deploy.deploy', at(destructive, { version }));
	const [write, no] = await ctx.mrtr('alice', [{ tool: 'execute_write', arguments: moved, answer: 'decline' }, { tool: 'execute_destructive', arguments: moved, answer: 'decline' }]);
	ctx.check('deploy.deploy of it onto the scheduled @Alpha deployment through execute_write is refused, naming execute_destructive', write.body?.error_type === 'WrongTool' && write.body?.tool === 'execute_destructive' && write.body?.message?.includes(`:${version}`), text(write));
	ctx.check('through execute_destructive it asks first, naming the new version, and the decline leaves @Alpha on the old one', no.asked?.[0]?.message?.includes(`@Alpha/${destructive}:${version}`) && no.body?.error_type === 'Declined' && (await get(destructive)).version !== version, no.asked?.[0]?.message ?? text(no));
	const dir = 'rrv-h2';
	await op('fs_write', { path: `${dir}/scanfiles.pipe`, content: fs.readFileSync(path.join(ctx.scratch, 'scanfiles', 'scanfiles.pipe'), 'utf8') });
	await op('fs_write', { path: `${dir}/README.md`, content: '# RRV scan beside the file tool\n\nA pipe the schedule checks deploy.\n' });
	const before = (await get(destructive)).version;
	const added = await op('deploy.add_pipe', { pipe_path: `${dir}/scanfiles.pipe`, deploy_to: '@Alpha' });
	ctx.check('deploy.add_pipe with deploy_to the scheduled @Alpha deployment is refused (Scheduled), pointing to deploy.deploy, and @Alpha stays on its version', added.error && added.body?.error_type === 'Scheduled' && added.body?.hint?.includes('deploy.deploy') && (await get(destructive)).version === before, text(added));
	const cleared = await op('deploy.set_schedule', at(destructive, { source_id: 'source_1', schedule: null }));
	ctx.check('clearing its schedule runs through execute_write, unasked', !cleared.error && !armed(await get(destructive)), text(cleared));
}

// What tool, database.* and restart take to act on a run directly: the reads select 1 as one, and
// restart puts `pipe` on the run.
function acts(token, pipe) {
	const sql = 'select 1 as one';
	return {
		tool: { token, tool: 'execute', input: { sql } },
		'database.query': { token, sql },
		'database.transaction': { token, statements: [{ sql }] },
		'database.dialect': { token },
		restart: { token, project_id: pipe.project_id, source: pipe.source, pipeline: pipe },
	};
}

// A different body for the published pipe at `address` (webhook straight to response): what a restart
// would swap onto its run.
function swapped(address) {
	return { name: 'RRV swapped body', schema: 2, source: 'webhook_1', project_id: address.split('.').at(-1), components: [hook(), echo('webhook_1')] };
}

// An inline pipeline whose rocketride_sql node takes raw SQL on the caller's own database.
function sqlPipeline() {
	const chat = { id: 'chat_1', provider: 'chat', config: { mode: 'Source', type: 'chat' } };
	const sql = { id: 'sql_1', provider: 'rocketride_sql', config: { allow_execute: true, scope: '@me' }, input: [{ lane: 'questions', from: 'chat_1' }] };
	return { name: 'RRV inline SQL', schema: 2, source: 'chat_1', project_id: crypto.randomUUID(), components: [chat, sql] };
}

// alice deploys an app whose one pipe has these components, through the execute tools, and waits
// for its server build: the app's id, its pipe by reference and the pipe's address.
async function deployApp(ctx, op, components) {
	const slug = `rrvapp${crypto.randomUUID().replace(/-/g, '').slice(0, 8)}`;
	const folder = (await op('deploy.create_app', { slug })).result?.folder;
	const pipe = { name: 'RRV app pipe', schema: 2, source: 'webhook_1', project_id: crypto.randomUUID(), components };
	await op('fs_write', { path: `${folder}/pipelines/app.pipe`, content: JSON.stringify(pipe, null, 2) });
	const added = await op('deploy.add_app', { app_root: folder, comment: 'rrv app pipe' });
	const ref = { appId: `${ctx.fixtures.orgs.A.developerId}.${slug}`, pipe: 'pipelines/app.pipe', version: added.result?.artifact?.registryVersion };
	let build = added.error ? `deploy failed: ${added.message}` : 'queued';
	for (let i = 0; i < 20 && ['queued', 'building'].includes(build); i++) {
		const r = await op('wait_for_app_build', { app_id: ref.appId, registry_version: ref.version, timeout: 45 }, { timeoutMs: 90000 });
		build = r.error ? r.message : r.result?.buildStatus;
	}
	ctx.check("alice deploys an app whose one pipe uses her node, and its build finishes (execute_write deploy.add_app, execute_read wait_for_app_build)", build === 'ok', `${ref.appId} v${ref.version}: ${build}`);
	return { ref, address: `${ctx.fixtures.orgs.A.developerId}.${pipe.project_id}` };
}

// A pipe runs by address with text, a stored file and the parameter its author exposed; the
// parameter its node marks "tool": false is refused by name; the answer is also in the store.
export async function pipeByAddress(ctx) {
	const s = await ctx.as('alice');
	const op = opsFor(ctx, s);
	const address = await publish(
		ctx,
		'split',
		'RRV split',
		[hook(), step('split_1', 'preprocessor_langchain', 'webhook_1'), step('response_1', 'response_documents', 'split_1', 'documents')],
		{ chunk: 'split_1.strlen', key: 'response_1.laneName' }
	);
	const seen = await op('interfaces', { address });
	const flags = Object.fromEntries((seen.result?.parameters ?? []).map((p) => [p.name, p.tool]));
	ctx.check('interfaces() lists chunk (tool: true) and key (the response node marks it "tool": false)', flags.chunk === true && flags.key === false, JSON.stringify(flags));

	const words = (prefix) => Array.from({ length: 40 }, (_, i) => `${prefix}${i}`).join(' ');
	const seeded = await op('fs_write', { path: 'rrv/in.txt', content: words('stored') });
	ctx.check('alice puts rrv/in.txt in her store (execute_write fs_write)', !seeded.error, seeded.message || 'written');

	const pieces = (output) => (output?.result?.documents ?? []).map((d) => d.page_content);
	const r = await ctx.call(s, 'execute_read', pipeCall(address, { text: words('typed'), files: ['rrv/in.txt'], params: { chunk: 60 } }));
	const [typed, stored] = r.body?.result?.outputs ?? [];
	const cut = (list, prefix) => list.length > 1 && list.every((p) => p.length <= 60) && list.join(' ').includes(`${prefix}0`) && list.join(' ').includes(`${prefix}39`);
	ctx.check('the pipe runs by address through execute_read, one input for the text and one for the file', !r.error && typed?.input === 'text' && stored?.input === 'rrv/in.txt', text(r));
	ctx.check('the text came through, cut at the chunk size the call set (60)', cut(pieces(typed), 'typed'), JSON.stringify(pieces(typed)).slice(0, 300));
	ctx.check('the stored file came through, cut at 60 too', cut(pieces(stored), 'stored'), JSON.stringify(pieces(stored)).slice(0, 300));
	const plain = await ctx.call(s, 'execute_read', pipeCall(address, { text: words('typed') }));
	ctx.check("without the parameter the pipe keeps its own chunk size (512): one piece", pieces(plain.body?.result?.outputs?.[0]).length === 1, JSON.stringify(pieces(plain.body?.result?.outputs?.[0])).slice(0, 200));

	const kept = await op('fs_read', { path: r.body?.result?.output_path ?? '', length: 1000000 });
	let saved = null;
	try {
		saved = JSON.parse(kept.result?.content ?? '');
	} catch {}
	ctx.check('the whole answer is in her store at output_path (execute_read fs_read)', JSON.stringify(saved?.result?.outputs) === JSON.stringify(r.body?.result?.outputs), kept.error ? kept.message : r.body?.result?.output_path);

	const refused = await ctx.call(s, 'execute_read', pipeCall(address, { text: 'x', params: { key: 'mine' } }));
	ctx.check('a parameter the model may not set (key) is refused by name, listing the ones it may', refused.error && refused.body?.error_type === 'InvalidArguments' && /\bkey\b/.test(refused.body?.message) && JSON.stringify(refused.body?.parameters) === '["chunk"]', text(refused));
	await stop(ctx, op, [r.body?.result?.token, ...(await inlineFiles(ctx, s, op, address))]);
}

// An inline pipeline takes the same stored file through send_files, read from the caller's own store
// with the pipe path's file code; no one reaches another's file or run that way. Returns its tokens.
async function inlineFiles(ctx, s, op, address) {
	const inlineEcho = () => ({ name: 'RRV inline echo', schema: 2, source: 'webhook_1', project_id: crypto.randomUUID(), components: [hook(), echo('webhook_1')] });
	const started = await op('use', { pipeline: inlineEcho() });
	const token = started.result?.token;
	ctx.check('alice starts an inline echo pipeline (execute_write use)', !started.error && token, text(started));
	const fed = await op('send_files', { token, files: ['rrv/in.txt'] });
	const out = fed.result?.outputs?.[0];
	ctx.check('it takes rrv/in.txt from her store through send_files (execute_write), one input, echoed whole', !fed.error && fed.result?.status === 'completed' && out?.input === 'rrv/in.txt' && said(out).includes('stored0') && said(out).includes('stored39'), text(fed));
	const kept = await op('fs_read', { path: fed.result?.output_path ?? '', length: 1000000 });
	ctx.check('that answer is in her store at output_path too (execute_read fs_read)', !kept.error && kept.result?.content?.includes('stored39'), kept.error ? kept.message : fed.result?.output_path);
	const missing = await op('send_files', { token, files: ['rrv/none.txt'] });
	const missingPipe = await ctx.call(s, 'execute_read', pipeCall(address, { files: ['rrv/none.txt'] }));
	ctx.check('a missing file answers the same NotFound as a pipe run by address', missing.body?.error_type === 'NotFound' && missing.message === String(missingPipe.body?.message ?? ''), `${text(missing)} / ${text(missingPipe)}`);
	const disk = await op('send_files', { token, files: ['/etc/hosts'] });
	ctx.check("a path on the engine machine's disk is no store file: NotFound", disk.body?.error_type === 'NotFound', text(disk));

	const hers = `=user/${ctx.fixtures.users.alice.userId}/rrv/in.txt`;
	const tokens = [token];
	for (const name of ['bob', 'carol']) {
		const other = opsFor(ctx, await ctx.as(name));
		const own = await other('use', { pipeline: inlineEcho() });
		tokens.push(own.result?.token);
		const read = await other('fs_read', { path: hers });
		const sent = await other('send_files', { token: own.result?.token, files: [hers] });
		ctx.check(`${name} can't send alice's file by her user id into their own run: refused as their fs_read of it is`, read.error && sent.error && sent.body?.error_type === read.body?.error_type && sent.message === read.message, `${text(read)} / ${text(sent)}`);
		await other('fs_write', { path: 'rrv/mine.txt', content: `${name}'s` });
		const into = await other('send_files', { token, files: ['rrv/mine.txt'] });
		ctx.check(`${name} can't send their own file into alice's inline run: the engine refuses another's run`, into.error && /not your control/.test(into.message), text(into));
		await stop(ctx, other, [own.result?.token]);
	}
	return [token];
}

// A run over 45 seconds finishes as an MCP task, and in an app without tasks through "still
// running", monitor and fs_read. The slow pipe uses alice's own sleep node, so it is destructive.
export async function longRun(ctx) {
	const node = await sleepNode(ctx);
	const address = await publish(ctx, 'slow', 'RRV slow', [hook(), step('sleep_1', node, 'webhook_1'), echo('sleep_1')]);
	ctx.note(`The slow pipe runs ${node}, which sleeps the seconds its text names. A node alice published counts as destructive, so the pipe runs through execute_destructive.`);

	const s = await ctx.as('alice');
	const op = opsFor(ctx, s);
	const started = Date.now();
	const first = await ctx.call(s, 'execute_destructive', pipeCall(address, { text: 'sleep 55 rrv without tasks' }), { timeoutMs: 120000 });
	const answeredIn = (Date.now() - started) / 1000;
	const running = first.body?.result ?? {};
	ctx.check(
		'an app without tasks (2025-11-25 client) gets "still running" with a token and an output path after about 45 seconds',
		!first.error && running.status === 'running' && running.token && running.output_path && answeredIn >= 44 && answeredIn < 60,
		`${answeredIn}s: ${text(first)}`
	);
	const waited = await op('monitor', { token: running.token, timeout: 45 }, { timeoutMs: 60000 });
	const doneIn = (Date.now() - started) / 1000;
	ctx.check('monitor on the token answers done once the run finished, past 55 seconds', waited.result?.done === true && waited.result?.reason === 'finished' && doneIn >= 55, `${waited.result?.reason} at ${doneIn}s`);
	const read = await op('fs_read', { path: running.output_path ?? '' });
	let saved = null;
	try {
		saved = JSON.parse(read.result?.content ?? '');
	} catch {}
	ctx.check('fs_read on the output path returns the pipe\'s answer', saved?.ok === true && said(saved?.result?.outputs?.[0]).includes('rrv without tasks'), read.error ? read.message : (read.result?.content ?? '').slice(0, 300));

	const [task] = await ctx.tasks('alice', [{ tool: 'execute_destructive', arguments: pipeCall(address, { text: 'sleep 50 rrv as a task' }), answer: 'accept' }], 'carol');
	const polls = task.task?.polls ?? [];
	const last = polls[polls.length - 1];
	ctx.write('task.json', task.task ?? task);
	ctx.check('an app with MCP tasks (2026-07-28 client) is asked first, then handed a task at once', task.asked?.length === 1 && task.task?.handed?.resultType === 'task' && task.task?.handed?.status === 'working' && (task.task?.handed?.taskId ?? '').length >= 32, JSON.stringify(task.task?.handed ?? task.error));
	ctx.check('tasks/get reports it working, then completed past 45 seconds', polls.some((p) => p.status === 'working') && last?.status === 'completed' && last.s >= 45, JSON.stringify(polls.map((p) => `${p.s}s ${p.status}`)));
	ctx.check("the task's result is the pipe's answer", !task.error && said(task.body?.result?.outputs?.[0]).includes('rrv as a task'), text(task));
	ctx.check("carol (another org) can neither read nor cancel alice's task", NOT_YOURS.test(task.task?.other?.get?.error ?? '') && NOT_YOURS.test(task.task?.other?.cancel?.error ?? ''), JSON.stringify(task.task?.other));
	ctx.uncovered = 'Claude web and ChatGPT themselves: hosted apps need a public address and sign-in (build.md, Proof), so the task path ran on the official Python client with a tasks extension and the other path on the TypeScript client';
	await stop(ctx, op, [running.token, task.body?.result?.token]);
}
