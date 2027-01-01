// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// APP BUILDER OPS — the VS Code implementations of host.preview.*
// =============================================================================
//
// The host half of the App Builder page (declared in
// shared/ops/previewOps.ts): workspace file IO against the app's native
// folder, the OS pickers, the dev-session inner loop, and the staged
// sign-in. The page's SDK half rides the brokered `client.app.*` ops through
// the shared adapter — never through here. AppScreenProvider keeps only the
// panel lifecycle (tabs, HTML, feeds onto topics); every request/response
// verb lives in this table.
// =============================================================================

import * as vscode from 'vscode';
import { devContainerNameOf } from 'rocketride';
import * as path from 'path';
import { ConnectionManager } from '../connection/connection';
import { appIconDataUri, MAX_README_IMAGE_BYTES, scanWorkspaceApps } from 'shared/tools/appdev';
import type { IScannedWorkspaceApp as ScannedApp } from 'shared/tools/appdev';
import { hostWorkspaceFs } from '../providers/toolhost/hostWorkspaceFs';
import { assertRealContained } from '../shared/util/realContainment';
import { readAppListing, saveAppListing, verifyAppSource } from 'rocketride/app-pack';
// Deep file imports (never the barrel — it drags the React view layer into
// the extension-host bundle).
import { runListingPreflight } from 'shared/tools/appdev/preflight';
import { probePackage } from 'shared/tools/appdev/compatProbe';
import { getDevSessionManager } from '../appdev/devSessionManager';
import { deployApp } from '../appdev/publish';
import { getLogger } from '../shared/util/output';
import { signInPreview } from '../auth/previewAuth';
import { PREVIEW_TOKENS, followHost, keepsPreviewLogin, mayBeginPreviewLogin, previewSessionOf, sessionIdentityOf } from '../appdev/previewSessions';
import { ConfigManager } from '../config';
import { registerOpHandlers } from 'shell/core';
import type { IOpBus, OpImplTable } from 'shell/core';
import type { PreviewHostOpMap, AppBuilderLoadPayload } from 'shared/ops/previewOps';

/** Longest wait for each server check before a move: a silent server fails
 *  the move instead of holding the request open. */
const SERVER_CHECK_TIMEOUT_MS = 10_000;

/** What the registration needs from the extension. */
interface IAppBuilderOpsDeps {
	context: vscode.ExtensionContext;
	connectionManager: ConnectionManager;
	/** Subscribes to the host's sign-out edge (BusHost.onSignOut): the
	 *  preview tokens are dropped on it. Returns the unsubscribe. */
	onSignOut: (listener: () => void) => () => void;
}

/** The host connection events after which the preview tokens follow the host's identity. */
const IDENTITY_EVENTS = ['shell:accountUpdate', 'shell:connected', 'shell:disconnected', 'shell:statusChange'] as const;

/**
 * Registers the App Builder's host verbs.
 *
 * @param bus - The root's op bus.
 * @param deps - See {@link IAppBuilderOpsDeps}.
 * @returns Unregister-all function.
 */
export function registerVscodePreviewOps(bus: IOpBus, deps: IAppBuilderOpsDeps): () => void {
	const { context, connectionManager, onSignOut } = deps;

	/** The host's identity now (user and organization): '' when not connected or signed out. */
	const identityNow = (): string => (connectionManager.isConnected() ? sessionIdentityOf(connectionManager.getClient()?.getAccountInfo()) : '');

	// The preview tokens follow the host: another known identity drops every
	// token minted under the last one, and the sign-out edge drops them all
	// Counts the host's sign-outs: a preview login that started before one
	// keeps no token, whatever identity reads afterwards
	let signOutGeneration = 0;
	const unfollow = followHost(PREVIEW_TOKENS, {
		identity: identityNow,
		onIdentityEvent: (listener) => {
			for (const event of IDENTITY_EVENTS) connectionManager.on(event, listener);
			return () => {
				for (const event of IDENTITY_EVENTS) connectionManager.off(event, listener);
			};
		},
		onSignOut: (listener) =>
			onSignOut(() => {
				signOutGeneration += 1;
				listener();
			}),
	});

	/** The app's workspace binding, or throws the standard unbound error. */
	const resolveApp = async (appId: string): Promise<ScannedApp> => {
		const apps = await scanWorkspaceApps(hostWorkspaceFs);
		const app = apps.find((a) => a.id === appId);
		if (!app) throw new Error(`App "${appId}" has no bound folder in this workspace.`);
		return app;
	};

	/**
	 * Traversal-guarded absolute path for an app-folder-relative file: the
	 * lexical rule first, then the RESOLVED one (a symlinked `assets/` must
	 * not carry a read or write outside the app folder) — the same ruling
	 * PACKAGE › Assets gets on the pipeline side.
	 */
	const resolveAppFile = async (folder: string, relPath: string): Promise<string> => {
		const rel = String(relPath ?? '').replace(/^\.\//, '');
		const abs = path.resolve(folder, ...rel.split('/'));
		if (!abs.startsWith(path.resolve(folder) + path.sep)) {
			throw new Error('Path escapes the app folder.');
		}
		await assertRealContained(folder, abs, 'Path escapes the app folder.');
		return abs;
	};

	/**
	 * Replaces the App Builder tab of a renamed app with one on its new id.
	 * The tab's document (the folder's .rrapp trigger) keeps its path, so the
	 * old tab must close first or VS Code would only reveal it. The old dev
	 * server stops right away (not after the closed-panel linger) so the new
	 * one gets the app's port.
	 */
	const reopenRenamed = async (folder: string, oldId: string, newId: string): Promise<void> => {
		await getDevSessionManager()?.stop(oldId, { immediate: true });
		const folderKey = vscode.Uri.file(folder).fsPath;
		const tabs = vscode.window.tabGroups.all
			.flatMap((group) => group.tabs)
			.filter((tab) => tab.input instanceof vscode.TabInputCustom && tab.input.viewType === 'rocketride.appBuilder' && path.dirname(tab.input.uri.fsPath) === folderKey);
		const document = tabs.length > 0 ? (tabs[0].input as vscode.TabInputCustom).uri : undefined;
		const column = tabs.length > 0 ? tabs[0].group.viewColumn : undefined;
		if (tabs.length > 0) await vscode.window.tabGroups.close(tabs);
		if (document) {
			// Same document, same editor column: it now resolves to the new id.
			await vscode.commands.executeCommand('vscode.openWith', document, 'rocketride.appBuilder', column);
		} else {
			await vscode.commands.executeCommand('rocketride.app.open', newId);
		}
	};

	/**
	 * Builds the preview URL: the Development Mode engine's shell with the
	 * app locked + dev hooks on. (The old `rocketride.appdev.shellUrl`
	 * override was deleted 2026-10-26 — the shell dev loop deploys the
	 * rebuilt shell to the connected server instead.)
	 */
	const buildPreviewUrl = (appId: string): string => {
		const base = connectionManager.getHttpUrl?.() || 'http://localhost:5565';
		// _ts busts the browser's cached index.html — the flavor picker lives
		// in the html, and a stale copy silently serves the wrong shell flavor.
		return `${base.replace(/\/$/, '')}/?appid=${encodeURIComponent(appId)}&rrdev=1&_ts=${Date.now()}`;
	};

	const impls: OpImplTable<PreviewHostOpMap> = {
		'host.preview.load': async (p): Promise<AppBuilderLoadPayload> => {
			const apps = await scanWorkspaceApps(hostWorkspaceFs);
			const app = apps.find((a) => a.id === p.app);
			return {
				app: {
					id: p.app,
					// The dev container is named by the host: the org's developer id
					// plus the slug, or local_<slug> before the org has claimed one
					moduleId: devContainerNameOf(p.app, (connectionManager.getClient()?.getAccountInfo() as { organization?: { developerId?: string | null } } | null | undefined)?.organization?.developerId),
					name: app?.name ?? p.app,
					version: app?.version,
					description: app?.description,
					// Workspace-bound with no server record = 'local'; server
					// statuses (draft/pending/...) arrive with the marketplace
					// wiring (M5).
					status: 'local',
				},
				previewUrl: buildPreviewUrl(p.app),
				// VSCode variant: files are native, F5 debug removed 2026-10-16.
				// hasReviewLadder mirrors the server's account backend: only a
				// server declaring 'oss' publishes @public directly;
				// unknown/disconnected keeps the gated default.
				capabilities: {
					hasNativeFiles: true,
					canDebug: false,
					hasReviewLadder: !(connectionManager.getClient()?.getAccountInfo()?.capabilities ?? []).includes('oss'),
				},
			};
		},

		'host.preview.restart': async (p) => {
			// Preview Reload = full inner-loop reset: kill the dev server, pnpm
			// install (package.json may have changed), fresh rsbuild dev. The
			// new server's first successful build triggers the preview reload.
			const app = await resolveApp(p.app);
			await getDevSessionManager()?.restart(app);
		},

		'host.preview.reveal': async (p) => {
			const app = await resolveApp(p.app);
			await vscode.commands.executeCommand('revealInExplorer', vscode.Uri.file(app.folder));
		},

		'host.preview.login': async (p) => {
			// PREVIEW-SCOPED sign-in: its own PKCE round trip through the
			// system browser (loopback redirect, the CLI's native client) —
			// the EXTENSION's session is never read, written, or replaced.
			// A developer testing their app's sign-in can use any account,
			// repeatedly, while this window stays signed in as themselves.
			// The minted session key stays HERE, kept for this app under the
			// identity the host held when the flow started (PREVIEW_TOKENS);
			// the page asks host.preview.session for it once this resolves.
			// The preview shell keeps it frame-local, so preview sign-in/out
			// and window sign-in/out stay fully independent.
			// The token is kept under the host's identity: with none (not
			// connected) it could be kept for no one, so the flow is refused
			// before the browser opens, with words the page can show
			const started = { identity: identityNow(), signOuts: signOutGeneration };
			if (!mayBeginPreviewLogin(started)) throw new Error('Connect RocketRide before signing in to the preview: the preview session is kept for the signed-in account.');
			try {
				const token = await signInPreview(ConfigManager.getInstance().getEffectiveCloudUrl());
				// The host's identity moved, or the host signed out, during the
				// browser flow: kept for no one
				if (keepsPreviewLogin(started, { identity: identityNow(), signOuts: signOutGeneration }, token)) PREVIEW_TOKENS.set(p.app, started.identity, token);
			} catch (err) {
				// Abandoned or rejected — the preview keeps its prompt.
				getLogger().output(`[appdev] preview sign-in did not complete: ${err}`);
			}
		},

		'host.preview.session': (p) =>
			// The window's credential is read now, for the identity held now;
			// the preview's own token only when it was minted for that identity
			previewSessionOf({ identity: identityNow, windowCredential: () => connectionManager.resolveAuthCredential() }, PREVIEW_TOKENS, p.app),

		'host.preview.signOut': async (p) => {
			// The preview user signed out inside the preview: its token goes
			PREVIEW_TOKENS.dropApp(p.app);
		},

		'host.preview.deploy': async (p) => {
			// DEPLOY = zip the app folder from disk and upload it as the next
			// immutable registry version (the server builds the one true bundle).
			await deployApp(p.app, String(p.message ?? ''));
		},

		'host.preview.loadListing': async (p) => {
			// The listing IS the appManifest — read it from disk.
			const apps = await scanWorkspaceApps(hostWorkspaceFs);
			const scanned = apps.find((a) => a.id === p.app);
			return scanned ? readAppListing(scanned.folder) : null;
		},

		'host.preview.saveListing': async (p) => {
			// Persist the listing back into package.json (files are truth; the
			// next deploy packs it as metadata.manifest).
			const app = await resolveApp(p.app);
			saveAppListing(app.folder, p.draft);
		},


		'host.preview.preflight': async (p) => {
			// The SHARED tiered readiness bar (one implementation for every
			// host), fed with this host's IO: native-fs existence + the
			// dependency compat probe (Node fetch) — closes the gap where a
			// Node-only dep would survive to deploy from VSCode.
			const apps = await scanWorkspaceApps(hostWorkspaceFs);
			const scanned = apps.find((a) => a.id === p.app);
			if (!scanned) {
				return runListingPreflight(null, { fileKind: async () => null });
			}
			const listing = readAppListing(scanned.folder);
			const wsRoot = vscode.workspace.getWorkspaceFolder(vscode.Uri.file(scanned.folder))?.uri;
			// Declared runtime deps for the compat rows.
			let dependencies: Record<string, string> = {};
			try {
				const pkgBytes = await vscode.workspace.fs.readFile(vscode.Uri.joinPath(vscode.Uri.file(scanned.folder), 'package.json'));
				dependencies = (JSON.parse(Buffer.from(pkgBytes).toString('utf8')) as { dependencies?: Record<string, string> }).dependencies ?? {};
			} catch { /* unreadable package.json — the manifest row already failed */ }
			return runListingPreflight(listing, {
				fileKind: async (rel) => {
					try {
						const { type } = await vscode.workspace.fs.stat(vscode.Uri.joinPath(vscode.Uri.file(scanned.folder), ...rel.split('/')));
						return type & vscode.FileType.Directory ? 'dir' : 'file';
					} catch {
						return null;
					}
				},
				// The deploy pack's own check of the files it would carry
				packRefusal: async () => (wsRoot ? (verifyAppSource(wsRoot.fsPath, scanned.folder).checks.find((c) => c.id === 'env-files' && !c.ok)?.note ?? null) : null),
				includeExists: async (entry) => {
					try {
						if (!wsRoot) return false;
						await vscode.workspace.fs.stat(vscode.Uri.joinPath(wsRoot, ...entry.split('/')));
						return true;
					} catch {
						return false;
					}
				},
				dependencies,
				// Bounded fetches — without a timeout one hung module-source
				// request stalls the whole readiness bar.
				probeDependency: (name, range) => probePackage({
					name,
					version: range,
					fetchText: async (url) => {
						const response = await fetch(url, { signal: AbortSignal.timeout(30_000) });
						return { ok: response.ok, status: response.status, text: response.ok ? await response.text() : '' };
					},
				}),
			});
		},

		'host.preview.pickAssetFile': async (p) => {
			// Native picker for PACKAGE › Assets: the file may live anywhere —
			// the pane copies its bytes beside the manifest (icon.svg/png,
			// assets/<name>), so containment is the write's concern, not the
			// pick's. Bytes cross the bridge as base64.
			const app = await resolveApp(p.app);
			const picked = await vscode.window.showOpenDialog({
				canSelectMany: false,
				defaultUri: vscode.Uri.file(app.folder),
				openLabel: 'Select',
				filters: p.accept === 'image' ? { Images: ['svg', 'png', 'jpg', 'jpeg', 'gif', 'webp'] } : { Markdown: ['md'] },
			});
			if (!picked || picked.length === 0) return null;
			const bytes = await vscode.workspace.fs.readFile(picked[0]);
			return { name: path.basename(picked[0].fsPath), dataB64: Buffer.from(bytes).toString('base64') };
		},

		'host.preview.pickIncludePath': async (p) => {
			// Native picker for an include path — a workspace FOLDER or FILE.
			// The result is WORKSPACE-relative (include entries pack from the
			// workspace root, unlike app-relative assets). The native dialog
			// cannot offer files and folders TOGETHER on Windows/Linux (macOS
			// only), so a QuickPick asks which kind first.
			const app = await resolveApp(p.app);
			const wsRoot = vscode.workspace.getWorkspaceFolder(vscode.Uri.file(app.folder))?.uri;
			if (!wsRoot) throw new Error('The app folder is not inside an open workspace folder.');
			const choice = await vscode.window.showQuickPick(
				[
					{ label: 'Folder', description: 'include a whole directory' },
					{ label: 'File', description: 'include a single file' },
				],
				{ placeHolder: 'Include a folder or a single file?' }
			);
			if (!choice) return null;
			const wantFolder = choice.label === 'Folder';
			const picked = await vscode.window.showOpenDialog({
				canSelectMany: false,
				canSelectFiles: !wantFolder,
				canSelectFolders: wantFolder,
				defaultUri: wsRoot,
				openLabel: 'Select',
			});
			if (!picked || picked.length === 0) return null;
			const rel = path.relative(wsRoot.fsPath, picked[0].fsPath);
			if (rel.startsWith('..') || path.isAbsolute(rel)) {
				throw new Error('The path must live inside the workspace. Include paths are workspace-relative and packed from the workspace root.');
			}
			// The workspace root itself would pack the entire workspace into
			// every deploy — an include entry names something in it.
			if (!rel) throw new Error('Select a folder inside the workspace, not the workspace root itself.');
			return rel.split(path.sep).join('/');
		},

		'host.preview.readTextFile': async (p) => {
			// One app-folder-relative text file for preview (icon SVG, README
			// markdown). Traversal-guarded and size-capped. Null ONLY when the
			// file does not exist; everything else (the size refusal, a
			// permission error) rejects.
			const app = await resolveApp(p.app);
			const abs = await resolveAppFile(app.folder, p.relPath);
			try {
				// Stat BEFORE reading: the manifest can name an arbitrarily large
				// file, and checking byteLength after the read means the whole
				// thing is already in memory by then.
				const stat = await vscode.workspace.fs.stat(vscode.Uri.file(abs));
				if (stat.size > 512 * 1024) throw new Error('File is over the 512KB preview limit.');
				const bytes = await vscode.workspace.fs.readFile(vscode.Uri.file(abs));
				return Buffer.from(bytes).toString('utf8');
			} catch (err) {
				if (err instanceof vscode.FileSystemError && err.code === 'FileNotFound') return null;
				throw err;
			}
		},

		'host.preview.readImage': async (p) => {
			// One app-folder-relative image as a data: URI — README images are
			// binary, so the text-read path would corrupt them. Reuses the icon
			// inliner with the README size budget.
			const app = await resolveApp(p.app);
			const abs = await resolveAppFile(app.folder, p.relPath);
			return (await appIconDataUri(hostWorkspaceFs, abs, MAX_README_IMAGE_BYTES)) ?? null;
		},

		'host.preview.writeFile': async (p) => {
			// One app-folder-relative file from PACKAGE › Assets (the icon, the
			// README, a dropped image). Same containment as the reads — the
			// resolved check runs BEFORE the folder chain is created, against
			// the nearest existing ancestor, so no folder is ever created
			// through a symlink that leaves the app; `assets/` need not exist.
			const app = await resolveApp(p.app);
			const abs = await resolveAppFile(app.folder, p.relPath);
			const target = vscode.Uri.file(abs);
			await vscode.workspace.fs.createDirectory(vscode.Uri.joinPath(target, '..'));
			const bytes = p.dataB64 !== undefined ? Buffer.from(p.dataB64, 'base64') : Buffer.from(p.text ?? '', 'utf8');
			await vscode.workspace.fs.writeFile(target, bytes);
		},

		'host.preview.openFile': async (p) => {
			// "Open in editor": the file in a text editor beside the App Builder.
			const app = await resolveApp(p.app);
			const abs = await resolveAppFile(app.folder, p.relPath);
			const document = await vscode.workspace.openTextDocument(vscode.Uri.file(abs));
			await vscode.window.showTextDocument(document, vscode.ViewColumn.Beside);
		},
	};

	const unregister = registerOpHandlers<PreviewHostOpMap>(bus, impls);
	return () => {
		unregister();
		unfollow();
	};
}
