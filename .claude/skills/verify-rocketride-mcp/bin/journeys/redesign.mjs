// Journeys for the redesigned tool layer whose behavior the plan pins down exactly. They are
// reported "not built" until their feature exists; then they run as written here.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { run } from '../lib/proc.mjs';
import { cleanEnv, engineOf } from '../lib/launch.mjs';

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

export async function nodePermission(ctx) {
	const wt = ctx.worktree;
	const r = await run({
		cmd: engineOf(wt),
		args: ['-m', 'pytest', '-p', 'no:cacheprovider', '-v', path.join(wt, 'nodes', 'test', 'test_permission.py'), '--rootdir', path.join(wt, 'nodes')],
		cwd: path.join(wt, 'dist', 'server'),
		env: cleanEnv({ RR_NODES: path.join(wt, 'nodes', 'src', 'nodes') }),
		logFile: path.join(ctx.dir, 'test_permission.log'),
	});
	ctx.check('nodes/test/test_permission.py passes', r.code === 0, `exit ${r.code}`);
	const missing = [];
	const root = path.join(wt, 'nodes', 'src', 'nodes');
	for (const node of fs.readdirSync(root)) {
		const dir = path.join(root, node);
		if (!fs.statSync(dir).isDirectory()) continue;
		for (const f of fs.readdirSync(dir).filter((f) => /^services.*\.json$/.test(f))) {
			const body = fs.readFileSync(path.join(dir, f), 'utf8');
			if (!/^\s*"permission"\s*:\s*"(read|write|destructive)"/m.test(body)) missing.push(`${node}/${f}`);
		}
	}
	ctx.write('nodes-without-permission.json', missing);
	ctx.check('every services*.json declares permission read, write or destructive', missing.length === 0, missing.length ? `${missing.length} missing, first ${missing[0]}` : 'all declare it');
}
