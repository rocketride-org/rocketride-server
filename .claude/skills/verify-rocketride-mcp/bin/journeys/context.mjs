// What a journey gets: recorded MCP sessions as any fixture caller, an SDK escape hatch for
// setup no MCP tool covers, named checks, and an evidence folder of its own.
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { Transcript, connect, payload } from '../lib/mcp.mjs';
import { OSS_KEY, cleanEnv, engineOf } from '../lib/launch.mjs';
import { instancePaths } from '../lib/instance.mjs';

const PY = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'py');

export class JourneyContext {
	constructor({ state, fixtures, proofDir, journey, surfaces, suites }) {
		this.state = state;
		this.fixtures = fixtures;
		this.surfaces = surfaces;
		this.suites = suites;
		this.worktree = state.worktree;
		this.rel = path.join('journeys', journey.id);
		this.dir = path.join(proofDir, this.rel);
		fs.mkdirSync(this.dir, { recursive: true });
		this.transcript = new Transcript(path.join(this.dir, 'mcp.jsonl'));
		this.checks = [];
		this.sessions = [];
		this.scratch = path.join(instancePaths(state.name).tmp, journey.id);
		fs.mkdirSync(this.scratch, { recursive: true });
	}

	url(engine = 'saas') {
		return `http://127.0.0.1:${engine === 'oss' ? this.state.ports.oss : this.state.ports.saas}/mcp`;
	}

	token(caller) {
		if (caller === 'oss') return OSS_KEY;
		return this.fixtures.users[caller]?.key ?? this.fixtures.scopedKeys[caller]?.key;
	}

	async as(caller, engine = 'saas') {
		const session = await connect({ url: this.url(engine), token: this.token(caller), caller: engine === 'oss' ? 'oss' : caller, transcript: this.transcript });
		this.sessions.push(session);
		return session;
	}

	// Call a tool and return {error, body}: error is true for isError results, body is the payload.
	async call(session, tool, args, { timeoutMs = 120000 } = {}) {
		const result = await session.call(tool, args, { timeout: timeoutMs });
		return { error: Boolean(result.isError), body: payload(result), raw: result };
	}

	check(name, ok, detail = '') {
		this.checks.push({ name, ok: Boolean(ok), detail: typeof detail === 'string' ? detail : JSON.stringify(detail).slice(0, 400) });
		this.transcript.note(`check ${ok ? 'PASS' : 'FAIL'}: ${name}`);
		return Boolean(ok);
	}

	note(text) {
		this.transcript.note(text);
	}

	write(name, content) {
		fs.writeFileSync(path.join(this.dir, name), typeof content === 'string' ? content : JSON.stringify(content, null, 2));
		return path.join(this.rel, name);
	}

	// Python SDK calls as one caller, recorded in the transcript as sdk lines.
	sdk(caller, calls) {
		this.transcript.write(caller, 'sdk->', calls);
		return new Promise((resolve, reject) => {
			const child = spawn(engineOf(this.worktree), [path.join(PY, 'sdk_call.py'), `http://127.0.0.1:${this.state.ports.saas}`, this.token(caller)], {
				cwd: this.scratch,
				env: cleanEnv({}),
			});
			let out = '';
			let err = '';
			child.stdout.on('data', (d) => (out += d));
			child.stderr.on('data', (d) => (err += d));
			child.on('close', (code) => {
				try {
					const results = JSON.parse(out.trim().split('\n').pop());
					this.transcript.write(caller, '<-sdk', results);
					resolve(results);
				} catch {
					this.transcript.write(caller, '!!', { sdkExit: code, stderr: err.slice(-2000) });
					reject(new Error(`sdk_call exited ${code}: ${err.slice(-400)}`));
				}
			});
			child.stdin.end(JSON.stringify(calls));
		});
	}

	// Tool calls through a 2026-07-28 client (bin/py/mrtr_call.py, the official Python client) that
	// answers each question the server asks with the call's `answer`. Recorded as mrtr lines.
	mrtr(caller, calls, engine = 'saas') {
		return this.#python('mrtr_call.py', 'mrtr', caller, calls, engine);
	}

	// Tool calls through a 2026-07-28 client that follows MCP tasks (bin/py/tasks_call.py): it polls
	// tasks/get until each task ends. With `other`, that caller tries to read and cancel each task too.
	tasks(caller, calls, other) {
		return this.#python('tasks_call.py', 'tasks', caller, calls, 'saas', other ? [this.token(other)] : []);
	}

	#python(script, label, caller, calls, engine, extra = []) {
		const who = engine === 'oss' ? 'oss' : caller;
		this.transcript.write(who, `${label}->`, calls);
		return new Promise((resolve, reject) => {
			const child = spawn(engineOf(this.worktree), ['-I', path.join(PY, script), this.url(engine), this.token(caller), ...extra], {
				cwd: this.scratch,
				env: cleanEnv({}),
			});
			let out = '';
			let err = '';
			child.stdout.on('data', (d) => (out += d));
			child.stderr.on('data', (d) => (err += d));
			child.on('close', (code) => {
				try {
					const { results, wire } = JSON.parse(out.trim().split('\n').pop());
					for (const line of wire) this.transcript.write(who, `${label} ${line.dir}`, line);
					this.transcript.write(who, `<-${label}`, results);
					resolve(results.map((r) => ({ ...r, body: r.structured ?? null, error: Boolean(r.isError || r.error) })));
				} catch {
					this.transcript.write(who, '!!', { [`${label}Exit`]: code, stderr: err.slice(-2000) });
					reject(new Error(`${script} exited ${code}: ${err.slice(-400)}`));
				}
			});
			child.stdin.end(JSON.stringify(calls));
		});
	}

	async close() {
		for (const s of this.sessions) await s.close();
	}
}

// The echo pipe: a webhook source answered by a response node, no outside service.
export function echoPipe(name) {
	return {
		name,
		schema: 2,
		source: 'webhook_1',
		project_id: crypto.randomUUID(),
		components: [
			{ id: 'webhook_1', provider: 'webhook', config: { hideForm: true, mode: 'Source', type: 'webhook' } },
			{ id: 'response_1', provider: 'response', config: { lanes: [] }, input: [{ lane: 'text', from: 'webhook_1' }] },
		],
	};
}
