// Journeys for the redesigned tool layer whose behavior the plan pins down exactly. They are
// reported "not built" until their feature exists; then they run as written here.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { run } from '../lib/proc.mjs';
import { cleanEnv, engineOf } from '../lib/launch.mjs';
import { echoPipe } from './context.mjs';

const FIVE = ['search', 'execute_read', 'execute_write', 'execute_destructive', 'upload_file'];
const TOOL_FOR = { read: 'execute_read', write: 'execute_write', destructive: 'execute_destructive', delete: 'execute_destructive' };

export async function fiveTools(ctx) {
	for (const engine of ['saas', 'oss']) {
		const tools = ctx.tools[engine];
		ctx.check(`${engine}: tools/list is exactly the 5 tools`, tools.length === 5 && FIVE.every((t) => tools.includes(t)), tools.join(', '));
	}
	const s = await ctx.as('alice');
	let answer;
	try {
		const r = await ctx.call(s, 'run_pipeline', { pipeline: {} });
		answer = { error: r.error, text: JSON.stringify(r.body) };
	} catch (error) {
		answer = { error: true, text: String(error.message) };
	}
	ctx.check('calling an old tool name (run_pipeline) errors and points to search', answer.error && /\bsearch\b/.test(answer.text), answer.text.slice(0, 300));
}

function loadTable(ctx) {
	const file = path.join(ctx.worktree, 'packages', 'client-common', 'operations.yaml');
	const json = execFileSync(engineOf(ctx.worktree), ['-c', 'import json,sys,yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1]))))', file], { encoding: 'utf8', env: cleanEnv({}) });
	const doc = JSON.parse(json);
	const rows = doc.functions ?? doc.operations ?? doc;
	return Object.entries(rows).map(([name, row]) => ({ name, kind: row.kind, group: row.group }));
}

// Every function through both wrong tools (refused, naming the right one), and through the
// right tool (not refused for its tool). Elicitation is declined, so nothing destructive runs.
export async function executeSplit(ctx) {
	const rows = loadTable(ctx);
	ctx.write('function-table.json', rows);
	ctx.check('the function table has 122 rows', rows.length === 122, `${rows.length} rows`);
	const s = await ctx.as('alice');
	s.onElicit = () => ({ action: 'decline' });
	const misses = [];
	for (const row of rows) {
		const right = TOOL_FOR[row.kind];
		if (!right) {
			misses.push(`${row.name}: unknown kind ${row.kind}`);
			continue;
		}
		for (const tool of Object.values(TOOL_FOR).filter((t, i, a) => a.indexOf(t) === i)) {
			const r = await ctx.call(s, tool, { kind: 'function', name: row.name, args: {} });
			const text = JSON.stringify(r.body ?? '');
			const namesRight = text.includes(right);
			if (tool !== right && !(r.error && namesRight)) misses.push(`${row.name} via ${tool}: ${r.error ? 'error without naming ' + right : 'ran'}`);
			if (tool === right && r.error && /wrong tool|use execute_/i.test(text)) misses.push(`${row.name} via ${tool}: refused as the wrong tool`);
		}
	}
	ctx.write('split-misses.json', misses);
	ctx.check('each function runs only through the tool for its kind, and the wrong tool names the right one', misses.length === 0, misses.length ? `${misses.length} misses, first: ${misses[0]}` : `${rows.length * 3} calls`);
}

const PERMISSIONS = ['read', 'write', 'destructive'];

// The seed's and an upload's own summary functions, on the worktree's engine, given one definition
// with each permission: the engine expands it (services.cpp checkShape) or refuses it.
const PERMISSION_DOORS = `
import json

from ai.account.node_deploy import summary_record
from ai.account.seed_nodes import node_summary_of


def definition(permission):
    return {'title': 'RRV Permission Probe', 'protocol': 'rrv_permission_probe://', 'path': 'nodes.rrv_permission_probe',
            'register': 'filter', 'node': 'python', 'classType': ['text'], 'capabilities': [],
            'lanes': {'text': ['text']}, 'properties': [], 'permission': permission}


def seed(d):
    return node_summary_of({'moduleId': 'rrv_permission_probe', 'services': 'services.json'}, {'services.json': json.dumps(d).encode()})


def upload(d):
    return summary_record({'nodeId': 'rrv_permission_probe', 'services': {'services.json': d}, 'icons': {}})


out = {}
for permission in ('write', 'admin'):
    for door, call in (('seed', seed), ('upload', upload)):
        try:
            out[f'{door} {permission}'] = {'ok': True, 'permission': call(definition(permission))['summary'].get('permission')}
        except Exception as exc:
            out[f'{door} {permission}'] = {'ok': False, 'error': f'{type(exc).__name__}: {exc}'}
print('RRV_DOORS ' + json.dumps(out))
`;

// Every shipped node declares its permission, the engine carries it into the service list a client
// reads, interfaces() answers a published pipe's, and any other value is refused at seed and upload.
export async function nodePermission(ctx) {
	const wt = ctx.worktree;
	const server = path.join(wt, 'dist', 'server');
	const env = cleanEnv({ RR_NODES: path.join(wt, 'nodes', 'src', 'nodes') });
	const r = await run({
		cmd: engineOf(wt),
		args: ['-m', 'pytest', '-p', 'no:cacheprovider', '-v', path.join(wt, 'nodes', 'test', 'test_permission.py'), '--rootdir', path.join(wt, 'nodes')],
		cwd: server,
		env,
		logFile: path.join(ctx.dir, 'test_permission.log'),
	});
	ctx.check('nodes/test/test_permission.py passes', r.code === 0, `exit ${r.code}`);

	// A file that names no protocol is a shared property file: the engine allows only propertyDefinitions in it
	const declared = {};
	const missing = [];
	let shared = 0;
	const root = path.join(wt, 'nodes', 'src', 'nodes');
	for (const node of fs.readdirSync(root)) {
		const dir = path.join(root, node);
		if (!fs.statSync(dir).isDirectory()) continue;
		for (const f of fs.readdirSync(dir).filter((f) => /^services.*\.json$/.test(f))) {
			const body = fs.readFileSync(path.join(dir, f), 'utf8');
			const type = body.match(/^\s*"protocol"\s*:\s*"([^":]+):\/\/"/m)?.[1]?.toLowerCase();
			if (!type) {
				shared += 1;
				continue;
			}
			const permission = body.match(/^\s*"permission"\s*:\s*"(read|write|destructive)"/m)?.[1];
			if (permission) declared[type] = permission;
			else missing.push(`${node}/${f}`);
		}
	}
	ctx.write('nodes-without-permission.json', missing);
	ctx.write('declared-permissions.json', declared);
	ctx.check(
		'every node definition declares permission read, write or destructive',
		missing.length === 0,
		missing.length ? `${missing.length} missing, first ${missing[0]}` : `${Object.keys(declared).length} definitions; ${shared} shared property files left out`
	);

	const [listing] = await ctx.sdk('alice', [{ method: 'get_services' }]);
	const services = listing.ok ? (listing.result?.services ?? {}) : {};
	const listed = Object.fromEntries(Object.entries(services).map(([name, summary]) => [name, summary?.permission ?? null]));
	ctx.write('listed-permissions.json', listed);
	const wrong = Object.entries(listed).filter(([name, permission]) => !PERMISSIONS.includes(permission) || (declared[name.toLowerCase()] && declared[name.toLowerCase()] !== permission));
	ctx.check(
		"the SaaS engine's service list (seeded rail rows) carries each node's declared permission",
		listing.ok && Object.keys(listed).length > 0 && wrong.length === 0,
		listing.ok ? (wrong.length ? `${wrong.length} wrong, first ${wrong[0].join(': ')}` : `${Object.keys(listed).length} services, all match`) : listing.error
	);

	// webhook -> anonymize_text -> response, exposing one parameter an LLM may set and one it may not
	const dir = path.join(ctx.scratch, 'masked');
	fs.mkdirSync(dir, { recursive: true });
	const pipe = echoPipe('rrv permission masked echo');
	pipe.components.splice(1, 0, { id: 'anon_1', provider: 'anonymize_text', config: {}, input: [{ lane: 'text', from: 'webhook_1' }] });
	pipe.components[2].input = [{ lane: 'text', from: 'anon_1' }];
	pipe.parameters = { maskChar: 'anon_1.anonymizeChar', entities: 'anon_1.entityTypes' };
	const file = path.join(dir, 'masked.pipe');
	fs.writeFileSync(file, JSON.stringify(pipe, null, 2));
	fs.writeFileSync(path.join(dir, 'README.md'), '# RRV permission masked echo\n\nMasks personal data in its text input and echoes it back. Published by verify-rocketride-mcp.\n');
	const address = `${ctx.fixtures.orgs.A.developerId}.${pipe.project_id}`;
	const [published, answer] = await ctx.sdk('alice', [
		{ method: 'deploy.add_pipe', args: [file], kwargs: { deploy_to: '@me', comment: 'rrv p04 permission' } },
		{ method: 'interfaces', args: [address] },
	]);
	const providers = pipe.components.map((c) => c.provider);
	const expected = providers.map((p) => declared[p]).reduce((a, b) => (PERMISSIONS.indexOf(a) >= PERMISSIONS.indexOf(b) ? a : b));
	ctx.check(
		`interfaces() answers the published pipe's permission: ${expected}, the most of its nodes' (${providers.map((p) => `${p} ${declared[p]}`).join(', ')})`,
		published.ok && answer.ok && answer.result?.permission === expected,
		published.ok ? (answer.ok ? `permission ${answer.result?.permission}` : answer.error) : published.error
	);
	const flags = Object.fromEntries((answer.ok ? (answer.result?.parameters ?? []) : []).map((p) => [p.name, p.tool]));
	ctx.check(
		"interfaces() tells each exposed parameter's tool flag: maskChar true, entities false (anonymize marks it \"tool\": false)",
		flags.maskChar === true && flags.entities === false,
		answer.ok ? JSON.stringify(flags) : answer.error
	);

	const script = path.join(ctx.scratch, 'permission_doors.py');
	fs.writeFileSync(script, PERMISSION_DOORS);
	const doorsLog = path.join(ctx.dir, 'permission-doors.log');
	const probe = await run({ cmd: engineOf(wt), args: [script], cwd: server, env, logFile: doorsLog });
	const doors = JSON.parse(fs.readFileSync(doorsLog, 'utf8').match(/^RRV_DOORS (.*)$/m)?.[1] ?? '{}');
	ctx.write('permission-doors.json', doors);
	ctx.check(
		'a definition with permission "write" is seeded and uploaded with it in the summary',
		probe.code === 0 && doors['seed write']?.permission === 'write' && doors['upload write']?.permission === 'write',
		JSON.stringify({ seed: doors['seed write'], upload: doors['upload write'] })
	);
	ctx.check(
		'a definition with permission "admin" is refused at seed and at upload, naming permission',
		['seed admin', 'upload admin'].every((door) => doors[door]?.ok === false && /The permission of .* must be one of "read", "write" or "destructive"/.test(doors[door]?.error ?? '')),
		JSON.stringify({ seed: doors['seed admin']?.error, upload: doors['upload admin']?.error })
	);
}
