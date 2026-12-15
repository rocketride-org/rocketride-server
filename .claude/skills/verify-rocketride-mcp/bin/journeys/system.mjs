// System checks: the parts every later piece leans on are really there and really work.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import * as esbuild from 'esbuild';
import { chromium } from 'playwright-core';
import { opsFor } from './ops.mjs';
import { WIDGET_HOST } from '../lib/launch.mjs';
import { payload } from '../lib/mcp.mjs';
import { sleep } from '../lib/proc.mjs';

const HOST = path.join(path.dirname(path.dirname(new URL(import.meta.url).pathname)), 'host');

function serve(port, routes) {
	const server = http.createServer((req, res) => {
		const body = routes[new URL(req.url, 'http://x').pathname];
		if (body === undefined) return res.writeHead(404).end();
		res.writeHead(200, { 'content-type': body.type }).end(body.data);
	});
	server.stop = () => (server.closeAllConnections(), new Promise((r) => server.close(r)));
	return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve(server)));
}

export const uiOf = (t) => t._meta?.ui?.resourceUri ?? t._meta?.['ui/resourceUri'];

// Render the dropper the way an MCP Apps host does: read its ui:// resource, load it in a
// sandboxed iframe on its own origin, connect AppBridge, send the tool input and result. With
// `file`, choose that file in the widget and wait for its answer. Screenshots and host events
// are saved as `<name>-*` in the journey's folder.
export async function showDropper(ctx, s, { name, toolInput, toolResult, file }) {
	const tool = (await s.tools()).find((t) => t.name === 'upload_file');
	const res = await s.client.readResource({ uri: uiOf(tool) });
	const html = res.contents?.[0]?.text ?? '';
	const events = [];
	const seen = { html, events };
	let server, browser;
	try {
		const built = await esbuild.build({ entryPoints: [path.join(HOST, 'host.mjs')], bundle: true, format: 'esm', platform: 'browser', write: false, logLevel: 'silent' });
		const port = ctx.state.ports.host;
		const widgetUrl = `http://${WIDGET_HOST}:${port}/widget.html`;
		const page = fs.readFileSync(path.join(HOST, 'host.html'), 'utf8').replace('__RRV__', JSON.stringify({ tool: tool.name, widgetUrl, toolInput, toolResult }));
		server = await serve(port, {
			'/': { type: 'text/html', data: page },
			'/host.js': { type: 'text/javascript', data: built.outputFiles[0].text },
			'/widget.html': { type: 'text/html', data: html },
		});
		browser = await chromium.launch({ headless: true, args: [`--host-resolver-rules=MAP ${WIDGET_HOST} 127.0.0.1`] });
		const tab = await browser.newPage({ viewport: { width: 820, height: 420 } });
		tab.on('console', (m) => events.push({ ms: Date.now(), console: m.type(), text: m.text() }));
		tab.on('request', (r) => events.push({ ms: Date.now(), request: r.method(), url: r.url(), frame: r.frame().url() }));
		tab.on('response', (r) => events.push({ ms: Date.now(), response: r.status(), url: r.url() }));
		tab.on('requestfailed', (r) => events.push({ ms: Date.now(), failed: r.url(), error: r.failure()?.errorText }));
		await tab.exposeFunction('rrvLog', (text) => events.push({ ms: Date.now(), host: text }));
		await tab.exposeFunction('rrvCallTool', async (params) => s.client.callTool(params));
		await tab.exposeFunction('rrvReadResource', async (params) => s.client.readResource(params));
		await tab.goto(`http://127.0.0.1:${port}/`);

		const frame = await waitForFrame(tab, '/widget.html');
		await frame.waitForFunction(() => !/Getting the upload ready/.test(document.body.innerText), null, { timeout: 30000 }).catch(() => {});
		seen.connected = events.some((e) => e.host === 'initialized');
		seen.text = await frame.evaluate(() => document.body.innerText);
		seen.dropZone = await frame.evaluate(() => Boolean(document.querySelector('input[type=file]')));
		await tab.screenshot({ path: path.join(ctx.dir, `${name}-ready.png`) });
		if (file && seen.dropZone) {
			await frame.setInputFiles('input[type=file]', file);
			await frame.waitForFunction(() => /Saved to|failed|could not|over|Ask the assistant/i.test(document.body.innerText), null, { timeout: 60000 }).catch(() => {});
			seen.after = await frame.evaluate(() => document.body.innerText);
			await tab.screenshot({ path: path.join(ctx.dir, `${name}-after-upload.png`) });
			seen.blocked = events.filter((e) => /CORS|Access-Control|Access to XMLHttpRequest/.test(e.text ?? '')).map((e) => e.text);
		}
	} finally {
		ctx.write(`${name}-host-events.json`, events);
		await browser?.close().catch(() => {});
		await server?.stop().catch(() => {});
	}
	return seen;
}

// The runs a caller has going, by token.
async function runTokens(op) {
	const listed = await op('get_tasks');
	return new Set((Array.isArray(listed.result) ? listed.result : []).map((row) => row.token).filter(Boolean));
}

// The dropper renders from a real upload_file result, connects, shows its drop zone, and a file
// chosen in it is sent (what lands in the store is p15's to check). It starts no run; any run of
// alice's that appears while it works is stopped, and the check fails if one can't be.
export async function dropperHost(ctx) {
	const s = await ctx.as('alice');
	const op = opsFor(ctx, s);
	const before = await runTokens(op);
	try {
		const tool = (await s.tools()).find((t) => t.name === 'upload_file' && uiOf(t));
		if (!ctx.check('upload_file carries the dropper UI resource', tool, tool ? `${tool.name} -> ${uiOf(tool)}` : 'none')) return;
		const toolInput = { path: 'rrv/s1-drop.txt' };
		const toolResult = await s.call(tool.name, toolInput);
		ctx.check('upload_file returns a one-time upload link', !toolResult.isError && payload(toolResult)?.upload_url, JSON.stringify(payload(toolResult)).slice(0, 200));

		const file = path.join(ctx.scratch, 'rrv-drop.txt');
		fs.writeFileSync(file, 'dropped through the widget by verify-rocketride-mcp\n');
		const seen = await showDropper(ctx, s, { name: 'dropper', toolInput, toolResult, file });
		ctx.check('resources/read returns the widget HTML', seen.html.includes('<html'), `${seen.html.length} chars`);
		ctx.check('the widget connected through AppBridge (ui/initialize)', seen.connected, seen.events.filter((e) => e.host).map((e) => e.host).join(', '));
		ctx.check('the widget shows its drop zone after the tool result', seen.dropZone, (seen.text ?? '').slice(0, 200));
		ctx.write('upload-observation.txt', `Widget text after choosing a file:\n${seen.after}\n\nBrowser errors about the upload:\n${(seen.blocked ?? []).join('\n') || 'none'}\n`);
		ctx.note(`upload through the widget (an observation, not a check; promise p15 owns uploads): ${(seen.after ?? '').slice(0, 160)}`);
	} finally {
		const started = [...(await runTokens(op))].filter((token) => !before.has(token));
		for (const token of started) await op('terminate', { token });
		const left = [...(await runTokens(op))].filter((token) => !before.has(token));
		ctx.check('s1 leaves no run of its own going', left.length === 0, started.length ? `started ${started.join(', ')}; still going: ${left.join(', ') || 'none'}` : 'it started none');
	}
}

async function waitForFrame(tab, suffix) {
	for (let i = 0; i < 60; i++) {
		const f = tab.frames().find((fr) => fr.url().endsWith(suffix));
		if (f) return f;
		await sleep(250);
	}
	throw new Error(`no frame loaded ${suffix}`);
}

function psql(container, db, sql) {
	return execFileSync('docker', ['exec', container, 'psql', '-U', 'rruser', '-d', db, '-tA', '-F', '|', '-c', sql], { encoding: 'utf8' }).trim();
}

// Index text through a SaaS pipeline: local MiniLM embeddings into rocketride_vector, which
// reaches the org database through the broker. Then read the rows from that database.
export async function vectorStore(ctx) {
	const op = opsFor(ctx, await ctx.as('alice'));
	const collection = `rrv_check_${Date.now()}`;
	const pipeline = {
		name: 'rrv vector check',
		schema: 2,
		source: 'webhook_1',
		project_id: crypto.randomUUID(),
		components: [
			{ id: 'webhook_1', provider: 'webhook', config: { hideForm: true, mode: 'Source', type: 'webhook' } },
			{ id: 'preprocessor_langchain_1', provider: 'preprocessor_langchain', config: {}, input: [{ lane: 'text', from: 'webhook_1' }] },
			{ id: 'embedding_transformer_1', provider: 'embedding_transformer', config: { profile: 'miniLM' }, input: [{ lane: 'documents', from: 'preprocessor_langchain_1' }] },
			{ id: 'rocketride_vector_1', provider: 'rocketride_vector', config: { collection, scope: '@org' }, input: [{ lane: 'documents', from: 'embedding_transformer_1' }] },
		],
	};
	const text = 'RocketRide verification text. The vector door stores this sentence as an embedding in pgvector.';
	const r = await op('submit', { pipeline, data: text, ttl: 900 }, { timeoutMs: 15 * 60 * 1000 });
	const nodeError = r.result?.error?.message;
	ctx.check('the index pipeline runs through MCP (execute_write submit) without a node error', !r.error && !nodeError, r.error ? r.message : nodeError ?? `address ${r.result?.address}`);

	const container = ctx.state.container;
	let found = null;
	for (let i = 0; i < 60 && !found; i++) {
		const dbs = psql(container, 'postgres', "SELECT datname FROM pg_database WHERE datname LIKE 't\\_%'").split('\n').filter(Boolean);
		for (const db of dbs) {
			const tables = psql(container, db, `SELECT table_schema||'.'||table_name FROM information_schema.tables WHERE table_name ILIKE '%${collection}%'`).split('\n').filter(Boolean);
			for (const table of tables) {
				const [schema, name] = table.split('.');
				const rows = Number(psql(container, db, `SELECT count(*) FROM "${schema}"."${name}"`));
				const dims = psql(container, db, `SELECT a.atttypmod FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_type t ON t.oid=a.atttypid WHERE n.nspname='${schema}' AND c.relname='${name}' AND t.typname='vector'`);
				if (rows > 0) found = { db, table, rows, dims };
			}
		}
		if (!found) await sleep(2000);
	}
	ctx.write('vector-rows.json', found ?? { collection, found: false });
	ctx.check('the broker made a tenant database and the rows landed in pgvector', found, found ? `${found.rows} rows in ${found.db} ${found.table}` : `no table for ${collection} with rows`);
	ctx.check('the rows carry 384-dimension MiniLM vectors', found && found.dims === '384', found ? `vector(${found.dims})` : 'none');
}
