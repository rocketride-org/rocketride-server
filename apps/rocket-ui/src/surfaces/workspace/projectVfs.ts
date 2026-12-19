// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * projectVfs — {@link IVirtualFileSystem} adapter over the server project
 * store.
 *
 * Bridges the shell's VFS vocabulary (the one the stock SaveFileDialog
 * browses) onto the projectStore helpers, which prepend PROJECT_DIR and talk
 * to the server over the client's fs* methods. This is the browser host's
 * "RocketVFS" — the VS Code host provides its own adapter over the workspace
 * folder.
 */

import type { RocketRideClient, IVirtualFileSystem } from 'shell';
import { perView } from 'shared/modules/vfs/viewDocuments';
import { saveDocumentEditor } from '../../agent/editorControls';
import { getWorkspaceVfs, isWritable } from './vfs/workspace';

/** The workspace mount that holds pipelines; project-store paths are relative to it. */
const PIPELINES_MOUNT = 'pipelines';

/**
 * How a pipeline document's URI starts when its file is outside the pipelines
 * mount: the URI is the file's path relative to the mount, so a file at
 * `apps/x/pipelines/y.pipe` is `../apps/x/pipelines/y.pipe`. No path inside
 * the mount can start this way (the workspace refuses a '..' name), so the
 * URIs pipelines already had keep their meaning.
 */
const OUTSIDE_MOUNT = '../';

/** The project-store VFS, plus the workspace view's path versions (see IWorkspaceFileSystem). */
export interface ProjectVfs extends IVirtualFileSystem {
	/** Writes a pipeline, serialized as fsWriteJson does; `expect` is the version it was loaded at. */
	write(path: string, content: unknown, origin?: string, expect?: number): Promise<void>;
	readVersioned(path: string, opts?: { stored?: boolean }): Promise<{ content: unknown; version: number }>;
	version(path: string): number;
}

/**
 * The workspace view path of a pipeline document URI: a path under the
 * pipelines mount ('chat.pipe' is 'pipelines/chat.pipe'), or a file outside it
 * ('../apps/x/y.pipe' is 'apps/x/y.pipe'). Never throws: an editor computes it
 * while it renders.
 *
 * @param uri - The document URI, a path relative to the pipelines mount.
 * @returns The workspace path.
 */
export function pipelineViewPath(uri: string): string {
	const rel = uri.replace(/^\/+/, '');
	return rel.startsWith(OUTSIDE_MOUNT) ? rel.slice(OUTSIDE_MOUNT.length) : `${PIPELINES_MOUNT}/${rel}`;
}

/**
 * The pipeline document URI of a workspace path, the inverse of
 * {@link pipelineViewPath}: one file has one URI wherever it is opened from
 * (the Files explorer, the Pipelines pane, the agent), so it never opens as
 * two tabs. A file under pipelines/ keeps the URI it always had.
 *
 * @param path - The workspace path ('pipelines/chat.pipe', 'apps/x/y.pipe').
 * @returns The document URI.
 */
export function pipelineDocUri(path: string): string {
	const p = path.replace(/^\/+/, '');
	return p.startsWith(`${PIPELINES_MOUNT}/`) ? p.slice(PIPELINES_MOUNT.length + 1) : `${OUTSIDE_MOUNT}${p}`;
}

/**
 * The folder a new pipeline goes in, as a workspace path, from the
 * `rocketride.pipeBuilder.defaultPipelinePath` setting: VS Code's reading
 * (workspace-relative, its `${workspaceFolder}/` prefix dropped, `pipelines`
 * when unset or when it would leave the workspace). A value that names no
 * folder Rocket Builder can write (a bare name like `drafts`) is a folder
 * under pipelines/, where this host always put it, when the workspace can
 * write that folder too; otherwise (`.pipelines`: no name directly under a
 * root may start with '.') it is pipelines/ itself.
 *
 * @param setting - The setting's effective value.
 * @returns The workspace folder, e.g. 'pipelines'.
 */
export function defaultPipelineDir(setting: unknown): string {
	const raw = String(setting ?? '')
		.replace(/^\$\{workspaceFolder\}[/\\]?/, '')
		.replace(/\\/g, '/')
		.replace(/^\/+|\/+$/g, '');
	if (!raw || /^[a-zA-Z]:/.test(raw) || raw.split('/').some((s) => s === '' || s === '.' || s === '..')) return PIPELINES_MOUNT;
	if (isWritable(raw)) return raw;
	const underMount = `${PIPELINES_MOUNT}/${raw}`;
	return isWritable(underMount) ? underMount : PIPELINES_MOUNT;
}

/**
 * The workspace path a project VFS path stands for: a path under the
 * pipelines mount, or a file outside it (see {@link OUTSIDE_MOUNT}). A '.'
 * or '..' name anywhere else is refused, as the mount's lens refused it.
 *
 * @param path - A path relative to the pipelines mount.
 * @returns The workspace path.
 * @throws Error on a path that would climb out any other way.
 */
function viewPathOf(path: string): string {
	const p = String(path ?? '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
	const outside = p.startsWith(OUTSIDE_MOUNT);
	const rest = outside ? p.slice(OUTSIDE_MOUNT.length) : p;
	if (rest.split('/').some((s) => s === '.' || s === '..')) throw new Error(`Path traversal is not allowed: '${String(path)}'`);
	if (outside) return rest;
	return rest ? `${PIPELINES_MOUNT}/${rest}` : PIPELINES_MOUNT;
}

/** The newest pipeline write called through a project VFS, whether it landed, and the path's version when it did. */
interface PipelineWrite {
	text: string;
	landed: boolean;
	version?: number;
}

/**
 * The newest pipeline write called through a project VFS on each path of a
 * view. It lands once the view keeps it (the store in auto mode, the staging
 * store in manual mode); until then a reload would lose it.
 */
const pipelineWrites = perView<PipelineWrite>();

// =============================================================================
// FACTORY
// =============================================================================

/**
 * Builds a project-store VFS bound to the shared workspace view.
 *
 * Routes through the staged workspace (pipelines mount) so staged
 * (uncommitted) pipeline edits are what consumers see — paths stay
 * relative to the project-store root, and read/write keep the parsed-JSON
 * contract (fsReadJson/fsWriteJson shapes). This is the ONLY pipeline
 * file adapter: every pipeline read/write in the app goes through it. A
 * pipeline outside the mount (an app's own) is reached by its document URI,
 * `../<workspace path>` (pipelineDocUri).
 *
 * The client may be null (not connected yet) — operations then reject with
 * "Not connected", which consumers surface inline (e.g. the save dialog's
 * tree notice) instead of crashing.
 *
 * @param client - The connected RocketRide client, or null.
 * @returns A VFS whose paths are relative to the project-store root.
 */
export function createProjectVfs(client: RocketRideClient | null): ProjectVfs {
	/** Throws the standard not-connected error when no client exists. */
	const requireConnected = (): void => {
		if (!client) throw new Error('Not connected');
	};
	// step: the shared staged view; each path maps to its workspace path, under
	// the pipelines mount or (by its document URI) outside it
	const workspace = getWorkspaceVfs();

	return {
		// Directory listing, normalized to the VFS { name, type } shape.
		list: async (dir: string) => {
			requireConnected();
			return workspace.list(viewPathOf(dir));
		},
		// async so a requireConnected() failure REJECTS (the documented
		// contract) instead of throwing synchronously.
		read: async (path: string) => {
			requireConnected();
			return JSON.parse(String(await workspace.read(viewPathOf(path))));
		},
		write: async (path: string, content: unknown, origin?: string, expect?: number) => {
			requireConnected();
			const target = viewPathOf(path);
			// step: mirror fsWriteJson's serialization exactly
			const text = JSON.stringify(content, null, 2);
			const mine: PipelineWrite = { text, landed: false };
			pipelineWrites(workspace).set(target, mine);
			// step: the view counts the write's version when the write is called, so read it
			// before awaiting: mutations queued behind this one move the version meanwhile
			const writing = workspace.write(target, text, origin, expect);
			mine.version = workspace.version(target);
			await writing;
			mine.landed = true;
		},
		readVersioned: async (path: string, opts?: { stored?: boolean }) => {
			requireConnected();
			const { content, version } = await workspace.readVersioned(viewPathOf(path), opts);
			return { content: JSON.parse(String(content)), version };
		},
		version: (path: string) => workspace.version(viewPathOf(path)),
		rename: async (oldPath: string, newPath: string) => {
			requireConnected();
			await workspace.rename(viewPathOf(oldPath), viewPathOf(newPath));
		},
		// Files AND directories: the view routes by actual kind (folders
		// remove recursively at the backend).
		delete: async (path: string) => {
			requireConnected();
			await workspace.delete(viewPathOf(path));
		},
		mkdir: async (path: string) => {
			requireConnected();
			await workspace.mkdir(viewPathOf(path));
		},
	};
}

// =============================================================================
// DOCUMENTS — the pipeline tabs' adapter, and the canvas save
// =============================================================================

/** What a canvas save wrote, by Documents URI, while it asks Documents to mark the tab clean. */
const marking = new Map<string, string>();

/** The view version each pipeline object was read or saved at; Documents holds the object as it is. */
const loadedVersions = new WeakMap<object, number>();

/** The version a pipeline object Documents holds was read or saved at; undefined for content this page did not read or save. */
export function loadedVersion(content: unknown): number | undefined {
	return typeof content === 'object' && content !== null ? loadedVersions.get(content) : undefined;
}

/**
 * The content adapter Documents reads and writes pipeline tabs through: the project VFS with
 * Documents' lenient error contract. Reads take the stored pipeline past every unsaved buffer and
 * note its version (loadedVersion). A canvas saves through savePipeline, then asks Documents to
 * mark the tab clean, which lands here with the content just written and is skipped. Any other
 * write (the close dialog's Save) is made by the pipeline's canvas at its loaded version, and
 * rejects when it did not land so Documents keeps the tab open.
 */
export function createDocumentsVfs(client: RocketRideClient | null): IVirtualFileSystem {
	const projectVfs = createProjectVfs(client);
	return {
		list: async (dir: string) => {
			try {
				return await projectVfs.list(dir);
			} catch {
				return [];
			}
		},
		read: async (uri: string) => {
			try {
				const { content, version } = await projectVfs.readVersioned(uri, { stored: true });
				if (typeof content === 'object' && content !== null) loadedVersions.set(content, version);
				return content;
			} catch {
				return null;
			}
		},
		write: async (uri: string, content: unknown) => {
			if (!content) return;
			const text = JSON.stringify(content, null, 2);
			if (marking.get(uri) === text) return;
			const saving = saveDocumentEditor(getWorkspaceVfs(), uri);
			if (!saving) throw new Error(`${uri} was not saved: no open canvas holds it, so its version cannot be checked.`);
			await saving;
			// step: the newest write of the pipeline landed with this content, and nothing changed the path since
			// (a discard, or a later write of the same text that was not kept, moves its version)
			const write = pipelineWrites(getWorkspaceVfs()).get(pipelineViewPath(uri));
			if (write?.landed !== true || write.version !== projectVfs.version(uri) || write.text !== text) throw new Error(`${uri} was not saved: the canvas did not save this content.`);
		},
		rename: (oldPath: string, newPath: string) => projectVfs.rename(oldPath, newPath),
		delete: (path: string) => projectVfs.delete(path),
		mkdir: (path: string) => projectVfs.mkdir(path),
	};
}

/**
 * Saves the pipeline a canvas holds: one write at the version the canvas
 * loaded, then Documents marks the tab clean (its adapter writes nothing for
 * it). Typing during the write, or a mutation queued behind it, leaves the
 * tab dirty.
 *
 * @returns The version of this write, the canvas's new loaded version.
 */
export async function savePipeline(projectVfs: ProjectVfs, docs: { getState(): { documents: Record<string, { content: unknown } | undefined> }; saveDocument(uri: string): Promise<void> } | null, saveFilename: string, uri: string, project: unknown, expect: number): Promise<number> {
	const writing = projectVfs.write(saveFilename, project, 'editor', expect);
	const mine = projectVfs.version(saveFilename);
	await writing;
	if (typeof project === 'object' && project !== null) loadedVersions.set(project, mine);
	const written = JSON.stringify(project, null, 2);
	// step: a mutation queued behind this write (a discard, another write) moved the path on, so this
	// save is not what the path holds: the tab stays dirty
	if (projectVfs.version(saveFilename) !== mine) return mine;
	if (docs && JSON.stringify(docs.getState().documents[uri]?.content, null, 2) === written) {
		marking.set(uri, written);
		try {
			await docs.saveDocument(uri);
		} finally {
			marking.delete(uri);
		}
	}
	return mine;
}

/**
 * Reloads the pipeline a canvas holds through Documents, past every editor's
 * unsaved buffer.
 *
 * @returns The version the reloaded content belongs to, or null when nothing reloaded (the pipeline is gone or not valid JSON, or typing landed during the read), so the canvas keeps its version.
 */
export async function reloadPipeline(docs: { getState(): { documents: Record<string, { version: number; dirty: boolean; content: unknown } | undefined> }; revertDocument(uri: string): Promise<void> } | null, uri: string): Promise<number | null> {
	if (!docs) return null;
	const before = docs.getState().documents[uri]?.version;
	await docs.revertDocument(uri);
	// step: Documents counts a reload only when its read gave content, and leaves the document clean only when it applied it
	const after = docs.getState().documents[uri];
	return after !== undefined && after.version !== before && !after.dirty ? (loadedVersion(after.content) ?? null) : null;
}
