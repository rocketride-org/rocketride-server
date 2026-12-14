// Read-only: is this instance up, ours, on the worktree's own code, and answering MCP?
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { LABEL, instancePaths, readState, slotOwner } from './instance.mjs';
import { commandLine, isOurs, listenerPid, readRecords } from './proc.mjs';
import { probe } from './mcp.mjs';
import { OSS_KEY, engineOf } from './launch.mjs';

const REDESIGN_TOOLS = ['search', 'execute_read', 'execute_write', 'execute_destructive', 'upload_file'];

function treeHash(dir) {
	const hash = crypto.createHash('sha256');
	const walk = (d) => {
		for (const entry of fs.readdirSync(d, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
			const full = path.join(d, entry.name);
			if (entry.isDirectory()) {
				if (!['__pycache__', 'node_modules'].includes(entry.name)) walk(full);
			} else if (entry.name.endsWith('.py')) hash.update(path.relative(dir, full)).update(fs.readFileSync(full));
		}
	};
	walk(dir);
	return hash.digest('hex').slice(0, 16);
}

const isLocal = (url) => {
	try {
		return ['127.0.0.1', 'localhost', '[::1]'].includes(new URL(url).hostname);
	} catch {
		return false;
	}
};

// Follows the discovery an OAuth client does (401 challenge, then the metadata it names), and
// fetches the metadata only once its URL is local, so the check itself never reaches production.
async function oauthMetadata(port) {
	const res = await fetch(`http://127.0.0.1:${port}/mcp`, { method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' }, body: '{}' });
	const url = res.headers.get('www-authenticate')?.match(/resource_metadata="([^"]+)"/)?.[1];
	if (!url || !isLocal(url)) return { ok: false, detail: `401 challenge names ${url ?? 'no resource_metadata'}` };
	const doc = await (await fetch(url)).json();
	const named = [doc.resource, ...(doc.authorization_servers ?? [])];
	return { ok: named.length > 1 && named.every(isLocal), detail: `${url}: resource ${doc.resource}, authorization servers ${named.slice(1).join(', ') || 'none'}` };
}

export function surfaceOf(tools) {
	if (REDESIGN_TOOLS.every((t) => tools.includes(t))) return 'redesign';
	if (tools.includes('run_pipeline')) return 'legacy';
	return 'unknown';
}

export async function doctor(name) {
	const checks = [];
	const add = (check, ok, detail) => checks.push({ check, ok: Boolean(ok), detail });
	const state = readState(name);
	if (!state) {
		add('instance state', false, `no state for ${name}; run launch`);
		return { name, ok: false, checks };
	}
	const p = instancePaths(name);
	add('slot claim', slotOwner(state.slot) === name, `slot ${state.slot} owner ${slotOwner(state.slot)}`);

	const records = readRecords(p.pids);
	for (const want of ['broker', 'saas', 'oss']) {
		const rec = records.find((r) => r.name === want);
		const ours = rec && isOurs(rec);
		add(`${want} process`, ours, rec ? `pid ${rec.pid} ${ours ? 'running' : 'gone'}` : 'never started');
		if (ours && want !== 'broker') {
			const line = commandLine(rec.pid) ?? '';
			add(`${want} engine binary`, line.startsWith(engineOf(state.worktree)), line.split(' ')[0]);
		}
	}
	for (const [label, port, who] of [['saas', state.ports.saas, 'saas'], ['oss', state.ports.oss, 'oss'], ['broker', state.ports.broker, 'broker']]) {
		const rec = records.find((r) => r.name === who);
		const listeners = listenerPid(port);
		add(`${label} port ${port} owned`, rec && listeners.includes(rec.pid), `listeners ${listeners.join(',') || 'none'}`);
	}

	try {
		const out = execFileSync('docker', ['ps', '--filter', `name=^${state.container}$`, '--filter', `label=${LABEL}=${name}`, '--format', '{{.Status}}'], { encoding: 'utf8' }).trim();
		add('postgres container', out.startsWith('Up'), out || 'not running');
		const ext = execFileSync('docker', ['exec', state.container, 'psql', '-U', 'rruser', '-d', 'rrtenant', '-tAc', "SELECT extversion FROM pg_extension WHERE extname='vector'"], { encoding: 'utf8' }).trim();
		add('pgvector', ext !== '', `vector ${ext || 'missing'}`);
		const ssl = execFileSync('docker', ['exec', state.container, 'psql', '-U', 'rruser', '-d', 'rrtenant', '-tAc', 'SHOW ssl'], { encoding: 'utf8' }).trim();
		add('postgres offers TLS (broker DSNs get sslmode=require)', ssl === 'on', `ssl ${ssl}`);
	} catch (error) {
		add('postgres container', false, String(error.message).split('\n')[0]);
	}
	const broker = await fetch(`http://127.0.0.1:${state.ports.broker}/health`).then((r) => r.ok).catch(() => false);
	add('broker health', broker, `http://127.0.0.1:${state.ports.broker}/health`);

	const src = path.join(state.worktree, 'packages', 'ai', 'src', 'ai', 'modules', 'mcp');
	const dist = path.join(state.worktree, 'dist', 'server', 'ai', 'modules', 'mcp');
	const srcHash = treeHash(src);
	const distHash = fs.existsSync(dist) ? treeHash(dist) : 'missing';
	add('engine runs this worktree\'s MCP code', srcHash === distHash, `source ${srcHash}, dist ${distHash}${srcHash === distHash ? '' : ' (run ./builder ai:sync)'}`);
	add('dropper widget built', fs.existsSync(path.join(dist, 'apps', 'dist', 'dropper.html')), 'dist/server/ai/modules/mcp/apps/dist/dropper.html');
	add('no dist/server/.env', !fs.existsSync(path.join(state.worktree, 'dist', 'server', '.env')), 'the engine would load it');

	const fixtures = fs.existsSync(p.fixtures) ? JSON.parse(fs.readFileSync(p.fixtures, 'utf8')) : null;
	const surfaces = {};
	for (const [label, port, token] of [['saas', state.ports.saas, fixtures?.users?.alice?.key], ['oss', state.ports.oss, OSS_KEY]]) {
		try {
			const tools = await probe(`http://127.0.0.1:${port}/mcp`, token);
			surfaces[label] = surfaceOf(tools);
			add(`${label} /mcp tools/list`, tools.length > 0, `${tools.length} tools, ${surfaces[label]} surface`);
		} catch (error) {
			add(`${label} /mcp tools/list`, false, String(error.message).split('\n')[0]);
		}
		try {
			const meta = await oauthMetadata(port);
			add(`${label} OAuth metadata names only local hosts`, meta.ok, meta.detail);
		} catch (error) {
			add(`${label} OAuth metadata names only local hosts`, false, String(error.message).split('\n')[0]);
		}
	}
	return { name, ok: checks.every((c) => c.ok), worktree: state.worktree, ports: state.ports, surfaces, checks };
}
