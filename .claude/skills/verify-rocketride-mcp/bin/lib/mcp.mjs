// A real MCP client (the official TypeScript SDK over streamable HTTP) that records every
// JSON-RPC message it sends and receives, answers elicitation the way a journey says, and
// exposes the SDK's experimental tasks client.
import fs from 'node:fs';
import path from 'node:path';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { ElicitRequestSchema } from '@modelcontextprotocol/sdk/types.js';

class RecordingTransport {
	constructor(inner, record) {
		this.inner = inner;
		this.record = record;
	}
	async start() {
		this.inner.onmessage = (message, extra) => {
			this.record('<-', message);
			this.onmessage?.(message, extra);
		};
		this.inner.onerror = (error) => {
			this.record('!!', { error: String(error?.message ?? error) });
			this.onerror?.(error);
		};
		this.inner.onclose = () => this.onclose?.();
		return this.inner.start();
	}
	async send(message, options) {
		this.record('->', message);
		try {
			return await this.inner.send(message, options);
		} catch (error) {
			this.record('!!', { error: String(error?.message ?? error), code: error?.code });
			throw error;
		}
	}
	async close() {
		return this.inner.close();
	}
	get sessionId() {
		return this.inner.sessionId;
	}
	setProtocolVersion(version) {
		this.inner.setProtocolVersion?.(version);
	}
}

export class Transcript {
	constructor(file) {
		this.file = file;
		this.started = Date.now();
		fs.mkdirSync(path.dirname(file), { recursive: true });
		fs.writeFileSync(file, '');
	}
	write(caller, dir, message) {
		fs.appendFileSync(this.file, JSON.stringify({ ms: Date.now() - this.started, caller, dir, message }) + '\n');
	}
	note(text) {
		this.write('journey', '##', { note: text });
	}
}

// onElicit decides each elicitation/create; the default declines, so nothing is ever
// accepted that a journey did not choose to accept.
export async function connect({ url, token, caller, transcript, name = 'verify-rocketride-mcp' }) {
	const record = (dir, message) => transcript?.write(caller, dir, message);
	const inner = new StreamableHTTPClientTransport(new URL(url), {
		requestInit: { headers: token ? { Authorization: `Bearer ${token}` } : {} },
	});
	const client = new Client(
		{ name, version: '1.0.0' },
		{ capabilities: { elicitation: { form: {} } } }
	);
	const session = { client, caller, onElicit: () => ({ action: 'decline' }), elicitations: [] };
	client.setRequestHandler(ElicitRequestSchema, async (request) => {
		const answer = await session.onElicit(request.params);
		session.elicitations.push({ params: request.params, answer });
		return answer;
	});
	await client.connect(new RecordingTransport(inner, record));
	session.close = () => client.close().catch(() => {});
	session.tools = async () => (await client.listTools()).tools;
	session.call = (name, args = {}, options) => client.callTool({ name, arguments: args }, undefined, options);
	return session;
}

// The JSON payload today's tools put in their first text block, or null.
export function payload(result) {
	const text = result?.content?.find((c) => c.type === 'text')?.text;
	if (text === undefined) return null;
	try {
		return JSON.parse(text);
	} catch {
		return { text };
	}
}

export async function probe(url, token) {
	const s = await connect({ url, token, caller: 'probe' });
	try {
		return (await s.tools()).map((t) => t.name);
	} finally {
		await s.close();
	}
}
