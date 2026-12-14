// One verification instance: its slot, ports, paths and saved state.
// Everything an instance owns derives from its name and its claimed slot, so two
// instances never share a port, store, database or temp dir.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';

export const ROOT = process.env.RRV_ROOT || path.join(os.homedir(), '.rocketlib', 'verify-rocketride-mcp');
export const ENGINE_SOURCE =
	process.env.RRV_ENGINE_SOURCE || '/Users/dylansavage/Desktop/RocketRide-Project/worktrees/mcp-redesign';
export const PROOF_ROOT =
	process.env.RRV_PROOF_ROOT || '/Users/dylansavage/Desktop/RocketRide-Project/rocketride-saas/.verify/mcp-redesign';
export const SAAS_REPO = process.env.RRV_SAAS_REPO || '/Users/dylansavage/Desktop/RocketRide-Project/rocketride-saas';
export const SAAS_REF = process.env.RRV_SAAS_REF || 'origin/feat/named-pipes';
export const PG_IMAGE = 'pgvector/pgvector:0.8.0-pg16';
export const LABEL = 'verify-rocketride-mcp.instance';

// Live engines stay in 48000-49151: above the 20000-47999 range builder test servers claim,
// below macOS's ephemeral ports at 49152. Each slot holds three 100-port task windows and
// the instance's service ports.
const SLOT_FIRST = 48000;
const SLOT_SIZE = 350;
export const SLOT_COUNT = 3;
export const TASK_WINDOW = 100;

export function portsFor(slot) {
	const base = SLOT_FIRST + slot * SLOT_SIZE;
	return {
		saasTasks: base,
		ossTasks: base + 100,
		suiteTasks: base + 200,
		saas: base + 300,
		oss: base + 301,
		suite: base + 302,
		pg: base + 303,
		broker: base + 304,
		host: base + 305,
		proxy: base + 306,
	};
}

export function worktreeOf(dir) {
	return execFileSync('git', ['-C', dir, 'rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim();
}

export function defaultInstanceName(worktree) {
	return path.basename(worktree).replace(/[^a-z0-9-]/gi, '-').toLowerCase();
}

export function instancePaths(name) {
	const dir = path.join(ROOT, 'instances', name);
	return {
		dir,
		state: path.join(dir, 'state.json'),
		logs: path.join(dir, 'logs'),
		tmp: path.join(dir, 'tmp'),
		storeSaas: path.join(dir, 'store-saas'),
		storeOss: path.join(dir, 'store-oss'),
		storeSuite: path.join(dir, 'store-suite'),
		bootstrap: path.join(dir, 'bootstrap.json'),
		fixtures: path.join(dir, 'fixtures.json'),
		pids: path.join(dir, 'pids'),
	};
}

export function containerName(name) {
	return `rrv-${name}-pg`;
}

function slotDir(slot) {
	return path.join(ROOT, 'slots', String(slot));
}

export function slotOwner(slot) {
	try {
		return fs.readFileSync(path.join(slotDir(slot), 'instance'), 'utf8').trim();
	} catch {
		return null;
	}
}

// mkdir is atomic, so of two launches racing for a slot exactly one wins it.
export function claimSlot(name) {
	fs.mkdirSync(path.join(ROOT, 'slots'), { recursive: true });
	for (let slot = 0; slot < SLOT_COUNT; slot++) if (slotOwner(slot) === name) return slot;
	for (let slot = 0; slot < SLOT_COUNT; slot++) {
		try {
			fs.mkdirSync(slotDir(slot));
		} catch {
			continue;
		}
		fs.writeFileSync(path.join(slotDir(slot), 'instance'), name);
		return slot;
	}
	const owners = [...Array(SLOT_COUNT).keys()].map((s) => `${s}=${slotOwner(s)}`).join(', ');
	throw new Error(`all ${SLOT_COUNT} slots are taken (${owners}); run cleanup on one of them first`);
}

export function releaseSlot(name) {
	for (let slot = 0; slot < SLOT_COUNT; slot++) {
		if (slotOwner(slot) !== name) continue;
		fs.rmSync(slotDir(slot), { recursive: true, force: true });
	}
}

export function readState(name) {
	try {
		return JSON.parse(fs.readFileSync(instancePaths(name).state, 'utf8'));
	} catch {
		return null;
	}
}

export function writeState(name, state) {
	const p = instancePaths(name).state;
	fs.mkdirSync(path.dirname(p), { recursive: true });
	fs.writeFileSync(`${p}.tmp`, JSON.stringify(state, null, 2));
	fs.renameSync(`${p}.tmp`, p);
}

// One verify per instance at a time: a second one would stop the first one's test engine.
// The lock holds its pid, so a lock left by a run that died is taken over.
export function lockInstance(name) {
	const dir = path.join(ROOT, 'locks');
	fs.mkdirSync(dir, { recursive: true });
	const file = path.join(dir, `${name}.pid`);
	const holder = Number(fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : 0);
	if (holder && holder !== process.pid) {
		try {
			process.kill(holder, 0);
			throw new Error(`instance ${name} is being verified by pid ${holder}; wait for it or use another --instance`);
		} catch (error) {
			if (error.code !== 'ESRCH') throw error;
		}
	}
	fs.writeFileSync(file, String(process.pid));
	return () => fs.rmSync(file, { force: true });
}

export function listInstances() {
	try {
		return fs.readdirSync(path.join(ROOT, 'instances'));
	} catch {
		return [];
	}
}
