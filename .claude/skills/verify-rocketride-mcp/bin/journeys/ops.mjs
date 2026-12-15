// Function calls through the execute tools. The tool that runs each function comes from its kind in
// packages/client-common/operations.yaml, so a journey can't route a function through the wrong tool.
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { cleanEnv, engineOf } from '../lib/launch.mjs';

export const TOOL_FOR = { read: 'execute_read', write: 'execute_write', delete: 'execute_destructive' };

const tables = new Map();

// Every row of the function table: {name, kind, group, target, untrusted, starts_pipe}.
export function loadTable(ctx) {
	if (!tables.has(ctx.worktree)) {
		const file = path.join(ctx.worktree, 'packages', 'client-common', 'operations.yaml');
		const json = execFileSync(engineOf(ctx.worktree), ['-c', 'import json,sys,yaml; print(json.dumps(yaml.safe_load(open(sys.argv[1]))))', file], { encoding: 'utf8', env: cleanEnv({}) });
		tables.set(ctx.worktree, Object.entries(JSON.parse(json)).map(([name, row]) => ({ name, ...row })));
	}
	return tables.get(ctx.worktree);
}

export function toolFor(ctx, name) {
	const row = loadTable(ctx).find((r) => r.name === name);
	if (!row) throw new Error(`no function ${name} in operations.yaml`);
	return TOOL_FOR[row.kind];
}

// op(function, args, options) -> {error, body, result, message, raw} for one recorded session.
export function opsFor(ctx, session) {
	return async (name, args = {}, options) => {
		const r = await ctx.call(session, toolFor(ctx, name), { kind: 'function', name, args }, options);
		return { ...r, result: r.body?.result, message: String(r.body?.message ?? r.body?.text ?? '') };
	};
}
