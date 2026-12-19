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
// WORKSPACE — Rocket Builder's workspace service (composition root)
// =============================================================================

/**
 * Everything HOST-SPECIFIC about Rocket Builder's view of the RocketRide
 * cloud workspace lives here:
 *
 *   - the root table: the three store roots (apps/ nodes/ pipelines/) and
 *     their translation to the store's physical layout (.projects/.appdev,
 *     .projects/.nodes, loose .pipe files at the .projects root), plus the
 *     read-only .rocketride/, served from the server's guide bundle and
 *     never written to the store,
 *   - the CachedVfs backend enforcing the structural rules (roots are
 *     protected, entities never change kind by renaming) and announcing
 *     every mutation on the shell event bus,
 *   - createWorkspace() — the COMPOSITION ROOT: RocketApp's bootstrap builds
 *     the one Workspace service (staged view + CommitPolicy) with the real
 *     mode and awaits staging rehydration before any consumer renders,
 *   - WORKSPACE_GUIDE — the instructions rocket-ui passes into the shared
 *     FilesystemTools constructor so the LLM knows what the tree contains,
 *   - WorkspaceTools — rocket-ui's own toolkit (the list_workspace entity
 *     inventory). The guide + toolkit are the agent-loop library (consumed
 *     when the in-app agent lands), not dead code.
 *
 * The agent is assembled as:
 *   new FilesystemTools(getWorkspaceVfs(), WORKSPACE_GUIDE)
 *   new WorkspaceTools()
 */

import { CachedVfs, getClient } from 'shell';
import type { IVirtualFileSystem, RocketRideClient, WorkspaceBinding } from 'shell';
import { emitFsChange } from 'shared/utils/fsNotify';
import { StagedFileSystem } from 'shared/modules/vfs/stagedFileSystem';
import { StagingStore } from 'shared/modules/vfs/staging';
import { CommitPolicy } from 'shared/modules/vfs/commitPolicy';
import type { IWorkspaceFileSystem } from 'shared/modules/vfs/vfsTypes';
import { ROCKETRIDE_ROOT } from 'shared/modules/vfs/referenceTree';
import type { ReferenceTree } from 'shared/modules/vfs/referenceTree';
import { loadRocketRideReference } from './referenceFiles';
import { editorControl } from '../../../agent/editorControls';

// =============================================================================
// CONSTANTS — physical layout (mirrors appdev/appStore.ts)
// =============================================================================

/** Physical root of the cloud workspace in the user's store tree. */
const PROJECTS_DIR = '.projects';
/** Physical subdirectory holding app projects. */
const APPDEV_DIR = '.appdev';
/** Physical subdirectory holding node packages. */
const NODES_DIR = '.nodes';

/** Directories the VFS never walks (platform-owned build trees). */
const SKIP_DIRS = ['node_modules', 'dist', 'build', '.git'];

/** The store's mkdir sentinel — never surfaced to the agent. */
const DIR_MARKER = '.dirmarker';

/**
 * The bus origin stamped when a view caller passes none. Callers that need
 * echo suppression (dev sessions) or attribution (the agent) pass their own
 * identity through the view's origin parameter.
 */
const DEFAULT_WRITE_ORIGIN = 'workspace';

/** The longest a scope switch waits to learn whether a kept workspace's staged state is still current. */
export const STAGING_CHECK_TIMEOUT_MS = 10_000;

// =============================================================================
// SCOPE — whose store tree the workspace is rooted in
// =============================================================================

/**
 * The storage scope of the workspace tree. 'team' roots every mount in the
 * development team's shared file area (teams/<id>/files/...) so the whole
 * team reads and writes ONE source tree; 'user' is the caller's private
 * store — the pre-team behavior and the fallback when no valid dev team
 * exists (devTeam unset, or orphaned by an org switch).
 */
export type WorkspaceScope = { kind: 'user' } | { kind: 'team'; teamId: string };

/**
 * The active scope. Set by createWorkspace() before the first path
 * translation; 'user' until then so pre-bootstrap translations (none are
 * expected) fail safe into the caller's own tree rather than a team's. Only
 * the raw binary reads and bus adoption follow it; a workspace backend keeps
 * the scope it was built for.
 */
let activeScope: WorkspaceScope = { kind: 'user' };

/** Team ids ride inside store paths — allow only plain id characters. */
const SAFE_TEAM_ID = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;

/**
 * The store-path prefix of a scope: the team's id root '=team/<tid>/'
 * (plan 2.5; resolved and authorized server-side by team membership), or ''
 * for the caller's own tree.
 *
 * @returns The prefix every physical path translation applies.
 */
function scopePrefix(scope: WorkspaceScope): string {
	return scope.kind === 'team' ? `=team/${scope.teamId}/` : '';
}


/**
 * Maps a scope-relative physical path (e.g. '.projects/.appdev/foo') to the
 * full store path in a scope, the ACTIVE one unless told. The escape hatch
 * for the few raw binary reads that bypass the view (appStore.appPath) —
 * everything else goes through toStorePath.
 *
 * @param rel - The scope-relative physical path.
 * @param scope - The scope to translate into (default: the active one).
 * @returns The full store path.
 */
export function toScopedStorePath(rel: string, scope: WorkspaceScope = activeScope): string {
	return `${scopePrefix(scope)}${rel}`;
}

/**
 * The staging namespace segment of a scope: staged-but-uncommitted state is
 * a property of (user, host app, SCOPE) — the layers staged against one
 * team's tree must never rehydrate into another team's (or the user's own)
 * workspace. '' keeps the user tree's staging at its pre-team path, so
 * existing staged state survives this change.
 *
 * @param scope - The workspace scope.
 * @returns The extra path segment for the StagingStore ('' for user scope).
 */
export function stagingScopeKey(scope: WorkspaceScope): string {
	return scope.kind === 'team' ? `team-${scope.teamId}` : '';
}

/**
 * The Documents binding of a scope. The shell keeps one appState for every
 * team, so a team's tabs, with their unsaved pipelines, go in a slot of
 * their own: another team must not open them, and could save them over its
 * own files. The user scope keeps the top level, where its tabs always were.
 *
 * @param scope - The workspace scope.
 * @param binding - The shell's appState binding.
 * @returns The binding Documents persists through.
 */
export function documentsBinding(scope: WorkspaceScope, binding: WorkspaceBinding): WorkspaceBinding {
	if (scope.kind === 'user') return binding;
	const slot = stagingScopeKey(scope);
	const slotOf = (appState: Record<string, unknown>): Record<string, unknown> => (appState[slot] as Record<string, unknown> | undefined) ?? {};
	return {
		...binding,
		appState: slotOf(binding.appState),
		updateAppState: (update) => binding.updateAppState((prev) => ({ ...prev, [slot]: update(slotOf(prev)) })),
	};
}

/**
 * Resolves the workspace scope from the connected identity: the account's
 * development team, honored ONLY while it names a team of the active org
 * (after an org switch devTeam can point into the previous org). Anything
 * else falls back
 * to the user's private tree, never to an arbitrary team.
 *
 * @param auth - The ConnectResult identity (null while unauthenticated).
 * @returns The scope the workspace should be rooted in.
 */
export function resolveWorkspaceScope(auth: { devTeam?: string; organization?: { teams?: Array<{ id: string }> } | null } | null): WorkspaceScope {
	const devTeam = auth?.devTeam;
	if (!devTeam || !SAFE_TEAM_ID.test(devTeam)) return { kind: 'user' };
	const teams = auth?.organization?.teams ?? [];
	if (!teams.some((t) => t.id === devTeam)) return { kind: 'user' };
	return { kind: 'team', teamId: devTeam };
}

// =============================================================================
// ROOTS — the workspace's top-level folders <-> physical store paths
// =============================================================================

/** How a top-level folder is served: a directory in the user's store, or a read-only reference tree. */
type RootSpec = { readonly kind: 'store'; readonly dir: string } | { readonly kind: 'reference'; readonly load: () => Promise<ReferenceTree> };

/**
 * The workspace's top-level folders in display order: three store roots (scope-relative physical
 * directories), then the read-only reference root served from the server. Listing, parsing, store
 * translation, bus mapping and refusal messages all derive from this table.
 */
const ROOTS = {
	apps: { kind: 'store', dir: `${PROJECTS_DIR}/${APPDEV_DIR}` },
	nodes: { kind: 'store', dir: `${PROJECTS_DIR}/${NODES_DIR}` },
	pipelines: { kind: 'store', dir: PROJECTS_DIR },
	[ROCKETRIDE_ROOT]: { kind: 'reference', load: loadRocketRideReference },
} as const satisfies Record<string, RootSpec>;

type RootName = keyof typeof ROOTS;
/** A top-level folder backed by the store. */
type StoreRoot = { [K in RootName]: (typeof ROOTS)[K]['kind'] extends 'store' ? K : never }[RootName];

/** A path under a store root: the only input toStorePath takes. */
type WritablePath = { readonly kind: 'store'; readonly root: StoreRoot; readonly rest: string };
/** A path under the read-only reference root. */
type ReferencePath = { readonly kind: 'reference'; readonly root: Exclude<RootName, StoreRoot>; readonly rest: string };

/** Every root name, in display order. */
const ROOT_NAMES = Object.keys(ROOTS) as RootName[];

function isStoreRoot(name: RootName): name is StoreRoot {
	return ROOTS[name].kind === 'store';
}

/** The store roots, in display order. */
const STORE_ROOTS = ROOT_NAMES.filter(isStoreRoot);

/** The store roots, deepest directory first, so a nested root wins over the one that holds it. */
const STORE_ROOTS_DEEPEST_FIRST = [...STORE_ROOTS].sort((a, b) => ROOTS[b].dir.length - ROOTS[a].dir.length);

/** Names folders for a message, e.g. 'apps/, nodes/ or pipelines/'. */
function folderList(names: readonly string[], last: 'and' | 'or'): string {
	const folders = names.map((name) => `${name}/`);
	return folders.length > 1 ? `${folders.slice(0, -1).join(', ')} ${last} ${folders[folders.length - 1]}` : folders.join('');
}

/** Where changes may go, for refusal messages. */
const WRITABLE_FOLDERS = folderList(STORE_ROOTS, 'or');

/**
 * Parses a workspace path against the root table. The generic tool layer has
 * already normalized separators; this refuses a '.' or '..' name, which the
 * Explorer's rename and create can type, and enforces what is specific to
 * THIS tree.
 *
 * @param raw - A normalized workspace path.
 * @param allowRoot - Whether '' (the workspace root) is acceptable.
 * @returns The parsed path, or null for the root.
 */
function parsePath(raw: string): WritablePath | ReferencePath;
function parsePath(raw: string, allowRoot: true): WritablePath | ReferencePath | null;
function parsePath(raw: string, allowRoot = false): WritablePath | ReferencePath | null {
	const cleaned = String(raw ?? '').replace(/^\/+|\/+$/g, '');
	if (!cleaned) {
		if (allowRoot) return null;
		throw new Error(`A path inside ${WRITABLE_FOLDERS} is required.`);
	}
	const segments = cleaned.split('/').filter((s) => s.length > 0);
	if (segments.some((s) => s === '.' || s === '..')) throw new Error(`A path may not hold a '.' or '..' name: '${cleaned}'`);
	// step: the first segment must be one of the roots
	const root = segments[0] as RootName;
	if (!ROOT_NAMES.includes(root)) {
		throw new Error(`Unknown root '${segments[0]}' — the workspace has exactly ${folderList(ROOT_NAMES, 'and')}.`);
	}
	const rest = segments.slice(1);
	if (!isStoreRoot(root)) return { kind: 'reference', root, rest: rest.join('/') };
	// step: entries directly under a store root may not be dot-named (they
	// would collide with the physical dot-directories the mapping hides)
	if (rest.length > 0 && rest[0].startsWith('.')) {
		throw new Error(`Names directly under ${root}/ may not start with '.': '${rest[0]}'`);
	}
	return { kind: 'store', root, rest: rest.join('/') };
}

/**
 * The store-side parse of a path: the one way to a WritablePath, so a
 * reference path can never become a store write. The staged view runs it
 * before every mutation as its read-only rule.
 *
 * @param path - A normalized workspace path.
 * @throws "<root>/ is read-only reference. Write under apps/, nodes/ or pipelines/." for a reference root, and parsePath's errors.
 */
function writablePath(path: string): WritablePath {
	const parsed = parsePath(path);
	if (parsed.kind === 'reference') throw new Error(`${parsed.root}/ is read-only reference. Write under ${WRITABLE_FOLDERS}.`);
	return parsed;
}

/**
 * Whether the workspace accepts changes to a path: writablePath's rule as a
 * yes or no.
 *
 * @returns False for the read-only reference root and paths outside the roots.
 */
export function isWritable(path: string): boolean {
	try {
		writablePath(path);
		return true;
	} catch {
		return false;
	}
}

/**
 * Maps a store path to its physical store path in a scope.
 *
 * @returns The store-relative physical path.
 */
function toStorePath(wp: WritablePath, scope: WorkspaceScope): string {
	const dir = ROOTS[wp.root].dir;
	return `${scopePrefix(scope)}${wp.rest ? `${dir}/${wp.rest}` : dir}`;
}

/**
 * The full store path of a writable workspace path in the active scope, for
 * the few raw reads that bypass the view (the pipeline packer reads committed
 * bytes): 'pipelines/x.pipe' is '.projects/x.pipe', 'apps/a/x.pipe' is
 * '.projects/.appdev/a/x.pipe'.
 *
 * @param path - A workspace path under apps/, nodes/ or pipelines/.
 * @returns The full store path.
 * @throws For the read-only reference root and paths outside the roots (writablePath's errors).
 */
export function workspaceStorePath(path: string): string {
	return toStorePath(writablePath(path), activeScope);
}

/**
 * Translates a PHYSICAL store path (as announced on the shell notification
 * bus) into its virtual workspace path — THE one physical→virtual
 * translation point. Bus consumers (cross-page change adoption) call this
 * instead of comparing store prefixes themselves; everything else in the
 * app speaks virtual paths only.
 *
 * @param storePath - The store-relative path from an onFsChange event.
 * @returns The virtual path ('apps/...', 'nodes/...', 'pipelines/...'),
 *          or null when the path lies outside the store roots (other
 *          dot-trees like .agents, unrelated store areas).
 */
export function storePathToVirtual(storePath: string): string | null {
	let p = String(storePath ?? '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
	// step: paths from another scope are NOT this workspace's content — a
	// user-tree event while the workspace is team-rooted (or vice versa)
	// must not be adopted into the virtual tree.
	const prefix = scopePrefix(activeScope);
	if (prefix) {
		if (!p.startsWith(prefix)) return null;
		p = p.slice(prefix.length);
	} else if (p.startsWith('@') || p.startsWith('=')) {
		// Any root ('@me', '@<team>', '=team/<tid>', ...) is another scope:
		// under the own tree no entry may start with either sigil
		return null;
	}
	for (const root of STORE_ROOTS_DEEPEST_FIRST) {
		const dir = ROOTS[root].dir;
		if (p === dir) return root;
		if (!p.startsWith(`${dir}/`)) continue;
		const rest = p.slice(dir.length + 1);
		// step: a dot-named first segment is never workspace content: another
		// root's physical folder, a store dot-tree (.agents, .staging), or a
		// name parsePath refuses
		return rest.startsWith('.') ? null : `${root}/${rest}`;
	}
	return null;
}

/**
 * The connected client, or a loud failure — the workspace tree is only
 * reachable from connected UI, so a missing client is a wiring bug.
 *
 * @returns The shared RocketRideClient.
 */
function requireClient(): RocketRideClient {
	const client = getClient();
	if (!client) throw new Error('No connected client — the agent workspace needs the shell connection.');
	return client;
}

/**
 * Lists one physical directory as agent-visible entries: the mkdir sentinel
 * vanishes, and at the pipelines root the physical dot-directories (which
 * ARE the other store roots) vanish too.
 *
 * @param client - The connected client.
 * @param wp - The store directory being listed.
 * @returns Entries with name and type.
 */
async function listPhysicalDir(client: RocketRideClient, wp: WritablePath, scope: WorkspaceScope): Promise<Array<{ name: string; type: 'file' | 'dir' }>> {
	const { entries } = await client.fsListDir(toStorePath(wp, scope));
	return entries
		.filter((e) => {
			if (e.name === DIR_MARKER) return false;
			// step: the pipelines root is the .projects root — hide its dot-dirs
			if (wp.root === 'pipelines' && wp.rest === '' && e.name.startsWith('.')) return false;
			return true;
		})
		.map((e) => ({ name: e.name, type: e.type }));
}

// =============================================================================
// BACKEND + VFS — the workspace tree all builders and the agent share
// =============================================================================

/**
 * Lists one workspace folder as the store holds it, skipping nothing: the
 * workspace's CachedVfs never walks SKIP_DIRS (node_modules, dist, build,
 * .git), so its view lists those folders as empty. The agent's file tools
 * use this for their `.env` check of a folder move or delete there
 * (AgentHost.listStored). Staged changes not yet committed are not in it.
 *
 * @param ws - The workspace whose scope the path translates into.
 * @param dir - A virtual workspace path.
 * @returns The folder's entries.
 * @throws When the store cannot list it.
 */
export function listStoredDir(ws: Workspace, dir: string): Promise<{ name: string; type: 'file' | 'dir' }[]> {
	return createWorkspaceBackend(ws.scope).list(dir);
}

/**
 * The CachedVfs backend: an IVirtualFileSystem keyed by VIRTUAL paths that
 * performs the root translation per call, serves the read-only reference
 * root from its tree, enforces the structural rules (protected roots, no
 * cross-root moves), and announces every mutation on the shell event bus.
 * Every store path translates into the scope the backend was built for, so
 * a call that outlives a team switch still lands in its own team's tree.
 *
 * @returns The workspace backend for a CachedVfs.
 */
function createWorkspaceBackend(scope: WorkspaceScope): IVirtualFileSystem {
	return {
		/** Lists one virtual directory ('' = the roots). */
		async list(dir: string): Promise<{ name: string; type: 'file' | 'dir' }[]> {
			const parsed = parsePath(dir, true);
			if (parsed === null) return ROOT_NAMES.map((name) => ({ name, type: 'dir' as const }));
			if (parsed.kind === 'store') return listPhysicalDir(requireClient(), parsed, scope);
			let tree: ReferenceTree;
			try {
				tree = await ROOTS[parsed.root].load();
			} catch (err) {
				// step: an empty folder, not a throw — the tree walk lists every
				// folder in one pass, so a throw here would empty the whole
				// workspace. A read retries the load and shows the error.
				console.log(`[workspace] ${err instanceof Error ? err.message : String(err)}`);
				return [];
			}
			return tree.list(parsed.rest);
		},
		/** Reads one file as UTF-8 text; a reference file comes from its tree. */
		async read(path: string): Promise<unknown> {
			const parsed = parsePath(path);
			if (parsed.kind === 'reference') return (await ROOTS[parsed.root].load()).read(parsed.rest);
			return requireClient().fsReadString(toStorePath(parsed, scope));
		},
		/**
		 * Batch text read via the store's native fsReadMany (one round trip
		 * per 256 paths instead of one per file); reference files come from
		 * their tree. Same text contract as read(); unreadable entries are
		 * omitted.
		 */
		async readMany(paths: string[]): Promise<Record<string, unknown>> {
			const out: Record<string, unknown> = {};
			const stored: Array<{ path: string; storePath: string }> = [];
			for (const path of paths) {
				const parsed = parsePath(path);
				if (parsed.kind === 'store') {
					stored.push({ path, storePath: toStorePath(parsed, scope) });
					continue;
				}
				try {
					out[path] = (await ROOTS[parsed.root].load()).read(parsed.rest);
				} catch {
					/* unreadable, or the bundle didn't load — omitted by contract */
				}
			}
			if (stored.length === 0) return out;
			const client = requireClient();
			const decoder = new TextDecoder();
			for (let i = 0; i < stored.length; i += 256) {
				const chunk = stored.slice(i, i + 256);
				const results = await client.fsReadMany(chunk.map((s) => s.storePath));
				results.forEach((entry, idx) => {
					if (entry.ok && entry.data) out[chunk[idx].path] = decoder.decode(entry.data);
				});
			}
			return out;
		},
		/** Writes one file as UTF-8 text and announces the change. */
		async write(path: string, content: unknown, origin?: string): Promise<void> {
			const wp = writablePath(path);
			if (!wp.rest) throw new Error(`Cannot write to the ${wp.root}/ root.`);
			const storePath = toStorePath(wp, scope);
			await requireClient().fsWriteString(storePath, String(content));
			emitFsChange(storePath, origin ?? DEFAULT_WRITE_ORIGIN);
		},
		/** Renames within one root and announces both ends. */
		async rename(oldPath: string, newPath: string, origin?: string): Promise<void> {
			const from = writablePath(oldPath);
			const to = writablePath(newPath);
			if (!from.rest || !to.rest) throw new Error('Roots cannot be renamed.');
			// step: an app does not become a node by renaming
			if (from.root !== to.root) {
				throw new Error(`Cannot move between ${from.root}/ and ${to.root}/ — entities do not change kind by renaming.`);
			}
			const fromStore = toStorePath(from, scope);
			const toStore = toStorePath(to, scope);
			await requireClient().fsRename(fromStore, toStore);
			emitFsChange(fromStore, origin ?? DEFAULT_WRITE_ORIGIN);
			emitFsChange(toStore, origin ?? DEFAULT_WRITE_ORIGIN);
		},
		/** Deletes a file (or a directory recursively) and announces it. */
		async delete(path: string, origin?: string): Promise<void> {
			const wp = writablePath(path);
			if (!wp.rest) throw new Error(`Refusing to delete the ${wp.root}/ root.`);
			const client = requireClient();
			const storePath = toStorePath(wp, scope);
			// step: route by actual kind — the tool layer has already enforced
			// the explicit-recursive policy for directories
			const stat = await client.fsStat(storePath);
			if (stat.type === 'dir') await client.fsRmdir(storePath, true);
			else await client.fsDelete(storePath);
			emitFsChange(storePath, origin ?? DEFAULT_WRITE_ORIGIN);
		},
		/** Creates a directory and announces it. */
		async mkdir(path: string, origin?: string): Promise<void> {
			const wp = writablePath(path);
			if (!wp.rest) throw new Error(`The ${wp.root}/ root already exists.`);
			const storePath = toStorePath(wp, scope);
			await requireClient().fsMkdir(storePath);
			emitFsChange(storePath, origin ?? DEFAULT_WRITE_ORIGIN);
		},
	};
}

/**
 * The workspace service: the ONE staged view every consumer shares (the
 * builders register their editor overlays on it, the agent's
 * FilesystemTools is constructed with it, the sidebar lists through it)
 * plus the CommitPolicy that owns its mode.
 */
export interface Workspace {
	/** The staged view — all reads/writes go through it. */
	view: StagedFileSystem;
	scope: WorkspaceScope;
	/** The scope's key: '' for the user's own tree, 'team-<id>' for a team's. */
	scopeKey: string;
	/** The single mode owner (autoCommit setting → setMode). */
	policy: CommitPolicy;
	/**
	 * True when the autoCommit=true setting could NOT be applied at boot
	 * because rehydration restored pending changes — the workspace runs in
	 * manual mode until the host prompts commit / discard / stay.
	 */
	pendingBlocksAuto: boolean;
}

/** The composition-root singleton — built once at app bootstrap. */
let workspace: Workspace | null = null;
/** In-flight creation, so concurrent bootstrap calls share one build. */
let workspaceBuild: Promise<Workspace> | null = null;
/** The scope key the current build was rooted in ('' = user scope). */
let builtScopeKey: string | null = null;
/**
 * Every workspace built in this document, by scope key, with its staging
 * store. Going back to a scope reuses its workspace, since a call from before
 * the switch can still stage into it; a second workspace over the same
 * staging namespace would rewrite the manifest without that change.
 */
const builtByScope = new Map<string, { ws: Workspace; staging: StagingStore }>();

/**
 * Parks an outgoing workspace before a scope switch: every dirty editor
 * buffer is STAGED (never committed — write-through is disabled first, so
 * auto mode cannot silently flush unsaved edits to the outgoing tree), and
 * the staged layers persist into the OUTGOING scope's namespace. Returning
 * to that scope later rehydrates everything exactly as left; restored
 * pending state then refuses auto mode via the existing boot prompt. A
 * canvas's unsaved pipeline is not among them: Documents is torn down
 * first and keeps it in the scope's own slot (documentsBinding).
 *
 * Runs while the outgoing scope is still active — the writes must
 * translate against the tree they belong to.
 *
 * @param outgoing - The workspace being torn down.
 * @returns What could not be kept (F62): the dirty paths neither saved nor staged, and whether parking itself failed; null when everything was kept.
 */
async function stashForScopeSwitch(outgoing: Workspace): Promise<ScopeSwitchLoss | null> {
	const view = outgoing.view;
	const lost: string[] = [];
	try {
		void view.setWriteThrough(false);
		for (const path of view.dirtyPaths()) {
			// step: an editor saves its own buffer, so it knows the version the write took and shows no
			// "changed outside this editor" on return. A refused save falls back to staging the buffer
			const editors = editorControl(view, path);
			if (editors && (await editors.save(() => {}).then(() => true, () => false))) continue;
			try {
				// step: read serves the dirty overlay (the live buffer) — the
				// write stages it with its base hash captured for the commit gate
				const content = await view.read(path);
				await view.write(path, content, 'scope-switch');
			} catch (err) {
				// A single unstageable buffer must not strand the switch; the
				// person is told which file was lost (F62, the host's notice)
				console.log(`[workspace] scope switch: failed to stage dirty buffer '${path}' — its unsaved content is lost:`, err);
				lost.push(path);
			}
		}
	} catch (err) {
		console.log('[workspace] scope switch: failed to park the outgoing workspace:', err);
		return { paths: lost, parkFailed: true };
	}
	return lost.length > 0 ? { paths: lost, parkFailed: false } : null;
}

/** What a scope switch could not keep of the outgoing workspace's unsaved buffers (F62). */
export interface ScopeSwitchLoss {
	/** The dirty paths that could be neither saved nor staged, in the order they were tried. */
	paths: string[];
	/** True when parking the outgoing workspace failed outright, so unsaved buffers beyond `paths` may be lost too. */
	parkFailed: boolean;
}

/**
 * What the scope switches lost and the person has not dismissed yet (F62). It lives here, outside any
 * component, until the notice is dismissed: a host that cannot show it yet (the developer-id gate in
 * front of the workspace) or unmounts before it is dismissed (a shell app switch) finds it again.
 */
let pendingScopeSwitchLoss: ScopeSwitchLoss | null = null;

/**
 * Adds a switch's loss to one not dismissed yet, so two switches in quick succession never drop a
 * notice: the paths of both (each once, in order), `parkFailed` if either failed outright; a clean
 * switch (null) leaves the pending loss as it is.
 *
 * @param pending - The loss not dismissed yet, or null.
 * @param next - What the latest switch could not keep, or null.
 * @returns The loss to hold, or null when neither lost anything.
 */
export function mergeScopeSwitchLoss(pending: ScopeSwitchLoss | null, next: ScopeSwitchLoss | null): ScopeSwitchLoss | null {
	if (!pending) return next;
	if (!next) return pending;
	return { paths: [...new Set([...pending.paths, ...next.paths])], parkFailed: pending.parkFailed || next.parkFailed };
}

/**
 * What the scope switches lost and the person has not dismissed yet, for the host to show (F62). Reading
 * it changes nothing: it stays until dismissScopeSwitchLoss.
 *
 * @returns The loss, or null when nothing is pending.
 */
export function peekScopeSwitchLoss(): ScopeSwitchLoss | null {
	return pendingScopeSwitchLoss;
}

/**
 * The person dismissed the notice showing `shown`: what it showed is done with. A loss reported after
 * it was shown stays pending, so the next notice shows it.
 *
 * @param shown - The loss the dismissed notice showed.
 */
export function dismissScopeSwitchLoss(shown: ScopeSwitchLoss): void {
	pendingScopeSwitchLoss = lossAfterDismiss(pendingScopeSwitchLoss, shown);
}

/**
 * What stays pending once the notice showing `shown` is dismissed: the paths it did not show, and a park
 * failure it did not report.
 *
 * @param pending - The loss pending now.
 * @param shown - The loss the dismissed notice showed.
 * @returns The loss still to show, or null.
 */
export function lossAfterDismiss(pending: ScopeSwitchLoss | null, shown: ScopeSwitchLoss): ScopeSwitchLoss | null {
	if (!pending) return null;
	const seen = new Set(shown.paths);
	const paths = pending.paths.filter((path) => !seen.has(path));
	const parkFailed = pending.parkFailed && !shown.parkFailed;
	return paths.length > 0 || parkFailed ? { paths, parkFailed } : null;
}

/**
 * The sentence that tells the person what a scope switch lost, naming the files.
 *
 * @param loss - What the switch could not keep.
 * @returns The sentence.
 */
export function scopeSwitchLossMessage(loss: ScopeSwitchLoss): string {
	const shown = loss.paths.slice(0, 5);
	const more = loss.paths.length - shown.length;
	const names = shown.join(', ') + (more > 0 ? ` and ${more} more` : '');
	if (loss.paths.length === 0) return 'Unsaved changes may have been lost when the workspace switched: they could not be kept.';
	const files = loss.paths.length === 1 ? '1 unsaved file' : `${loss.paths.length} unsaved files`;
	const tail = loss.parkFailed ? ' Other unsaved changes may have been lost too.' : '';
	return `${files} could not be kept when the workspace switched and ${loss.paths.length === 1 ? 'its' : 'their'} changes are lost: ${names}.${tail}`;
}

/**
 * Reopens the workspace of a scope the user switched away from and back to,
 * keeping its staged layers. Its cache is dropped and its tree walked again,
 * since nothing kept them current while another scope was active.
 *
 * @param kept - The scope's workspace from before.
 * @returns The workspace service, ready for its first read.
 */
async function reopenWorkspace(kept: Workspace, autoCommit: boolean, walkLimitMs?: number): Promise<Workspace> {
	const view = kept.view;
	const failed = (err: unknown): void => {
		console.log('[workspace] scope switch: re-walking the tree failed:', err);
	};
	if (walkLimitMs === undefined) {
		view.invalidate();
		await view.refresh().catch(failed);
	} else {
		// step: the server was not answering: the switch waits for the re-walk only up to the
		// limit. Until a fresh listing lands, the tree is the one this workspace had (refresh swaps it
		// in whole) and cached contents are kept, not cleared. When the walk completes it adopts the
		// fresh tree and the kept contents are cleared, so the next read of each file takes the
		// server's copy instead of one cached before the switch
		const walked = view.refresh().then(() => view.invalidate(), failed);
		let timer: ReturnType<typeof setTimeout> | undefined;
		const limit = new Promise<void>((resolve) => {
			timer = setTimeout(resolve, walkLimitMs);
		});
		await Promise.race([walked, limit]).finally(() => clearTimeout(timer));
	}
	const pendingBlocksAuto = autoCommit && view.hasPendingChanges();
	const effectiveAuto = autoCommit && !pendingBlocksAuto;
	if (effectiveAuto) void view.setWriteThrough(true);
	return { ...kept, policy: new CommitPolicy(view, effectiveAuto), pendingBlocksAuto };
}

/**
 * Builds the workspace service: backend + CachedVfs + StagedFileSystem +
 * StagingStore + CommitPolicy. Called ONCE from RocketApp's bootstrap,
 * BEFORE any consumer renders; later calls (React remount of the bootstrap
 * effect) return the existing instance — the workspace lives for the
 * document, not the component.
 *
 * The real mode is applied here, not flipped later by consumers: the view
 * rehydrates persisted staged layers first (reads before that resolve
 * would see un-staged base state), and only THEN can autoCommit=true be
 * honored — restored pending changes refuse auto mode (never a silent
 * flush), reported via `pendingBlocksAuto` for the host's prompt.
 *
 * @param options.hostAppId - The hosting app's id (staging namespace).
 * @param options.autoCommit - The host's autoCommit setting value.
 * @returns The workspace service, ready for its first read.
 */
export function createWorkspace(options: { hostAppId: string; autoCommit: boolean; scope?: WorkspaceScope }): Promise<Workspace> {
	const scope = options.scope ?? { kind: 'user' as const };
	const scopeKey = stagingScopeKey(scope);
	// step: same scope — the existing (or in-flight) build IS the workspace;
	// remounts of the bootstrap effect land here.
	if (workspaceBuild && builtScopeKey === scopeKey) return workspaceBuild;

	// A DIFFERENT scope: park the outgoing workspace (stage dirty buffers
	// into ITS namespace while ITS translation is still active), then build
	// fresh against the new tree or reopen the one built before. Chained
	// through workspaceBuild so a consumer arriving mid-switch awaits the
	// finished switch, never a half-torn-down view.
	const outgoing = workspaceBuild;
	builtScopeKey = scopeKey;
	const build = (async () => {
		if (outgoing) {
			const old = await outgoing.catch(() => null);
			// step: what could not be kept is held for the host to show (F62), added to what an earlier
			// switch lost and the host has not taken yet
			if (old) pendingScopeSwitchLoss = mergeScopeSwitchLoss(pendingScopeSwitchLoss, await stashForScopeSwitch(old));
		}
		// step: the scope roots EVERY path translation — set only after the
		// outgoing workspace is parked, before the first read fires. The
		// parked view must not stay reachable once the scope flips (its
		// reads would translate through the NEW prefix), so getWorkspace()
		// fails loudly until this build finishes.
		workspace = null;
		activeScope = scope;
		// step: not when another tab changed the scope's staged state
		// meanwhile (proven); the kept layers would erase it. When it cannot
		// be told in time (the server not answering), the kept workspace is
		// reopened with all its layers, its store unverified, so its next
		// save writes only over the manifest it last saw: a rebuild
		// would need the same unanswered server
		const kept = builtByScope.get(scopeKey);
		if (kept) {
			const current = await kept.staging.checkCurrent(STAGING_CHECK_TIMEOUT_MS);
			if (current !== 'changed') {
				if (current === 'unknown') kept.staging.markUnverified();
				workspace = await reopenWorkspace(kept.ws, options.autoCommit, current === 'unknown' ? STAGING_CHECK_TIMEOUT_MS : undefined);
				return workspace;
			}
		}
		const base = new CachedVfs(createWorkspaceBackend(scope), { skipDirs: SKIP_DIRS });
		// step: staged until rehydration settles — write-through cannot be
		// decided before the restored pending state is known. Staging is
		// namespaced per scope: each team's (and the user tree's) pending
		// state rehydrates only into its own workspace.
		const staging = new StagingStore(options.hostAppId, scopeKey);
		const view = new StagedFileSystem(base, staging, {
			writeThrough: false,
			// step: the read-only rule — a change to .rocketride/ (or outside
			// the roots) is refused before it stages, in both modes
			assertWritable: writablePath,
			// step: staged mutations announce on the SAME bus as physical
			// writes — manual mode's saves reach every onFsChange consumer
			// (dev preview, rescans) exactly like write-through saves do.
			// Write-through delegates to the backend, which announces itself.
			// Either way the path is in this workspace's scope, even after a
			// team switch.
			onMutate: (p, origin) => emitFsChange(toStorePath(writablePath(p), scope), origin ?? DEFAULT_WRITE_ORIGIN),
		});
		await view.whenReady();
		const pendingBlocksAuto = options.autoCommit && view.hasPendingChanges();
		const effectiveAuto = options.autoCommit && !pendingBlocksAuto;
		if (effectiveAuto) void view.setWriteThrough(true);
		const policy = new CommitPolicy(view, effectiveAuto);
		workspace = { view, scope, scopeKey, policy, pendingBlocksAuto };
		builtByScope.set(scopeKey, { ws: workspace, staging });
		return workspace;
	})();
	// step: a failed build must not stay memoized — clear the cache (only
	// while this build is still the current one) so the next call retries.
	build.catch(() => {
		if (workspaceBuild === build) {
			workspaceBuild = null;
			builtScopeKey = null;
		}
	});
	workspaceBuild = build;
	return build;
}

/**
 * The workspace service, or a loud failure — consumers run strictly after
 * RocketApp's bootstrap created it, so a miss is a wiring bug.
 *
 * @returns The workspace service.
 */
export function getWorkspace(): Workspace {
	if (!workspace) throw new Error('Workspace not created — createWorkspace() must run at app bootstrap before any consumer.');
	return workspace;
}

/**
 * The shared workspace view, as the plain view contract.
 *
 * @returns The staged view.
 */
export function getWorkspaceVfs(): IWorkspaceFileSystem {
	return getWorkspace().view;
}

/**
 * The staged view with its staging surface exposed (commit / rollback /
 * changedPaths) — for the pending-changes UI and the commit policy.
 *
 * @returns The staged view.
 */
export function getStagedWorkspace(): StagedFileSystem {
	return getWorkspace().view;
}

// =============================================================================
// BYTES — the raw escape hatch beside the text-only view
// =============================================================================

/**
 * Reads one workspace file as bytes, straight from the store: the view's
 * content contract is text (vfsTypes), so images — icons, README assets —
 * come through here. Null when the file is absent or over `maxBytes`.
 *
 * @param path - The virtual path ('apps/...', 'pipelines/...').
 * @param maxBytes - The size cap.
 * @param scope - The scope to read in (default: the active one; a dev session passes its own).
 * @returns The bytes, or null.
 */
export async function readWorkspaceBytes(path: string, maxBytes: number, scope: WorkspaceScope = activeScope): Promise<Uint8Array | null> {
	// step: the reference root is served from the app, never the store
	const parsed = parsePath(path);
	if (parsed.kind === 'reference') return null;
	const [entry] = await requireClient().fsReadMany([toStorePath(parsed, scope)]);
	if (!entry?.ok || !entry.data || entry.data.byteLength > maxBytes) return null;
	return entry.data;
}

/**
 * Writes one workspace file as bytes through the store's handle API (the
 * view stages strings only), records it in the view's inventory so the
 * Explorer lists it, and announces the change like a view write.
 *
 * Bytes bypass staging (stagedFileSystem: binary paths flow through in
 * write-through mode only), so the write is refused in manual mode: a byte
 * write there would land in the store at once, where Discard could not
 * take it back.
 *
 * @param path - The virtual path.
 * @param data - The bytes.
 * @param origin - The writer's identity for the change notification.
 */
export async function writeWorkspaceBytes(path: string, data: Uint8Array, origin?: string): Promise<void> {
	const wp = writablePath(path);
	if (!wp.rest) throw new Error(`Cannot write to the ${wp.root}/ root.`);
	const client = requireClient();
	// step: the workspace that is current when the write STARTS is the one
	// the write and the inventory update reach — a scope switch during the
	// write must not land or list this file in the new scope
	const { view, policy, scope } = getWorkspace();
	const storePath = toStorePath(wp, scope);
	if (policy.getMode() === 'manual') throw new Error(`Cannot write ${path}: binary files are written straight to the store, which manual commit mode cannot stage. Commit or discard pending changes and turn auto-commit on first.`);
	const { handle } = await client.fsOpen(storePath, 'w');
	try {
		await client.fsWrite(handle, data);
	} finally {
		await client.fsClose(handle, 'w');
	}
	view.invalidate(path);
	view.upsert(path, 'file');
	emitFsChange(storePath, origin ?? DEFAULT_WRITE_ORIGIN);
}

/**
 * Creates the folder chain above a path when it is not there yet (the
 * store does not create parents on write), through the view so the
 * Explorer learns of each folder.
 *
 * @param path - The virtual path of the file about to be written.
 */
export async function ensureWorkspaceParents(path: string): Promise<void> {
	const view = getWorkspaceVfs();
	const segments = path.split('/').filter((s) => s.length > 0);
	// step: the mount itself always exists; walk the folders under it
	for (let depth = 2; depth < segments.length; depth++) {
		const dir = segments.slice(0, depth).join('/');
		if ((await view.stat(dir)) === null) await view.mkdir(dir);
	}
}
