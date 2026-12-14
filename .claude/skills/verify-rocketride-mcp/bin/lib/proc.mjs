// Processes this skill starts: detached, logged, recorded by pid, and stopped only by that pid.
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';

export function startDetached({ name, cmd, args, cwd, env, logFile, pidDir, marker, code }) {
	fs.mkdirSync(path.dirname(logFile), { recursive: true });
	fs.mkdirSync(pidDir, { recursive: true });
	const out = fs.openSync(logFile, 'a');
	const child = spawn(cmd, args, { cwd, env, detached: true, stdio: ['ignore', out, out] });
	child.unref();
	const record = { name, pid: child.pid, marker: marker ?? args[0], code, cmd, args, cwd, logFile, startedAt: new Date().toISOString() };
	fs.writeFileSync(path.join(pidDir, `${name}.json`), JSON.stringify(record, null, 2));
	return record;
}

export function commandLine(pid) {
	try {
		return execFileSync('ps', ['-o', 'command=', '-p', String(pid)], { encoding: 'utf8' }).trim();
	} catch {
		return null;
	}
}

// A pid is ours only while its command line still carries the marker we started it with
// (a port or a script path); a reused pid is not.
export function isOurs(record) {
	const line = commandLine(record.pid);
	return line !== null && line.includes(record.marker);
}

export function readRecords(pidDir) {
	try {
		return fs
			.readdirSync(pidDir)
			.filter((f) => f.endsWith('.json'))
			.map((f) => JSON.parse(fs.readFileSync(path.join(pidDir, f), 'utf8')));
	} catch {
		return [];
	}
}

export async function stopRecord(record, pidDir) {
	const file = path.join(pidDir, `${record.name}.json`);
	if (!isOurs(record)) {
		fs.rmSync(file, { force: true });
		return 'gone';
	}
	const signal = (sig) => {
		try {
			process.kill(-record.pid, sig);
		} catch {
			try {
				process.kill(record.pid, sig);
			} catch {}
		}
	};
	signal('SIGTERM');
	for (let i = 0; i < 40 && isOurs(record); i++) await sleep(250);
	if (isOurs(record)) signal('SIGKILL');
	for (let i = 0; i < 20 && isOurs(record); i++) await sleep(250);
	fs.rmSync(file, { force: true });
	return isOurs(record) ? 'still running' : 'stopped';
}

export function sleep(ms) {
	return new Promise((r) => setTimeout(r, ms));
}

export function portOpen(port, host = '127.0.0.1') {
	return new Promise((resolve) => {
		const s = net.connect({ port, host });
		s.once('connect', () => (s.destroy(), resolve(true)));
		s.once('error', () => resolve(false));
	});
}

export function listenerPid(port) {
	try {
		const out = execFileSync('lsof', ['-nP', `-iTCP:${port}`, '-sTCP:LISTEN', '-t'], { encoding: 'utf8' });
		return out.trim().split('\n').filter(Boolean).map(Number);
	} catch {
		return [];
	}
}

export async function waitFor(what, test, { timeoutMs = 120000, intervalMs = 500, record } = {}) {
	const end = Date.now() + timeoutMs;
	while (Date.now() < end) {
		if (record && !isOurs(record)) throw new Error(`${what}: process ${record.pid} exited; see ${record.logFile}`);
		if (await test()) return;
		await sleep(intervalMs);
	}
	throw new Error(`${what}: not ready after ${Math.round(timeoutMs / 1000)} s`);
}

// run() children lead their own process groups, so a signal to rrv does not reach them.
const running = new Set();

export function killRunning() {
	for (const pid of running) {
		try {
			process.kill(-pid, 'SIGKILL');
		} catch {}
	}
}

// Run to completion with output teed to a log file. Never throws on a non-zero exit.
export function run({ cmd, args, cwd, env, logFile, timeoutMs = 0, echo = false }) {
	return new Promise((resolve) => {
		fs.mkdirSync(path.dirname(logFile), { recursive: true });
		const out = fs.createWriteStream(logFile);
		out.write(`$ (cd ${cwd} && ${[cmd, ...args].join(' ')})\n\n`);
		const started = Date.now();
		const child = spawn(cmd, args, { cwd, env, detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
		if (child.pid) running.add(child.pid);
		let tail = '';
		const take = (chunk) => {
			out.write(chunk);
			if (echo) process.stderr.write(chunk);
			tail = (tail + chunk.toString()).slice(-20000);
		};
		child.stdout.on('data', take);
		child.stderr.on('data', take);
		let timer = null;
		if (timeoutMs > 0)
			timer = setTimeout(() => {
				out.write(`\n[rrv] timed out after ${timeoutMs} ms, killing process group\n`);
				try {
					process.kill(-child.pid, 'SIGKILL');
				} catch {}
			}, timeoutMs);
		child.on('error', (error) => {
			running.delete(child.pid);
			if (timer) clearTimeout(timer);
			out.end(`\n[rrv] could not start: ${error.message}\n`);
			resolve({ code: 127, signal: null, seconds: 0, tail: error.message });
		});
		child.on('close', (code, sig) => {
			running.delete(child.pid);
			if (timer) clearTimeout(timer);
			const seconds = Math.round((Date.now() - started) / 100) / 10;
			out.end(`\n[rrv] exit ${code ?? sig} after ${seconds} s\n`);
			resolve({ code: code ?? 1, signal: sig, seconds, tail });
		});
	});
}
