// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// HIDDEN PREVIEW — a preview of one app that only the agent sees
// =============================================================================

/**
 * check_app builds an app in a preview, and use_app acts in the agent's own copy of one. The agent host
 * boots those here: the same session, page and handshake as the App Builder's Design preview, in an
 * offscreen iframe (watch.ts draws use_app's copy where the user can watch it). Whoever booted it
 * disposes it, so nothing keeps running after it.
 */

import { ConnectionManager, type RocketRideClient } from 'shell';
import type { BootConfirm, PreviewApp } from 'shared/modules/agent/host';
import type { WatchStatus } from 'shared/tools/appdev';
import { createDevPreviewPage } from '../surfaces/preview/session/devPreviewPage';
import { WebDevSession } from '../surfaces/preview/session/devSession';
import { keepPictures } from '../surfaces/preview/appPicture';
import { isStageOn } from '../surfaces/mode/stagePlace';
import { keepKeyboard } from '../surfaces/preview/releaseFocus';
import { answerPreviewMessage } from '../surfaces/preview/session/previewHandshake';
import { answerDialogs } from './pageDom';

/** How long boot plus the first build may take. Measured at 0.7 s locally; the rest is room for slow networks inside check_app's 60 s build wait. */
const BOOT_TIMEOUT_MS = 30_000;

/** The frame's layout size, in CSS pixels. The watch view scales the frame rather than resizing it, so the app never lays out again. */
export const PREVIEW_SIZE = { width: 1200, height: 800 } as const;

/** Offscreen at full size rather than display:none, so an app that measures itself lays out as it would in view. */
export const OFFSCREEN_STYLE = `position:fixed;left:-20000px;top:0;width:${PREVIEW_SIZE.width}px;height:${PREVIEW_SIZE.height}px;border:none;`;

/** A booted hidden preview. */
export interface HiddenPreview {
	readonly session: WebDevSession;
	/** The offscreen iframe; the app page reads the preview's window through it. */
	readonly frame: HTMLIFrameElement;
	/** What the app focused by itself, since the keyboard is taken back from it (keepKeyboard). */
	focused(): Element | null;
	/** How many times the app has focused something by itself (keepKeyboard). */
	focuses(): number;
	/** Removes the iframe and ends the session. A second call does nothing. */
	dispose(): void;
}

/**
 * Boots a hidden preview for one app: a new WebDevSession (open() loads its files as models), an offscreen
 * iframe on createDevPreviewPage(appId) with the legacy /?appid=<id>&rrdev=1 fallback, and the shared
 * handshake with the builder's own token (ConnectionManager.getInstance().loadToken()). Resolves once the first
 * build has run. Rejects, after cleaning up, on timeout, abort or open failure.
 *
 * The preview's alerts, confirms and prompts are answered for its whole life (pageDom answerDialogs): the
 * frame is same-origin in the user's tab, so one left open would block the whole builder.
 *
 * @param client - The connected client the session builds with.
 * @param app - The app: its manifest id, its folder under apps/ and its display name.
 * @param opts - The signal that gives up the boot,
 *   `onDevReady`, called with the preview's window each time its shell announces its dev hooks: on the
 *   first load and after every reload, before the app's code runs; `onDialog`, which hears what each
 *   dialog said and how it was answered; and `confirm`, the folder's boot approval again, which the first
 *   build asks right before it reads the files (WebDevSession.confirmNextBuild).
 * @returns The attached session, its frame, and dispose(), which removes the iframe and ends the session.
 */
export function bootHiddenPreview(client: RocketRideClient, app: PreviewApp, opts: { signal?: AbortSignal; onDevReady?: (win: Window) => void; onDialog?: (note: string) => void; confirm?: BootConfirm } = {}): Promise<HiddenPreview> {
	const { signal, onDevReady, onDialog, confirm } = opts;
	// step: hidden, so findDevSession never hands an agent's preview to the user's lookups or to another conversation's check
	// step: adoptExternalChanges false, so a later agent write never runs under the user's token before the
	// next approval; a use or a check brings it up to date (catchUp) after its approval
	const session = new WebDevSession(client, app.id, app.folder, app.name, { hidden: true, adoptExternalChanges: false });
	// step: the first build too reads only files the boot approval saw, and reads again (asking again) when they changed meanwhile
	if (confirm) session.confirmNextBuild(confirm);
	const frame = document.createElement('iframe');
	frame.style.cssText = OFFSCREEN_STYLE;
	frame.setAttribute('aria-hidden', 'true');
	frame.tabIndex = -1;
	// step: marks the agent's frames, so the browser-agent eval runner's blob-iframe query skips them
	frame.dataset.rrAgentPreview = 'true';
	let revokePage: (() => void) | undefined;
	let onMessage: ((e: MessageEvent) => void) | undefined;
	let disposed = false;
	// step: nobody can be at an offscreen app, so it never holds the keyboard
	// step: on Builder's stage the app's card on the start screen gets its picture from this copy too
	const pictures = isStageOn() ? keepPictures(session) : null;
	const { stop: stopKeeping, held: focused, takes: focuses } = keepKeyboard(window, () => frame);

	const dispose = (): void => {
		if (disposed) return;
		disposed = true;
		stopKeeping();
		pictures?.stop();
		if (onMessage) window.removeEventListener('message', onMessage);
		frame.remove();
		revokePage?.();
		session.dispose();
	};

	const boot = async (): Promise<void> => {
		// step: open() reports a failure on the watch feed rather than by throwing
		let opened: WatchStatus = { state: 'idle' };
		const unwatch = session.subscribeWatch((status) => {
			opened = status;
		});
		await session.open();
		unwatch();
		if (opened.state === 'error') throw new Error(`the app could not be opened: ${opened.reason ?? 'no reason reported'}`);

		const page = await createDevPreviewPage(app.id).catch(() => null);
		// step: a boot given up on while the page was made has already cleaned up, so the page is the last thing to drop
		if (disposed) {
			page?.revoke();
			return;
		}
		revokePage = page?.revoke;

		// step: the listener stays until dispose(), because the check reads the console and errors it forwards
		const built = new Promise<void>((resolve, reject) => {
			onMessage = (e: MessageEvent): void => {
				const win = frame.contentWindow;
				if (!win || e.source !== win) return;
				// step: each load's document gets its own dialogs, so they are answered again on every devReady
				if ((e.data as { type?: unknown } | null)?.type === 'shell:devReady') {
					answerDialogs(win, (note) => onDialog?.(note));
					onDevReady?.(win);
				}
				void answerPreviewMessage(session, win, e.data, () => ConnectionManager.getInstance().loadToken())?.then(resolve, reject);
			};
			window.addEventListener('message', onMessage);
		});
		frame.src = page?.url ?? `${window.location.origin}/?appid=${encodeURIComponent(app.id)}&rrdev=1`;
		document.body.appendChild(frame);
		await built;
	};

	return new Promise((resolve, reject) => {
		const timer = setTimeout(() => fail(new Error(`the preview did not start within ${BOOT_TIMEOUT_MS / 1000} s`)), BOOT_TIMEOUT_MS);
		const onAbort = (): void => fail(new Error('the run was stopped'));
		const stopWaiting = (): void => {
			clearTimeout(timer);
			signal?.removeEventListener('abort', onAbort);
		};
		function fail(err: unknown): void {
			stopWaiting();
			dispose();
			reject(err);
		}
		if (signal?.aborted) {
			onAbort();
			return;
		}
		signal?.addEventListener('abort', onAbort, { once: true });
		boot().then(() => {
			stopWaiting();
			if (!disposed) resolve({ session, frame, focused, focuses, dispose });
		}, fail);
	});
}
