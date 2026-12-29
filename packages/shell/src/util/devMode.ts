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

/**
 * Dev-mode hooks for app development (the App Builder inner loop).
 *
 * Gives embedders (the web App Builder's same-origin preview iframe, the
 * VSCode preview, or a developer at the browser console) a supported way to:
 *   - inject a locally built/linked app into the running shell WITHOUT
 *     Module Federation (registerLocalApp),
 *   - evict a cached descriptor so the app remounts fresh (invalidateApp),
 *   - obtain the host's live shared modules (getShareScope) so a dev-linked
 *     app resolves react/shell/shared to the SAME instances a bundled
 *     app would get from the MF share scope.
 *
 * Everything here is inert unless dev hooks are enabled, and they are a
 * BUILD-TIME capability only: a development build (NODE_ENV !== 'production'
 * — `rsbuild dev`, or the dev flavor stitched beside the production assets,
 * which the App Builder previews select with `?rrdev=1` or an injected
 * `__rrDevBoot` in index.html's flavor picker). A production build never
 * enables them from the URL, sessionStorage or an injected boot config (see
 * devGate.ts).
 *
 * Who sends `rrdev:*` messages (the only trusted senders; see
 * isTrustedEmbedderMessage in devGate.ts, which documents each flow):
 *   - the VS Code extension's App Builder webview (apps/vscode AppWebview.tsx
 *     PreviewFrame, origin `vscode-webview://<id>`) — the shell's PARENT;
 *   - the web App Builder (apps/rocket-ui AppBuilderProvider.tsx), a page of
 *     the shell's OWN origin — the PARENT of its preview iframe and the OPENER
 *     of its debug tab (it posts `rrdev:auth`; same-origin only).
 * Messages from anyone else — a cross-origin window.opener, a foreign framing
 * page, a loopback page of another origin (being loopback makes no origin a
 * sender; a loopback-served shell's own origin is one, like any shell's), any
 * other origin, or an unrelated window — are ignored, and registerRemote entries
 * must be loopback dev-server URLs.
 */

import React from 'react';
import { appSlugOf } from 'rocketride';
import * as ReactDom from 'react-dom';
import * as ReactJsxRuntime from 'react/jsx-runtime';
import * as ReactJsxDevRuntime from 'react/jsx-dev-runtime';
import * as rocketride from 'rocketride';
import { ConnectionManager } from '../connection/connection';
import { devBootConfig, isDevHooksEnabled, isEmbeddedDevShell, isTrustedEmbedderMessage, normalizeDevRemoteEntry, trustedParentOrigin } from './devGate';
import { registerLocalApp, unregisterLocalApp, invalidateAppDescriptor, registerDevRemote, failDevRemoteWait, isDevPreviewPage, previewLockedAppId } from './appLoader';
import type { LocalAppMeta } from './appLoader';

// The gate lives in devGate.ts (a leaf module — the ConnectionManager needs
// it too, and this module imports the ConnectionManager); re-exported here so
// dev-mode consumers keep one import site.
export { isDevHooksEnabled };

// =============================================================================
// TYPES
// =============================================================================

/**
 * The dev API installed on window.__rrShellDev when dev hooks are enabled.
 * Consumed by same-origin embedders via iframe.contentWindow.__rrShellDev.
 */
export interface RrShellDevApi {
	/**
	 * API version — bump on additions/breaking changes so embedders can
	 * feature-gate. v2: share scope grew 'react/jsx-runtime',
	 * 'react/jsx-dev-runtime' (automatic-JSX dev links), and 'rocketride'
	 * (the SDK singleton, matching the MF share scope). v3: local-first dev —
	 * rrdev:registerRemote accepts a `manifest` payload (workspace
	 * package.json appManifest) and URL-convention self-registration exists.
	 */
	version: 3;
	/** Registers a local descriptor loader for an app (see appLoader). */
	registerLocalApp: typeof registerLocalApp;
	/** Removes a local descriptor loader (see appLoader). */
	unregisterLocalApp: typeof unregisterLocalApp;
	/** Evicts an app's cached descriptor; active apps reload + remount. */
	invalidateApp: typeof invalidateAppDescriptor;
	/**
	 * Returns the host's live shared modules (react, react-dom, the jsx
	 * runtimes, shell, rocketride).
	 */
	getShareScope: () => Record<string, unknown> | undefined;
}

declare global {
	interface Window {
		/** Dev hooks API — present only when dev hooks are enabled. */
		__rrShellDev?: RrShellDevApi;
	}
}

// =============================================================================
// EMBEDDED SESSION HANDSHAKE
// =============================================================================

// The embedder answers this shell's `shell:devReady` with its definitive
// session state (`rrdev:auth` — a token to adopt, or empty for "no session").
// The FIRST such answer lands while the shell still shows its loading screen:
// bootstrap holds behind waitForEmbeddedSession() so the initial boot comes up
// already authenticated instead of flashing the sign-in gate and rebooting
// when the token arrives. The promise is created synchronously in
// installDevHooks() BEFORE anything is posted to the embedder, so an answer
// can never race the shell's wait.

/** Resolves the boot-window answer; null once the window has closed. */
let bootAnswerResolve: ((token: string | null) => void) | null = null;
/** The pending boot-window answer; null until installDevHooks() runs. */
let bootAnswerPromise: Promise<string | null> | null = null;

/**
 * Settles the boot-window answer exactly once.
 *
 * @param token - The adopted token, or null for "no session".
 * @returns True when this call closed the boot window; false when it was
 *          already closed (the caller must reconcile by other means).
 */
function settleBootAnswer(token: string | null): boolean {
	if (!bootAnswerResolve) return false;
	const resolve = bootAnswerResolve;
	bootAnswerResolve = null;
	resolve(token);
	return true;
}

/**
 * Waits for the embedder's session answer before the first boot.
 *
 * Resolves with the adopted token, or null when the embedder answered "no
 * session" — or when the fallback timeout fires (an embedder that does not
 * speak the App Builder protocol never answers). The timeout CLOSES the boot
 * window: a late answer must then reload into its state (the boot already
 * completed without it) rather than being silently swallowed.
 *
 * Resolves immediately when this shell is not an embedded dev preview.
 *
 * @param timeoutMs - Grace period for protocol-less embedders.
 * @returns The embedder-supplied token, or null.
 */
export function waitForEmbeddedSession(timeoutMs: number): Promise<string | null> {
	// Not an embedded dev preview, or hooks not installed — nothing will answer.
	if (!isEmbeddedDevShell() || !bootAnswerPromise) {
		return Promise.resolve(null);
	}
	return new Promise((resolve) => {
		// Fallback for embedders without the protocol: close the window and
		// proceed unauthenticated after the grace period.
		const timer = window.setTimeout(() => {
			settleBootAnswer(null);
		}, timeoutMs);
		void bootAnswerPromise?.then((token) => {
			window.clearTimeout(timer);
			resolve(token);
		});
	});
}

/**
 * TEST-ONLY: forget the boot-window answer so a test can boot the dev hooks
 * again as a freshly loaded document would. Production code never calls
 * this — a real page gets a fresh module, and with it a fresh boot window,
 * on every load.
 */
export function resetDevModeForTests(): void {
	bootAnswerResolve = null;
	bootAnswerPromise = null;
}

// =============================================================================
// EMBEDDER MESSAGES (rrdev:*)
// =============================================================================

/**
 * Maps a posted workspace manifest (appManifest + top-level version) to
 * the local registration meta. The icon stays a PATH — it is resolved
 * under the app's dev prefix, where the proxy serves the app folder.
 *
 * @param manifest - The posted manifest payload, when any.
 * @returns Registration meta, or undefined when nothing was posted.
 */
function metaFromManifest(manifest?: Record<string, unknown>): LocalAppMeta | undefined {
	if (!manifest || typeof manifest !== 'object') return undefined;
	// The manifest carries the slug; an older one may still carry a prefix
	const appId = appSlugOf(typeof manifest.id === 'string' ? manifest.id : '');
	const contributes = manifest.contributes;
	const configuration = contributes && typeof contributes === 'object' && !Array.isArray(contributes)
		? (contributes as Record<string, unknown>).configuration
		: manifest.configuration;
	// data:/absolute icons pass through verbatim (the VSCode watcher now
	// INLINES the workspace icon as a data URI); only bare relative paths
	// still map under the dev prefix as a legacy fallback.
	const iconPath = typeof manifest.icon === 'string' && manifest.icon && appId
		? (/^(data:|https?:)/i.test(manifest.icon)
			? manifest.icon
			: `/apps/${encodeURIComponent(appId)}/dev/${manifest.icon.replace(/^\.\//, '')}`)
		: undefined;
	return {
		name: typeof manifest.name === 'string' ? manifest.name : undefined,
		description: typeof manifest.description === 'string' ? manifest.description : undefined,
		version: typeof manifest.version === 'string' ? manifest.version : undefined,
		icon: iconPath,
		configuration: configuration as LocalAppMeta['configuration'],
		categories: Array.isArray(manifest.categories) ? (manifest.categories as string[]) : undefined,
		// The app's REAL auth requirement — the dev entry must behave like
		// the deployed app would, auth gate included (absent = the
		// platform default, true).
		authenticated: manifest.authenticated !== false,
	};
}

/** Collaborators of the message handler (injectable so tests need no shell boot). */
export interface EmbedderMessageDeps {
	/** Registers a dev-server-hosted MF remote (appLoader.registerDevRemote). */
	registerRemote: typeof registerDevRemote;
	/** The token holder (ConnectionManager.getInstance()). */
	connection: () => Pick<ConnectionManager, 'loadToken' | 'saveToken' | 'clearToken'>;
	/** Reloads the page into a changed session state. */
	reload: () => void;
}

const defaultEmbedderDeps: EmbedderMessageDeps = {
	registerRemote: registerDevRemote,
	connection: () => ConnectionManager.getInstance(),
	reload: () => window.location.reload(),
};

/**
 * Handles one window `message` event. ONLY the trusted embedder may drive it
 * (isTrustedEmbedderMessage: dev build; the sender is this window's parent or
 * — for the web App Builder's debug tab — its same-origin opener; and its
 * origin is in the closed embedder set) — everything else, including every
 * message that carries a token or a remote entry, is dropped without effect.
 *
 * The protocol (unchanged):
 *   - `rrdev:registerRemote` — the embedder KNOWS its rsbuild dev server's
 *     address and posts it here; this shell wires the remote itself (entry
 *     vetted: absolute loopback http(s) only). The optional `manifest` is the
 *     WORKSPACE package.json's appManifest — in dev the workspace is the truth
 *     for metadata (name, icon path, configuration), not the server registry.
 *   - `rrdev:auth` — the embedder's DEFINITIVE session state: a token to adopt
 *     (the VSCode host's own credential) or empty for "no session" (signed
 *     out, or Inherit Auth off). One message covers grant and revoke — there
 *     is no separate clear message.
 *
 * @param e - The message event.
 * @param deps - Collaborators; defaults to the live shell.
 */
export function handleEmbedderMessage(e: Pick<MessageEvent, 'data' | 'origin' | 'source'>, deps: EmbedderMessageDeps = defaultEmbedderDeps): void {
	const data = e.data as { type?: string; appId?: string; moduleId?: string; name?: string; entry?: string; token?: string; manifest?: Record<string, unknown> } | undefined;
	// Cheap shape filter first so unrelated window messages stay silent.
	if (typeof data?.type !== 'string' || !data.type.startsWith('rrdev:')) return;
	if (!isTrustedEmbedderMessage(e)) {
		console.warn(`[devMode] ignoring ${data.type} from untrusted sender (origin ${JSON.stringify(e.origin)})`);
		return;
	}
	if (data.type === 'rrdev:registerRemote') {
		if (!data.appId || !data.moduleId || !data.entry) {
			console.warn(`[devMode] ignoring rrdev:registerRemote without appId/moduleId/entry: ${JSON.stringify({ appId: data.appId, moduleId: data.moduleId, entry: data.entry })}`);
			return;
		}
		const entry = normalizeDevRemoteEntry(data.entry);
		if (entry === null) {
			console.warn(`[devMode] ignoring rrdev:registerRemote: entry ${JSON.stringify(data.entry)} is not a loopback dev-server URL`);
			return;
		}
		// step: the optional manifest is the WORKSPACE package.json's
		// appManifest — in dev the workspace is the truth for metadata
		// (name, icon path, configuration), not the server registry
		deps.registerRemote(data.appId, data.moduleId, data.name || data.appId, entry, metaFromManifest(data.manifest));
	} else if (data.type === 'rrdev:auth' && typeof data.token === 'string') {
		const cm = deps.connection();
		// loadToken() yields '' when absent, so '' compares as "no session"
		// on both sides of the protocol.
		if (cm.loadToken() === data.token) {
			// Already in the answered state — just release a pending boot
			// wait; on later re-answers (re-inject, toggle no-op) this is
			// a no-op.
			settleBootAnswer(data.token || null);
			return;
		}
		if (data.token) cm.saveToken(data.token); else cm.clearToken();
		if (settleBootAnswer(data.token || null)) {
			// Boot-window answer: bootstrap is still holding behind the
			// loading screen and proceeds straight into the new state —
			// no reload, no sign-in flash.
			console.log(`[devMode] embedder session ${data.token ? 'received' : 'empty'} — continuing boot`);
		} else {
			// Post-boot change (Inherit Auth toggled, explicit sign-in,
			// late credential): reboot into the new state exactly once —
			// after the reload the states match and this is a no-op.
			console.log(`[devMode] embedder session ${data.token ? 'received' : 'cleared'} — rebooting`);
			deps.reload();
		}
	}
}

// =============================================================================
// DEV SHARE SCOPE + WINDOW API INSTALL
// =============================================================================

/**
 * Global key for the dev share scope. Anchored on globalThis with the same
 * idiom as the ConnectionManager singleton (connection.ts): under Module
 * Federation a duplicated copy of this module would otherwise hold its own
 * module-level scope object, and embedders reading through a different copy
 * would see nothing. Reflect accepts symbol keys without unsafe casts.
 */
const DEV_SHARE_SCOPE_KEY = Symbol.for('rocketride.devShareScope');

/**
 * Installs the dev hooks: anchors the dev share scope, exposes
 * window.__rrShellDev, and notifies a parent embedder via postMessage.
 *
 * No-ops (and exposes nothing on window/globalThis) when the dev gate is
 * off. Called once from bootstrap after the probe registers the app
 * manifest. The barrels are imported dynamically so the install stays fully
 * async and the gate check costs nothing in production flows.
 */
export async function installDevHooks(): Promise<void> {
	// Gate: everything below is dev-only surface.
	if (!isDevHooksEnabled()) return;

	// Open the boot-window answer BEFORE the first await: bootstrap may call
	// waitForEmbeddedSession() as soon as React mounts, and the promise must
	// exist by then (see the handshake section above).
	if (!bootAnswerPromise) {
		bootAnswerPromise = new Promise((resolve) => { bootAnswerResolve = resolve; });
	}

	// Resolve the SAME live module the MF share scope hands to real apps:
	// the shell's public barrel (src/index.ts — the module rsbuild shares as
	// 'shell'). A dev-linked app and a bundled app must see identical API
	// objects. There is no 'shared' entry — the shared library is STATIC
	// (each app bundles its own copy), never served from the share scope.
	const shellUi = await import('../index');

	// Anchor the share scope on globalThis (see DEV_SHARE_SCOPE_KEY note).
	// The jsx runtimes ride along so automatic-JSX dev links resolve them to
	// the shell's copies (whose internal 'react' is the shared singleton), and
	// 'rocketride' hands out the SAME SDK singleton the MF share scope serves.
	const scope: Record<string, unknown> = {
		'react': React,
		'react-dom': ReactDom,
		'react/jsx-runtime': ReactJsxRuntime,
		'react/jsx-dev-runtime': ReactJsxDevRuntime,
		'shell': shellUi,
		'rocketride': rocketride,
	};
	Reflect.set(globalThis, DEV_SHARE_SCOPE_KEY, scope);

	// Expose the dev API for same-origin embedders and the browser console.
	window.__rrShellDev = {
		version: 3,
		registerLocalApp,
		unregisterLocalApp,
		invalidateApp: invalidateAppDescriptor,
		getShareScope: () => Reflect.get(globalThis, DEV_SHARE_SCOPE_KEY) as Record<string, unknown> | undefined,
	};

	// Embedded previews: mirror this shell's console + errors to the parent
	// embedder so hosts without same-origin access (the VSCode webview) can
	// render them in the App Builder's Console/Errors panes. Rows are aimed at
	// the trusted embedder's origin (see installConsoleForwarding).
	installConsoleForwarding();

	// Embedded previews: accept dev-remote registrations and session state
	// from the TRUSTED embedder only: handleEmbedderMessage checks the sender's
	// window relation AND its origin (the closed set in devGate.ts) before any
	// message can touch the session token or register a remote.
	window.addEventListener('message', (e: MessageEvent) => handleEmbedderMessage(e));

	// URL-CONVENTION SELF-REGISTRATION (local-first dev): a tab opened with
	// ?appid=X&rrdev=1 on a dev origin needs no message channel — the dev
	// server's proxy serves the app's workspace files at the conventional
	// /apps/X/dev/ prefix, so the shell registers the app from its own URL.
	// External browser tabs and F5 sessions work with no panel attached;
	// the embedded preview gets the same registration as a boot-time
	// fallback (the parent's push remains the live-update channel). The
	// entry is the shell's own origin plus the conventional prefix, and — like
	// every dev remote — it must be a LOOPBACK dev-server URL (registerDevRemote
	// refuses anything else): a shell served from a real origin (cloud with
	// rrdev=1) is not a dev-proxy session, so it neither probes nor registers.
	void (async () => {
		// The lock + dev flag come from the URL with the per-tab
		// sessionStorage fallbacks (previewLockedAppId / isDevPreviewPage) —
		// an OAuth sign-in round trip returns to `/?code=…` with the preview
		// params stripped, and keying registration on the raw URL left that
		// boot waiting forever for a registration nothing would ever send.
		const appId = previewLockedAppId();
		// An authored page (devBootConfig) is registered by the builder that authored it, never from a URL
		// convention: probing would only fail its hold before that registration arrives
		if (!appId || !isDevPreviewPage() || devBootConfig() !== null) return;
		// Failure settles the TOP-LEVEL page's dev-remote hold (no embedder
		// exists to register instead). A FRAMED page's fetch failing is the
		// NORMAL web-builder case (blob injection, no /dev prefix) — there the
		// parent's push is the registration channel, so never fail the wait.
		const failHold = (reason: string): void => {
			if (window.self === window.top) failDevRemoteWait(appId, reason);
		};
		try {
			const prefix = `/apps/${encodeURIComponent(appId)}/dev`;
			// Absolute, vetted entry: the dev-proxy origin is this page's own
			// origin. A non-loopback shell yields null — fail the hold now
			// instead of probing an origin that can never register.
			const entry = normalizeDevRemoteEntry(`${window.location.origin}${prefix}/remoteEntry.js`);
			if (entry === null) {
				failHold(`Dev apps load only from a loopback dev server; this shell is served from ${window.location.origin}`);
				return;
			}
			const res = await fetch(`${prefix}/package.json`, { cache: 'no-store' });
			if (!res.ok) {
				failHold(`No dev app at ${prefix} (HTTP ${res.status}) — is this the app's dev-proxy origin?`);
				return;
			}
			const pkg = (await res.json()) as Record<string, unknown>;
			const manifest = (pkg.appManifest ?? {}) as Record<string, unknown>;
			if (appSlugOf(typeof manifest.id === 'string' ? manifest.id : '') !== appId) {
				failHold(`Dev app at ${prefix} is "${String(manifest.id)}", not "${appId}"`);
				return;
			}
			// The container name is whatever the BUILD emitted: its Module
			// Federation manifest declares it. Nothing is guessed from an account
			// here — the host that ran the build named the namespace, and the
			// built artifact is the one source of truth this page can read.
			const mfRes = await fetch(`${prefix}/mf-manifest.json`, { cache: 'no-store' });
			const mf = mfRes.ok ? ((await mfRes.json()) as { name?: unknown }) : null;
			const moduleId = mf && typeof mf.name === 'string' && mf.name ? mf.name : '';
			if (!moduleId) {
				failHold(`Dev app at ${prefix} has no mf-manifest.json naming its container — is this an rsbuild Module Federation build?`);
				return;
			}
			const name = typeof manifest.name === 'string' && manifest.name ? manifest.name : appId;
			console.log(`[devMode] self-registering "${appId}" from ${prefix} (URL convention)`);
			registerDevRemote(appId, moduleId, name, entry, metaFromManifest({
				...manifest,
				version: typeof pkg.version === 'string' ? pkg.version : undefined,
			}));
		} catch (err) {
			/* not a dev-proxy origin — nothing to register */
			failHold(`Dev manifest fetch failed: ${err instanceof Error ? err.message : String(err)}`);
		}
	})();

	// A FRAMED preview's sign-out must reach its embedder: the panel holds
	// the preview-scoped session and re-answers it on every devReady, so
	// without this notification the next handshake would resurrect the
	// session the user just ended.
	if (window.parent !== window) {
		ConnectionManager.getInstance().on('shell:logout', () => {
			try { window.parent.postMessage({ type: 'rrdev:signedOut' }, '*'); } catch { /* parentless */ }
		});
	}

	// Tell the embedder the hooks are ready so it doesn't have to poll. The
	// embedder is the parent (iframe preview) or the opener (the builder's
	// debug tab) — a top-level un-opened page posts to itself harmlessly.
	try {
		const embedder = (window.opener as Window | null) ?? window.parent;
		embedder?.postMessage({ type: 'shell:devReady' }, '*');
	} catch { /* sandboxed/parentless — console users just call the API */ }

	console.log('[devMode] Dev hooks installed (window.__rrShellDev)');

	// Boot forensics for embedded previews: the href reveals WHY this boot
	// happened (?code= OAuth return, stripped params, plain reload) and the
	// unload hook reveals WHEN something navigates the page away — both
	// mirrored to the embedder's Console pane by the forwarding above.
	if (window.parent !== window) {
		// flavor= identifies WHICH shell build booted (dev = development React
		// with refresh hooks) — the first thing to check when HMR misbehaves.
		console.log(`[devMode] boot flavor=${process.env.NODE_ENV} href=${window.location.href} referrer=${document.referrer || '(none)'}`);
		window.addEventListener('beforeunload', () => {
			console.warn(`[devMode] page unloading from ${window.location.href}`);
		});
	}
}

// =============================================================================
// CONSOLE FORWARDING (EMBEDDED PREVIEWS)
// =============================================================================

/**
 * Wraps console.log/warn/error and taps window error events, forwarding each
 * entry to the parent embedder as `shell:devConsole` / `shell:devError`
 * postMessages. Installed only when dev hooks are on AND the shell is
 * actually embedded (window.parent !== window) — a top-level dev shell
 * forwards nothing.
 */
function installConsoleForwarding(): void {
	if (window.parent === window) return;

	/** Serializes one console argument (objects JSON-ified, cycles tagged). */
	const asText = (value: unknown): string => {
		if (typeof value === 'string') return value;
		// Errors JSON-stringify to {} — their message/stack are non-enumerable.
		// Losing them cost a debugging session; never again.
		if (value instanceof Error) return value.stack || `${value.name}: ${value.message}`;
		try {
			return JSON.stringify(value) ?? String(value);
		} catch {
			return String(value);
		}
	};

	/** Posts one row to the embedder; never throws into app code. */
	const forward = (type: string, payload: Record<string, unknown>): void => {
		// Console rows carry hrefs (OAuth `?code=` returns included) — aim
		// them at the trusted embedder's origin only; with no trusted parent
		// (a foreign framing page, origin unknown) nothing is forwarded.
		const target = trustedParentOrigin();
		if (!target) return;
		try {
			window.parent.postMessage({ type, ...payload }, target);
		} catch { /* embedder gone — drop the row */ }
	};

	// Wrap the three mirrored levels; every other console method stays native
	for (const level of ['log', 'warn', 'error'] as const) {
		const native = console[level].bind(console);
		console[level] = (...args: unknown[]): void => {
			native(...args);
			forward('shell:devConsole', { level, text: args.map(asText).join(' ').slice(0, 2000) });
		};
	}

	// Uncaught errors + unhandled rejections → the Errors pane
	window.addEventListener('error', (e) => {
		forward('shell:devError', { message: e.message, source: e.filename ? `${e.filename.split('/').pop()}:${e.lineno}` : undefined });
	});
	window.addEventListener('unhandledrejection', (e) => {
		forward('shell:devError', { message: `Unhandled rejection: ${asText(e.reason instanceof Error ? e.reason.message : e.reason)}` });
	});
}
