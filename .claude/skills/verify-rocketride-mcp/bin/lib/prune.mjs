// ai:sync copies the worktree's ai source over dist/server/ai and never deletes, so a Python file
// the worktree removed stays in the engine (and in a clone of the integration engine). Remove the
// MCP module's leftovers, so dist runs exactly the worktree's code.
import fs from 'node:fs';
import path from 'node:path';

export function pruneDeletedMcpFiles(worktree) {
	const rel = ['ai', 'modules', 'mcp'];
	const src = path.join(worktree, 'packages', 'ai', 'src', ...rel);
	const dist = path.join(worktree, 'dist', 'server', ...rel);
	const removed = [];
	const walk = (dir) => {
		for (const entry of fs.existsSync(dir) ? fs.readdirSync(dir, { withFileTypes: true }) : []) {
			const full = path.join(dir, entry.name);
			if (entry.isDirectory()) {
				if (!['__pycache__', 'node_modules'].includes(entry.name)) walk(full);
			} else if (entry.name.endsWith('.py') && !fs.existsSync(path.join(src, path.relative(dist, full)))) {
				fs.rmSync(full);
				removed.push(path.relative(dist, full));
			}
		}
	};
	walk(dist);
	return removed;
}
