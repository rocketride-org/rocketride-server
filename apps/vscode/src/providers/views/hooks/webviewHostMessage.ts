// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/** The part of a frame's window needed to walk the frames below it. */
export interface IWebviewFrameRef {
	/** How many child frames the window has (`window.length`). */
	readonly length: number;
	/** The child frames, by index (`window[0]`, `window[1]`, ...). */
	readonly [index: number]: IWebviewFrameRef | undefined;
}

/** Minimal window shape needed to verify a message came from the VS Code host frame. */
export interface IWebviewWindowRef extends IWebviewFrameRef {
	readonly origin: string;
}

/**
 * Whether `source` is a frame below `frame`, at any depth.
 *
 * @param source - `MessageEvent.source`.
 * @param frame - The window whose child frames are searched.
 * @returns True when `source` is a child frame, or a frame below one.
 */
function isDescendantFrame(source: unknown, frame: IWebviewFrameRef): boolean {
	for (let i = 0; i < frame.length; i++) {
		const child = frame[i];
		if (!child) continue;
		if (child === source || isDescendantFrame(source, child)) return true;
	}
	return false;
}

/**
 * Returns whether a `window` `message` event came from VS Code's outer webview
 * host frame rather than a child iframe (such as the App Builder preview frame),
 * a detached frame, or the webview posting to itself.
 *
 * VS Code delivers `webview.postMessage()` from its outer `index.html` frame
 * into the inner `fake.html` frame via `contentWindow.postMessage(data, window.origin)`,
 * so a legitimate host message has `origin === window.origin` (non-empty,
 * non-opaque) and a source that is another window.
 *
 * The source cannot be compared with `window.parent`: VS Code runs
 * `window.parent = window` (and the same for `top`) in every script-enabled
 * webview before the page's own scripts, so inside a webview `window.parent`
 * is the webview itself and never the host frame. The host frame is told
 * apart by what it is not: the webview's origin is unique to it, so the only
 * windows that can post with that origin are the host frame, the webview
 * itself, and same-origin frames below it (a `srcdoc` iframe inherits the
 * origin). The last two are excluded here.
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
	if (origin !== win.origin) return false;
	if (!source || source === win) return false;
	return !isDescendantFrame(source, win);
}
