// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DEV TOOL OPS — the pinned-tools store over the bus
// =============================================================================
//
// `host.devtools.*` (declared in shared/ops/hostOps.ts): the Install/Remove
// surface the dev-tool details pages drive. The pinned set is HOST state
// (DevToolStore persists it per workspace); every change pushes
// `host.devtools.changed` so all open surfaces (details pages, the sidebar
// strip) agree without asking.
// =============================================================================

import * as vscode from 'vscode';
// The shell's DOM-free entry (see busHost.ts).
import { registerOpHandlers } from 'shell/core';
import type { IOpBus, OpImplTable, ShellOpMap, ShellOpSpec } from 'shell/core';
import type { HostOpMap } from 'shared/ops/hostOps';
import type { DevToolStore } from '../providers/DevToolStore';

/** How long one README fetch may take before it is given up on. */
const README_FETCH_TIMEOUT_MS = 10_000;

/** The cookie the artifact door reads; its value is the bearer credential
 *  itself (shell.py artifacts_session mints exactly that). */
const APP_COOKIE = 'rr_apps_token';

/**
 * The README text op: the details page's README, fetched by the EXTENSION
 * — the webview's origin can neither pass CORS at the engine nor carry the
 * artifact cookie (the icon works because toolRows inlines it the same
 * way). Declared here, beside its implementation; the shared HostOpMap's
 * `host.devtools.readme` is the page-opening emitOp.
 */
interface DevToolReadmeOpMap extends ShellOpMap {
	'host.devtools.readmeText': ShellOpSpec<{ url: string }, { markdown: string | null }>;
	/** The connection's credential and the engine it belongs to, for the one
	 *  request a webview must make itself: the engine's artifact-cookie route
	 *  (see artifactCookie.ts). Only the engine can set that cookie, and only
	 *  in the webview that asks, so the host cannot make the request for it.
	 *  A null credential when there is no live connection. */
	'host.devtools.artifactCredential': ShellOpSpec<Record<string, never>, { credential: string | null; engineHttpUrl: string }>;
}

/** What the registrations need from the host. */
interface IDevToolOpsDeps {
	context: vscode.ExtensionContext;
	/** The engine's HTTP base ('' when unknown) — the only origin the
	 *  README fetch may reach. */
	engineBase: () => string;
	/** The connection's bearer credential (the artifact cookie's value), or
	 *  undefined when none is available — the fetch then goes anonymous. */
	authCredential: () => Promise<string | undefined>;
	/** The pinned-tools store Install/Remove acts on. */
	devTools: DevToolStore;
	/** Closes a tool's open frame panel (the Remove flow retires it). */
	closeToolPanel: (appId: string) => void;
	/** The Dev Tools RESET (re-fetch registry, reload stale panels + the
	 *  sidebar's own page) — owned by the sidebar provider. */
	refreshTools: () => Promise<void>;
	/** Fire-and-forget op to every attached realm (BusHost.broadcastEmitOp). */
	broadcast: (op: string, params: unknown) => void;
}

/**
 * Registers the pinned-tools ops and the change push (disposed via
 * context.subscriptions).
 */
export function registerVscodeDevToolOps(bus: IOpBus, deps: IDevToolOpsDeps): void {
	const { context, devTools, closeToolPanel, refreshTools, broadcast, engineBase, authCredential } = deps;

	/**
	 * Fetches a README behind its engine URL: null for 404 (no README), the
	 * markdown otherwise; any other status or a network failure rejects.
	 * The artifact cookie rides along when a credential exists, as the
	 * browser shell's own fetch carries it.
	 */
	const fetchReadme = async (url: string): Promise<string | null> => {
		const base = engineBase();
		// step: the credential is sent to the engine only — never to a URL
		// a page handed over
		if (!base || !url.startsWith(`${base}/`)) throw new Error('The README URL is not on the connected engine.');
		const credential = await authCredential();
		const abort = new AbortController();
		const timer = setTimeout(() => abort.abort(), README_FETCH_TIMEOUT_MS);
		try {
			const res = await fetch(url, { signal: abort.signal, ...(credential ? { headers: { Cookie: `${APP_COOKIE}=${credential}` } } : {}) });
			if (res.status === 404) return null;
			if (!res.ok) throw new Error(`HTTP ${res.status} from the engine.`);
			return await res.text();
		} finally {
			clearTimeout(timer);
		}
	};
	/**
	 * The connection's credential, named with the engine it belongs to. The
	 * engine is read before and after the credential: the connection can move
	 * to another engine while the credential resolves, and a credential whose
	 * engine is not known for certain is not handed out at all. The webview
	 * sends it only to the engine named here (artifactCookie.ts).
	 */
	const artifactCredential = async (): Promise<{ credential: string | null; engineHttpUrl: string }> => {
		const engineHttpUrl = engineBase();
		const credential = (await authCredential()) ?? null;
		if (!engineHttpUrl || engineBase() !== engineHttpUrl) return { credential: null, engineHttpUrl: '' };
		return { credential, engineHttpUrl };
	};
	registerOpHandlers<DevToolReadmeOpMap>(bus, {
		'host.devtools.readmeText': async (p) => ({ markdown: await fetchReadme(p.url) }),
		'host.devtools.artifactCredential': artifactCredential,
	});

	const impls: OpImplTable<HostOpMap> = {
		'host.devtools.installed': () => ({ ids: devTools.getAll() }),
		// Pin — the store change fans out (tab strip, details pages) through
		// the changed push below.
		'host.devtools.install': (p) => {
			devTools.add(p.appId);
		},
		// Unpin AND retire the tool's open frame panel; a details page stays
		// open (VS Code keeps the extension page open after uninstall too).
		'host.devtools.remove': (p) => {
			devTools.remove(p.appId);
			closeToolPanel(p.appId);
		},
		// Strip-tab selection brings an OPEN window forward; never creates one.
		'host.devtools.reveal': async (p) => {
			await vscode.commands.executeCommand('rocketride.devtool.reveal', p.appId);
		},
		'host.devtools.readme': async (p) => {
			await vscode.commands.executeCommand('rocketride.devtool.readme', p.appId);
		},
		// The RESET reboots the CALLER's own page too — always an emitOp.
		'host.devtools.refresh': async () => {
			await refreshTools();
		},
		// The DevToolProps.documents API: a tool's own editor-area documents.
		'host.devtools.openDoc': async (p) => {
			await vscode.commands.executeCommand('rocketride.devtool.open', p.appId, p.docKey, p.title);
		},
		'host.devtools.closeDoc': async (p) => {
			await vscode.commands.executeCommand('rocketride.devtool.close', p.appId, p.docKey);
		},
	};
	registerOpHandlers<HostOpMap>(bus, impls);

	context.subscriptions.push(devTools.onDidChange(() => broadcast('host.devtools.changed', { ids: devTools.getAll() })));
}
