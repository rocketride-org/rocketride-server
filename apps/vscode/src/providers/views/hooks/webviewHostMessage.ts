// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** Minimal window shape needed to verify a message came from the VS Code host frame. */
export interface IWebviewWindowRef {
	readonly origin: string;
	readonly parent: unknown;
}

/**
 * Returns whether a `window` `message` event came from VS Code's outer webview
 * host frame rather than a child iframe (such as the App Builder preview frame),
 * a sibling/opener, a detached frame, or the webview posting to itself.
 *
 * VS Code delivers `webview.postMessage()` from its outer `index.html` frame
 * into the inner `fake.html` frame via `contentWindow.postMessage(data, window.origin)`,
 * so legitimate host messages always have `source === window.parent` (distinct
 * from `window`) and `origin === window.origin` (non-empty, non-opaque).
 *
 * Kept free of React, DOM globals, and `shell` so `src/test` can test it under
 * `node:test` without rendering a webview.
 *
 * @param origin - `MessageEvent.origin`.
 * @param source - `MessageEvent.source`.
 * @param win - The receiving webview `window`.
 * @returns True only when the message matches the outer VS Code host frame.
 */
export function isWebviewHostMessage(origin: string, source: unknown, win: IWebviewWindowRef): boolean {
	if (!win.origin || win.origin === 'null') return false;
	if (!win.parent || win.parent === win) return false;
	return source === win.parent && origin === win.origin;
}
