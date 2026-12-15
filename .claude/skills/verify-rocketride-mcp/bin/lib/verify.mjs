// The one command: launch, doctor, suites, journeys, report, cleanup. Proof goes to
// PROOF_ROOT/<piece>/<short-sha>/ and outlives the cleanup.
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { PROOF_ROOT, instancePaths, lockInstance, readState } from './instance.mjs';
import { launch, OSS_KEY } from './launch.mjs';
import { doctor, surfaceOf } from './doctor.mjs';
import { cleanup } from './cleanup.mjs';
import { runSuites, stopTestEngines } from './suites.mjs';
import { probe } from './mcp.mjs';
import { writeReport } from './report.mjs';
import { JOURNEYS, SYSTEM_CHECKS } from '../journeys/index.mjs';
import { JourneyContext } from '../journeys/context.mjs';

const git = (wt, ...args) => execFileSync('git', ['-C', wt, ...args], { encoding: 'utf8' }).trim();

// A lock dir holding its owner's pid; one whose owner died (a killed run) is taken over.
function takeLock(lock) {
	try {
		fs.mkdirSync(lock);
	} catch {
		let owner = 0;
		try {
			owner = Number(fs.readFileSync(path.join(lock, 'pid'), 'utf8').trim());
		} catch {
			if (Date.now() - fs.statSync(lock).mtimeMs < 60000) return false;
		}
		try {
			if (owner) process.kill(owner, 0);
			if (owner) return false;
		} catch (error) {
			if (error.code !== 'ESRCH') return false;
		}
	}
	fs.writeFileSync(path.join(lock, 'pid'), String(process.pid));
	return true;
}

// <piece>/<sha>/, or <piece>/<sha>-<instance>/ while another instance is verifying the same
// commit (a builder and a reviewer can).
export function proofDirFor(piece, worktree, instance) {
	const sha = git(worktree, 'rev-parse', '--short=9', 'HEAD');
	const dirty = git(worktree, 'status', '--porcelain').length > 0;
	const base = path.join(PROOF_ROOT, String(piece), `${sha}${dirty ? '-dirty' : ''}`);
	fs.mkdirSync(path.dirname(base), { recursive: true });
	const dir = [base, `${base}-${instance}`].find((d) => takeLock(`${d}.lock`));
	if (!dir) throw new Error(`another verify is writing ${base}-${instance} (remove its .lock if no run is going)`);
	const lock = `${dir}.lock`;
	if (fs.existsSync(dir)) fs.renameSync(dir, `${dir}.prev-${new Date().toISOString().replace(/[:.]/g, '-')}`);
	fs.mkdirSync(dir, { recursive: true });
	return { dir, lock, sha, dirty };
}

export function secretsOf(name) {
	const p = instancePaths(name);
	const state = readState(name);
	const out = Object.values(state?.secrets ?? {});
	try {
		const fx = JSON.parse(fs.readFileSync(p.fixtures, 'utf8'));
		for (const u of Object.values(fx.users)) out.push(u.key);
		for (const k of Object.values(fx.scopedKeys)) out.push(k.key);
	} catch {}
	return out.filter((s) => s && s.length >= 8);
}

// Anthropic keys are matched by shape: the evals runner holds one that rrv never sees.
export function redact(text, secrets) {
	for (const s of secrets) text = text.split(s).join('<redacted>');
	return text.replace(/sk-ant-[\w-]+/g, '<redacted>');
}

function copyLogs(name, proofDir, secrets) {
	const src = instancePaths(name).logs;
	const dst = path.join(proofDir, 'logs');
	fs.mkdirSync(dst, { recursive: true });
	for (const f of fs.existsSync(src) ? fs.readdirSync(src) : []) {
		const text = fs.readFileSync(path.join(src, f), 'utf8');
		fs.writeFileSync(path.join(dst, f), redact(text.length > 5e6 ? text.slice(-5e6) : text, secrets));
	}
}

// Every text file in the proof, whoever wrote it, loses the instance's keys and passwords.
export function redactTree(dir, secrets) {
	for (const rel of filesUnder(dir, dir)) {
		if (!/\.(json|jsonl|log|txt|md|yaml)$/.test(rel)) continue;
		const file = path.join(dir, rel);
		const text = fs.readFileSync(file, 'utf8');
		const clean = redact(text, secrets);
		if (clean !== text) fs.writeFileSync(file, clean);
	}
}

function filesUnder(dir, base) {
	return fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) => (e.isDirectory() ? filesUnder(path.join(dir, e.name), base) : [path.relative(base, path.join(dir, e.name))]));
}

export async function runJourneys(state, proofDir, suites, only, piece) {
	const fixtures = JSON.parse(fs.readFileSync(instancePaths(state.name).fixtures, 'utf8'));
	const tools = {
		saas: await probe(`http://127.0.0.1:${state.ports.saas}/mcp`, fixtures.users.alice.key),
		oss: await probe(`http://127.0.0.1:${state.ports.oss}/mcp`, OSS_KEY),
	};
	const surfaces = { saas: surfaceOf(tools.saas), oss: surfaceOf(tools.oss) };
	const results = [];
	for (const journey of [...JOURNEYS, ...SYSTEM_CHECKS]) {
		if (only && !only.includes(journey.id)) continue;
		process.stderr.write(`rrv: journey ${journey.id}\n`);
		const ctx = new JourneyContext({ state, fixtures, proofDir, journey, surfaces, suites });
		ctx.tools = tools;
		const started = Date.now();
		let verdict;
		let reason = '';
		try {
			const missing = journey.built ? await journey.built(ctx) : null;
			// `pieces` lists a promise's pieces in build order, so the last one completes it.
			// Verifying that piece with the feature still undetected is a failure.
			const completes = String(journey.pieces ?? '').split(/,\s*/).at(-1) === String(piece);
			if (missing) {
				verdict = completes ? 'fail' : 'not built';
				reason = completes ? `piece ${piece} completes this promise but it is not built: ${missing}` : missing;
			} else {
				await journey.run(ctx);
				const failed = ctx.checks.filter((c) => !c.ok);
				verdict = ctx.checks.length > 0 && failed.length === 0 ? 'pass' : 'fail';
				reason = ctx.checks.length === 0 ? 'no checks ran' : failed.map((c) => (c.detail ? `${c.name} (${c.detail})` : c.name)).join('; ');
			}
		} catch (error) {
			verdict = 'fail';
			reason = `journey error: ${error.message}`;
			ctx.note(`error: ${error.stack}`);
		} finally {
			await ctx.close();
		}
		const result = {
			id: journey.id,
			kind: journey.promise ? 'promise' : 'system',
			promise: journey.promise ?? journey.what,
			feature: journey.feature,
			pieces: journey.pieces,
			verdict,
			reason,
			uncovered: ctx.uncovered,
			checks: ctx.checks,
			seconds: Math.round((Date.now() - started) / 100) / 10,
		};
		ctx.write('result.json', result);
		result.evidence = filesUnder(ctx.dir, proofDir);
		results.push(result);
	}
	return { results, tools, surfaces };
}

export async function verify({ piece, instance, worktree, suites: suiteMode, only, keep }) {
	const unlock = lockInstance(instance);
	let proof;
	try {
		proof = proofDirFor(piece, worktree, instance);
	} catch (error) {
		unlock();
		throw error;
	}
	const started = new Date().toISOString();
	const meta = { piece, sha: proof.sha, dirty: proof.dirty, worktree, branch: git(worktree, 'rev-parse', '--abbrev-ref', 'HEAD'), instance, started };
	const record = { meta, launch: null, doctor: null, suites: [], journeys: [], cleanup: null, errors: [] };
	let secrets = [];
	const save = () => fs.writeFileSync(path.join(proof.dir, 'run.json'), redact(JSON.stringify(record, null, 2), secrets));
	try {
		try {
			const state = await launch({ name: instance, worktree });
			record.launch = { ok: true, ports: state.ports, steps: state.steps, engineSource: state.engineSource, saas: state.saas, readyAt: state.readyAt };
		} catch (error) {
			record.launch = { ok: false, error: error.message, steps: readState(instance)?.steps };
			throw error;
		}
		secrets = secretsOf(instance);
		record.doctor = await doctor(instance);
		save();
		if (!record.doctor.ok) throw new Error('doctor found problems; see run.json');
		const state = readState(instance);
		if (suiteMode !== 'none') record.suites = await runSuites(state, proof.dir, { only: suiteMode === 'all' ? null : suiteMode.split(',') });
		save();
		const j = await runJourneys(state, proof.dir, record.suites, only, piece);
		record.journeys = j.results;
		record.surfaces = j.surfaces;
		record.toolCounts = { saas: j.tools.saas.length, oss: j.tools.oss.length };
	} catch (error) {
		record.errors.push(error.message);
	} finally {
		if (readState(instance)) {
			await stopTestEngines(readState(instance));
			secrets = secrets.length ? secrets : secretsOf(instance);
			copyLogs(instance, proof.dir, secrets);
		}
		record.meta.finished = new Date().toISOString();
		if (!keep) record.cleanup = await cleanup(instance);
		save();
		writeReport(proof.dir, record, { kept: keep, redact: (text) => redact(text, secrets) });
		redactTree(proof.dir, secrets);
		fs.rmSync(proof.lock, { recursive: true, force: true });
		unlock();
	}
	const survived = ['report.md', 'run.json'].every((f) => fs.existsSync(path.join(proof.dir, f)));
	const count = (v) => record.journeys.filter((r) => r.kind === 'promise' && r.verdict === v).length;
	const ok = record.errors.length === 0 && record.suites.every((s) => s.ok) && record.journeys.every((r) => r.verdict !== 'fail') && survived;
	const summary = `promises: ${count('pass')} pass, ${count('fail')} fail, ${count('not built')} not built; suites: ${record.suites.filter((s) => s.ok).length}/${record.suites.length} ok; system checks: ${record.journeys.filter((r) => r.kind === 'system' && r.verdict === 'pass').length}/${record.journeys.filter((r) => r.kind === 'system').length} pass; proof survived cleanup: ${survived}${record.errors.length ? `\nerrors: ${record.errors.join('; ')}` : ''}`;
	return { ok, proofDir: proof.dir, summary };
}
