// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { isWebviewHostMessage } from '../providers/views/hooks/webviewHostMessage';
import type { IWebviewWindowRef } from '../providers/views/hooks/webviewHostMessage';

function makeWebview(origin: string): { host: object; child: object; win: IWebviewWindowRef } {
	const host = { name: 'vscode-webview-host' };
	const child = { name: 'preview-iframe' };
	const win: IWebviewWindowRef = { origin, parent: host };
	return { host, child, win };
}

test('accepts messages from the outer VS Code host frame on desktop (vscode-webview://) and web (https://)', () => {
	for (const origin of ['vscode-webview://0a1b2c3d-4e5f', 'https://0a1b2c3d.vscode-cdn.net']) {
		const { host, win } = makeWebview(origin);
		assert.equal(isWebviewHostMessage(origin, host, win), true, origin);
	}
});

test('rejects messages from a cross-origin child iframe (e.g. App Builder preview)', () => {
	const { child, win } = makeWebview('vscode-webview://0a1b2c3d-4e5f');
	assert.equal(isWebviewHostMessage('https://evil.example', child, win), false);
	assert.equal(isWebviewHostMessage('http://127.0.0.1:4173', child, win), false);
});

test('rejects messages from a same-origin child iframe, self, detached frame, or unknown source', () => {
	const origin = 'vscode-webview://0a1b2c3d-4e5f';
	const { child, win } = makeWebview(origin);
	assert.equal(isWebviewHostMessage(origin, child, win), false, 'same-origin child frame');
	assert.equal(isWebviewHostMessage(origin, win, win), false, 'self-posted message');
	assert.equal(isWebviewHostMessage(origin, null, win), false, 'null source');
	assert.equal(isWebviewHostMessage(origin, undefined, win), false, 'undefined source');
	assert.equal(isWebviewHostMessage(origin, { name: 'sibling' }, win), false, 'sibling/opener frame');
});

test('rejects messages from parent when origin does not match (including empty or opaque)', () => {
	const { host, win } = makeWebview('vscode-webview://0a1b2c3d-4e5f');
	assert.equal(isWebviewHostMessage('https://evil.example', host, win), false);
	assert.equal(isWebviewHostMessage('vscode-webview://other-webview', host, win), false);
	assert.equal(isWebviewHostMessage('', host, win), false);
	assert.equal(isWebviewHostMessage('null', host, win), false);
});

test('rejects all messages when the webview itself is top-level or has an empty/opaque origin or missing parent', () => {
	const host = { name: 'vscode-webview-host' };
	const topLevel = { origin: 'vscode-webview://0a1b2c3d-4e5f', parent: undefined as unknown };
	topLevel.parent = topLevel;
	assert.equal(isWebviewHostMessage(topLevel.origin, topLevel, topLevel), false, 'top-level window');

	assert.equal(isWebviewHostMessage('', host, { origin: '', parent: host }), false, 'empty window.origin');
	assert.equal(isWebviewHostMessage('null', host, { origin: 'null', parent: host }), false, 'opaque window.origin');
	assert.equal(isWebviewHostMessage('vscode-webview://a', null, { origin: 'vscode-webview://a', parent: null }), false, 'null parent');
	assert.equal(isWebviewHostMessage('vscode-webview://a', undefined, { origin: 'vscode-webview://a', parent: undefined }), false, 'undefined parent');
});
