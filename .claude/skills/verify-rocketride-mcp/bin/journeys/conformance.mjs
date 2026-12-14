// The official MCP conformance suite against both engines' /mcp, judged against the
// fixture-only baseline in conformance-baseline.yaml.
import fs from 'node:fs';
import path from 'node:path';
import { run } from '../lib/proc.mjs';
import { startAuthProxy } from '../lib/authproxy.mjs';

const SCRIPTS = path.dirname(path.dirname(new URL(import.meta.url).pathname));
const BIN = path.join(SCRIPTS, 'node_modules', '.bin', 'conformance');
const BASELINE = path.join(SCRIPTS, 'conformance-baseline.yaml');

export async function conformance(ctx) {
	for (const [engine, caller] of [['oss', 'oss'], ['saas', 'alice']]) {
		const port = engine === 'oss' ? ctx.state.ports.oss : ctx.state.ports.saas;
		const proxy = await startAuthProxy({ port: ctx.state.ports.proxy, target: `http://127.0.0.1:${port}`, token: ctx.token(caller) });
		const log = path.join(ctx.dir, `conformance-${engine}.log`);
		let r;
		try {
			r = await run({
				cmd: BIN,
				args: ['server', '--url', `http://127.0.0.1:${ctx.state.ports.proxy}/mcp`, '--expected-failures', BASELINE, '-o', path.join(ctx.dir, `conformance-${engine}`)],
				cwd: ctx.scratch,
				env: process.env,
				logFile: log,
				timeoutMs: 15 * 60 * 1000,
			});
		} finally {
			await proxy.stop();
		}
		const text = fs.readFileSync(log, 'utf8').replace(/\x1b\[[0-9;]*m/g, '');
		const section = (title) => (text.split(title)[1] ?? '').split('\n\n')[0].split('\n').map((l) => l.replace(/^\s*[✗✓~]\s*/, '').trim()).filter(Boolean);
		const unexpected = section('Unexpected failures (not in baseline):');
		const stale = section('Stale baseline entries (now passing - remove from baseline):');
		const total = text.match(/Total: (\d+) passed, (\d+) failed/);
		ctx.check(
			`${engine}: conformance passes against the fixture-only baseline`,
			r.code === 0,
			`exit ${r.code}; ${total ? `${total[1]} checks passed, ${total[2]} failed` : 'no total'}; unexpected: ${unexpected.join(', ') || 'none'}; stale: ${stale.join(', ') || 'none'}`
		);
	}
	ctx.note('The suite has no header option, so a local proxy adds the bearer and passes Host and Origin through unchanged.');
}
