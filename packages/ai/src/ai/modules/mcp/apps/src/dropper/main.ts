/**
 * MIT License
 * Copyright (c) 2026 Aparavi Software AG
 * See LICENSE file for details.
 *
 * Dropper widget on upload_file. Each call's result decides the view:
 * - the app already sent the file (Claude's file transfers, ChatGPT's file
 *   parameter): {ok, saved: true, path, bytes}, shown as one line;
 * - otherwise {ok, path, upload_url, max_bytes}: a drop zone that sends one
 *   file to upload_url, the single-use link to the server's
 *   PUT /mcp/upload/<nonce>. The request carries no credential: the link is
 *   its own. The answer is {status: 'OK', data: {path, bytes}} once the file
 *   is stored, or {status: 'Error', error: {error}}.
 * XHR, not fetch, for upload progress. csp.connectDomains holds this server's
 * origin (apps.py), and the server allows the widget's origin on this route.
 */
import { App } from '@modelcontextprotocol/ext-apps';

import { mountBrandHeader } from '../shared/brand';
import { applyHostTheme } from '../shared/host-theme';
import '../shared/theme.css';

interface Saved {
	ok: true;
	saved: true;
	path: string;
	bytes: number;
}

interface Link {
	ok: true;
	path: string;
	upload_url: string;
	max_bytes: number;
}

interface Failure {
	ok: false;
	message?: string;
}

type ToolPayload = Saved | Link | Failure;

const app = new App({ name: 'RocketRide dropper', version: '0.2.0' });
applyHostTheme(app);
const root = document.getElementById('root') as HTMLElement;

function payloadOf(result: unknown): ToolPayload | null {
	if (result === null || typeof result !== 'object') return null;
	const content = (result as { content?: Array<{ type: string; text?: string }> }).content ?? [];
	const text = content.find((c) => c.type === 'text')?.text;
	if (!text) return null;
	try {
		return JSON.parse(text) as ToolPayload;
	} catch {
		return null;
	}
}

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
	const node = document.createElement(tag);
	if (cls) node.className = cls;
	if (text !== undefined) node.textContent = text;
	return node;
}

function size(bytes: number): string {
	if (bytes < 1000) return `${bytes} bytes`;
	const units = ['KB', 'MB', 'GB'];
	let value = bytes;
	let unit = -1;
	while (value >= 1000 && unit < units.length - 1) {
		value /= 1000;
		unit += 1;
	}
	return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

function showSaved(path: string, bytes: number): void {
	root.replaceChildren(el('p', 'rr-message', `Saved to ${path} (${size(bytes)}).`));
}

function showError(message: string): void {
	root.replaceChildren(el('p', 'rr-message rr-message-error', message));
}

function upload(link: Link, file: File): void {
	if (file.size > link.max_bytes) {
		showError(`${file.name} is ${size(file.size)}. Files of up to ${size(link.max_bytes)} can be saved.`);
		return;
	}
	const bar = el('div', 'bar');
	const fill = el('div', 'fill');
	bar.appendChild(fill);
	root.replaceChildren(el('p', 'rr-busy', `Uploading ${file.name}…`), bar);

	const xhr = new XMLHttpRequest();
	xhr.open('PUT', link.upload_url);
	xhr.setRequestHeader('Content-Type', 'application/octet-stream');
	xhr.upload.onprogress = (e) => {
		if (e.lengthComputable) fill.style.width = `${Math.round((e.loaded / e.total) * 100)}%`;
	};
	xhr.onload = () => {
		let answer: { status?: string; data?: { path: string; bytes: number }; error?: { error?: string } } | null = null;
		try {
			answer = JSON.parse(xhr.responseText);
		} catch {
			answer = null;
		}
		if (xhr.status === 200 && answer?.status === 'OK' && answer.data) {
			showSaved(answer.data.path, answer.data.bytes);
			return;
		}
		console.error('upload failed', xhr.status, xhr.responseText);
		showError(answer?.error?.error ?? `The upload failed (HTTP ${xhr.status}). Ask the assistant for a new upload link.`);
	};
	xhr.onerror = () => showError('The upload could not reach RocketRide. Ask the assistant for a new upload link.');
	xhr.send(file);
}

function dropZone(link: Link): HTMLElement {
	const zone = el('div', 'dropzone', `Drop a file to save it at ${link.path}, or click to choose`);
	zone.setAttribute('role', 'button');
	zone.tabIndex = 0;
	const picker = el('input');
	picker.type = 'file';
	picker.style.display = 'none';
	picker.onchange = () => picker.files?.[0] && upload(link, picker.files[0]);
	// The picker sits inside the zone, so its click would bubble back and open the dialog twice.
	picker.onclick = (e) => e.stopPropagation();
	zone.appendChild(picker);
	zone.onclick = () => picker.click();
	zone.onkeydown = (e) => {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			picker.click();
		}
	};
	zone.ondragover = (e) => {
		e.preventDefault();
		zone.classList.add('drag');
	};
	zone.ondragleave = (e) => {
		if (!(e.relatedTarget instanceof Node) || !zone.contains(e.relatedTarget)) zone.classList.remove('drag');
	};
	zone.ondrop = (e) => {
		e.preventDefault();
		zone.classList.remove('drag');
		const file = e.dataTransfer?.files[0];
		if (file) upload(link, file);
	};
	return zone;
}

mountBrandHeader('RocketRide Dropper');

app.ontoolresult = (result) => {
	const payload = payloadOf(result);
	root.classList.remove('empty');
	if (payload?.ok && 'saved' in payload) showSaved(payload.path, payload.bytes);
	else if (payload?.ok && 'upload_url' in payload) root.replaceChildren(dropZone(payload));
	else showError(payload && !payload.ok && payload.message ? payload.message : 'There is no upload link to send a file to.');
};
app.connect().catch(() => {
	root.classList.remove('empty');
	showError('Could not connect to the MCP host.');
});
