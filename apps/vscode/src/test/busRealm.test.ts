// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { isWebviewHostMessage } from '../providers/views/hooks/webviewHostMessage';
import type { IWebviewFrameRef, IWebviewWindowRef } from '../providers/views/hooks/webviewHostMessage';

/**
 * A webview window as VS Code presents it to the page: one child frame (the
 * preview iframe) with a frame of its own, and no way to reach the host frame
 * (VS Code sets `window.parent = window`, so the host is known only as a
 * message's source).
 */
function makeWebview(origin: string): { host: object; child: IWebviewFrameRef; grandchild: IWebviewFrameRef; win: IWebviewWindowRef } {
	const host = { name: 'vscode-webview-host' };
	const grandchild: IWebviewFrameRef = { length: 0 };
	const child: IWebviewFrameRef = { length: 1, 0: grandchild };
	const win: IWebviewWindowRef = { origin, length: 1, 0: child };
	return { host, child, grandchild, win };
}

test('accepts messages from the outer VS Code host frame on desktop (vscode-webview://) and web (https://)', () => {
	for (const origin of ['vscode-webview://0a1b2c3d-4e5f', 'https://0a1b2c3d.vscode-cdn.net']) {
		const { host, win } = makeWebview(origin);
		assert.equal(isWebviewHostMessage(origin, host, win), true, origin);
	}
});

test('accepts the host frame in a webview with no child frames', () => {
	const origin = 'vscode-webview://0a1b2c3d-4e5f';
	assert.equal(isWebviewHostMessage(origin, { name: 'vscode-webview-host' }, { origin, length: 0 }), true);
});

test('rejects messages from a cross-origin child iframe (e.g. App Builder preview)', () => {
	const { child, win } = makeWebview('vscode-webview://0a1b2c3d-4e5f');
	assert.equal(isWebviewHostMessage('https://evil.example', child, win), false);
	assert.equal(isWebviewHostMessage('http://127.0.0.1:4173', child, win), false);
});

test('rejects messages from a same-origin frame below the webview, self, or a missing source', () => {
	const origin = 'vscode-webview://0a1b2c3d-4e5f';
	const { child, grandchild, win } = makeWebview(origin);
	assert.equal(isWebviewHostMessage(origin, child, win), false, 'same-origin child frame');
	assert.equal(isWebviewHostMessage(origin, grandchild, win), false, 'same-origin frame below a child frame');
	assert.equal(isWebviewHostMessage(origin, win, win), false, 'self-posted message');
	assert.equal(isWebviewHostMessage(origin, null, win), false, 'null source');
	assert.equal(isWebviewHostMessage(origin, undefined, win), false, 'undefined source');
});

test('rejects messages from the host frame when origin does not match (including empty or opaque)', () => {
	const { host, win } = makeWebview('vscode-webview://0a1b2c3d-4e5f');
	assert.equal(isWebviewHostMessage('https://evil.example', host, win), false);
	assert.equal(isWebviewHostMessage('vscode-webview://other-webview', host, win), false);
	assert.equal(isWebviewHostMessage('', host, win), false);
	assert.equal(isWebviewHostMessage('null', host, win), false);
});

test('rejects all messages when the webview has an empty or opaque origin', () => {
	const host = { name: 'vscode-webview-host' };
	assert.equal(isWebviewHostMessage('', host, { origin: '', length: 0 }), false, 'empty window.origin');
	assert.equal(isWebviewHostMessage('null', host, { origin: 'null', length: 0 }), false, 'opaque window.origin');
});
