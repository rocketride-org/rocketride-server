// rrv evals: the agent tests, run once per piece after verify passes and never inside it. An
// mcp-use agent works through ../evals/suites against the instance's engines as the fixture's
// callers and a judge model scores it. Results go to <proof>/evals/ and report.md.
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { PROOF_ROOT, SAAS_REPO, instancePaths, lockInstance } from './instance.mjs';
import { OSS_KEY, cleanEnv, launch } from './launch.mjs';
import { cleanup } from './cleanup.mjs';
import { run } from './proc.mjs';
import { redactTree, secretsOf } from './verify.mjs';

const EVALS = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'evals');
const CACHE = process.env.RRV_CACHE || path.join(os.homedir(), '.cache', 'verify-rocketride-mcp');
// tokenstash keeps ANTHROPIC_API_KEY here; only the runner's own process reads the file.
const ENV_FILE = process.env.RRV_EVALS_ENV_FILE || path.join(SAAS_REPO, '.env.local');

// The runner's Python, installed once per requirements hash like the pinned Node tools.
function evalsPython() {
	const req = path.join(EVALS, 'requirements.txt');
	const venv = path.join(CACHE, `evals-py-${crypto.createHash('sha256').update(fs.readFileSync(req)).digest('hex').slice(0, 12)}`);
	if (!fs.existsSync(path.join(venv, '.ready'))) {
		const stage = `${venv}.stage-${process.pid}`;
		const quiet = { stdio: ['ignore', 2, 2] };
		fs.rmSync(stage, { recursive: true, force: true });
		execFileSync('uv', ['venv', '--quiet', '--python', '3.12', stage], quiet);
		execFileSync('uv', ['pip', 'install', '--quiet', '--python', path.join(stage, 'bin', 'python'), '-r', req], quiet);
		fs.writeFileSync(path.join(stage, '.ready'), '');
		fs.rmSync(venv, { recursive: true, force: true });
		fs.renameSync(stage, venv);
	}
	return path.join(venv, 'bin', 'python');
}

function proofDirOf(piece, worktree, instance) {
	const git = (...args) => execFileSync('git', ['-C', worktree, ...args], { encoding: 'utf8' }).trim();
	const base = path.join(PROOF_ROOT, String(piece), `${git('rev-parse', '--short=9', 'HEAD')}${git('status', '--porcelain') ? '-dirty' : ''}`);
	const dir = [`${base}-${instance}`, base].find((d) => fs.existsSync(path.join(d, 'report.md')));
	if (!dir) throw new Error(`no verify proof at ${base}; run \`rrv verify ${piece}\` at this commit first`);
	return dir;
}

// The callers journeys use: oss on the OSS engine, every fixture user and scoped key on SaaS.
function targets(state) {
	const fx = JSON.parse(fs.readFileSync(instancePaths(state.name).fixtures, 'utf8'));
	const saas = `http://127.0.0.1:${state.ports.saas}/mcp`;
	const out = { oss: { url: `http://127.0.0.1:${state.ports.oss}/mcp`, token: OSS_KEY } };
	for (const [id, caller] of Object.entries({ ...fx.users, ...fx.scopedKeys })) out[id] = { url: saas, token: caller.key };
	return out;
}

export async function evals({ piece, instance, worktree, keep }) {
	const proofDir = proofDirOf(piece, worktree, instance);
	const out = path.join(proofDir, 'evals');
	const python = evalsPython();
	const unlock = lockInstance(instance);
	if (fs.existsSync(out)) fs.renameSync(out, `${out}.prev-${new Date().toISOString().replace(/[:.]/g, '-')}`);
	let result;
	try {
		const state = await launch({ name: instance, worktree });
		result = await run({
			cmd: python,
			args: [path.join(EVALS, 'run_evals.py'), '--suites', path.join(EVALS, 'suites'), '--env-file', ENV_FILE, '--out', out],
			cwd: instancePaths(instance).tmp,
			env: cleanEnv({ RRV_EVAL_TARGETS: JSON.stringify(targets(state)) }),
			logFile: path.join(out, 'log.txt'),
			timeoutMs: 30 * 60 * 1000,
		});
	} finally {
		const secrets = secretsOf(instance);
		if (!keep) await cleanup(instance);
		unlock();
		if (fs.existsSync(out)) redactTree(out, secrets);
	}
	const read = (f) => (fs.existsSync(path.join(out, f)) ? fs.readFileSync(path.join(out, f), 'utf8') : null);
	const body = read('report.md') ?? `No results: the runner exited ${result.code}. See [evals/log.txt](evals/log.txt).`;
	const reportFile = path.join(proofDir, 'report.md');
	const head = fs.readFileSync(reportFile, 'utf8').split('\n## Agent evals\n')[0].trimEnd();
	const intro = `Run once with \`rrv evals ${piece}\` on ${new Date().toISOString()}, outside verify. Transcripts, scores, tokens, cost and model names per task: [evals/results.json](evals/results.json). Log: [evals/log.txt](evals/log.txt).`;
	fs.writeFileSync(reportFile, `${head}\n\n## Agent evals\n\n${intro}\n\n${body}`);
	const summary = result.tail.match(/^evals: .*$/m)?.[0] ?? `evals: runner exited ${result.code}; see ${path.join(out, 'log.txt')}`;
	return { ok: result.code === 0, proofDir, summary };
}
