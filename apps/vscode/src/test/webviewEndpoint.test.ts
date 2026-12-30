// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * A webview document's bus endpoint ends in both directions: once closed it
 * posts nothing to the webview, so the document served next in the same
 * webview never receives an answer meant for the one before it.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { createWebviewEndpoint } from '../providers/toolhost/webviewEndpoint';

test('an open endpoint posts to the webview and hands the document messages to its subscribers', () => {
	const posted: unknown[] = [];
	const received: unknown[] = [];
	const { endpoint, deliver } = createWebviewEndpoint((message) => posted.push(message));
	endpoint.subscribe((message) => received.push(message));

	endpoint.post({ id: 1 });
	deliver({ id: 2 });

	assert.deepEqual(posted, [{ id: 1 }]);
	assert.deepEqual(received, [{ id: 2 }]);
});

test('the answer to the document before never reaches the document served next in the same webview', () => {
	// One webview, two documents in turn: what is posted reaches whichever document is shown
	const webview: unknown[] = [];
	const moduleA = createWebviewEndpoint((message) => webview.push(message));
	// Module A asked for its README; the answer is still being fetched when the tab is pointed at module B
	const answerA = (): void => moduleA.endpoint.post({ id: 1, readme: 'README of A' });
	moduleA.close();
	const moduleB = createWebviewEndpoint((message) => webview.push(message));

	// A's answer arrives late, then B's own, which has the same request id (ids start over in a new document)
	answerA();
	moduleB.endpoint.post({ id: 1, readme: 'README of B' });

	assert.deepEqual(webview, [{ id: 1, readme: 'README of B' }]);
});

test('a closed endpoint hands nothing to its subscribers', () => {
	const received: unknown[] = [];
	const { endpoint, deliver, close } = createWebviewEndpoint(() => undefined);
	endpoint.subscribe((message) => received.push(message));

	close();
	deliver({ id: 1 });

	assert.deepEqual(received, []);
});

test('unsubscribing stops one subscriber and leaves the others', () => {
	const first: unknown[] = [];
	const second: unknown[] = [];
	const { endpoint, deliver } = createWebviewEndpoint(() => undefined);
	const off = endpoint.subscribe((message) => first.push(message));
	endpoint.subscribe((message) => second.push(message));

	off();
	deliver('x');

	assert.deepEqual(first, []);
	assert.deepEqual(second, ['x']);
});
