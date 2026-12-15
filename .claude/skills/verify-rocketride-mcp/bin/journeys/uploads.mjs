// p15: files reach the store through every route upload_file offers, and every link works once,
// for one hour, for one path, up to 500 MB. Driven as each app would: curl on the link, the
// dropper in the MCP Apps host stand-in, ChatGPT's file parameter (a link our server downloads),
// and Claude's file transfers (the files extension's round trip, sent by hand). Claude's real
// transfers need a directory listing and approved hosts, so the real apps stay manual checks.
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { opsFor } from './ops.mjs';
import { showDropper } from './system.mjs';
import { OSS_LINK_SECONDS } from '../lib/launch.mjs';
import { sleep } from '../lib/proc.mjs';

const MB500 = 500_000_000;
const FILES = 'io.modelcontextprotocol/files';

// PUT a file to a link with curl, as a model in a shell would.
async function curl(ctx, caller, file, url) {
	const out = path.join(ctx.scratch, `curl-${Date.now()}.json`);
	ctx.transcript.write(caller, 'curl ->', { cmd: `curl -T ${path.basename(file)} <upload_url>`, bytes: fs.statSync(file).size, url });
	const { stdout } = await promisify(execFile)('curl', ['-sS', '-T', file, '-o', out, '-w', '%{http_code}', '--max-time', '900', url]);
	const answer = { status: Number(stdout), body: fs.existsSync(out) ? JSON.parse(fs.readFileSync(out, 'utf8') || 'null') : null };
	fs.rmSync(out, { force: true });
	ctx.transcript.write(caller, '<-curl', answer);
	return answer;
}

// One 2026-07-28 tools/call of upload_file from an app that sends files itself (Claude's file
// transfers): it declares the files extension on the call, as Claude does.
async function filesCall(ctx, caller, args, extra = {}) {
	const body = {
		jsonrpc: '2.0',
		id: 1,
		method: 'tools/call',
		params: {
			name: 'upload_file',
			arguments: args,
			...extra,
			_meta: {
				'io.modelcontextprotocol/protocolVersion': '2026-07-28',
				'io.modelcontextprotocol/clientInfo': { name: 'rrv-files', version: '1.0.0' },
				'io.modelcontextprotocol/clientCapabilities': { extensions: { [FILES]: { upload: {} } } },
			},
		},
	};
	ctx.transcript.write(caller, 'files ->', body);
	const res = await fetch(ctx.url(), {
		method: 'POST',
		headers: {
			authorization: `Bearer ${ctx.token(caller)}`,
			'content-type': 'application/json',
			accept: 'application/json, text/event-stream',
			'mcp-protocol-version': '2026-07-28',
			'mcp-method': 'tools/call',
			'mcp-name': 'upload_file',
		},
		body: JSON.stringify(body),
	});
	const text = await res.text();
	const messages = res.headers.get('content-type')?.startsWith('text/event-stream')
		? text.split('\n').filter((l) => l.startsWith('data:')).map((l) => JSON.parse(l.slice(5)))
		: [JSON.parse(text)];
	const message = messages.find((m) => m.result || m.error) ?? {};
	ctx.transcript.write(caller, '<-files', { status: res.status, message });
	return message.result ?? { error: message.error };
}

function serveOnce(data) {
	const server = http.createServer((req, res) => res.writeHead(200, { 'content-type': 'text/plain' }).end(data));
	return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server)));
}

export async function uploads(ctx) {
	const s = await ctx.as('alice');
	const op = opsFor(ctx, s);
	const bob = opsFor(ctx, await ctx.as('bob'));
	const issue = async (session, p) => {
		const r = await ctx.call(session, 'upload_file', { path: p });
		return r.error ? { error: r.body } : r.body;
	};
	const stat = async (p, o = op) => (await o('fs_stat', { path: p })).result ?? {};
	const text = async (p) => (await op('fs_read', { path: p, length: 4096 })).result?.content;

	// curl on a single-use link: the file lands at the link's path, in the caller's store.
	const content = `p15 curl upload ${Date.now()}\n`.padEnd(1024 * 1024, '.');
	const small = path.join(ctx.scratch, 'one-mb.bin');
	fs.writeFileSync(small, content);
	const first = await issue(s, 'rrv/p15/curl.bin');
	const hour = (Date.parse(first.expires_at) - Date.now()) / 1000;
	ctx.check('upload_file gives a link valid for one hour, capped at 500 MB', first.upload_url && hour > 3480 && hour <= 3600 && first.max_bytes === MB500, `expires in ${Math.round(hour)} s, max_bytes ${first.max_bytes}`);
	const put = await curl(ctx, 'alice', small, first.upload_url);
	ctx.check('curl -T on the link stores the file at its path', put.status === 200 && put.body?.data?.path === 'rrv/p15/curl.bin' && put.body?.data?.bytes === content.length, JSON.stringify(put).slice(0, 200));
	const read = await text('rrv/p15/curl.bin');
	ctx.check('fs_read reads the uploaded bytes back from the store', read === content.slice(0, read?.length ?? 0) && (await stat('rrv/p15/curl.bin')).size === content.length, `${read?.length} chars read`);
	const again = await curl(ctx, 'alice', small, first.upload_url);
	ctx.check('the same link a second time is refused (single use)', again.status === 404, JSON.stringify(again.body).slice(0, 160));
	ctx.check("the file is in alice's store only: bob does not see it", !(await stat('rrv/p15/curl.bin', bob)).exists, 'bob fs_stat');

	// One path: the link takes no path of its own, and stays usable after the refusal.
	const second = await issue(s, 'rrv/p15/one-path.bin');
	const moved = await curl(ctx, 'alice', small, `${second.upload_url}?path=rrv/p15/elsewhere.bin`);
	const kept = await curl(ctx, 'alice', small, second.upload_url);
	ctx.check('a link sent with another path is refused, and stores only at its own path', moved.status === 400 && kept.status === 200 && kept.body?.data?.path === 'rrv/p15/one-path.bin' && !(await stat('rrv/p15/elsewhere.bin')).exists, `${moved.status} then ${kept.status}`);

	// One hour: the OSS engine's links live OSS_LINK_SECONDS (the instance's setting), so one expires here.
	const oss = await ctx.as('oss', 'oss');
	const brief = await issue(oss, 'rrv/p15/late.bin');
	const wait = Date.parse(brief.expires_at) - Date.now();
	if (ctx.check(`an OSS link expires within ${OSS_LINK_SECONDS} s (MCP_UPLOAD_LINK_SECONDS)`, brief.upload_url && wait <= OSS_LINK_SECONDS * 1000 + 2000, `expires in ${wait} ms`)) {
		await sleep(wait + 1500);
		const late = await curl(ctx, 'oss', small, brief.upload_url);
		ctx.check('a link used after it expires is refused', late.status === 404, JSON.stringify(late.body).slice(0, 160));
	}

	// The cap: 500 MB is stored, one byte more is refused. Sparse files, deleted right after.
	const big = path.join(ctx.scratch, '500mb.bin');
	try {
		fs.closeSync(fs.openSync(big, 'w'));
		fs.truncateSync(big, MB500);
		const at = await issue(s, 'rrv/p15/500mb.bin');
		const full = await curl(ctx, 'alice', big, at.upload_url);
		ctx.check('a 500 MB file is stored', full.status === 200 && full.body?.data?.bytes === MB500 && (await stat('rrv/p15/500mb.bin')).size === MB500, JSON.stringify(full).slice(0, 200));
		await op('fs_delete', { path: 'rrv/p15/500mb.bin' });
		fs.truncateSync(big, MB500 + 1);
		const over = await issue(s, 'rrv/p15/500mb-plus.bin');
		const refused = await curl(ctx, 'alice', big, over.upload_url);
		ctx.check('500 MB plus one byte is refused with the cap, and nothing is stored', refused.status === 413 && /500000000/.test(JSON.stringify(refused.body)) && !(await stat('rrv/p15/500mb-plus.bin')).exists, JSON.stringify(refused).slice(0, 200));
	} finally {
		fs.rmSync(big, { force: true });
	}

	// The dropper: the drop zone stores the file the user chose.
	const dropFile = path.join(ctx.scratch, 'dropped.txt');
	fs.writeFileSync(dropFile, `dropped in the widget ${Date.now()}\n`);
	const dropInput = { path: 'rrv/p15/dropped.txt' };
	const dropResult = await s.call('upload_file', dropInput);
	const dropped = await showDropper(ctx, s, { name: 'p15-dropzone', toolInput: dropInput, toolResult: dropResult, file: dropFile });
	ctx.check('the dropper shows its drop zone for a link', dropped.dropZone, (dropped.text ?? '').slice(0, 160));
	ctx.check('a file dropped in the widget is stored, and the widget says where', /Saved to rrv\/p15\/dropped\.txt/.test(dropped.after ?? '') && (await text('rrv/p15/dropped.txt')) === fs.readFileSync(dropFile, 'utf8'), `${(dropped.after ?? '').slice(0, 160)}${dropped.blocked?.length ? ` blocked: ${dropped.blocked[0]}` : ''}`);

	// ChatGPT's file parameter: the server downloads the file, and the dropper shows the saved path.
	const chat = `attached in ChatGPT ${Date.now()}\n`;
	const files = await serveOnce(chat);
	try {
		const chatInput = { path: 'rrv/p15/chatgpt.txt', chatgpt_file: { download_url: `http://127.0.0.1:${files.address().port}/file.txt`, file_id: 'file-rrv', file_name: 'file.txt', mime_type: 'text/plain' } };
		const chatResult = await s.call('upload_file', chatInput);
		const saved = JSON.parse(chatResult.content?.[0]?.text ?? '{}');
		ctx.check("ChatGPT's file parameter is downloaded into the store", saved.saved && saved.bytes === chat.length && (await text('rrv/p15/chatgpt.txt')) === chat, JSON.stringify(saved));
		const shown = await showDropper(ctx, s, { name: 'p15-saved', toolInput: chatInput, toolResult: chatResult });
		ctx.check('when the app already sent the file, the dropper shows the saved path and no drop zone', /Saved to rrv\/p15\/chatgpt\.txt/.test(shown.text ?? '') && !shown.dropZone, (shown.text ?? '').slice(0, 160));
	} finally {
		files.close();
	}

	// Claude's file transfers: the files extension's round trip, as Claude sends it.
	const claude = `sent by the app itself ${Date.now()}\n`;
	const args = { path: 'rrv/p15/claude.txt', file: { id: 'file-1', name: 'claude.txt', mimeType: 'text/plain', size: claude.length } };
	const asked = await filesCall(ctx, 'alice', args);
	const target = asked.uploads?.[0];
	ctx.check('a call with the file declared answers upload_required with a single-use target', asked.resultType === 'upload_required' && target?.method === 'PUT' && target?.credentials === 'omit' && asked.requestState, JSON.stringify(asked).slice(0, 240));
	if (target) {
		const sent = await fetch(target.url, { method: 'PUT', headers: target.headers, body: claude });
		ctx.transcript.write('alice', '<-target', { status: sent.status, body: await sent.text() });
		const done = await filesCall(ctx, 'alice', args, { requestState: asked.requestState });
		ctx.check('the retry after the transfer answers the saved path, and the file is in the store', done.structuredContent?.saved && done.structuredContent?.path === 'rrv/p15/claude.txt' && (await text('rrv/p15/claude.txt')) === claude, JSON.stringify(done.structuredContent ?? done).slice(0, 200));
	}
	ctx.note("Not driven here: Claude's and ChatGPT's real apps. Claude transfers files only for directory-listed connectors with approved hosts, and the host stand-in does not enforce a widget's CSP. Both stay manual checks for Dylan.");
}
