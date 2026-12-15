// Bring an instance up from nothing: engine files, pgvector, broker, SaaS database and users,
// the SaaS engine and the OSS engine. Ready means an MCP client lists tools on both.
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import {
	ENGINE_SOURCE,
	LABEL,
	PG_IMAGE,
	SAAS_REF,
	SAAS_REPO,
	TASK_WINDOW,
	claimSlot,
	containerName,
	instancePaths,
	portsFor,
	readState,
	writeState,
} from './instance.mjs';
import { run, startDetached, stopRecord, waitFor, readRecords, isOurs, portOpen, listenerPid } from './proc.mjs';
import { bootstrapManifest, userSpec } from './fixture.mjs';
import { probe } from './mcp.mjs';
import { pruneDeletedMcpFiles } from './prune.mjs';

const SCRIPTS = path.dirname(path.dirname(new URL(import.meta.url).pathname));
const PY = path.join(SCRIPTS, 'py');
const CACHE = process.env.RRV_CACHE || path.join(os.homedir(), '.cache', 'verify-rocketride-mcp');
export const OSS_KEY = 'MYAPIKEY';
const NO_AUTH_SERVER = 'http://127.0.0.1:9';

const log = (msg) => process.stderr.write(`rrv: ${msg}\n`);

// The engine reads RR_* and ROCKETRIDE_* from its environment; a developer shell can carry
// ones that point at real databases, so engines start from a clean copy plus ours.
export function cleanEnv(extra) {
	const env = {};
	for (const [k, v] of Object.entries(process.env)) if (!/^(RR_|ROCKETRIDE_|MCP_)/.test(k)) env[k] = v;
	return { ...env, ...extra };
}

export function engineOf(worktree) {
	return path.join(worktree, 'dist', 'server', 'engine');
}

async function step(state, id, args, cwd, env = cleanEnv({})) {
	const p = instancePaths(state.name);
	const [cmd, ...rest] = args;
	const result = await run({ cmd, args: rest, cwd, env, logFile: path.join(p.logs, `${id}.log`) });
	state.steps = [...(state.steps || []).filter((s) => s.id !== id), { id, command: args.join(' '), cwd, code: result.code, seconds: result.seconds }];
	writeState(state.name, state);
	if (result.code !== 0) throw new Error(`${id} exited ${result.code}; see ${path.join(p.logs, `${id}.log`)}`);
	return result;
}

// A light worktree runs on a copy-on-write clone of the integration worktree's engine and
// syncs its own Python into it. Only a worktree that configured its own engine (a C++ piece,
// build/CMakeCache.txt) builds itself: every ./builder call leaves state in build/, so build/
// alone says nothing.
export function ownsEngine(wt) {
	return fs.existsSync(path.join(wt, 'build', 'CMakeCache.txt'));
}

async function prepareEngine(state) {
	const wt = state.worktree;
	const builder = path.join(wt, 'builder');
	if (ownsEngine(wt) && wt !== ENGINE_SOURCE) {
		await step(state, 'engine-build', [builder, 'server:build'], wt);
	} else if (!fs.existsSync(engineOf(wt))) {
		// dist/. merges into a dist/ that a builder action already made; plain dist would nest.
		await step(state, 'engine-clone', ['cp', '-cR', `${path.join(ENGINE_SOURCE, 'dist')}/.`, path.join(wt, 'dist')], wt);
	}
	if (!fs.existsSync(engineOf(wt))) throw new Error(`no engine at ${engineOf(wt)} after preparing it`);
	if (fs.existsSync(path.join(wt, 'dist', 'server', '.env')))
		throw new Error(`${wt}/dist/server/.env exists; the engine would load it. Move it out of the way first.`);
	await step(state, 'widgets-build', [builder, 'mcp-widgets:build'], wt);
	await step(state, 'ai-sync', [builder, 'ai:sync'], wt);
	state.prunedMcpFiles = pruneDeletedMcpFiles(wt);
	await step(state, 'client-python-sync', [builder, 'client-python:sync-source'], wt);
	state.engineSource = wt === ENGINE_SOURCE || ownsEngine(wt) ? 'own build' : `clone of ${ENGINE_SOURCE}/dist`;
}

// The SaaS extension comes from a saas worktree (RRV_SAAS_DIR) or from git archive of
// RRV_SAAS_REF, cached by commit so nothing in the saas checkout is touched.
async function saasSource(state) {
	if (process.env.RRV_SAAS_DIR) {
		const dir = process.env.RRV_SAAS_DIR;
		const commit = execFileSync('git', ['-C', dir, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
		return { root: dir, src: path.join(dir, 'extension', 'src'), commit, from: dir };
	}
	const commit = execFileSync('git', ['-C', SAAS_REPO, 'rev-parse', SAAS_REF], { encoding: 'utf8' }).trim();
	const root = path.join(CACHE, `saas-${commit.slice(0, 12)}`);
	if (!fs.existsSync(path.join(root, '.ready'))) {
		const stage = `${root}.stage-${process.pid}`;
		fs.rmSync(stage, { recursive: true, force: true });
		fs.mkdirSync(stage, { recursive: true });
		const paths = ['extension', 'apps/mcp-search'].filter((p) => {
			try {
				return execFileSync('git', ['-C', SAAS_REPO, 'ls-tree', commit, p], { encoding: 'utf8' }).trim() !== '';
			} catch {
				return false;
			}
		});
		execFileSync('sh', ['-c', `git -C "${SAAS_REPO}" archive ${commit} ${paths.join(' ')} | tar -x -C "${stage}"`]);
		fs.writeFileSync(path.join(stage, '.ready'), commit);
		fs.rmSync(root, { recursive: true, force: true });
		fs.renameSync(stage, root);
	}
	return { root, src: path.join(root, 'extension', 'src'), commit, from: `${SAAS_REF} via git archive` };
}

function docker(args, opts = {}) {
	return execFileSync('docker', args, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'], ...opts }).trim();
}

async function ensureDocker() {
	try {
		docker(['info', '--format', '{{.ServerVersion}}']);
		return;
	} catch {}
	log('starting Docker Desktop');
	execFileSync('open', ['-a', 'Docker']);
	await waitFor('docker daemon', async () => {
		try {
			docker(['info', '--format', '{{.ServerVersion}}']);
			return true;
		} catch {
			return false;
		}
	}, { timeoutMs: 180000, intervalMs: 2000 });
}

async function ensurePostgres(state) {
	await ensureDocker();
	const name = containerName(state.name);
	const ours = ['--filter', `name=^${name}$`, '--filter', `label=${LABEL}=${state.name}`];
	if (!docker(['ps', '-q', ...ours])) {
		const stopped = docker(['ps', '-aq', ...ours]);
		if (stopped) docker(['rm', '-f', '-v', ...stopped.split('\n')]);
		// A new container is an empty database: the users and the engine that knew the old one go too.
		const p = instancePaths(state.name);
		fs.rmSync(p.fixtures, { force: true });
		const saas = alive(state, 'saas');
		if (saas) await stopRecord(saas, p.pids);
		docker([
			'run', '-d', '--name', name, '--label', `${LABEL}=${state.name}`,
			'-p', `127.0.0.1:${state.ports.pg}:5432`,
			'-e', 'POSTGRES_USER=rruser', '-e', `POSTGRES_PASSWORD=${state.secrets.pg}`, '-e', 'POSTGRES_DB=rrtenant',
			PG_IMAGE,
			// The SaaS account adds sslmode=require to every broker DSN (AccountBase._pin_dsn_tls), so
			// the vector door refuses a database without TLS. The image's own snakeoil pair serves.
			'-c', 'ssl=on', '-c', 'ssl_cert_file=/etc/ssl/certs/ssl-cert-snakeoil.pem', '-c', 'ssl_key_file=/etc/ssl/private/ssl-cert-snakeoil.key',
		]);
	}
	await waitFor('postgres', async () => {
		try {
			docker(['exec', name, 'psql', '-U', 'rruser', '-d', 'rrtenant', '-tAc', 'SELECT 1']);
			return true;
		} catch {
			return false;
		}
	}, { timeoutMs: 90000, intervalMs: 1000 });
	docker(['exec', name, 'psql', '-U', 'rruser', '-d', 'rrtenant', '-c', 'CREATE EXTENSION IF NOT EXISTS vector']);
	state.container = name;
}

export function pgUrls(state) {
	const auth = `rruser:${state.secrets.pg}@127.0.0.1:${state.ports.pg}`;
	return {
		tenant: `postgresql://${auth}/rrtenant`,
		admin: `postgresql://${auth}/postgres`,
		platform: `postgresql+asyncpg://${auth}/rrv_platform`,
	};
}

function alive(state, name) {
	const rec = readRecords(instancePaths(state.name).pids).find((r) => r.name === name);
	return rec && isOurs(rec) ? rec : null;
}

// A live engine that loaded other code is stopped, so proof at a commit comes from that commit.
async function current(state, name) {
	const rec = alive(state, name);
	if (rec && state.code && rec.code === state.code) return rec;
	if (rec) await stopRecord(rec, instancePaths(state.name).pids);
	return null;
}

async function startBroker(state) {
	const p = instancePaths(state.name);
	if (!alive(state, 'broker')) {
		startDetached({
			name: 'broker',
			cmd: engineOf(state.worktree),
			args: [path.join(PY, 'broker.py'), String(state.ports.broker)],
			marker: `broker.py ${state.ports.broker}`,
			cwd: p.tmp,
			env: cleanEnv({ RRV_BROKER_TOKEN: state.secrets.broker, RRV_PG_ADMIN_DSN: pgUrls(state).admin, RRV_PG_HOST_PORT: String(state.ports.pg) }),
			logFile: path.join(p.logs, 'broker.log'),
			pidDir: p.pids,
		});
	}
	await waitFor('broker', async () => (await fetch(`http://127.0.0.1:${state.ports.broker}/health`).catch(() => null))?.ok, { timeoutMs: 30000 });
}

export function saasEnv(state) {
	const p = instancePaths(state.name);
	return cleanEnv({
		RRV_SAAS_SRC: state.saas.src,
		RR_DB_URL: pgUrls(state).platform,
		RR_ZITADEL_URL: NO_AUTH_SERVER,
		RR_ENCRYPTION_KEY: state.secrets.fernet,
		RR_BOOTSTRAP_FILE: p.bootstrap,
		RR_STORE_URL: `filesystem://${p.storeSaas}`,
		RR_DB_BROKER_URL: `http://127.0.0.1:${state.ports.broker}/provision`,
		RR_DB_BROKER_TOKEN: state.secrets.broker,
		RR_NODES: path.join(state.worktree, 'nodes', 'src', 'nodes'),
		TMPDIR: p.tmp,
	});
}

// Upload links on the OSS engine live seconds, not an hour, so p15 sees one expire. The SaaS
// engine keeps the hour.
export const OSS_LINK_SECONDS = 10;

export function ossEnv(state, store) {
	return cleanEnv({
		RR_APIKEY: OSS_KEY,
		RR_STORE_URL: `filesystem://${store}`,
		RR_NODES: path.join(state.worktree, 'nodes', 'src', 'nodes'),
		MCP_UPLOAD_LINK_SECONDS: String(OSS_LINK_SECONDS),
		TMPDIR: instancePaths(state.name).tmp,
	});
}

// The origin the dropper renders on in the MCP Apps host stand-in (journeys/system.mjs). Engines
// allow it on the upload route, as deployed engines allow Claude's and ChatGPT's widget origins.
export const WIDGET_HOST = 'rrv-widget.localhost';

export async function startEngine(state, { name, args, env, port, tasks }) {
	const p = instancePaths(state.name);
	if (await portOpen(port)) throw new Error(`port ${port} is already in use (pid ${listenerPid(port).join(',') || 'unknown'}); a stranger must not answer for this instance`);
	return startDetached({
		name,
		cmd: engineOf(state.worktree),
		args: [...args, '--host=127.0.0.1', `--port=${port}`, `--base_port=${tasks}`, `--port_window=${TASK_WINDOW}`],
		marker: `--port=${port}`,
		code: state.code,
		cwd: path.join(state.worktree, 'dist', 'server'),
		// Unset, these default to production, and an OAuth client that reads the engine's
		// metadata registers itself at auth.rocketride.ai. Nothing listens on the local issuer.
		env: {
			...env,
			MCP_RESOURCE_IDENTIFIER: `http://127.0.0.1:${port}/mcp`,
			MCP_AUTHORIZATION_SERVER: NO_AUTH_SERVER,
			RR_CORS_WIDGET_ORIGINS: `http://${WIDGET_HOST}:${state.ports.host}`,
		},
		logFile: path.join(p.logs, `${name}.log`),
		pidDir: p.pids,
	});
}

// Ready: the process we started owns the port and lists tools to an MCP client.
export async function waitMcp(what, url, token, record) {
	const port = Number(new URL(url).port);
	await waitFor(`${what} /mcp`, async () => {
		if (record && !listenerPid(port).includes(record.pid)) return false;
		try {
			return (await probe(url, token)).length > 0;
		} catch {
			return false;
		}
	}, { timeoutMs: 240000, intervalMs: 1500, record });
}

// The MCP search pipelines (SaaS apps/mcp-search, piece 4b) and where they live once deployed
// in RocketRide's own org; null for a SaaS source that has none.
export function searchPipes(state, fixtures) {
	const app = path.join(state.saas.root, 'apps', 'mcp-search');
	if (!fs.existsSync(path.join(app, 'src', 'search.pipe'))) return null;
	if (!fixtures.users.rocketride) throw new Error(`instance ${state.name} has fixtures from before the RocketRide user; run \`rrv cleanup\`, then launch again`);
	const address = (name) => `${fixtures.orgs.R.developerId}.${JSON.parse(fs.readFileSync(path.join(app, 'src', `${name}.pipe`), 'utf8')).project_id}`;
	return { app, search: address('search'), index: address('index') };
}

// The engine runs the search pipeline as RocketRide (catalog search, piece 4c); the index
// trigger (piece 4d) runs the index pipeline the same way.
function searchEnv(pipes, fixtures) {
	return pipes ? { RR_MCP_SEARCH_PIPE: pipes.search, RR_MCP_INDEX_PIPE: pipes.index, RR_MCP_SEARCH_KEY: fixtures.users.rocketride.key } : {};
}

async function startSaas(state) {
	const p = instancePaths(state.name);
	fs.writeFileSync(p.bootstrap, JSON.stringify(bootstrapManifest(), null, 2));
	await step(state, 'saas-migrate', [engineOf(state.worktree), path.join(PY, 'saas_tool.py'), 'extension.saas.tools.migrate', '--url', pgUrls(state).platform], p.tmp, saasEnv(state));
	// Users come first: the engine's search settings carry the RocketRide user's key.
	if (!fs.existsSync(p.fixtures)) {
		const spec = path.join(p.tmp, 'user-spec.json');
		fs.writeFileSync(spec, JSON.stringify(userSpec(), null, 2));
		await step(state, 'saas-users', [engineOf(state.worktree), path.join(PY, 'saas_users.py'), spec, p.fixtures], p.tmp, saasEnv(state));
	}
	const fixtures = JSON.parse(fs.readFileSync(p.fixtures, 'utf8'));
	const pipes = searchPipes(state, fixtures);
	const rec = (await current(state, 'saas')) || (await startEngine(state, { name: 'saas', args: [path.join(PY, 'boot_saas.py'), '--saas'], env: { ...saasEnv(state), ...searchEnv(pipes, fixtures) }, port: state.ports.saas, tasks: state.ports.saasTasks }));
	await waitFor('saas engine port', async () => (await fetch(`http://127.0.0.1:${state.ports.saas}/`).catch(() => null)) !== null, { timeoutMs: 240000, intervalMs: 1000, record: rec });
	await waitMcp('saas engine', `http://127.0.0.1:${state.ports.saas}/mcp`, fixtures.users.alice.key, rec);
	if (pipes) {
		const uri = `http://127.0.0.1:${state.ports.saas}`;
		await step(state, 'search-pipes', [engineOf(state.worktree), path.join(PY, 'platform_pipes.py'), uri, pipes.app, path.join(p.tmp, 'search-pipes')], p.tmp, cleanEnv({ RRV_KEY: fixtures.users.rocketride.key, RRV_ADMIN_KEY: fixtures.users.root.key }));
	}
}

async function startOss(state) {
	const p = instancePaths(state.name);
	const rec = (await current(state, 'oss')) || (await startEngine(state, { name: 'oss', args: ['ai/eaas.py'], env: ossEnv(state, p.storeOss), port: state.ports.oss, tasks: state.ports.ossTasks }));
	await waitMcp('oss engine', `http://127.0.0.1:${state.ports.oss}/mcp`, OSS_KEY, rec);
}

export async function launch({ name, worktree }) {
	const slot = claimSlot(name);
	const p = instancePaths(name);
	for (const d of [p.dir, p.logs, p.tmp, p.storeSaas, p.storeOss, p.storeSuite, p.pids]) fs.mkdirSync(d, { recursive: true });
	const prior = readState(name);
	const state = {
		name,
		slot,
		worktree,
		ports: portsFor(slot),
		secrets: prior?.secrets ?? {
			pg: crypto.randomBytes(12).toString('hex'),
			broker: crypto.randomBytes(16).toString('hex'),
			fernet: crypto.randomBytes(32).toString('base64').replace(/\+/g, '-').replace(/\//g, '_'),
		},
		steps: prior?.steps ?? [],
		startedAt: prior?.startedAt ?? new Date().toISOString(),
	};
	if (prior && prior.worktree !== worktree)
		throw new Error(`instance ${name} belongs to ${prior.worktree}; clean it up or pick another --instance`);
	fs.chmodSync(p.dir, 0o700);
	writeState(name, state);
	log(`instance ${name}: slot ${slot}, ports ${JSON.stringify(state.ports)}`);
	await prepareEngine(state);
	state.saas = await saasSource(state);
	// The code the engines load: this clean commit and the SaaS extension's commit. A dirty
	// tree (or dirty SaaS code under RRV_SAAS_DIR) has no name for its code, so its engines are
	// never reused.
	const git = (dir, ...args) => execFileSync('git', ['-C', dir, ...args], { encoding: 'utf8' }).trim();
	const saasDirty = process.env.RRV_SAAS_DIR && git(process.env.RRV_SAAS_DIR, 'status', '--porcelain', '--', 'extension', 'apps/mcp-search');
	state.code = git(worktree, 'status', '--porcelain') || saasDirty ? null : `${git(worktree, 'rev-parse', 'HEAD')} saas ${state.saas.commit}`;
	writeState(name, state);
	await ensurePostgres(state);
	await startBroker(state);
	await Promise.all([startSaas(state), startOss(state)]);
	state.readyAt = new Date().toISOString();
	writeState(name, state);
	log(`instance ${name} ready: saas http://127.0.0.1:${state.ports.saas}/mcp, oss http://127.0.0.1:${state.ports.oss}/mcp`);
	return state;
}
