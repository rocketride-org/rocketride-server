// Every unit suite, run as direct commands on the worktree's own engine. Builder test
// actions are not used: in a light worktree they compile a whole engine (about 4 GB).
// The node and SDK suites get a test engine of their own inside the instance's slot.
import fs from 'node:fs';
import path from 'node:path';
import { instancePaths } from './instance.mjs';
import { run, readRecords, stopRecord } from './proc.mjs';
import { OSS_KEY, cleanEnv, engineOf, ossEnv, pgUrls, startEngine, waitMcp } from './launch.mjs';

const PYTEST = ['-m', 'pytest', '-p', 'no:cacheprovider', '-v'];

function pytestCounts(text) {
	const line = [...text.matchAll(/^.*=+ (.*\d+ (?:passed|failed|error|errors|skipped|deselected).*) in [\d.]+s.*=+\s*$/gm)].map((m) => m[1]);
	const counts = { passed: 0, failed: 0, errors: 0, skipped: 0 };
	for (const summary of line) {
		for (const [, n, what] of summary.matchAll(/(\d+) (passed|failed|errors?|skipped)/g)) {
			const key = what.startsWith('error') ? 'errors' : what;
			counts[key] += Number(n);
		}
	}
	return { ...counts, runs: line.length };
}

function jestCounts(text) {
	const tests = text.match(/^Tests:\s+(.*)$/m)?.[1] ?? '';
	const suites = text.match(/^Test Suites:\s+(.*)$/m)?.[1] ?? '';
	const n = (s, what) => Number(s.match(new RegExp(`(\\d+) ${what}`))?.[1] ?? 0);
	return { passed: n(tests, 'passed'), failed: n(tests, 'failed'), skipped: n(tests, 'skipped'), suites: suites, runs: tests ? 1 : 0 };
}

async function withTestEngine(state, { mock }, body) {
	const p = instancePaths(state.name);
	fs.rmSync(p.storeSuite, { recursive: true, force: true });
	fs.mkdirSync(p.storeSuite, { recursive: true });
	const env = { ...ossEnv(state, p.storeSuite), ...(mock ? { RR_MOCK: path.join(state.worktree, 'nodes', 'test', 'mocks') } : {}) };
	const rec = await startEngine(state, { name: 'suite', args: ['ai/eaas.py'], env, port: state.ports.suite, tasks: state.ports.suiteTasks });
	try {
		await waitMcp('test engine', `http://127.0.0.1:${state.ports.suite}/mcp`, OSS_KEY, rec);
		return await body(`http://127.0.0.1:${state.ports.suite}`);
	} finally {
		await stopRecord(rec, p.pids);
	}
}

// Each suite: what it is, how to run it, how to read its counts.
export function suiteTable(state) {
	const wt = state.worktree;
	const server = path.join(wt, 'dist', 'server');
	const engine = engineOf(wt);
	const nodesEnv = { RR_NODES: path.join(wt, 'nodes', 'src', 'nodes'), TMPDIR: instancePaths(state.name).tmp };
	const doors = path.join(wt, 'packages', 'ai', 'tests', 'ai', 'egress', 'doors');
	return [
		{
			id: 'ai-quick',
			what: 'server Python, the quick suite ./builder ai:test runs (coverage off)',
			parse: pytestCounts,
			steps: () => [{ cmd: engine, args: [...PYTEST, path.join(wt, 'packages', 'ai', 'tests'), '--rootdir', path.join(wt, 'packages', 'ai'), '--no-cov', '--ignore', doors, '-m', 'not slow and not full'], cwd: server, env: cleanEnv({ ...nodesEnv, RR_TEST_STRICT: '1' }) }],
		},
		{
			id: 'ai-vector-door',
			what: 'the vector door suite live against the instance pgvector (RR_TEST_PG_DSN), which ai:test leaves out',
			parse: pytestCounts,
			steps: () => [{ cmd: engine, args: [...PYTEST, path.join(doors, 'test_vector.py'), '--rootdir', path.join(wt, 'packages', 'ai'), '--no-cov', '-m', 'not slow', '-rs'], cwd: server, env: cleanEnv({ ...nodesEnv, RR_TEST_STRICT: '1', RR_TEST_PG_DSN: pgUrls(state).tenant }) }],
		},
		{
			id: 'nodes',
			what: 'nodes: the main pass against a test engine with RR_MOCK, then the five repo checks ./builder nodes:test runs',
			parse: pytestCounts,
			engine: { mock: true },
			steps: (uri) => {
				const env = cleanEnv({ ...nodesEnv, RR_MOCK: path.join(wt, 'nodes', 'test', 'mocks'), ROCKETRIDE_URI: uri, ROCKETRIDE_APIKEY: OSS_KEY, RR_TEST_LIVE_SERVER: '1', RR_STORE_URL: `filesystem://${instancePaths(state.name).storeSuite}`, RR_TEST_PG_DSN: pgUrls(state).tenant });
				const checks = ['test_validate_node_readme.py', 'test_lint_node_code.py', 'test_outbound_nodes.py', 'test_no_duplicate_definitions.py', 'test_lint_node_forms.py'];
				// pytest anchors a relative --ignore-glob at the cwd (dist/server), where it matches
				// nothing, and the full tests' large models then ran and filled the disk.
				const full = path.join(wt, 'nodes', '**', 'test_*_full');
				return [
					{ cmd: engine, args: [...PYTEST, path.join(wt, 'nodes', 'test'), '--rootdir', path.join(wt, 'nodes'), '--ignore-glob', `${full}.py`, '--ignore-glob', `${full}/**`, '-m', 'not skip_node', '-n', '8', '--dist', 'loadgroup'], cwd: server, env },
					...checks.map((f) => ({ cmd: engine, args: [...PYTEST, path.join(wt, 'tests', f)], cwd: wt, env })),
				];
			},
		},
		{
			id: 'client-python',
			what: 'Python SDK against a test engine, as ./builder client-python:test runs it',
			parse: pytestCounts,
			engine: { mock: false },
			steps: (uri) => [{ cmd: engine, args: [...PYTEST, path.join(wt, 'packages', 'client-python', 'tests'), '--rootdir', path.join(wt, 'packages', 'client-python')], cwd: server, env: cleanEnv({ ...nodesEnv, ROCKETRIDE_URI: uri, ROCKETRIDE_APIKEY: OSS_KEY }) }],
		},
		{
			id: 'client-typescript',
			what: 'TypeScript SDK: build, then jest against a test engine, as ./builder client-typescript:test runs it',
			parse: jestCounts,
			engine: { mock: false },
			steps: (uri) => [
				{ cmd: path.join(wt, 'builder'), args: ['client-typescript:build'], cwd: wt, env: cleanEnv({}), countless: true },
				{ cmd: path.join(wt, 'packages', 'client-typescript', 'node_modules', '.bin', 'jest'), args: ['--verbose'], cwd: path.join(wt, 'packages', 'client-typescript'), env: cleanEnv({ ROCKETRIDE_URI: uri, ROCKETRIDE_APIKEY: OSS_KEY }) },
			],
		},
	];
}

export async function runSuites(state, proofDir, { only } = {}) {
	const results = [];
	for (const suite of suiteTable(state)) {
		if (only && !only.includes(suite.id)) continue;
		process.stderr.write(`rrv: suite ${suite.id}\n`);
		const exec = async (uri) => {
			const out = { id: suite.id, what: suite.what, commands: [], counts: { passed: 0, failed: 0, errors: 0, skipped: 0 } };
			for (const [i, step] of suite.steps(uri).entries()) {
				const log = path.join(proofDir, 'suites', `${suite.id}${i ? `-${i}` : ''}.log`);
				const r = await run({ ...step, logFile: log, timeoutMs: 45 * 60 * 1000 });
				const counts = step.countless ? null : suite.parse(r.tail.length >= 20000 ? fs.readFileSync(log, 'utf8') : r.tail);
				out.commands.push({ command: [step.cmd, ...step.args].join(' '), cwd: step.cwd, exit: r.code, seconds: r.seconds, counts, log: path.relative(proofDir, log) });
				if (counts) for (const k of ['passed', 'failed', 'errors', 'skipped']) out.counts[k] += counts[k] ?? 0;
			}
			out.ok = out.commands.every((c) => c.exit === 0 && (c.counts === null || (c.counts.runs > 0 && c.counts.failed === 0 && (c.counts.errors ?? 0) === 0)));
			return out;
		};
		results.push(suite.engine ? await withTestEngine(state, suite.engine, exec) : await exec(null));
	}
	return results;
}

export async function stopTestEngines(state) {
	const p = instancePaths(state.name);
	for (const rec of readRecords(p.pids).filter((r) => r.name === 'suite')) await stopRecord(rec, p.pids);
}
