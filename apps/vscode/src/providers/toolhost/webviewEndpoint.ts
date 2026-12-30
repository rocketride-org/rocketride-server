// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The bus endpoint of one webview document, and its end.
 *
 * A webview realm is one DOCUMENT, not one webview: a page that is served
 * again in the same webview (the Module tab showing another module, a
 * rebooted sidebar) is a new realm, with request ids that start over. The
 * endpoint of the document before it must then be shut in BOTH directions.
 * Dropping only what it receives left its answers on their way out: an answer
 * to the old document's request was posted to the same webview, where the new
 * document took it for the answer to its own request of the same id (the
 * README of the module shown before).
 *
 * No `vscode` import: the endpoint is given the one thing it posts with, so
 * it runs under the unit tests.
 */

import type { IBusEndpoint } from 'shell/core';

/** One webview document's endpoint, with the two things its owner does to it. */
export interface IWebviewEndpoint {
	/** What the bus router talks to. */
	endpoint: IBusEndpoint;
	/** Hand a message the document sent to the endpoint's subscribers. */
	deliver(message: unknown): void;
	/** End the endpoint: nothing more is posted to the webview or handed to a subscriber. */
	close(): void;
}

/**
 * Builds the endpoint of the document a webview shows now.
 *
 * @param post - Posts one message to the webview.
 * @returns The endpoint, the way messages are handed to it, and its end.
 */
export function createWebviewEndpoint(post: (message: unknown) => void): IWebviewEndpoint {
	const subscribers = new Set<(message: unknown) => void>();
	let open = true;
	return {
		endpoint: {
			post: (message) => {
				// A closed endpoint's document is gone: the webview shows another one now
				if (open) post(message);
			},
			subscribe: (callback) => {
				subscribers.add(callback);
				return () => subscribers.delete(callback);
			},
		},
		deliver: (message) => {
			if (!open) return;
			for (const callback of [...subscribers]) callback(message);
		},
		close: () => {
			open = false;
			subscribers.clear();
		},
	};
}
