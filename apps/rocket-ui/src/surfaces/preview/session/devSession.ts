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
// WEB DEV SESSION — the design loop: models -> emit -> link -> inject
// =============================================================================

/**
 * One app document's design loop. Owns:
 *
 *  - The VFS: a lens over the shared staged workspace view, scoped to the
 *    app folder — the tree inventory (ALL files, binary assets included),
 *    the content cache, and the models' overlays, so `vfs.read()` always
 *    serves the CURRENT truth (the buffer while dirty, the cache/store
 *    otherwise).
 *  - The MODELS: every working-tree TEXT file as a Monaco model (per-FOLDER
 *    URI namespace file:///apps/<folder>/..., appModelUri: two folders may
 *    share a manifest id), loaded in one fsReadMany sweep —
 *    the compiler's input. There is NO editor over them anymore (the
 *    workspace Explorer's file tabs are the editing surface); the session
 *    adopts those tabs' saves off the notification bus and re-renders.
 *  - The TS setup: compiler options + bundled React types + the fetched
 *    platform types (shell.d.ts, vendored SDK) + automatic type acquisition
 *    (ata.ts) for everything the source imports. Acquisition waits for approval: a
 *    held session downloads nothing for what its files import until an
 *    approval (acquireTypes).
 *  - The BUILD: per-changed-file TS-worker emit (content-cached) ->
 *    Fast-Refresh instrumentation -> blob-link -> registerLocalApp into
 *    the preview realm. Remount is the baseline; a component-only save
 *    takes the hot path (single re-import + performReactRefresh) so state
 *    survives.
 *  - The FEEDS: console/errors (preview forwarding + build output) and
 *    watch status ('building' / 'ok' / 'held' / 'error'+reason) with replayed
 *    backlogs, mirroring the VSCode host's feed contract.
 *  - DEPENDENCIES: package.json deps resolved through the lock map +
 *    fetch-and-rewrite loader; undeclared imports surface as Monaco
 *    markers with an add-to-dependencies quick fix.
 */

import * as LocalJsxRuntime from 'react/jsx-runtime';
import { devContainerNameOf } from 'rocketride';
import * as LocalJsxDevRuntime from 'react/jsx-dev-runtime';
import * as LocalRocketride from 'rocketride';
import type { editor as MonacoEditorNs } from 'monaco-editor';
import { ConnectionManager } from 'shell';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { scopedFileSystem } from 'shared/modules/vfs/scopedFileSystem';
import { StaleVersionError } from 'shared/modules/vfs/stagedFileSystem';
import { AGENT_ORIGIN, markBuildWrite, onBootCard } from 'shared/modules/agent/toolkits/filesystem';
import { findAgentHost, type BootApproval, type BootConfirm } from 'shared/modules/agent/host';
import { agentBootLetThrough } from 'shared/modules/agent/toolkits/approval';
import { getWorkspace, storePathToVirtual, type Workspace } from '../../workspace/vfs/workspace';
import type { RocketRideClient, ShellNotification } from 'shell';
import type { ConsoleRow, AppErrorRow, WatchStatus } from 'shared/tools/appdev';
import { loadMonaco, setupAppTypescript, emitModel, detectLanguage } from 'shared/components/monaco';
import type { Monaco, TypescriptSetupHandle } from 'shared/components/monaco';
import { isTextFile } from './appFiles';
import { readAppImageDataUri, readAppPackage, readAppText } from './appStore';
import type { PackageJsonLike } from 'shared/tools/appdev';
import { fetchPlatformTypeLibs } from './typesFeed';
import { importInPreview, linkModules, revokeLink, ensureLexer } from './linker';
import type { LinkModule, LinkResult } from './linker';
import { linkResolvedDependencies, LOCK_FILE, lockFilePath, relinkDependencies, resolveDependencies } from './deps';
import type { DependencyResolution, DependencySet } from './deps';
import { approvalFingerprint, linksAsModule } from './savedApproval';
import { savedApprovalCounts, type ApprovalSlot, type SavedApproval } from './savedApproval';
import { createAtaEngine } from './ata';
import type { AtaEngine } from './ata';
import { loadRefreshTools, isComponentOnlyModule } from './hmr';
import type { RefreshTools } from './hmr';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Per-feed backlog cap (matches the VSCode host's FEED_BACKLOG). */
const FEED_BACKLOG = 500;

/** The linked entry module — the MF expose root's source. */
const ENTRY_PATH = 'src/AppDescriptor.ts';

/**
 * The longest a build resolves its dependencies right before a boot card (resolveEarly), in milliseconds:
 * the registry requests are aborted then. The same as the card's own wait for it (approval.ts).
 */
const EARLY_RESOLVE_MS = 10_000;

/** Marker owner for the session's diagnostics. */
const MARKER_OWNER = 'rr-appdev';

/**
 * The Monaco model URI of one file of an app folder: keyed by the FOLDER, never the manifest id, since two
 * folders may share an id and must never share models (or the emits cached by model URI). The `apps/`
 * level keeps the namespace apart from the workspace file tabs' `file:///workspace/` and the type libs'
 * `file:///node_modules/`. appCheck.ts reads the markers under the same prefix.
 *
 * @param folder - The app's folder under apps/.
 * @param path - The file's path inside the folder.
 */
export function appModelUri(folder: string, path: string): string {
	return `file:///apps/${folder}/${path}`;
}

/** Renders a feed timestamp ("09:12:11"). */
function feedTime(): string {
	return new Date().toTimeString().slice(0, 8);
}

/**
 * Page-shared Monaco emit cache — key `<model URI>@<versionId>` value the
 * TS-worker output.
 *
 * The emit (TS -> JS) is a pure function of a model's content, and split
 * panels share one Monaco model per URI, so two sessions of the same app
 * transpile each file ONCE between them instead of each running its own
 * worker pass. Only this stage is shared: instrumentation bakes in the
 * session namespace and linking binds to a preview realm's share scope, so
 * both stay per-session/per-realm downstream.
 *
 * Bounded by the number of distinct files opened this page-session (one
 * entry per URI+version; a new version overwrites via the versioned key,
 * and superseded entries are pruned in emitOne). A URI's entries also go
 * when its model is disposed: a new model at that URI starts again at
 * version 1, and must not get the old content's output. The whole map dies
 * with the page.
 */
const sharedEmitCache = new Map<string, { js: string; map?: string }>();

/** The shared-cache key for one model at one version. */
function emitKey(uri: string, version: number): string {
	return `${uri}@${version}`;
}

function dropEmits(uri: string): void {
	for (const k of sharedEmitCache.keys()) {
		if (k.startsWith(`${uri}@`)) sharedEmitCache.delete(k);
	}
}

// =============================================================================
// SHARED MONACO STATE — reference-counted across sessions
// =============================================================================

// Split panels of one app folder adopt the SAME Monaco models (one per
// file:///apps/<folder>/ URI), and every session shares the page's one TypeScript
// defaults. Teardown is therefore reference-counted: the closing session
// releases its claim, and only the LAST release disposes — otherwise closing
// one panel would yank live models (and the React/platform type libs) out
// from under the session still open.

/** Live claims per model URI. */
const modelRefs = new Map<string, number>();

/**
 * The workspace view whose sessions claim each model URI. Monaco is page-wide and the URI names only the
 * folder, so another team's workspace may have a folder of the same name; its sessions (a hidden preview
 * still closing after a team switch) must never lend their models, which hold that team's files.
 */
const modelViews = new Map<string, Workspace['view']>();

/** The page's one TS setup, shared by every session while any is open. */
let sharedTsSetup: { handle: TypescriptSetupHandle; refs: number } | null = null;

/** Claims the shared TS setup (created on the first claim). */
function acquireTsSetup(monaco: Monaco): TypescriptSetupHandle {
	if (!sharedTsSetup) sharedTsSetup = { handle: setupAppTypescript(monaco), refs: 0 };
	sharedTsSetup.refs += 1;
	return sharedTsSetup.handle;
}

/** Releases one claim; the last one disposes the extra libs. */
function releaseTsSetup(): void {
	if (!sharedTsSetup) return;
	sharedTsSetup.refs -= 1;
	if (sharedTsSetup.refs <= 0) {
		sharedTsSetup.handle.dispose();
		sharedTsSetup = null;
	}
}

// =============================================================================
// OPEN SESSIONS — the open apps' dev sessions, found by app id
// =============================================================================

// Every open session is in this set, so code outside the App Builder document (the agent) can reach an
// app's session. Split panels each hold one; lookups prefer the one with a preview attached.

/** The open sessions, in creation order. */
const sessions = new Set<WebDevSession>();

/**
 * The open session for an app in one workspace, preferring one with a preview attached.
 *
 * @param appId - The app's id; ignored when `folder` is given.
 * @param view - The workspace's view; a session another team's workspace opened is skipped, even for the same app id.
 * @param folder - The app's folder under apps/, when the caller needs that folder's session: two folders may
 *   share a manifest id, and the folder is what a session builds, so it alone decides then.
 * @returns The session, or null when no session for the app (or folder) is open in that workspace.
 */
export function findDevSession(appId: string, view: Workspace['view'], folder?: string): WebDevSession | null {
	let first: WebDevSession | null = null;
	for (const session of sessions) {
		if (session.workspaceView !== view || (folder !== undefined ? session.folder !== folder : session.appId !== appId)) continue;
		if (session.previewAttached) return session;
		first ??= session;
	}
	return first;
}

/** The open session of a builder the agent opened on a folder (WebDevSession.agentOpened), preferring one with a preview attached. */
export function findAgentOpenedSession(view: Workspace['view'], folder: string): WebDevSession | null {
	let first: WebDevSession | null = null;
	for (const session of sessions) {
		if (!session.agentOpened || session.workspaceView !== view || session.folder !== folder) continue;
		if (session.previewAttached) return session;
		first ??= session;
	}
	return first;
}

// =============================================================================
// BUILDERS THE AGENT OPENED — by app folder
// =============================================================================
// The App Builder documents the agent's show_view opened (agentHost.ts), by the app FOLDER they show, while
// the document stays open. The mark and the folder's approved build belong to the folder, not to a session:
// a split or dragged tab, or a re-scan after a manifest change, mounts a new session, which starts held
// (adoptExternalChanges false) and links the folder's last approved build, never newer files. Every build
// of such a session from the files asks the folder's boot approval first (`confirm`, the latest show_view's),
// the first build included. A builder the user opened themselves is not here and keeps the default.
//
// Only the agent's opens name a folder in the document key (builderDocKey), so EVERY session mounted from
// a by-folder key starts held (builderSession), the folder's record here or not: a page reload or a team
// switch and back restores the document from the workspace, but not this memory-only record. What the
// workspace does restore is the approval kept with the document (savedApproval.ts): each approval that let a
// build of the files run keeps, in the document's own state, a fingerprint of exactly what that build read
// (the modules it links, package.json, the lock file), whose approval it was, and the folder (saveApproval).
// The user's own Approve and run (approveByUser) keeps it at the build it lets run, a live turn's boot
// approval (a card answered, or one the settings let through with no card: the chat's Auto, check_app's
// catch-up under Auto) at the build it let read the files; the chat's standing approval (`auto`, below) is not
// kept, so no later agent write is covered after a reload. An approval the user gave (Approve and run, a card
// answered) counts after a reload whatever the settings; one Auto let through counts only while the settings
// still let it through (savedApprovalCounts): after a switch to Ask it is ignored, not dropped, so the build
// asks, and a switch back to Auto finds it again.
// At its first build that needs an approval, a session mounted from the key compares the folder with what
// was kept (restoreSaved): when the fingerprint is the kept one, that build reads the files with nothing
// asked, and the session goes on as the approved one did: the user's approval makes the builder the user's
// again, a turn's approval leaves it held with that build as its approved one. When nothing was kept, or
// the files changed since by anyone, it builds nothing (HELD_MESSAGE) until a live agent turn's approval
// reaches it (check_app's catch-up, or a show_view that holds the folder again) or the user's own Approve
// and run (approveByUser), which builds and makes that builder the user's from then on, the next reload too.
// The user's own edits in a builder made theirs are run live but kept by no approval, so a reload after
// them asks again. Closing the document's last tab drops what was kept with it.
//
// Two things let a build from the files go on without asking, and neither runs code no approval let run:
//  - Nothing new: the folder is exactly as its approved build read it (ApprovedBuild.versions), so the build
//    links that approved build instead (buildOnce). A new session of the folder (a re-scan's) shows it so. A build
//    Auto let run is linked so only while the settings still let Auto through (stillApproved), as its kept approval.
//  - The chat's standing approval (AgentOpenedFolder.auto): a live turn's boot approval of the folder that the
//    settings let through with no card (Auto; never the appUse grant alone, bootLetThrough). It lasts while the
//    document stays open and the settings still let it through when the build asks; it covers exactly the
//    versions that approval saw, and later agent writes only as a live turn's approval answers again for them
//    (extendAutoApproval). Writes carry no chat id (AGENT_ORIGIN is every chat's), so a turn that has ended,
//    or a later turn of the same chat with no show_view of the folder, never extends it.

/** A build a session let through: each module's emitted, uninstrumented source, and the dependencies it linked against. */
interface ApprovedBuild {
	readonly sources: ReadonlyMap<string, LinkModule>;
	/** The dependencies as linked: another session relinks exactly their recorded entry URLs (relinkDependencies), never the live lock map. */
	readonly deps: DependencySet;
	/** The package.json the build was approved with, for the registration meta of a session that relinks it. */
	readonly pkg: PackageJsonLike;
	/**
	 * Each source model's text the build was approved with, by path: what a session that relinks it acquires
	 * types for (acquireTypesOf). The emitted sources cannot stand in, since emit drops type-only imports.
	 */
	readonly typeSources: ReadonlyMap<string, string>;
	/** The session the dependencies were settled for (their share shims carry its scope key). */
	readonly scopeKey: string;
	/**
	 * The folder's versions (folderVersions) the approval saw, moved to the lock file the build wrote right after
	 * it (settleDeps): a later build from a folder still at them would run nothing new, so it links this build.
	 * Null for a build no approval gated (a session that asks none).
	 */
	readonly versions: ReadonlyMap<string, number> | null;
	/**
	 * Whose approval a held builder's build read the files under: a card's answer (`chat`), Auto's (`auto`), or the
	 * one kept with the document (SavedApproval.by). Linked again with nothing asked only while it still counts
	 * (WebDevSession.stillApproved). Null for a build of a session that is not held, or that no approval gated.
	 */
	readonly by: SavedApproval['by'] | null;
}

/** The dependencies a build resolved (resolveDeps), right before its boot card or after its approval, and what they were resolved from. */
interface PendingDeps {
	/** The package.json read. */
	readonly pkg: PackageJsonLike;
	readonly resolution: DependencyResolution;
	/** package.json's and the lock file's versions, taken before either was read. */
	readonly versions: { readonly manifest: number; readonly lock: number };
}

/** One app folder whose builder the agent opened. */
interface AgentOpenedFolder {
	/** How many openings hold it (holdAgentOpenedBuilder). */
	holds: number;
	/**
	 * The folder's boot approval again, from the latest show_view of it; a rejection builds nothing. None for a
	 * builder opened early (AgentHost.showView `early`): it waits (HELD_MESSAGE) for a check's.
	 */
	confirm: BootConfirm | undefined;
	/** The folder's last approved build, whichever of its sessions made it. */
	approved: ApprovedBuild | null;
	/**
	 * The chat's standing approval: the folder's versions (folderVersions) a live turn's boot approval let run
	 * when the settings let it through with no card (bootLetThrough); null until one did. A build from a folder
	 * still at them asks nothing while the settings still let it through (confirmFiles). The last release drops it.
	 */
	auto: ReadonlyMap<string, number> | null;
}

/**
 * Whether the approval settings let a boot approval of the agent's code through with no card now, by the
 * approvals' own rule for it (agentBootLetThrough): Auto does; the appUse grant never covers code the agent
 * wrote, so Ask with that grant on still asks. The settings are the page's, one for every chat. With no agent
 * host, or one with no approval settings, nothing is let through.
 */
function bootLetThrough(): boolean {
	const prefs = findAgentHost()?.approvals?.run.read();
	return prefs !== undefined && agentBootLetThrough(prefs);
}

/** The agent-opened folders, per workspace view, so another team's same-named folder is never one. */
const agentOpenedFolders = new WeakMap<Workspace['view'], Map<string, AgentOpenedFolder>>();

/** The folder's record while the agent's builder of it is open, else undefined. */
function agentOpenedFolder(view: Workspace['view'], folder: string): AgentOpenedFolder | undefined {
	return agentOpenedFolders.get(view)?.get(folder);
}

/**
 * Holds an app folder's builder as one the agent opened, until the returned release is called (its document
 * closed). The last release drops the folder's approved build too.
 *
 * @param view - The workspace view the builder opens in.
 * @param folder - The app's folder under apps/, as the builder document names it.
 * @param confirm - The folder's boot approval again, which every build of the builder from the files asks first;
 *   undefined holds the builder with nothing to ask until a check's approval, a later show_view or the user's own.
 * @returns Releases this hold; safe to call more than once.
 */
export function holdAgentOpenedBuilder(view: Workspace['view'], folder: string, confirm: BootConfirm | undefined): () => void {
	const folders = agentOpenedFolders.get(view) ?? new Map<string, AgentOpenedFolder>();
	agentOpenedFolders.set(view, folders);
	const record = folders.get(folder);
	if (record) {
		record.holds += 1;
		record.confirm = confirm;
	} else folders.set(folder, { holds: 1, confirm, approved: null, auto: null });
	let held = true;
	return () => {
		if (!held) return;
		held = false;
		const now = folders.get(folder);
		if (!now) return;
		now.holds -= 1;
		if (now.holds <= 0) folders.delete(folder);
	};
}

/**
 * Hands the folder's builder a newer boot approval (a later show_view of a builder the agent opened earlier),
 * so its builds from the files ask in the chat that is running now. Does nothing for a folder the agent's
 * builder does not hold.
 */
export function renewAgentOpenedBuilder(view: Workspace['view'], folder: string, confirm: BootConfirm): void {
	const record = agentOpenedFolder(view, folder);
	if (record) record.confirm = confirm;
}

/** Whether the agent opened the folder's builder document and it is still open (holdAgentOpenedBuilder). */
export function isAgentOpenedBuilder(view: Workspace['view'], folder: string): boolean {
	return agentOpenedFolder(view, folder) !== undefined;
}

/**
 * What a held builder shows when it has no approval to ask for a build from the files, and what a builder
 * the user opened shows once it holds a change the agent wrote (holdsAgentChanges); the preview area offers
 * the Approve and run action beside it. The watch state is then `held` (waiting for the user), not `error`.
 */
export const HELD_MESSAGE = "Rocket's changes are waiting for your approval.";

// =============================================================================
// SESSION
// =============================================================================

/**
 * The web App Builder dev session (see the module doc).
 */
/**
 * The registration meta handed to the preview shell: the WORKSPACE
 * manifest's display + contribution facts, so the shell's chrome and
 * Settings overlay track the files under development (structurally matches
 * the shell's LocalAppMeta; this call crosses the window boundary).
 */
interface DevRegistrationMeta {
	name?: string;
	moduleId?: string;
	description?: string;
	version?: string;
	/** Icon as a data: URI — workspace files have no serving route. */
	icon?: string;
	configuration?: Record<string, unknown>;
	categories?: string[];
}

/** Icon size cap (chars) — mirrors the server dev overlay's discipline. */
const ICON_MAX_CHARS = 128 * 1024;

/** What settled() saw when it resolved. */
export interface SettleState {
	/** The watch status then: `error` means the latest build failed; `held`, that it waits for the user's Approve and run. */
	readonly watch: WatchStatus;
	/** Whether the shell had loaded the latest link's descriptor (React commits next). */
	readonly loaded: boolean;
}

export class WebDevSession {
	/** Workspace-manifest registration meta; refreshed with each deps settle. */
	private registrationMeta: DevRegistrationMeta | null = null;
	/** The newest refresh's generation: an older refresh that finishes later never assigns. */
	private metaGeneration = 0;

	/**
	 * Rebuilds the registration meta from a freshly read package.json — in
	 * dev, the workspace manifest is the truth for name, icon, description,
	 * version, and the settings schema. Icon resolves to a data: URI.
	 *
	 * Two refreshes can overlap (an icon change reading manifest A while a
	 * package.json change registers manifest B); only the newest one assigns,
	 * so an earlier read finishing last cannot restore stale meta.
	 *
	 * @param pkg - The parsed package.json (possibly {} on read failure).
	 */
	private async refreshRegistrationMeta(pkg: Record<string, unknown>): Promise<void> {
		const generation = ++this.metaGeneration;
		const m = (pkg.appManifest ?? {}) as Record<string, unknown>;
		// step: contributes.configuration preferred, bare configuration
		// tolerated — the same extraction shape the server deploy uses
		const contributes = m.contributes;
		const configuration = (contributes && typeof contributes === 'object' && !Array.isArray(contributes) ? (contributes as Record<string, unknown>).configuration : m.configuration) as Record<string, unknown> | undefined;
		const meta: DevRegistrationMeta = {
			name: typeof m.name === 'string' && m.name ? m.name : this.appName,
			moduleId: this.moduleId,
			description: typeof m.description === 'string' ? m.description : undefined,
			version: typeof pkg.version === 'string' ? pkg.version : undefined,
			configuration,
			categories: Array.isArray(m.categories) ? (m.categories as string[]) : undefined,
		};
		// step: icon -> data URI; unreadable/oversize icons fall back silently
		if (typeof m.icon === 'string' && m.icon) {
			try {
				const rel = m.icon.replace(/^\.\//, '');
				if (rel.toLowerCase().endsWith('.svg')) {
					const svg = await readAppText(this.folder, rel, this.workspace.view);
					const uri = svg !== null ? `data:image/svg+xml;utf8,${encodeURIComponent(svg)}` : null;
					if (uri !== null && uri.length <= ICON_MAX_CHARS) meta.icon = uri;
				} else {
					const uri = await readAppImageDataUri(this.folder, rel, this.workspace.scope);
					if (uri && uri.length <= ICON_MAX_CHARS) meta.icon = uri;
				}
			} catch {
				/* icon unreadable — chrome falls back to the monogram */
			}
		}
		// step: a newer refresh started while the icon read was pending — its
		// meta is the truth, this one is stale
		if (generation !== this.metaGeneration) return;
		this.registrationMeta = meta;
	}

	/** The app this session serves (findDevSession looks sessions up by it). */
	public readonly appId: string;
	/** The app's folder under apps/ (two folders may share a manifest id, so the agent matches on this too). */
	public readonly folder: string;
	/** The app's display name the session was opened with (the builder keys the user's Approve and run approval on it with the folder). */
	public readonly appName: string;
	private readonly moduleId: string;
	/** The workspace the session opened in; reads and lock writes that end after a team switch stay in it. */
	private readonly workspace: Workspace;
	/**
	 * The scope-registry key for links and shims: per SESSION, not per app —
	 * split panels run two sessions of one app in SEPARATE preview realms,
	 * and each session's generated shims/CSS must read back ITS realm's
	 * share scope and document, never the other panel's.
	 */
	private readonly scopeKey: string;

	private monaco: Monaco | null = null;
	private tsHandle: TypescriptSetupHandle | null = null;
	/** Automatic type acquisition — downloads .d.ts for whatever the source imports. */
	private ata: AtaEngine | null = null;
	private disposed = false;

	/** This session's identity on the notification bus (echo suppression). */
	private readonly sessionId = crypto.randomUUID();
	/** Unsubscribes the shell:notify listener; null until open(). */
	private unsubscribeNotify: (() => void) | null = null;

	// ── Models ───────────────────────────────────────────────────────────
	private readonly models = new Map<string, MonacoEditorNs.ITextModel>();
	/** THIS session's content listener on each of its models — an adopted model outlives the session. */
	private readonly modelListeners = new Map<string, { dispose: () => void }>();

	// ── Build state ──────────────────────────────────────────────────────
	private lastLink: LinkResult | null = null;
	private deps: DependencySet | null = null;
	private building = false;
	private buildQueued = false;
	private mounted = false;

	// ── Settling (settled()) ─────────────────────────────────────────────
	/** File changes being adopted: added in onFsChange, removed when the adoption ends. Covers the gap between a write and `building`. */
	private readonly adoptions = new Set<Promise<void>>();
	/** Whether the preview re-renders on its own when a file changes (the constructor's `adoptExternalChanges`; approveByUser turns it on). */
	private adoptsOnItsOwn: boolean;
	/** A session that does not re-render on its own adopted a change the preview does not show yet; the next build clears it. */
	private unbuilt = false;
	/**
	 * On a session that does not re-render on its own: what its last build from the models read (each
	 * module's emitted, uninstrumented source, and the dependencies it linked against). Those builds run
	 * only as an approved boot or catch-up, so this is the last approved code; a reload of the preview
	 * links it again (attachPreview), never newer files. An agent-opened builder keeps it on its folder's
	 * record instead (approved), so every session of the folder links the same one.
	 */
	private approvedBuild: ApprovedBuild | null = null;
	/** Whether this is a session of a builder the agent opened (the constructor's `agentOpened`) not yet made the user's (approveByUser). */
	private held: boolean;
	/**
	 * Set on a session that re-renders on its own (the user's) when a change the agent wrote arrives
	 * (origin AGENT_ORIGIN): from then on it adopts no change on its own and builds nothing from the files
	 * (HELD_MESSAGE) until the user's own Approve and run (approveByUser). The user's own changes before it
	 * re-render live as always.
	 */
	private heldForUser = false;
	/** Set when a held build from the files stopped with no approval and the preview shows no build; cleared by the next build. */
	private awaiting = false;
	/** The boot approval a catch-up was given, which the build it starts asks again right before it reads the files (confirmFiles). */
	private nextConfirm: BootConfirm | null = null;
	/** The package.json `deps` was settled from. */
	private depsPkg: PackageJsonLike = {};
	/** Dependencies settled in this session for another session's approved build (approvedDeps). */
	private relinkDeps: { readonly build: ApprovedBuild; readonly deps: DependencySet } | null = null;
	/** The approval kept with the builder's document (savedApproval.ts); null for a session with no such document. */
	private readonly saved: ApprovalSlot | null;
	/** Whether a build compared the folder with the approval kept with the document yet (restoreSaved): the first one that needs an approval does, once. */
	private savedChecked = false;
	/** Set by the user's own approval (approveByUser): the build it lets run keeps what it read with the document (saveApproval). A hold clears it. */
	private userApprovalToSave = false;
	/** The newest saveApproval's generation: an older one that finishes later never writes. */
	private saveGeneration = 0;
	/** How many builds read the models; a re-attach after the first relinks approvedBuild instead. */
	private modelBuilds = 0;
	/** Set by a re-attach on a session that does not re-render on its own: the next build links approvedBuild. A catch-up clears it. */
	private relinkApproved = false;
	/** Links injected into the preview. */
	private linked = 0;
	/** The newest link whose loader the shell has called and whose import has finished. */
	private loadedLink = 0;
	/** The preview document the latest link went into. A reload replaces it with one that shows nothing until the shell re-attaches. */
	private linkedDocument: Document | null = null;
	/** The preview document the newest link the shell loaded went into (showsBuild). */
	private loadedDocument: Document | null = null;
	/** Code changes shown in the preview: every link and every hot swap. */
	private revisions = 0;
	private readonly settleWaiters = new Set<() => void>();
	/** Set while open() loads the editor and the tree: a build asked meanwhile cannot read them, so open() runs it once they are in. */
	private loading = false;

	// ── Preview target ───────────────────────────────────────────────────
	private previewWindow: Window | null = null;
	/** The idle preview was unloaded (unloadPreview): changes are read in and wait for the next attach. */
	private unloaded = false;
	/** Checks that have the preview now (borrowPreview). */
	private borrowers = 0;
	private refresh: RefreshTools | null = null;
	/** Listeners told when what the preview shows may have changed (subscribePreview). */
	private readonly previewListeners = new Set<() => void>();

	// ── Feeds ────────────────────────────────────────────────────────────
	private readonly consoleBuffer: ConsoleRow[] = [];
	private readonly consoleListeners = new Set<(row: ConsoleRow) => void>();
	private readonly errorBuffer: AppErrorRow[] = [];
	private readonly errorListeners = new Set<(row: AppErrorRow) => void>();
	private watchStatus: WatchStatus = { state: 'idle' };
	private readonly watchListeners = new Set<(status: WatchStatus) => void>();
	private readonly unbuiltListeners = new Set<() => void>();

	/**
	 * The working tree as a caching VFS: the FULL inventory (binary assets
	 * included), content cache, and the models' dirty overlays. Preview
	 * surfaces and the build loop read through this seam.
	 */
	public readonly vfs: IWorkspaceFileSystem;

	/**
	 * @param client - The connected RocketRide client.
	 * @param appId - The app id.
	 * @param folder - The .appdev folder name.
	 * @param appName - Display name (registerLocalApp meta).
	 * @param opts - `hidden`: an agent's preview, which never joins the open sessions, so findDevSession
	 *   only ever returns the user's own. `adoptExternalChanges` (default true): whether a file change
	 *   written elsewhere (an editor tab, the agent, the Store pane) re-renders the preview on its own. The
	 *   change is always read into the models; false only holds back the hot swap and the rebuild, so the
	 *   preview keeps running the code it was approved with until catchUp() is called, a reload of the
	 *   preview included (attachPreview links the last approved build again). The agent's hidden preview
	 *   passes false; the user's own preview keeps the default, but holds a change the agent wrote until
	 *   the user's Approve and run (holdsAgentChanges). `agentOpened`: a session of a builder the
	 *   agent opened (a document opened by folder, builderSession). It adopts no change on its own whatever
	 *   `adoptExternalChanges` says, links its folder's last approved build when there is one, and asks the
	 *   folder's boot approval right before any build reads the files, the first one included.
	 *   `holdAgentChanges`: a session of a builder the user owns that replaces one holding the agent's changes
	 *   (holdsAgentChanges, a re-scan's new session): it starts holding them the same way, builds nothing from
	 *   the files and says HELD_MESSAGE until the user's Approve and run (approveByUser).
	 *   `saved`: the approval kept with the builder's document (a document opened by folder): each approval
	 *   that lets a build of the files run keeps what it read there (saveApproval), and a held session's first
	 *   build that needs an approval runs the files with nothing asked while they are exactly that (restoreSaved).
	 */
	constructor(client: RocketRideClient, appId: string, folder: string, appName: string, opts: { hidden?: boolean; adoptExternalChanges?: boolean; agentOpened?: boolean; holdAgentChanges?: boolean; saved?: ApprovalSlot } = {}) {
		this.appId = appId;
		this.folder = folder;
		this.appName = appName;
		this.saved = opts.saved ?? null;
		this.held = opts.agentOpened === true;
		this.adoptsOnItsOwn = !this.held && (opts.adoptExternalChanges ?? true);
		// step: the hold of the session this one replaces carries over: the files it reads hold the agent's changes
		if (!this.held && opts.holdAgentChanges === true) {
			this.heldForUser = true;
			this.adoptsOnItsOwn = false;
		}
		// The dev container is named by this host: the org's developer id plus
		// the slug, or local_<slug> before the org has claimed one
		this.moduleId = devContainerNameOf(appId, client.getAccountInfo()?.organization?.developerId);
		this.scopeKey = `${appId}#${this.sessionId}`;
		// step: a prefix lens over the ONE shared staged workspace view —
		// editor overlays, staged state, and agent writes all converge there
		this.workspace = getWorkspace();
		this.vfs = scopedFileSystem(this.workspace.view, `apps/${folder}`);
		// step: join the open sessions (findDevSession); dispose() leaves
		if (!opts.hidden) sessions.add(this);
	}

	// =========================================================================
	// LIFECYCLE
	// =========================================================================

	/**
	 * Opens the session: loads Monaco + the working tree into models and
	 * registers the type feeds. Injection waits for attachPreview(). A preview
	 * attached while this runs (its shell can be up before the editor is) asks
	 * for a build that cannot read the tree yet: that build runs once it is in.
	 *
	 * Every failure is SURFACED (watch 'error', errors feed) — a swallowed
	 * rejection here reads as an eternal "Loading..." and cost a debugging
	 * session; never again.
	 */
	async open(): Promise<void> {
		this.loading = true;
		let loaded = false;
		try {
			loaded = await this.loadTree();
		} finally {
			this.loading = false;
			// step: the build a preview attached meanwhile asked for was skipped (buildOnce), so it runs now; after a
			// failed load the watch keeps the load's error
			if (loaded && !this.disposed && this.previewWindow) void this.queueBuild();
		}
	}

	/**
	 * Loads Monaco, the type feeds and the working tree into models (open()).
	 *
	 * @returns True once the tree is in the models; false when the session was disposed first or the load
	 *   failed (the watch and the errors feed say why).
	 */
	private async loadTree(): Promise<boolean> {
		// step: what the bus says while the tree loads; null once the models exist and changes go straight through
		let held: Array<{ uri: string; origin: string }> | null = [];
		try {
			console.log('[appdev] session open: loading editor...');
			const monaco = await loadMonaco();
			if (this.disposed) return false;
			this.monaco = monaco;
			this.tsHandle = acquireTsSetup(monaco);
			this.ata = createAtaEngine(this.tsHandle, (message) => this.pushConsole('warn', message));
			await ensureLexer();

			// step: platform types (server-versioned) — fetched, IndexedDB-cached
			void fetchPlatformTypeLibs()
				.then((libs) => {
					if (this.disposed || !this.tsHandle) return;
					for (const lib of libs) this.tsHandle.addExtraLib(lib.content, lib.path);
					console.log(`[appdev] platform types registered (${libs.length} libs)`);
				})
				.catch((err) => {
					this.pushConsole('warn', `[types] platform types unavailable: ${err instanceof Error ? err.message : String(err)}`);
				});

			// step: join the notification bus BEFORE the tree is read, holding each
			// change until the models exist: a write landing mid-read is then either
			// in the read or adopted after it, never lost
			this.unsubscribeNotify = ConnectionManager.getInstance().on('shell:notify', (n: ShellNotification) => {
				if (n.kind !== 'onFsChange') return;
				if (held) held.push({ uri: n.uri, origin: n.origin });
				else this.onFsChange(n.uri, n.origin);
			});

			// step: inventory the whole tree (ALL files — binaries included),
			// then bulk-load just the TEXT files into models
			console.log('[appdev] session open: listing working tree...');
			await this.vfs.refresh();
			const paths = this.vfs
				.listEntries()
				.filter((e) => e.type === 'file' && isTextFile(e.path))
				.map((e) => e.path);
			console.log(`[appdev] session open: loading ${paths.length} files...`);
			// step: ONE view batch — staged content resolves from the layers,
			// the committed remainder rides the backend's native batch read
			const files = await this.vfs.readMany(paths);
			if (this.disposed) return false;
			for (const [path, text] of Object.entries(files)) {
				this.vfs.prime(path, String(text));
				this.wireModel(path, String(text));
			}
			console.log(`[appdev] session open: ${this.models.size} models ready`);
			// step: the inventory landed outside the view's own write paths —
			// tick its bus so tree consumers (Explorer) re-render
			this.vfs.notify();
			this.setWatch({ state: 'idle' });

			// step: adopt what landed during the load. Adopting re-reads the file and
			// leaves a model that already matches alone, so a change the read saw costs a read
			const early = held;
			held = null;
			for (const n of early) this.onFsChange(n.uri, n.origin);
			return true;
		} catch (err) {
			// a failed open keeps no subscription
			this.unsubscribeNotify?.();
			this.unsubscribeNotify = null;
			const stack = err instanceof Error ? (err.stack ?? err.message) : String(err);
			console.log('[appdev] session open FAILED:', stack);
			const message = err instanceof Error ? err.message : String(err);
			this.pushError(`[open] ${message}`);
			this.setWatch({ state: 'error', reason: message });
			return false;
		}
	}

	/**
	 * Adopts a preview realm (the iframe, or the debug tab) as the injection
	 * target: attaches the refresh runtime and runs the first build. Each
	 * reload of the preview attaches again. On a session that does not
	 * re-render on its own, a build has already read the models after the
	 * first attach, so a later attach links that last approved build
	 * (approvedBuild) again: app code that reloads its page never runs files
	 * changed since the approval.
	 *
	 * @param win - The same-origin preview window.
	 */
	async attachPreview(win: Window): Promise<void> {
		this.previewWindow = win;
		this.unloaded = false;
		this.mounted = false;
		// step: a new realm shows no build of the app until a link loads into it (showsBuild)
		this.notifyPreview();
		// step: dev-API version gate — the share scope must carry the jsx
		// runtimes (v2); an older shell can only run the remount loop
		const api = (win as unknown as { __rrShellDev?: { version: number } }).__rrShellDev;
		if (!api) {
			this.setWatch({ state: 'error', reason: 'The preview shell exposes no dev hooks — is it a dev-flavor shell with rrdev=1?' });
			return;
		}
		// step: attach Fast Refresh (lazy toolchain; degrade to remounts on failure)
		try {
			this.refresh = await loadRefreshTools();
			this.refresh.attach(win);
		} catch (err) {
			this.refresh = null;
			this.pushConsole('warn', `[hmr] Fast Refresh unavailable — falling back to remounts: ${err instanceof Error ? err.message : String(err)}`);
		}
		// step: a reload of a session that does not re-render on its own links the last approved build again;
		// so does a new session of an agent-opened builder whose folder has one (a split, a dragged tab, a re-scan).
		// A user's builder holding the agent's changes builds nothing (buildOnce) and shows HELD_MESSAGE instead.
		// A reload while the first build still runs (waiting on its approval) asks for that build's approved
		// snapshot too, never a second, unconfirmed read of the files once the first cleared its approval
		if (this.agentOpened ? this.approved !== null : !this.adoptsOnItsOwn && !this.heldForUser && (this.modelBuilds > 0 || this.building)) this.relinkApproved = true;
		await this.queueBuild();
	}

	/**
	 * The last approved build this session links on a reload: a held builder's folder's when the folder's
	 * record has one, else its own (a held session with no record, restored after a page reload, keeps the
	 * build a live turn's catch-up approved in it).
	 */
	private get approved(): ApprovedBuild | null {
		return this.held ? (agentOpenedFolder(this.workspace.view, this.folder)?.approved ?? this.approvedBuild) : this.approvedBuild;
	}

	/**
	 * Whether an approved build may be linked again with nothing asked: the approval it ran under still counts
	 * (savedApprovalCounts), so one Auto let run does only while the settings still let Auto through. A build with
	 * no giver (a session that is not held) always may.
	 */
	private stillApproved(build: ApprovedBuild): boolean {
		return build.by === null || savedApprovalCounts(build.by, bootLetThrough());
	}

	/** Records an approved build where `approved` reads it: the session's own, and a held builder's folder record when there is one. */
	private setApproved(build: ApprovedBuild): void {
		this.approvedBuild = build;
		if (!this.held) return;
		const record = agentOpenedFolder(this.workspace.view, this.folder);
		if (record) record.approved = build;
	}

	/**
	 * The dependencies an approved build links against in this session: its own when this session linked
	 * them, else linked here once from exactly the entry URLs the build recorded (relinkDependencies: their
	 * share shims carry this session's scope key, and the live lock map is never read), which also refreshes
	 * the registration meta from the package.json the build was approved with.
	 */
	private async approvedDeps(build: ApprovedBuild, scope: Record<string, unknown>): Promise<DependencySet> {
		if (build.scopeKey === this.scopeKey) return build.deps;
		if (this.relinkDeps?.build === build) return this.relinkDeps.deps;
		const deps = await relinkDependencies(build.deps.entries, this.scopeKey, scope);
		for (const problem of deps.problems) this.pushError(`[deps] ${problem}`);
		await this.refreshRegistrationMeta(build.pkg as Record<string, unknown>);
		this.relinkDeps = { build, deps };
		return deps;
	}

	/**
	 * Whether this is a session of a builder the agent opened (a document opened by folder, builderSession):
	 * it adopts no change on its own and builds from the files only through an approval. False once the user
	 * made it theirs (approveByUser).
	 */
	get agentOpened(): boolean {
		return this.held;
	}

	/**
	 * Whether a held build from the files stopped for want of an approval while the preview shows no build
	 * of the app (HELD_MESSAGE): the preview area shows the message and the Approve and run action then.
	 */
	get awaitingApproval(): boolean {
		return this.awaiting;
	}

	/**
	 * The user's own approval of this held builder (their Approve and run action): from now on it is the
	 * user's, adopts every change on its own and builds from the files with nothing asked, as a builder the
	 * user opened does. On a builder the user opened that holds the agent's changes (holdsAgentChanges) it
	 * lets them in the same way. The caller reloads the preview, whose attach builds the files, and that build
	 * keeps what it read with the builder's document as the user's approval (saveApproval). Does nothing on a
	 * session that holds nothing.
	 */
	approveByUser(): void {
		if (!this.held && !this.heldForUser) return;
		this.makeUsers();
		this.userApprovalToSave = true;
	}

	/**
	 * Makes the session the user's, as their approval does (approveByUser): it adopts every change on its own
	 * and builds from the files with nothing asked, holding only a change the agent writes from now on.
	 */
	private makeUsers(): void {
		this.held = false;
		this.heldForUser = false;
		this.adoptsOnItsOwn = true;
		this.nextConfirm = null;
		this.relinkApproved = false;
		this.awaiting = false;
		this.unbuilt = false;
		this.setWatch({ state: 'idle' });
		// step: the files are the user's to run now, so their imports' types are fetched too, from here on live
		this.acquireTypesOf(this.openSourceTexts());
	}

	/** Whether the files hold changes the preview does not run yet. */
	get hasUnbuiltChanges(): boolean {
		return this.unbuilt;
	}

	/** The build's status, as the watch feed last said it. */
	get watch(): WatchStatus {
		return this.watchStatus;
	}

	/** Whether the session adopts file changes on its own (false: held, it builds only through an approved catch-up). */
	get adoptsExternalChanges(): boolean {
		return this.adoptsOnItsOwn;
	}

	/** Whether a builder the user opened holds a change the agent wrote until the user's Approve and run (approveByUser). */
	get holdsAgentChanges(): boolean {
		return this.heldForUser;
	}

	/**
	 * Holds the agent's change on a session that re-renders on its own (the user's): nothing more is
	 * adopted live, and the preview area says HELD_MESSAGE with the Approve and run action.
	 */
	private holdForUser(): void {
		this.heldForUser = true;
		this.adoptsOnItsOwn = false;
		// step: the user's approval no longer covers the files, so no build keeps it with the document now
		this.userApprovalToSave = false;
		// step: type acquisition queued before the hold may hold the agent's text (a write read in by open(), or one
		// adopted live), so it is dropped; the approval queues every open model again (acquireTypesOf)
		this.ata?.cancel();
		this.showHeldForUser();
	}

	/** Says HELD_MESSAGE over the preview of a user's builder that holds the agent's changes; nothing is built. */
	private showHeldForUser(): void {
		this.unbuilt = true;
		this.awaiting = true;
		this.setWatch({ state: 'held', reason: HELD_MESSAGE });
	}

	/**
	 * Whether the document the preview shows now has loaded a build of the app: the shell called the loader of
	 * a link that went into it, and its import ended. Until then the preview shell has nothing of the app to
	 * show, so the builder covers it with what the build is doing (subscribePreview says when this changes).
	 */
	get showsBuild(): boolean {
		if (this.loadedDocument === null) return false;
		try {
			return this.previewWindow?.document === this.loadedDocument;
		} catch {
			// a page that went to another origin keeps its document to itself
			return false;
		}
	}

	/**
	 * The preview's window while it shows the app as its files are now, for a picture of it (appPicture.ts): the
	 * latest build is up, nothing builds or failed, and no change waits for an approval. Null otherwise.
	 */
	get picturable(): Window | null {
		const asItIs = !this.disposed && this.watchStatus.state === 'ok' && !this.building && this.adoptions.size === 0 && !this.unbuilt && !this.awaiting;
		return asItIs && this.showsBuild && this.showsLatestLink() ? this.previewWindow : null;
	}

	/** The scope of the workspace the session opened in. */
	get workspaceScope(): Workspace['scope'] {
		return this.workspace.scope;
	}

	/** Calls `listener` when what the preview shows may have changed (showsBuild): a realm attached, or a link loaded into it. */
	subscribePreview(listener: () => void): () => void {
		this.previewListeners.add(listener);
		return () => this.previewListeners.delete(listener);
	}

	/** Tells the preview listeners that what the preview shows may have changed. */
	private notifyPreview(): void {
		for (const listener of this.previewListeners) listener();
	}

	/** Whether a preview realm is attached to a live session, so builds inject and the console and errors feeds are live. */
	get previewAttached(): boolean {
		// step: only unloadPreview clears previewWindow, so any other removed iframe or closed debug tab shows only as .closed
		return this.previewWindow !== null && !this.previewWindow.closed && !this.disposed;
	}

	/** Lends the preview to a check, which keeps it loaded until the release. A second release does nothing. */
	borrowPreview(): () => void {
		this.borrowers++;
		let held = true;
		return () => {
			if (held) this.borrowers--;
			held = false;
		};
	}

	/**
	 * Lets go of an idle preview, so its host may remove the iframe; the next one that attaches gets the app again
	 * (attachPreview). Refused while the preview is anything but a finished build standing by: another window has the
	 * app (the debug tab), a build or a change is under way, a check has it, or changes wait for an approval. Also after
	 * a failed build: the app still on screen could not be built again.
	 *
	 * @param win - The iframe's window.
	 * @returns Whether it was let go.
	 */
	unloadPreview(win: Window): boolean {
		if (win !== this.previewWindow || !this.showsBuild || this.watchStatus.state !== 'ok') return false;
		if (this.building || this.adoptions.size > 0 || this.borrowers > 0 || this.unbuilt || this.awaiting) return false;
		// step: nor one that would come back asking for an approval (attachPreview links the approved build only while it counts)
		if (!this.adoptsOnItsOwn && (!this.approved || !this.stillApproved(this.approved))) return false;
		this.previewWindow = null;
		this.unloaded = true;
		this.mounted = false;
		this.refresh = null;
		this.linkedDocument = null;
		this.loadedDocument = null;
		this.notifyPreview();
		return true;
	}

	/** The view of the workspace the session opened in, which findDevSession matches. */
	get workspaceView(): Workspace['view'] {
		return this.workspace.view;
	}

	/** How many code changes the preview has shown (links and hot swaps). An app page compares it around an action to tell that a file change rebuilt the app under it. */
	get revision(): number {
		return this.revisions;
	}

	/**
	 * Resolves when the preview shows the latest work: no file change is being adopted, no build runs or
	 * waits, and the shell has loaded the latest link's descriptor. A hot swap needs no load. A failed
	 * build loads nothing, so it settles at once with watch `error`; so does one held for the user's Reload
	 * preview, with watch `held`.
	 *
	 * Reliable right after an agent write: the write queues its change notification before its promise
	 * resolves, and onFsChange counts the adoption, so the count is up before a later call can ask. The
	 * first read after a boot waits here too: the shell calls the loader only after it connects, so
	 * `loaded` stays false while it shows its loading screen. So does a read after the page reloads,
	 * until the new shell re-attaches and the session links the app into it.
	 *
	 * @param opts - `limitMs` caps the wait; `signal` ends it early. Either way it resolves.
	 */
	settled(opts: { signal?: AbortSignal; limitMs: number }): Promise<SettleState> {
		return new Promise((resolve) => {
			const check = (): void => {
				if (this.disposed || this.isSettled()) finish();
			};
			const giveUp = (): void => finish();
			const timer = setTimeout(giveUp, opts.limitMs);
			// a waiter leaves the set exactly once, so whichever ending comes first is the one that resolves
			const finish = (): void => {
				if (!this.settleWaiters.delete(check)) return;
				clearTimeout(timer);
				opts.signal?.removeEventListener('abort', giveUp);
				resolve({ watch: this.watchStatus, loaded: this.showsLatestLink() });
			};
			this.settleWaiters.add(check);
			opts.signal?.addEventListener('abort', giveUp, { once: true });
			check();
			if (opts.signal?.aborted) giveUp();
		});
	}

	/** Nothing being adopted, nothing building or queued, and the latest link loaded (or the build failed or is held, which loads nothing). */
	private isSettled(): boolean {
		return this.adoptions.size === 0 && !this.building && !this.buildQueued && (this.showsLatestLink() || this.watchStatus.state === 'error' || this.watchStatus.state === 'held');
	}

	/** Whether the shell has loaded the latest link, in the document the preview shows now. */
	private showsLatestLink(): boolean {
		if (this.loadedLink !== this.linked) return false;
		try {
			return this.previewWindow?.document === this.linkedDocument;
		} catch {
			// a page that went to another origin keeps its document to itself
			return false;
		}
	}

	/** Whether the document the preview shows now has some build of the app linked into it (not necessarily the latest). */
	private showsAnyLink(): boolean {
		if (this.linkedDocument === null) return false;
		try {
			return this.previewWindow?.document === this.linkedDocument;
		} catch {
			return false;
		}
	}

	/** Re-checks the settle waiters; called wherever a settle condition may have changed. */
	private poke(): void {
		for (const waiter of [...this.settleWaiters]) waiter();
	}

	/**
	 * Routes a preview postMessage (console/error forwarding) into the feeds.
	 *
	 * @param data - The posted message.
	 */
	handlePreviewMessage(data: Record<string, unknown> | undefined): void {
		if (!data || typeof data.type !== 'string') return;
		if (data.type === 'shell:devConsole') {
			const level = data.level === 'warn' || data.level === 'error' ? data.level : 'log';
			this.pushConsole(level, String(data.text ?? ''));
		} else if (data.type === 'shell:devError') {
			this.pushError(String(data.message ?? ''), typeof data.source === 'string' ? data.source : undefined);
		}
	}

	/** Tears the session down (models, overlays, blobs, type libs, feeds). */
	dispose(): void {
		this.disposed = true;
		sessions.delete(this);
		// step: a disposed session never settles, so its waiters end now as timed out
		this.poke();
		this.unsubscribeNotify?.();
		this.unsubscribeNotify = null;
		if (this.lastLink) revokeLink(this.lastLink.blobUrls);
		this.ata?.dispose();
		this.ata = null;
		// step: release — not dispose — the shared state; a model (and the TS
		// setup) dies only with its LAST session, so a split panel of the same
		// app keeps its editors and type libs when the other panel closes
		for (const path of [...this.models.keys()]) this.releaseModel(path);
		if (this.tsHandle) {
			releaseTsSetup();
			this.tsHandle = null;
		}
		this.consoleListeners.clear();
		this.errorListeners.clear();
		this.watchListeners.clear();
		this.previewListeners.clear();
	}

	// =========================================================================
	// MODEL WIRING
	// =========================================================================

	/**
	 * Creates (or adopts) the Monaco model for one text file and registers
	 * it as the file's VFS overlay: while the model is dirty, `vfs.read()`
	 * serves the buffer — every consumer sees the current truth through the
	 * one seam.
	 *
	 * @param path - The project-relative file path.
	 * @param text - The file's loaded content.
	 * @returns The wired model.
	 */
	private wireModel(path: string, text: string): MonacoEditorNs.ITextModel {
		const monaco = this.monaco!;
		// step: by FOLDER: a folder that claims another folder's manifest id never shares its models or emits
		const uri = monaco.Uri.parse(appModelUri(this.folder, path));
		const key = uri.toString();
		const existing = monaco.editor.getModel(uri);
		const claimed = (modelRefs.get(key) ?? 0) > 0;
		// step: only a session of the same workspace lends its model: another team's same-named folder holds other
		// files, and one URI can carry one model, so this session does not open until that one lets go
		if (existing && claimed && modelViews.get(key) !== this.workspace.view) {
			throw new Error(`apps/${this.folder} is still open in another team's preview. Reopen this builder once that preview has closed.`);
		}
		// step: a model nobody claims is not another session's live copy; it takes this session's own text
		if (existing && !claimed && existing.getValue() !== text) existing.setValue(text);
		const model = existing ?? monaco.editor.createModel(text, detectLanguage(path), uri);
		modelViews.set(key, this.workspace.view);
		// step: claim the model — adopted or created, every session holds one
		// reference, and dispose() releases rather than destroys (split panels)
		modelRefs.set(key, (modelRefs.get(key) ?? 0) + 1);
		this.models.set(path, model);
		const isSource = /\.(ts|tsx)$/.test(path);
		if (isSource) this.acquireTypes(path, model);
		this.modelListeners.set(
			path,
			model.onDidChangeContent(() => {
				// step: acquisition follows the keystrokes (debounced in the engine), on a session that is not held
				if (isSource) this.acquireTypes(path, model);
			})
		);
		return model;
	}

	/**
	 * Queues type acquisition (ata.ts) for one source model, on a session that runs what its files hold
	 * (adoptsOnItsOwn). A held session (an agent-opened builder, a user's builder holding the agent's
	 * change, an agent's hidden preview) downloads nothing for what the files import until an approval
	 * comes: the user's Approve and run (approveByUser) or an approved build from the files (a boot approval
	 * or a catch-up), each of which queues every open model (acquireTypesOf), and a relink of an approved
	 * build, which queues the text that build was approved with. The text is taken now, not when the
	 * debounced pass fires, so a change that arrives held in between is never read by a pass queued before
	 * it; and a session that turns held drops what it queued before (holdForUser), since that may hold the
	 * agent's text.
	 *
	 * @param path - The project-relative file path.
	 * @param model - The file's model.
	 */
	private acquireTypes(path: string, model: MonacoEditorNs.ITextModel): void {
		if (!this.adoptsOnItsOwn) return;
		const text = model.getValue();
		this.ata?.enqueue(path, () => text);
	}

	/** The text of every source model open now, by path: what an approval lets run, and what type acquisition reads. */
	private openSourceTexts(): Map<string, string> {
		const texts = new Map<string, string>();
		for (const [path, model] of this.models) {
			if (/\.(ts|tsx)$/.test(path)) texts.set(path, model.getValue());
		}
		return texts;
	}

	/**
	 * Queues type acquisition for each file's given text: what an approval (approveByUser, an approved build
	 * from the files, a relink of one) let run, which a held session acquired nothing for.
	 *
	 * @param texts - Each source file's approved text, by project-relative path.
	 */
	private acquireTypesOf(texts: ReadonlyMap<string, string>): void {
		for (const [path, text] of texts) this.ata?.enqueue(path, () => text);
	}

	/**
	 * Lets go of one file's model. The last session to let go disposes it, so
	 * Monaco's TypeScript worker drops its markers.
	 *
	 * @param path - The project-relative file path.
	 */
	private releaseModel(path: string): void {
		const model = this.models.get(path);
		if (!model) return;
		this.models.delete(path);
		this.modelListeners.get(path)?.dispose();
		this.modelListeners.delete(path);
		const key = model.uri.toString();
		const remaining = (modelRefs.get(key) ?? 1) - 1;
		if (remaining <= 0) {
			modelRefs.delete(key);
			modelViews.delete(key);
			dropEmits(key);
			model.dispose();
		} else {
			modelRefs.set(key, remaining);
		}
	}

	/**
	 * Whether the view confirms a file is gone. A failed check counts as not
	 * deleted.
	 *
	 * @param path - The project-relative file path.
	 */
	private async isDeleted(path: string): Promise<boolean> {
		try {
			return (await this.vfs.stat(path)) === null;
		} catch {
			return false;
		}
	}

	// =========================================================================
	// FOREIGN CHANGES — the notification bus (file tabs, the agent, Store pane, …)
	// =========================================================================

	/**
	 * Routes one onFsChange notification: only foreign writes inside THIS
	 * app's folder matter — the session's own saves already built.
	 *
	 * @param uri - The full store path that changed.
	 * @param origin - The writer's identity.
	 */
	private onFsChange(uri: string, origin: string): void {
		if (this.disposed || origin === this.sessionId) return;
		// step: bus events carry PHYSICAL store paths — the workspace module
		// owns the one translation point back into virtual paths
		const virtual = storePathToVirtual(uri);
		const prefix = `apps/${this.folder}/`;
		if (!virtual || !virtual.startsWith(prefix)) return;
		// step: a builder the user opened adopts their own changes live, but holds one the agent wrote until the
		// user's Approve and run; at once, so an adoption or build already under way sees it
		if (this.adoptsOnItsOwn && origin === AGENT_ORIGIN) this.holdForUser();
		const adoption = this.adoptExternalChange(virtual.slice(prefix.length)).finally(() => {
			this.adoptions.delete(adoption);
			this.poke();
		});
		this.adoptions.add(adoption);
		// step: the agent's write under the agent's builder may join the chat's standing approval while its turn is live
		if (this.held && origin === AGENT_ORIGIN) void this.extendAutoApproval();
	}

	/**
	 * Has the chat's standing approval of the folder (AgentOpenedFolder.auto) cover the agent's write that just
	 * landed: while the settings let a boot approval through with no card, and every path that moved since the
	 * standing approval was last written by the agent, it asks the folder's boot approval again. Only a live turn
	 * answers it (the turn that ended refuses at once, with no card), so a write joins only when it was made while
	 * the approving chat's turn ran; once answered, with the folder unchanged and the settings still letting it
	 * through, the standing approval moves to the folder as it is now. Writes carry no chat id, so this is the
	 * nearest the builder can tie a write to that chat.
	 */
	private async extendAutoApproval(): Promise<void> {
		const view = this.workspace.view;
		const record = agentOpenedFolder(view, this.folder);
		if (!record?.auto || !record.confirm || !bootLetThrough()) return;
		const seen = this.folderVersions();
		const from = record.auto;
		for (const path of new Set([...from.keys(), ...seen.keys()])) {
			if (from.get(path) !== (seen.get(path) ?? view.version(path)) && view.lastWriter(path) !== AGENT_ORIGIN) return;
		}
		let given: BootApproval;
		try {
			given = await record.confirm();
		} catch {
			return;
		}
		// step: only an approval the settings gave again extends the standing approval; a card the user answered is theirs
		if (given !== 'settings' || this.disposed || agentOpenedFolder(view, this.folder) !== record || record.auto !== from || !bootLetThrough() || !this.unchangedSince(seen)) return;
		record.auto = seen;
	}

	/**
	 * Brings a session that does not re-render on its own (`adoptExternalChanges: false`) up to date: waits
	 * for the file changes being read in, then starts a rebuild when one of them is not shown yet, or always
	 * with `force`. settled() waits for that rebuild. On a session that re-renders on its own it is a plain
	 * rebuild() when forced, and nothing otherwise.
	 *
	 * @param opts - `force`: rebuild even when nothing changed (check_app's rebuild). `confirm`: called
	 *   once the changes being read in are in, right before the rebuild reads the models (the agent's boot
	 *   approval again); a rejection builds nothing and rejects with it. A change read in while it waited
	 *   (a card) is confirmed again. The build it starts (a hidden preview's, or an agent-opened builder's)
	 *   asks `confirm` once more right before it reads the files and compares the folder after the read
	 *   (confirmFiles), so a change landing after this approval is never built under it; an approval given
	 *   here answers that ask with no card while the folder is unchanged.
	 */
	async catchUp(opts: { force?: boolean; confirm?: BootConfirm } = {}): Promise<void> {
		for (;;) {
			while (this.adoptions.size > 0) await Promise.allSettled([...this.adoptions]);
			await opts.confirm?.();
			if (this.adoptions.size === 0) break;
		}
		if (this.adoptsOnItsOwn) return opts.force ? this.rebuild() : undefined;
		if (this.disposed || !(opts.force || this.unbuilt)) return;
		// step: the build asks the same approval again right before it reads the files, and checks the folder after (confirmFiles)
		if (opts.confirm) this.nextConfirm = opts.confirm;
		// step: not awaited, so a long build is waited for in settled(), under its caller's limit and signal
		void this.rebuild();
	}

	/**
	 * Has the next build from the files (a hidden preview's first, which attachPreview starts) ask `confirm`
	 * right before it reads them and compare the folder after the read, reading and asking again when it
	 * changed (confirmFiles), as a catch-up's build does. A rejection builds nothing; the watch says why.
	 *
	 * @param confirm - The folder's boot approval again.
	 */
	confirmNextBuild(confirm: BootConfirm): void {
		this.nextConfirm = confirm;
	}

	/**
	 * Each path the view lists under the folder, with its version in the workspace view: what a boot approval
	 * saw. package.json and the lock file are always in it, listed or not, so the dependencies resolved before
	 * the approval can be held against the state it approved (settleDeps).
	 */
	private folderVersions(): Map<string, number> {
		const view = this.workspace.view;
		const versions = new Map(
			this.vfs.listEntries().map((entry) => {
				const path = `apps/${this.folder}/${entry.path}`;
				return [path, view.version(path)];
			})
		);
		for (const path of [`apps/${this.folder}/package.json`, lockFilePath(this.folder)]) versions.set(path, view.version(path));
		return versions;
	}

	/**
	 * Whether nothing under the folder was written, deleted or moved since `seen` (folderVersions), whoever
	 * did it. `read` names the paths (inside the folder) a build read: a file made and deleted again since
	 * `seen` is listed at neither end, but a build that read it in between still sees its version moved.
	 */
	private unchangedSince(seen: ReadonlyMap<string, number>, read: Iterable<string> = []): boolean {
		const now = this.folderVersions();
		const paths = new Set([...seen.keys(), ...now.keys()]);
		for (const path of read) paths.add(`apps/${this.folder}/${path}`);
		for (const path of paths) {
			if (seen.get(path) !== (now.get(path) ?? this.workspace.view.version(path))) return false;
		}
		return true;
	}

	/**
	 * The fingerprint (approvalFingerprint) of what a build from the files reads now: the text of each model it
	 * links (readSources), and package.json and the lock file as the view holds them (resolveDeps reads them
	 * there); with the folder's versions it was taken at. The models' text is taken before anything is awaited.
	 *
	 * @returns Null when it cannot be taken whole: a change is being read in, package.json or the lock file
	 *   could not be read and is not proven absent (the view's stat), anything under the folder changed while
	 *   it read, or the page cannot hash (approvalFingerprint).
	 */
	private async buildInputsFingerprint(): Promise<{ fingerprint: string; seen: Map<string, number> } | null> {
		if (this.adoptions.size > 0) return null;
		const seen = this.folderVersions();
		const files = new Map<string, string>();
		for (const [path, model] of this.models) {
			if (linksAsModule(path)) files.set(path, model.getValue());
		}
		const manifests = ['package.json', LOCK_FILE];
		const read = await this.vfs.readMany(manifests).catch(() => null);
		if (read === null || this.disposed) return null;
		for (const path of manifests) {
			if (path in read) files.set(path, String(read[path]));
			// step: readMany leaves out a file it could not read as it leaves out a missing one; only a missing one is an input's state
			else if ((await this.vfs.stat(path).catch(() => 'unknown')) !== null) return null;
		}
		if (this.disposed || this.adoptions.size > 0 || !this.unchangedSince(seen)) return null;
		// step: a page that cannot hash (no secure context) makes no fingerprint, so nothing is kept or matched
		const fingerprint = await approvalFingerprint(this.folder, files);
		return fingerprint === null ? null : { fingerprint, seen };
	}

	/**
	 * Compares the folder with the approval kept with the builder's document, once per session: when that
	 * approval was given in this folder and the folder's build inputs are exactly what it let run
	 * (buildInputsFingerprint), the build reads the files with nothing asked, and the session goes on as the
	 * approved one did: the user's approval makes it the user's again (makeUsers), a turn's leaves it held.
	 * Nothing kept, another folder, any change since, or an approval Auto let through while the settings no longer
	 * do (savedApprovalCounts) leaves the session as it is, and the build asks as before.
	 *
	 * @returns The folder's versions the fingerprint was taken at (`seen`), for the build to compare once it has
	 *   read the files (as confirmFiles' are), and whose approval it was (`by`); null when the kept approval does
	 *   not cover the files.
	 */
	private async restoreSaved(): Promise<{ seen: Map<string, number>; by: SavedApproval['by'] } | null> {
		this.savedChecked = true;
		const saved = this.saved?.read();
		if (!saved || saved.folder !== this.folder) return null;
		while (this.adoptions.size > 0) await Promise.allSettled([...this.adoptions]);
		const now = await this.buildInputsFingerprint();
		if (this.disposed || now === null || now.fingerprint !== saved.fingerprint) return null;
		// step: the hash was awaited after the folder was compared, so it is compared again before anything runs; an
		// approval Auto let through counts only while the settings still let it through, read now (savedApprovalCounts)
		if (this.adoptions.size > 0 || !this.unchangedSince(now.seen) || !savedApprovalCounts(saved.by, bootLetThrough())) return null;
		if (saved.by === 'user') this.makeUsers();
		return { seen: now.seen, by: saved.by };
	}

	/**
	 * Keeps what the build that called it just read, as the approval `by` gave, with the builder's document
	 * (savedApproval.ts), so a page reload, a team switch and back, or a new mount of the document runs it
	 * again with nothing asked while the files are exactly these (restoreSaved). Called in the same synchronous
	 * block as the build's last check of the folder, so the models' text is what it read; nothing is kept
	 * when the folder changed meanwhile or the page cannot hash, and a newer call wins over an older one that
	 * finishes later.
	 */
	private async saveApproval(by: SavedApproval['by']): Promise<void> {
		const saved = this.saved;
		if (!saved) return;
		const generation = ++this.saveGeneration;
		const now = await this.buildInputsFingerprint();
		if (now === null || this.disposed || generation !== this.saveGeneration) return;
		saved.write({ folder: this.folder, by, fingerprint: now.fingerprint });
	}

	/**
	 * Resolves the dependencies a build is to settle, right before its boot card or after its approval: reads package.json and the lock map
	 * and asks the registry for the versions the lock map lacks. Nothing is written and no app code runs.
	 *
	 * @param signal - Aborts the registry requests (resolveDependencies).
	 * @returns What was resolved, with package.json and the lock file's versions taken before either was read.
	 */
	private async resolveDeps(signal?: AbortSignal): Promise<PendingDeps> {
		const view = this.workspace.view;
		const manifest = `apps/${this.folder}/package.json`;
		const lock = lockFilePath(this.folder);
		const versions = { manifest: view.version(manifest), lock: view.version(lock) };
		const pkg = await readAppPackage(this.folder, view).catch(() => ({}));
		const resolution = await resolveDependencies(this.folder, pkg, view, signal);
		return { pkg, resolution, versions };
	}

	/**
	 * resolveDeps right before a boot card, within EARLY_RESOLVE_MS: past it the registry requests are
	 * aborted and it answers null, as does a resolve that fails, and the build resolves after the approval
	 * instead, as when no card shows. So neither the card nor the build waits on the registry without end.
	 *
	 * @returns What was resolved, or null when it was not done in time.
	 */
	private resolveEarly(): Promise<PendingDeps | null> {
		const abort = new AbortController();
		let timer: ReturnType<typeof setTimeout> | undefined;
		const bound = new Promise<null>((resolve) => {
			timer = setTimeout(() => {
				abort.abort(new Error(`the registry did not answer within ${EARLY_RESOLVE_MS / 1000} s`));
				resolve(null);
			}, EARLY_RESOLVE_MS);
		});
		const resolving = this.resolveDeps(abort.signal).then(
			(pending) => (abort.signal.aborted ? null : pending),
			() => null
		);
		return Promise.race([resolving, bound]).finally(() => clearTimeout(timer));
	}

	/**
	 * Settles what resolveDeps resolved, once the build may go on: the approval (when one was asked) saw
	 * package.json and the lock file as the resolve read them, and so does the view now. The new lock map is
	 * written then, against the version the resolve read, and in the same synchronous block its version goes
	 * into `confirmed` and is recorded as the approved build's own write (markBuildWrite), so that write
	 * alone asks nothing again; any other change still does. Then the dependencies are linked, and kept
	 * only while package.json is still the one resolved.
	 *
	 * @param confirmed - The folder's versions the approval saw (confirmFiles); null for a build that asks none.
	 * @returns False when package.json or the lock file moved since the resolve: the caller builds again.
	 */
	private async settleDeps(pending: PendingDeps, confirmed: Map<string, number> | null, scope: Record<string, unknown>): Promise<boolean> {
		const view = this.workspace.view;
		const manifest = `apps/${this.folder}/package.json`;
		const lock = lockFilePath(this.folder);
		const moved = (path: string, version: number): boolean => view.version(path) !== version || (confirmed !== null && confirmed.get(path) !== version);
		if (moved(manifest, pending.versions.manifest) || moved(lock, pending.versions.lock)) return false;
		if (pending.resolution.lockText !== null) {
			// step: the check above, the write's count and the record run in one synchronous block
			// step: the write makes the file only when the resolve proved it absent (a not-found answer) and the view lists
			// nothing there; a file read, or a read that failed for any other reason, is never taken as made, so the approval asks again
			const created = pending.resolution.lockAbsent && view.entryType(lock) === null;
			const writing = view.write(lock, pending.resolution.lockText, this.sessionId, pending.versions.lock);
			const written = view.version(lock);
			if (written !== pending.versions.lock && confirmed) {
				confirmed.set(lock, written);
				markBuildWrite(view, lock, { from: pending.versions.lock, to: written, created });
			}
			try {
				await writing;
			} catch (err) {
				if (err instanceof StaleVersionError) return false;
				this.pushError(`[deps] ${lock} could not be saved: ${err instanceof Error ? err.message : String(err)}`);
			}
		}
		const deps = await linkResolvedDependencies(pending.resolution, this.scopeKey, scope);
		if (this.disposed || view.version(manifest) !== pending.versions.manifest) return false;
		this.deps = deps;
		this.depsPkg = pending.pkg;
		for (const problem of deps.problems) this.pushError(`[deps] ${problem}`);
		await this.refreshRegistrationMeta(pending.pkg as Record<string, unknown>);
		return true;
	}

	/**
	 * The gate before a build reads the files, on an agent-opened builder or after a catch-up with an
	 * approval (a hidden preview's check): waits for the changes being read in, then asks the folder's boot
	 * approval again (the catch-up's, else the latest show_view's). A change that lands while it asks asks again.
	 *
	 * @returns The folder's versions the approval saw (`seen`), for the build to compare once it has read the
	 *   files, and whether the settings let it through with no card (`auto`: the standing approval, or an approval
	 *   answered while Auto); null when the approval was refused or there is none to ask (the watch says why), and
	 *   nothing is built. With none to ask (a held builder restored with no record, or whose agent hold ended) it
	 *   says HELD_MESSAGE with the watch `held`, and the preview area offers the user's own Approve and run
	 *   (approveByUser). With the folder exactly as the chat's standing approval saw it (AgentOpenedFolder.auto)
	 *   and the settings still letting it through, nothing is asked: what is read is what that approval let run.
	 * @param beforeCard - Runs right before the approval shows a card for the folder (onBootCard); not at all
	 *   when no card shows.
	 */
	private async confirmFiles(beforeCard?: () => Promise<void>): Promise<{ seen: Map<string, number>; auto: boolean } | null> {
		for (;;) {
			while (this.adoptions.size > 0) await Promise.allSettled([...this.adoptions]);
			const seen = this.folderVersions();
			const record = agentOpenedFolder(this.workspace.view, this.folder);
			// step: the settings are read again now: a switch to Ask, or the grant withdrawn, ends the standing approval
			if (this.held && this.nextConfirm === null && record?.auto && bootLetThrough() && this.unchangedSince(record.auto)) {
				// step: `seen` becomes the standing approval's map, as after a confirmation below, so the build's lock write (settleDeps) moves both
				record.auto = seen;
				return { seen, auto: true };
			}
			const confirm = this.nextConfirm ?? record?.confirm;
			if (!confirm) {
				this.unbuilt = true;
				this.awaiting = !this.showsAnyLink();
				this.setWatch({ state: 'held', reason: HELD_MESSAGE });
				return null;
			}
			const off = beforeCard ? onBootCard(this.workspace.view, `apps/${this.folder}`, beforeCard) : () => undefined;
			let given: BootApproval;
			try {
				given = await confirm();
			} catch (err) {
				this.nextConfirm = null;
				this.unbuilt = true;
				const reason = err instanceof Error ? err.message : String(err);
				this.pushConsole('warn', `[approval] ${reason}`);
				this.awaiting = !this.showsAnyLink();
				this.setWatch({ state: 'error', reason });
				return null;
			} finally {
				off();
			}
			if (this.disposed) return null;
			if (this.adoptions.size === 0 && this.unchangedSince(seen)) {
				// step: an approval the settings let through with no card is the chat's standing approval of what it saw;
				// `seen` is the map the build's lock write moves (settleDeps), so that write stays inside it. Whether it was
				// is what the approval says of itself (BootApproval), never the settings read now: a card answered just
				// before a switch to Auto stays the user's, and nothing Auto gave is kept as theirs
				const now = agentOpenedFolder(this.workspace.view, this.folder);
				const auto = given === 'settings';
				if (this.held && now && auto) now.auto = seen;
				return { seen, auto };
			}
		}
	}

	/**
	 * The parsed package.json when `path` is the icon its manifest declares
	 * (`./icon.svg` and `icon.svg` name the same file), else null — unreadable
	 * manifests answer null too.
	 *
	 * @param path - The project-relative path that changed.
	 * @returns The manifest to refresh the registration meta from, or null.
	 */
	private async packageIfDeclaredIcon(path: string): Promise<PackageJsonLike | null> {
		const pkg = await readAppPackage(this.folder).catch(() => null);
		const icon = (pkg?.appManifest as Record<string, unknown> | undefined)?.icon;
		return typeof icon === 'string' && icon.replace(/^\.\//, '') === path ? pkg : null;
	}

	/**
	 * Adopts a foreign write: refreshes the file's model from the store
	 * (CLEAN models only — a dirty model is the user's unsaved work and is
	 * never clobbered; split panels share Monaco models, so the common case
	 * is "content already current"), then re-renders an attached preview.
	 *
	 * @param path - The project-relative path that changed.
	 */
	private async adoptExternalChange(path: string): Promise<void> {
		if (!this.monaco) return;

		// step: a package.json change re-settles dependencies wherever it
		// came from (Store pane listing save, another session, scaffold)
		if (path === 'package.json') {
			this.deps = null;
		}

		// step: a replaced icon re-reads the registration meta from the
		// manifest, so the preview chrome shows it without a restart (the
		// meta reaches the shell on the rebuild below)
		const iconPkg = await this.packageIfDeclaredIcon(path);
		if (iconPkg) await this.refreshRegistrationMeta(iconPkg as Record<string, unknown>);

		// step: a foreign BINARY change never becomes a model — record the
		// entry (new assets appear in the tree) and drop stale cached bytes;
		// a binary ICON still re-registers through a rebuild. No other is noted
		// as unbuilt: no build links binaries
		if (!isTextFile(path)) {
			this.vfs.invalidate(path);
			this.vfs.upsert(path, 'file');
			if (iconPkg && (this.previewWindow || this.unloaded)) await this.rerender();
			return;
		}

		try {
			// step: through the VIEW — staged content must never be clobbered
			// by committed content on adoption
			const text = String(await this.vfs.read(path));
			if (this.disposed) return;
			this.vfs.prime(path, text);
			const model = this.models.get(path);
			if (!model) {
				// step: a NEW file — wire it exactly like open() does
				this.wireModel(path, text);
				this.vfs.notify();
			} else if (model.getValue() !== text) {
				// step: refresh the model — the store is the source of truth
				// (no editor binds these models; unsaved-work divergence died
				// with the Code pane)
				model.setValue(text);
				this.vfs.notify();
			}
		} catch {
			// Unreadable: deleted, or a transient store error. Only a confirmed deletion lets go of the model;
			// otherwise the rebuild below runs from the models we have.
			if (await this.isDeleted(path)) this.releaseModel(path);
		}

		// step: re-render an attached preview from the updated truth. The hot
		// path moved here from the old Code pane's save verb: a component-only
		// .tsx change with refresh attached re-imports just that module
		// (state survives); everything else re-links and remounts.
		if (!this.previewWindow && !this.unloaded) return;
		// step: a session that does not re-render on its own only notes the change; catchUp() builds it
		if (!this.adoptsOnItsOwn) {
			this.noteUnbuilt();
			return;
		}
		if (this.mounted && this.refresh && path.endsWith('.tsx') && path !== ENTRY_PATH && this.lastLink) {
			const emitted = await this.emitOne(path);
			if (emitted && (await isComponentOnlyModule(emitted.js))) {
				const ok = await this.hotSwap(path, emitted);
				if (ok) return;
			}
		}
		await this.rebuild();
	}

	/** Rebuilds for an adopted change, or only notes it on a session that does not re-render on its own. */
	private async rerender(): Promise<void> {
		if (this.adoptsOnItsOwn) await this.rebuild();
		else this.noteUnbuilt();
	}

	/** The files are ahead of what the preview runs. Not said on the watch feed: check_app takes each status there as a build's result. */
	private noteUnbuilt(): void {
		this.unbuilt = true;
		for (const listener of this.unbuiltListeners) listener();
	}

	/** Calls `listener` when the files get ahead of what the preview runs (hasUnbuiltChanges); the watch feed says when a build starts. */
	subscribeUnbuilt(listener: () => void): () => void {
		this.unbuiltListeners.add(listener);
		return () => this.unbuiltListeners.delete(listener);
	}

	/** Queues/coalesces a full rebuild from the models as they stand; a relink a reload asked for is dropped, since this build supersedes it. */
	async rebuild(): Promise<void> {
		this.relinkApproved = false;
		return this.queueBuild();
	}

	/** Queues/coalesces a full build: a relink of the approved build when a reload asked for one (relinkApproved), else from the models. */
	private async queueBuild(): Promise<void> {
		if (this.building) {
			this.buildQueued = true;
			return;
		}
		this.building = true;
		try {
			do {
				this.buildQueued = false;
				await this.buildOnce();
			} while (this.buildQueued && !this.disposed);
		} finally {
			this.building = false;
			this.poke();
		}
	}

	// =========================================================================
	// INTERNALS — emit / link / inject
	// =========================================================================

	/** Emits one TS/TSX model through the worker (page-shared, content-cached). */
	private async emitOne(path: string): Promise<{ js: string; map?: string } | null> {
		const monaco = this.monaco;
		const model = this.models.get(path);
		if (!monaco || !model) return null;
		const uri = model.uri.toString();
		const version = model.getVersionId();
		const key = emitKey(uri, version);
		const cached = sharedEmitCache.get(key);
		if (cached) return cached;
		const output = await emitModel(monaco, model.uri);
		if (!output.js) return null;
		// a model released while its emit ran (its file deleted, maybe made again at
		// the same path and version) must not put its output back in the cache
		if (this.models.get(path) !== model) return { js: output.js, map: output.map };
		// step: drop this URI's prior-version entry before storing the new one —
		// the versioned key would otherwise leave the superseded emit resident
		dropEmits(uri);
		const entry = { js: output.js, map: output.map };
		sharedEmitCache.set(key, entry);
		return entry;
	}

	/**
	 * Every module a build links, read from the models as they stand: each source module emitted (not yet
	 * instrumented), css verbatim, and a .pipe (JSON) as its default export, as deployed builds do.
	 */
	private async readSources(): Promise<Map<string, LinkModule>> {
		const sources = new Map<string, LinkModule>();
		for (const [path, model] of this.models) {
			// step: the same files the approval kept with the document fingerprints (buildInputsFingerprint)
			if (!linksAsModule(path)) continue;
			if (path.endsWith('.css')) {
				sources.set(path, { js: model.getValue() });
			} else if (path.endsWith('.pipe')) {
				sources.set(path, { js: `export default ${model.getValue()};` });
			} else {
				const emitted = await this.emitOne(path);
				if (emitted) sources.set(path, emitted);
			}
		}
		return sources;
	}

	/** One full build: emit changed -> instrument -> link -> inject; or, on a reload of a session that does not re-render on its own, the last approved build linked again. */
	private async buildOnce(): Promise<void> {
		const monaco = this.monaco;
		const win = this.previewWindow;
		// step: while open() loads the editor and the tree nothing can be read yet; open() runs this build once they are in
		if (this.loading || !monaco || !win || this.disposed) return;
		const api = (win as unknown as { __rrShellDev?: { version: number; registerLocalApp: (id: string, load: () => Promise<unknown>, meta?: DevRegistrationMeta) => void; invalidateApp: (id: string) => void; getShareScope: () => Record<string, unknown> | undefined } }).__rrShellDev;
		const rawScope = api?.getShareScope();
		if (!api || !rawScope) {
			this.setWatch({ state: 'error', reason: 'The preview shell exposes no dev share scope — reload the preview.' });
			return;
		}
		// A v1 preview shell (pre-scope-extension bytes, e.g. browser-cached)
		// lacks the jsx runtimes and the SDK module. Fill the gaps with the
		// BUILDER's own copies: element factories are plain-object producers
		// and both realms run the same React version, so linked code still
		// binds the PREVIEW's React through the 'react' shim.
		const scope: Record<string, unknown> = { ...rawScope };
		const filled: string[] = [];
		for (const [name, local] of [
			['react/jsx-runtime', LocalJsxRuntime],
			['react/jsx-dev-runtime', LocalJsxDevRuntime],
			['rocketride', LocalRocketride],
		] as Array<[string, unknown]>) {
			if (!scope[name]) {
				scope[name] = local;
				filled.push(name);
			}
		}
		if (filled.length > 0) {
			this.pushConsole('warn', `[link] preview shell serves a v${(api as { version?: number }).version ?? 1} dev scope — using builder-local ${filled.join(', ')} (hard-reload the preview to pick up the current shell)`);
		}
		// step: a reload of a session that does not re-render on its own links the last approved build, not the models.
		// A reload queued while the first build waited on its approval, with no approved build yet and that approval
		// still to ask (the first build reads again), is that build: it asks the same approval before it reads. A held
		// builder's build Auto let run is linked again only while the settings still let Auto through (stillApproved);
		// after a switch to Ask the build from the files asks instead, as a held builder's always does
		let approved = this.approved;
		let relink = this.relinkApproved && !(approved === null && this.nextConfirm !== null) && (approved === null || this.stillApproved(approved));
		this.relinkApproved = false;
		if (relink && !approved) {
			this.setWatch({ state: 'error', reason: 'The preview reloaded before any approved build of the app linked, so nothing is shown until the next approved check or use builds it.' });
			return;
		}
		// step: a user's builder that holds the agent's changes builds nothing from the files until their Approve and run
		if (!relink && this.heldForUser) {
			this.showHeldForUser();
			return;
		}
		// step: an agent-opened builder whose folder is exactly as its approved build read it (a re-scan's new session,
		// a pass queued again) would run nothing new, so it links that build with nothing asked. Nothing unapproved
		// runs: what is linked is the approved build itself, never the files, so even a change the comparison missed
		// is not run. A catch-up's build (nextConfirm) still reads the files under its own approval, and a build Auto
		// let run is linked so only while the settings still let Auto through (stillApproved)
		if (!relink && this.held && this.nextConfirm === null && approved?.versions) {
			while (this.adoptions.size > 0) await Promise.allSettled([...this.adoptions]);
			if (this.disposed) return;
			approved = this.approved;
			relink = approved !== null && approved.versions !== null && this.stillApproved(approved) && this.unchangedSince(approved.versions, [...approved.sources.keys(), ...approved.typeSources.keys()]);
			if (relink) this.unbuilt = false;
		}
		// step: an agent-opened builder reads the files only once the folder's boot approval let them run, the first
		// build included; so does a build a catch-up with an approval started (a hidden preview's check)
		const gated = !relink && (this.agentOpened || this.nextConfirm !== null);
		// step: the dependencies to settle are resolved right before the approval shows its card, when it shows one:
		// registry metadata only, nothing written to the folder and no app code run, so the one card covers the build
		// and the versions it settles, written once it is given (settleDeps). With no card (the folder already
		// approved, Auto or a grant), nobody to ask, or a held builder, nothing is resolved before the approval
		const early: { deps?: Promise<PendingDeps | null> } = {};
		const beforeCard = !relink && !this.deps ? (): Promise<void> => (early.deps ??= this.resolveEarly()).then(() => undefined) : undefined;
		// step: a held session's first build that needs an approval runs the files with nothing asked while they are
		// exactly what the approval kept with its document let run (a page reload, a team switch and back, a re-mount)
		const restored = gated && this.held && this.nextConfirm === null && !this.savedChecked ? await this.restoreSaved() : null;
		const confirmation = restored === null && gated ? await this.confirmFiles(beforeCard) : null;
		const confirmed = restored?.seen ?? confirmation?.seen ?? null;
		// step: whose approval this build reads the files under, when one gated it: the kept one's, a card's answer, or Auto's
		const givenBy: SavedApproval['by'] | null = restored?.by ?? (confirmation === null ? null : confirmation.auto ? 'auto' : 'chat');
		if (gated && !confirmed) return;
		if (this.disposed) return;
		this.awaiting = false;
		const started = performance.now();
		// step: a build from the models reads them as they stand, so a change adopted from here on is owed again
		if (!relink) {
			this.unbuilt = false;
			this.modelBuilds++;
		}
		this.setWatch({ state: 'building' });

		try {
			let deps: DependencySet;
			let sources: ReadonlyMap<string, LinkModule>;
			if (relink && approved) {
				sources = approved.sources;
				deps = await this.approvedDeps(approved, scope);
				// step: the relinked build was approved, so its text's imports are typed in the editor (a new session of
				// the folder has acquired nothing yet; one that approved it already holds these packages, so nothing is fetched)
				this.acquireTypesOf(approved.typeSources);
			} else {
				// step: settle dependencies once per package.json state — and
				// refresh the registration meta from the SAME fresh read: in dev
				// the workspace manifest is the truth for name/icon/settings too
				// step: resolved before the card, or now. A package.json change adopted since the resolve clears this.deps,
				// and what was resolved from the old package.json must not be kept over it: the next pass resolves again
				if (!this.deps && !(await this.settleDeps((early.deps && (await early.deps)) ?? (await this.resolveDeps()), confirmed, scope))) {
					this.unbuilt = true;
					this.buildQueued = true;
					return;
				}
				deps = this.deps as DependencySet;
				sources = await this.readSources();
				// step: the agent's change reached a user's builder while it read: what was read may hold it
				if (this.heldForUser) {
					this.showHeldForUser();
					return;
				}
				// step: a change that landed after the approval may be in what was read, so this is not the approved
				// code: the next pass asks again and reads again. The lock file the settle above wrote is part of what
				// was approved (settleDeps moved `confirmed` to it), so it alone asks nothing. The paths read count too:
				// a module made and deleted again in between is at neither end of the comparison
				if (confirmed && (this.adoptions.size > 0 || !this.unchangedSince(confirmed, sources.keys()))) {
					this.unbuilt = true;
					this.buildQueued = true;
					return;
				}
				this.nextConfirm = null;
				// step: on a session that does not re-render on its own this build is an approved one; a reload links it
				// again. The models are what was approved, so their imports' types are fetched now (acquireTypesOf)
				if (!this.adoptsOnItsOwn) {
					const typeSources = this.openSourceTexts();
					this.setApproved({ sources, deps, pkg: this.depsPkg, scopeKey: this.scopeKey, typeSources, versions: confirmed, by: this.held ? givenBy : null });
					this.acquireTypesOf(typeSources);
				}
				// step: what an approval let this build read is kept with the builder's document (saveApproval): the user's
				// own approval just given, or a live turn's boot approval of a held builder, as a card's answer or as Auto's
				// (savedApprovalCounts). A build the kept approval let through (restored) leaves it as it is. Called in this
				// synchronous block, so what is kept is what was read; the link waits for it, so a build is done only once
				// what it kept (or could not keep) is settled
				const by: SavedApproval['by'] | null = this.userApprovalToSave ? 'user' : confirmation !== null && this.held ? givenBy : null;
				this.userApprovalToSave = false;
				if (by !== null) await this.saveApproval(by);
				if (this.disposed) return;
			}

			// step: instrument every .tsx module for Fast Refresh; the rest link as read
			const linkInputs = new Map<string, LinkModule>();
			for (const [path, source] of sources) {
				linkInputs.set(path, this.refresh && path.endsWith('.tsx') ? this.refresh.instrument(source.js, path, source.map, this.sessionId) : source);
			}
			if (!linkInputs.has(ENTRY_PATH)) {
				this.setWatch({ state: 'error', reason: `The app has no ${ENTRY_PATH} — the design loop links from the descriptor root.` });
				return;
			}

			// step: link against the PREVIEW realm's share scope
			const result = await linkModules({
				appId: this.scopeKey,
				modules: linkInputs,
				entryPath: ENTRY_PATH,
				scope,
				previewWindow: win,
				resolveDependency: deps.resolve,
			});
			// step: a relink's diagnostics belong to the approved files, not the models the editor shows
			if (!relink) this.applyMarkers(result);
			if (result.errors.length > 0 || !result.entryUrl) {
				revokeLink(result.blobUrls);
				const reason = result.errors[0]?.message ?? 'Link failed.';
				for (const err of result.errors) this.pushError(`[link] ${err.message}`, err.path);
				this.setWatch({ state: 'error', reason });
				return;
			}

			// step: inject — fresh descriptor per call, remount via invalidate;
			// meta carries the WORKSPACE manifest (refreshed whenever deps
			// resettle) so the preview shell's chrome and Settings track it
			const entryUrl = result.entryUrl;
			// step: settled() waits for the shell to call this link's loader; a failed import counts as loaded
			// too, or a crashing app would hold every read for the whole limit
			const link = ++this.linked;
			const linkedDocument = win.document;
			this.linkedDocument = linkedDocument;
			const loaded = (): void => {
				this.loadedLink = Math.max(this.loadedLink, link);
				// step: an older link that ends late says nothing of the document a newer one went into
				if (link === this.linked) this.loadedDocument = linkedDocument;
				this.poke();
				this.notifyPreview();
			};
			api.registerLocalApp(
				this.appId,
				() =>
					importInPreview(win, entryUrl)
						.then((m) => m.default ?? m)
						.finally(loaded),
				this.registrationMeta ?? { name: this.appName, moduleId: this.moduleId }
			);
			api.invalidateApp(this.appId);
			this.revisions++;
			this.mounted = true;

			// step: retire the previous graph after the swap settles
			const previous = this.lastLink;
			this.lastLink = result;
			if (previous) setTimeout(() => revokeLink(previous.blobUrls), 5000);

			this.setWatch({ state: 'ok', durationMs: Math.round(performance.now() - started), target: 'linked in browser' });
		} catch (err) {
			this.setWatch({ state: 'error', reason: err instanceof Error ? err.message : String(err) });
		}
	}

	/**
	 * The hot path: rewrite ONE module against the last link's URLs, import
	 * it (its registrations overwrite the family ids), flush the refresh.
	 *
	 * @param path - The saved module's path.
	 * @param emitted - Its fresh emit output.
	 * @returns True when the hot swap succeeded (no rebuild needed).
	 */
	private async hotSwap(path: string, emitted: { js: string; map?: string }): Promise<boolean> {
		const last = this.lastLink;
		const refresh = this.refresh;
		const win = this.previewWindow;
		if (!last || !refresh || !win) return false;
		try {
			const instrumented = refresh.instrument(emitted.js, path, emitted.map, this.sessionId);
			// step: single-module relink against the existing graph
			const single = new Map<string, LinkModule>([[path, instrumented]]);
			// Reuse the full module map for RESOLUTION but only relink this
			// module: the last link's URLs are seeded as preLinked, so every
			// OTHER module keeps its existing instance — the saved module's
			// relative imports (contexts, stores) must bind to the objects the
			// mounted tree already holds, and Fast Refresh swaps only this
			// module's implementations by family id.
			const result = await linkModules({
				appId: this.scopeKey,
				modules: new Map([...this.buildResolutionMap(), ...single]),
				entryPath: path,
				preLinked: new Map([...last.moduleUrls].filter(([p]) => p !== path)),
				scope: (win as unknown as { __rrShellDev: { getShareScope: () => Record<string, unknown> } }).__rrShellDev.getShareScope(),
				previewWindow: win,
				resolveDependency: this.deps?.resolve ?? (() => null),
			});
			// a rebuild that landed meanwhile replaced the graph this link binds to
			if (result.errors.length > 0 || !result.entryUrl || this.lastLink !== last) {
				revokeLink(result.blobUrls);
				return false;
			}
			await importInPreview(win, result.entryUrl);
			refresh.performRefresh();
			this.revisions++;
			this.setWatch({ state: 'ok', durationMs: 0, target: 'hot refresh' });
			setTimeout(() => revokeLink(result.blobUrls), 5000);
			return true;
		} catch (err) {
			this.pushConsole('warn', `[hmr] hot swap failed — remounting: ${err instanceof Error ? err.message : String(err)}`);
			return false;
		}
	}

	/**
	 * The resolution map for a hot relink: every module's LAST emitted form
	 * (so the saved module's relative imports resolve and land on shims /
	 * fresh blobs of their own).
	 */
	private buildResolutionMap(): Map<string, LinkModule> {
		const map = new Map<string, LinkModule>();
		for (const [path, model] of this.models) {
			if (path.endsWith('.css')) {
				map.set(path, { js: model.getValue() });
				continue;
			}
			// step: this session's paths, pulled from the shared emit cache at
			// each model's current version (populated by the build's emitOne)
			const cached = sharedEmitCache.get(emitKey(model.uri.toString(), model.getVersionId()));
			if (cached) map.set(path, { js: cached.js, map: cached.map });
		}
		return map;
	}

	/** Paints link diagnostics as Monaco markers (undeclared deps included). */
	private applyMarkers(result: LinkResult): void {
		const monaco = this.monaco;
		if (!monaco) return;
		/** path -> markers. */
		const byPath = new Map<string, MonacoEditorNs.IMarkerData[]>();
		for (const err of result.errors) {
			const model = this.models.get(err.path);
			if (!model) continue;
			// step: anchor the marker at the offending specifier when the
			// message carries one, else at the file head
			const quoted = /"([^"]+)"/.exec(err.message)?.[1];
			let range = { startLineNumber: 1, startColumn: 1, endLineNumber: 1, endColumn: 2 };
			if (quoted) {
				const match = model.findMatches(quoted, false, false, true, null, false, 1)[0];
				if (match) range = match.range;
			}
			const markers = byPath.get(err.path) ?? [];
			markers.push({
				severity: monaco.MarkerSeverity.Error,
				message: err.message,
				code: err.message.includes('not a declared dependency') && quoted ? `rr-undeclared:${quoted}` : undefined,
				...range,
			});
			byPath.set(err.path, markers);
		}
		for (const [path, model] of this.models) {
			monaco.editor.setModelMarkers(model, MARKER_OWNER, byPath.get(path) ?? []);
		}
	}

	// =========================================================================
	// FEEDS
	// =========================================================================

	/** Pushes one console row (public — the provider merges build lines). */
	pushConsole(level: 'log' | 'warn' | 'error', text: string): void {
		const row: ConsoleRow = { time: feedTime(), level, text };
		this.consoleBuffer.push(row);
		if (this.consoleBuffer.length > FEED_BACKLOG) this.consoleBuffer.shift();
		for (const listener of this.consoleListeners) listener(row);
	}

	/** Pushes one error row. */
	pushError(message: string, source?: string): void {
		const row: AppErrorRow = { time: feedTime(), message, source };
		this.errorBuffer.push(row);
		if (this.errorBuffer.length > FEED_BACKLOG) this.errorBuffer.shift();
		for (const listener of this.errorListeners) listener(row);
	}

	/** Sets + broadcasts the watch status. */
	private setWatch(status: WatchStatus): void {
		this.watchStatus = status;
		for (const listener of this.watchListeners) listener(status);
		this.poke();
	}

	/** Console feed subscription (replays the backlog). */
	subscribeConsole(listener: (row: ConsoleRow) => void): () => void {
		for (const row of this.consoleBuffer) listener(row);
		this.consoleListeners.add(listener);
		return () => this.consoleListeners.delete(listener);
	}

	/** Errors feed subscription (replays the backlog). */
	subscribeErrors(listener: (row: AppErrorRow) => void): () => void {
		for (const row of this.errorBuffer) listener(row);
		this.errorListeners.add(listener);
		return () => this.errorListeners.delete(listener);
	}

	/** Watch feed subscription (replays the current status). */
	subscribeWatch(listener: (status: WatchStatus) => void): () => void {
		listener(this.watchStatus);
		this.watchListeners.add(listener);
		return () => this.watchListeners.delete(listener);
	}
}

// =============================================================================
// BUILDER SESSIONS — what an App Builder document mounts
// =============================================================================

/**
 * The dev session an App Builder document mounts, in the current workspace. A document opened by its
 * FOLDER is only ever the agent's open (builderDocKey), so it ALWAYS gets an agent-opened session, fresh or
 * restored with the workspace after a page reload or a team switch, whether or not the folder's in-memory
 * record (holdAgentOpenedBuilder) is there: held, linking the folder's last approved build when there is
 * one, building from the files only through an approval (the folder's boot approval, a live turn's
 * catch-up, the user's own Approve and run, approveByUser, or the approval kept with the document when the
 * files are exactly what it let run, restoreSaved). Every other document gets the user's default, which
 * re-renders on every save.
 *
 * @param opts.byFolder - Whether the document names its folder (`tool:apps/<slug>/<folder>`, builderDocKey)
 *   and the user has not made that builder theirs (approveByUser) yet.
 * @param opts.holdAgentChanges - Whether the session this one replaces held the agent's changes
 *   (holdsAgentChanges); the new one holds them too until the user's Approve and run. Ignored when `byFolder`.
 * @param opts.saved - The approval slot of a document opened by folder (documentApprovalSlot), made the
 *   user's or not; absent for a document opened by id.
 */
export function builderSession(client: RocketRideClient, appId: string, folder: string, appName: string, opts: { byFolder: boolean; holdAgentChanges?: boolean; saved?: ApprovalSlot }): WebDevSession {
	return new WebDevSession(client, appId, folder, appName, opts.byFolder ? { agentOpened: true, saved: opts.saved } : { holdAgentChanges: opts.holdAgentChanges === true, saved: opts.saved });
}
