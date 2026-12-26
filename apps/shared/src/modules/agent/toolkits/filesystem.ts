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
// FILESYSTEM TOOLKIT — generic file tools over a host-supplied workspace view
// =============================================================================

/**
 * The agent's file tools over a host-supplied workspace view. The host's backend
 * owns the namespace, path translation, change announcements and layout rules;
 * this file knows no layout beyond skipping the read-only .rocketride/ guides in
 * a whole-workspace search. A mutation of a path the user holds dirty asks first;
 * an edit or overwrite needs a read this run. Each change goes into the run's Undo
 * record (./undo.ts); reads show `«secret:<id>»` markers that writes put back
 * (./secretMarkers.ts). No tool reads, writes, moves or deletes a `.env` file,
 * since credentials live in Agent Connections, and a file holding a hidden key
 * does not move.
 */

import { lineCounts } from '../../../utils/lineDiff';
import { getMediaInfo } from '../../../utils/mediaTypes';
import { envFileKind, isEnvFile } from '../../vfs/envFiles';
import { sha256Hex } from '../../vfs/hash';
import { ROCKETRIDE_ROOT, isReferencePath } from '../../vfs/referenceTree';
import { StaleVersionError, StaleWriteError } from '../../vfs/stagedFileSystem';
import type { IWorkspaceFileSystem } from '../../vfs/vfsTypes';
import { SaveDroppedError, type EditorControl } from '../host';
import { AgentTool, AgentToolkit, RefusedError, type ToolStep } from '../tools';
import { SUMMARY_HARD_CAP } from '../wave/summary';
import { hasRefusedPathChar, listPaths, numberArg, type ChoiceFn } from './common';
import { HIDDEN_NOTE_LINE, SecretMarkers } from './secretMarkers';
import { UndoRecord } from './undo';

// =============================================================================
// CONSTANTS — caps and hygiene
// =============================================================================

/** Hard write cap in bytes — one whole-file write per call. */
const WRITE_MAX_BYTES = 4 * 1024 * 1024;

/** The writer identity every agent mutation carries, so the host can tell agent changes from the user's. */
export const AGENT_ORIGIN = 'agent';

/**
 * What the agent made or took away in a workspace view's life (the session), beyond what the view's last
 * writers show: an app folder create_app scaffolded (its files carry the scaffold's origin, not the
 * agent's; approval.ts marks it when the act is let through), and a path the agent deleted or moved away
 * (gone from the listing, so no listing finds its last writer; marked here). The approvals read it
 * (approval.ts agentTouched), so a grant never covers running the code under such a folder.
 */
const agentMarks = new WeakMap<IWorkspaceFileSystem, Set<string>>();

/**
 * A workspace path spelled one way for the marks: `/` separators, no slash at either end, in lower case. A
 * case-insensitive store (a local Windows or macOS folder) opens `Apps/X` as `apps/x`, so a mark must match
 * either spelling; on a case-sensitive store the fold only makes a look-alike path ask too, never run free.
 */
function markPath(path: string): string {
	return path.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '').toLowerCase();
}

/**
 * Marks a path the agent made or took away, for the rest of the view's life.
 *
 * @param vfs - The workspace view the agent works in (the run's host.vfs).
 * @param path - The workspace path: an app folder create_app made, or a path deleted or moved away.
 */
export function markAgentPath(vfs: IWorkspaceFileSystem, path: string): void {
	const p = markPath(path);
	if (!p) return;
	const marks = agentMarks.get(vfs) ?? new Set<string>();
	agentMarks.set(vfs, marks.add(p));
}

/**
 * Whether the agent made or took away anything at, under or above a folder (markAgentPath): a delete of the
 * folder's parent takes the folder with it.
 */
export function agentMarkedUnder(vfs: IWorkspaceFileSystem, folder: string): boolean {
	const root = markPath(folder);
	const marks = agentMarks.get(vfs);
	if (!root || !marks) return false;
	for (const p of marks) if (p === root || p.startsWith(`${root}/`) || root.startsWith(`${p}/`)) return true;
	return false;
}

/** One build write (markBuildWrite): the versions before and after it, and whether it made the file. */
interface BuildWrite {
	readonly from: number;
	readonly to: number;
	readonly created: boolean;
}

/**
 * The writes an app build made itself right after its boot approval, as part of what was approved (a dev
 * session saving the dependency versions it settled, rr-lock.json), by path spelled exactly as the view
 * spells it (buildWritePath): the version the approved state held (`from`), the version the write made
 * (`to`), and whether the write made the file. The approvals read it (approval.ts changedSince), so that
 * write alone does not ask again; any later change of the path does.
 */
const buildWrites = new WeakMap<IWorkspaceFileSystem, Map<string, BuildWrite>>();

/**
 * A path as the workspace view keys it: `/` separators, no slash at either end, and the case kept. Unlike
 * markPath it does not fold case: an exemption is a single exact write, so a look-alike path in other case
 * (another folder on a case-sensitive store) must not share it; a miss only asks again.
 */
function buildWritePath(path: string): string {
	return path.replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
}

/**
 * Records a write an app build made right after its boot approval, in the same synchronous block as the
 * write call, so `to` is exactly that write's version.
 *
 * @param vfs - The workspace view written through.
 * @param path - The workspace path written.
 * @param write - The path's version in the approved state, which the write was made against (`from`); its
 *   version once the write was counted (`to`); and whether the view listed no file there before (`created`).
 */
export function markBuildWrite(vfs: IWorkspaceFileSystem, path: string, write: BuildWrite): void {
	const p = buildWritePath(path);
	if (!p) return;
	const writes = buildWrites.get(vfs) ?? new Map<string, BuildWrite>();
	buildWrites.set(vfs, writes.set(p, write));
}

/**
 * Every path a build wrote (markBuildWrite) under a folder, spelled as recorded, whether or not the view
 * still lists it: an approval stamps and checks them too, so deleting such a file is seen as a change.
 *
 * @param folder - The app folder's workspace path (apps/<folder>).
 */
export function buildWritesUnder(vfs: IWorkspaceFileSystem, folder: string): string[] {
	const root = buildWritePath(folder);
	const writes = buildWrites.get(vfs);
	return root && writes ? [...writes.keys()].filter((path) => path.startsWith(`${root}/`)) : [];
}

/**
 * Whether a path's move from `stamped` to `now` is exactly the build write markBuildWrite recorded: the
 * path, spelled exactly, is at that write's version, and the stamp held the version the write was made
 * against. A stamp that did not list the path matches only a write that made the file. Any other version,
 * earlier or later, is not.
 *
 * @param stamped - The path's version in an approval's stamp; undefined when the stamp did not list it.
 * @param now - The path's version now.
 */
export function isBuildWrite(vfs: IWorkspaceFileSystem, path: string, stamped: number | undefined, now: number): boolean {
	const write = buildWrites.get(vfs)?.get(buildWritePath(path));
	if (write === undefined || now !== write.to) return false;
	return stamped === undefined ? write.created : stamped === write.from;
}

/**
 * What runs right before a boot card of an app folder shows, by folder spelled as the view spells it
 * (onBootCard): a build waiting on that card resolves what it will read, so the card covers it. Nothing
 * here runs when no card shows (the folder already approved, Auto or a grant, no chat to ask in).
 */
const bootCardHooks = new WeakMap<IWorkspaceFileSystem, Map<string, Set<() => Promise<void>>>>();

/**
 * Has `hook` run right before a boot card of `folder` shows (approval.ts runs beforeBootCard), until the
 * returned function is called.
 *
 * @param folder - The app folder's workspace path (apps/<folder>).
 * @returns Removes the hook.
 */
export function onBootCard(vfs: IWorkspaceFileSystem, folder: string, hook: () => Promise<void>): () => void {
	const key = buildWritePath(folder);
	const byFolder = bootCardHooks.get(vfs) ?? new Map<string, Set<() => Promise<void>>>();
	bootCardHooks.set(vfs, byFolder);
	const hooks = byFolder.get(key) ?? new Set<() => Promise<void>>();
	byFolder.set(key, hooks.add(hook));
	return () => {
		hooks.delete(hook);
		if (hooks.size === 0 && byFolder.get(key) === hooks) byFolder.delete(key);
	};
}

/**
 * Runs every hook onBootCard holds for `folder`, right before its boot card shows; waits for all of them,
 * whether they succeed or fail.
 *
 * @param folder - The app folder's workspace path (apps/<folder>).
 */
export async function beforeBootCard(vfs: IWorkspaceFileSystem, folder: string): Promise<void> {
	const hooks = [...(bootCardHooks.get(vfs)?.get(buildWritePath(folder)) ?? [])];
	await Promise.allSettled(hooks.map((hook) => hook()));
}

/** Lists one folder as the store holds it, skipping nothing (AgentHost.listStored). */
export type StoredLister = (dir: string) => Promise<Array<{ name: string; type: 'file' | 'dir' }>>;

/** search_files: most files visited per search. */
const SEARCH_MAX_FILES = 2000;
/** search_files: per-file content ceiling (longer content is skipped). */
const SEARCH_MAX_FILE_CHARS = 256 * 1024;
const SEARCH_READ_BATCH = 50;
/** search_files: default and hard caps on returned matches. */
const SEARCH_DEFAULT_RESULTS = 50;
const SEARCH_MAX_RESULTS = 200;

/** Directories never entered on search walks (platform-owned build trees). */
const SKIP_DIRS = new Set(['node_modules', 'dist', 'build', '.git']);

/** Extensions treated as text for search (everything else is skipped). */
const TEXT_EXTENSIONS = new Set(['ts', 'tsx', 'js', 'jsx', 'json', 'pipe', 'md', 'txt', 'css', 'html', 'svg', 'py', 'yaml', 'yml', 'toml', 'env', 'sh', 'cmd', 'sql', 'csv']);

/** Why every file tool refuses a `.env` file (see isEnvFile in ../../vfs/envFiles). */
export const ENV_REFUSAL = 'Credentials live in Agent Connections; the agent does not read or write .env files.';

/**
 * Why the file tools refuse `path` (isEnvFile), after "<op> refused: ": a credentials file (`.dev.vars`,
 * `.netrc`) is named as one; every other `.env` file gets ENV_REFUSAL.
 *
 * @param path - The refused path, as the call or the folder listing gave it.
 */
export function envRefusal(path: string): string {
	return envFileKind(path) === 'credentials' ? `${path} is a credentials file; credentials live in Agent Connections, and the agent does not read or write it.` : ENV_REFUSAL;
}

/**
 * Folder checks before a move or delete: the most entries (files and folders) one walk lists. Each costs a
 * name test and its folder's listing, nothing is read, so a folder with a large node_modules, dist or .git
 * still checks in full. What the key check reads has its own cap (SECRET_CHECK_MAX_FILES).
 */
const FOLDER_CHECK_MAX_ENTRIES = 100_000;
/** Folder checks before a move or delete: the deepest folder level one walk enters below the folder named. */
const FOLDER_CHECK_MAX_DEPTH = 32;
/**
 * Folder checks before a move or delete: the longest one walk lists, in milliseconds, so no listing holds a
 * move or delete without end. Well inside the tool's own limit, which the key check's reads share.
 */
const FOLDER_CHECK_MAX_MS = 60_000;
/** Folder checks before a move or delete: how many folders one walk lists at once, so the store's round trips overlap. */
const FOLDER_CHECK_LISTS_AT_ONCE = 8;
/** The key check before a move: the most text files it reads (those outside the build trees, see uncheckedOrSecret). */
const SECRET_CHECK_MAX_FILES = 5_000;
/**
 * The key check before a move: the longest text file, in characters, it reads. A longer one stops the
 * move, since it cannot be checked. Set to the write cap, so a file the agent could write passes (the cap
 * counts markers, so values longer than their markers can take a file past it, and its move stops),
 * and so do lockfiles and generated sources (about 1 MiB at most in this repo's apps).
 */
const SECRET_CHECK_MAX_CHARS = WRITE_MAX_BYTES;

/**
 * Whether content is text Undo can put back and lines can be counted in. The store decodes every file as UTF-8, so a
 * binary file still reads as a string, with NUL or U+FFFD characters in it.
 */
export function isText(content: unknown): content is string {
	return typeof content === 'string' && !content.includes('\0') && !content.includes('\uFFFD');
}

/**
 * Whether the key check reads a file: text by extension (the search set, or any extension the viewer
 * opens inline as text, which includes no extension at all, `.npmrc` and `.ini`). Images, media and
 * archives are not read.
 */
function isTextLike(path: string): boolean {
	const name = path.slice(path.lastIndexOf('/') + 1);
	const ext = name.includes('.') ? name.slice(name.lastIndexOf('.') + 1).toLowerCase() : '';
	return TEXT_EXTENSIONS.has(ext) || getMediaInfo(name).contentMode === 'inline';
}

/** The default group instructions — generic file-tool doctrine only. */
const FILESYSTEM_INSTRUCTIONS = `File tools operate on the workspace virtual filesystem. Paths are workspace-relative and always use forward slashes.
- Read a file before editing or overwriting it, unless you wrote it in this turn: after your own write_file or edit_file you hold its current content, so change it again without reading it. edit_file and write_file refuse a file you have not read. Read a file again only when a refusal says it changed since you read it.
- Prefer edit_file (exact-anchor find/replace) for changes; write_file replaces a whole file.
- Reads see the user's unsaved editor buffers. Changing a file with unsaved changes asks the user first; if they keep their changes, the call is refused: ask them how to proceed instead of retrying.
- A read shows at most about ${SUMMARY_HARD_CAP} characters of whole lines; a longer one ends with the offset to read on from, and a whole read of a long Markdown file returns its section outline with line ranges.`;

const UNSAVED_TITLE = 'Unsaved changes';

/** file_url's name, as the approval list rates its act. */
export const FILE_URL_TOOL = 'file_url';

/**
 * The folder of the caller's own files the media tools store generated files in, the one folder file_url links
 * into. The TypeScript SDK names the same folder `ATTACHMENT_FOLDER` (tmpFiles.ts) but does not export it from
 * its barrel.
 */
const GENERATED_FOLDER = '.tmp/';

/** How long a file_url link works, in seconds: what the linker is asked for and what the model is told. */
export const FILE_URL_SECONDS = 3600;

/** Gives the link to one stored file that works for `seconds` (the client's fsGetUrl). */
export type StoredLinker = (path: string, seconds: number) => Promise<string>;

/** What file_url needs: the host's linker, and the files it may link. */
export interface StoredLinks {
	/** Gives the link (the client's fsGetUrl). */
	readonly sign: StoredLinker;
	/** The stored paths generate_media returned in this run (MediaToolkit adds each): the only files file_url links. */
	readonly generated: ReadonlySet<string>;
}

// =============================================================================
// PATH HYGIENE — generic validation, no layout knowledge
// =============================================================================

/**
 * Normalizes and validates an agent-supplied path. Layout rules (which
 * roots exist, what may be deleted) belong to the host's backend; this
 * layer only refuses what no backend could accept, with messages the LLM
 * can act on.
 *
 * @param allowRoot - Whether '' (the tree root) is acceptable.
 * @returns The canonical path ('' only when allowRoot).
 */
export function normalizePath(raw: unknown, allowRoot = false): string {
	const cleaned = String(raw ?? '')
		.replace(/\\/g, '/')
		.replace(/^\/+|\/+$/g, '');
	if (!cleaned) {
		if (allowRoot) return '';
		throw new Error('A file or directory path is required.');
	}
	// step: refuse traversal, store-illegal characters and `:` (a stream or drive) up front
	if (hasRefusedPathChar(cleaned)) {
		throw new Error(`Path contains characters the store refuses: '${String(raw)}'`);
	}
	const segments = cleaned.split('/').filter((s) => s.length > 0);
	if (segments.some((s) => s === '.' || s === '..')) {
		throw new Error(`Path traversal is not allowed: '${String(raw)}'`);
	}
	return segments.join('/');
}

// =============================================================================
// UNSAVED CHANGES — asking the user before a change lands on their typing
// =============================================================================

/** How the toolkit asks about unsaved changes, and the editors that act on the answer. */
export interface UnsavedOptions {
	choose: ChoiceFn;
	editor: (path: string) => EditorControl | null;
}

function kept(dirty: string[]): string {
	return `The user kept their unsaved changes in ${listPaths(dirty)}. Ask them how to proceed; do not retry.`;
}

/** The question never showed, because another dialog was open: the user kept nothing. */
function unasked(dirty: string[]): string {
	return `The user was not asked about ${listPaths(dirty)} because another dialog was open. Try again after they close it.`;
}

/**
 * A call that changed nothing throws RefusedError, which the finish rule skips. One where a user
 * save landed or sent a write throws a plain Error: the file may have changed, so it needs its check.
 */
function refusal(message: string, changed: boolean): Error {
	return changed ? new Error(message) : new RefusedError(message);
}

// =============================================================================
// FILE TRACKER — what one run read and changed, and at which version
// =============================================================================

/** What the run did to a file. */
export type FileChange = 'added' | 'modified' | 'deleted' | 'renamed';

/** One file the run read or changed: the view's version and the content's SHA-256 at the run's last read or write. */
export interface TrackedFile {
	path: string;
	readVersion?: number;
	readHash?: string;
	/** The SHA-256 of the stored copy at that moment, which a delete is based on. Under unsaved typing it is the copy Discard mine brings back. */
	storedHash?: string;
	/** Unset when the run only read the file. */
	change?: FileChange;
	/** The path a renamed file came from. */
	from?: string;
	/** Lines the run added and removed in it; null once unknown (not text, too big), and it stays unknown. Unset when never counted. */
	lines?: { added: number; removed: number } | null;
}

/** The files one run read or changed. It keeps no file content. */
export class FileTracker {
	/** Each tracked file, by path, in the order first seen. */
	private readonly files = new Map<string, TrackedFile>();

	get(path: string): TrackedFile | undefined {
		return this.files.get(path);
	}

	/** The run read a file at `version`. */
	read(path: string, version: number, hash: string, stored = hash): void {
		const file = this.entry(path);
		file.readVersion = version;
		file.readHash = hash;
		file.storedHash = stored;
	}

	/** The run wrote a file at `version`; `existed` is whether it was there before. */
	wrote(path: string, version: number, hash: string, existed: boolean): void {
		this.folderBack(path);
		const file = this.entry(path);
		file.readVersion = version;
		file.readHash = hash;
		file.storedHash = hash;
		// step: an added or renamed file keeps its change; one deleted and written again is modified
		if (file.change === undefined) file.change = existed ? 'modified' : 'added';
		else if (file.change === 'deleted') file.change = 'modified';
	}

	/**
	 * Another tool of the run created a file, as create_app's scaffold does.
	 * The run has not read it, so an edit still needs a read first.
	 */
	created(path: string): void {
		this.folderBack(path);
		const file = this.entry(path);
		// step: as for a write, a file the run deleted and made again is modified
		if (file.change === undefined) file.change = 'added';
		else if (file.change === 'deleted') file.change = 'modified';
	}

	/** The run deleted a file or a folder at `version`; every tracked file under it goes too. `held` lists every file a folder held, read or not. */
	deleted(path: string, version: number, held: readonly string[] = []): void {
		let existed = true;
		const created = new Set<string>();
		for (const file of this.within(path)) {
			// step: a file the run created and then deleted was never a change
			if (file.change === 'added') {
				this.files.delete(file.path);
				created.add(file.path);
				if (file.path === path) existed = false;
				continue;
			}
			file.change = 'deleted';
			file.readVersion = version;
			file.readHash = undefined;
			file.storedHash = undefined;
			file.from = undefined;
			// step: what the run counted before is not what the delete removed; a file's own delete counts again (count), a folder's does not
			file.lines = undefined;
		}
		// step: a file the folder held that the run never read is deleted too, with a row of its own, so the folder coming back does not hide it
		for (const file of held) if (!this.files.has(file) && !created.has(file)) this.files.set(file, { path: file, change: 'deleted', readVersion: version });
		if (existed && !this.files.has(path)) this.files.set(path, { path, change: 'deleted', readVersion: version });
	}

	/**
	 * The run renamed a file or a folder. Each moved file takes its version
	 * after the rename, so the run's own move is not someone else's change.
	 */
	renamed(from: string, to: string, version: (path: string) => number): void {
		const moving = this.within(from);
		if (moving.length === 0) moving.push({ path: from });
		for (const file of moving) {
			const target = to + file.path.slice(from.length);
			// step: a file renamed into a folder the run deleted brings the folder back, as a write does
			this.folderBack(target);
			this.files.delete(file.path);
			const origin = file.change === 'renamed' ? file.from : file.path;
			this.files.set(target, {
				...file,
				path: target,
				readVersion: version(target),
				change: file.change === 'added' ? 'added' : 'renamed',
				from: file.change === 'added' ? undefined : origin,
			});
		}
	}

	/** The tracked files someone else changed since the run last read or wrote them; deleted ones are left out. */
	changedSince(vfs: { version(path: string): number }): TrackedFile[] {
		return [...this.files.values()].filter((file) => file.change !== 'deleted' && file.readVersion !== undefined && file.readVersion < vfs.version(file.path));
	}

	/**
	 * Counts lines on a changed file.
	 *
	 * @param delta - The lines a change added and removed; undefined when they cannot be known, which makes the file's counts unknown for good.
	 * @param net - The delta is the file's whole change this turn (taken against what it held before the turn), so it replaces the counts; else it adds to them.
	 */
	count(path: string, delta: { added: number; removed: number } | undefined, net: boolean): void {
		const file = this.files.get(path);
		if (!file || file.change === undefined || file.lines === null) return;
		if (!delta) file.lines = null;
		else if (net || !file.lines) file.lines = { ...delta };
		else file.lines = { added: file.lines.added + delta.added, removed: file.lines.removed + delta.removed };
	}

	/** What the run changed, one row per file, in the order first seen, with its line counts when they are known. */
	changes(): Array<{ path: string; change: FileChange; from?: string; added?: number; removed?: number }> {
		const out: Array<{ path: string; change: FileChange; from?: string; added?: number; removed?: number }> = [];
		for (const { path, change, from, lines } of this.files.values()) {
			if (change !== undefined) out.push({ path, change, ...(from === undefined ? {} : { from }), ...(lines ? { added: lines.added, removed: lines.removed } : {}) });
		}
		return out;
	}

	/**
	 * A file now exists under a folder the run deleted, so the folder is back:
	 * its own deleted row goes. Rows of files under it that stay deleted are kept.
	 *
	 * @param path - Canonical path of the file written or created.
	 */
	private folderBack(path: string): void {
		for (let cut = path.lastIndexOf('/'); cut > 0; cut = path.lastIndexOf('/', cut - 1)) {
			const folder = path.slice(0, cut);
			if (this.files.get(folder)?.change === 'deleted') this.files.delete(folder);
		}
	}

	/** The record of a path, made on first use. */
	private entry(path: string): TrackedFile {
		let file = this.files.get(path);
		if (!file) {
			file = { path };
			this.files.set(path, file);
		}
		return file;
	}

	/** The tracked files at or under a path. */
	private within(path: string): TrackedFile[] {
		return [...this.files.values()].filter((file) => file.path === path || file.path.startsWith(`${path}/`));
	}
}

// =============================================================================
// MARKDOWN OUTLINE — the sections of a file too long for one read
// =============================================================================

/**
 * Each `#` to `###` heading outside a code fence, with the lines its section spans: up to the next
 * heading of the same or a higher level. `###` headings go when the outline would not fit SUMMARY_HARD_CAP.
 *
 * @param note - The read's hidden-secret note, kept in the outline.
 * @returns The outline, or null when the file has no headings or even its `#` and `##` ones do not fit.
 */
function markdownOutline(path: string, lines: string[], note: string): string | null {
	const headings: Array<{ from: number; level: number; text: string }> = [];
	let fenced = false;
	lines.forEach((line, i) => {
		if (/^\s*```/.test(line)) fenced = !fenced;
		const level = fenced ? 0 : (/^(#{1,3})\s/.exec(line)?.[1].length ?? 0);
		if (level > 0) headings.push({ from: i + 1, level, text: line.trimEnd() });
	});
	const sections = headings.map((heading, i) => {
		const next = headings.slice(i + 1).find((later) => later.level <= heading.level);
		return { ...heading, to: next ? next.from - 1 : lines.length };
	});
	for (const deepest of [3, 2]) {
		const kept = sections.filter((section) => section.level <= deepest);
		if (kept.length === 0) return null;
		const rows = kept.map((section) => `${section.from}-${section.to} ${section.text}`);
		const outline = `[${path} has ${lines.length} lines, more than one read shows. Its sections, with line ranges:]\n${rows.join('\n')}${note}\n[Read a section with offset=<from> and limit=<to-from+1>; you can read several in one step.]`;
		if (outline.length <= SUMMARY_HARD_CAP) return outline;
	}
	return null;
}

// =============================================================================
// READ PAGE — what the model is shown of a stored read
// =============================================================================

/** A stored window's header: its first line, the file's line count, and the path. */
const WINDOW_HEADER = /^\[Lines (\d+)-\d+ of (\d+) in ([^\n]*)\]\n/;

/**
 * read_file's view of a stored read: the whole lines that fit SUMMARY_HARD_CAP under a
 * `[Lines a-b of N in path]` header, ending with the offset to read on from when cut, and a whole
 * read of a long Markdown file as its outline. Every page has the header, which also keeps a JSON
 * file (a .pipe, package.json) from being shown as a structural summary that cuts its strings.
 *
 * @param result - The read as stored: the file, or a window under its header, then the hidden-secret note, if any.
 * @param args - The read's arguments; a window's first line and the file's line count come from its header.
 */
function readPage(result: string, args: Record<string, unknown>): string {
	const note = HIDDEN_NOTE_LINE.exec(result)?.[0] ?? '';
	const text = result.slice(0, result.length - note.length);
	const whole = args.offset === undefined && args.limit === undefined;
	const window = whole ? null : WINDOW_HEADER.exec(text);
	// an empty window has no header and no lines to page
	if (!whole && !window) return result;
	const path = window ? window[3] : normalizePath(args.path);
	const start = window ? Number(window[1]) : 1;
	const slice = (window ? text.slice(window[0].length) : text).split('\n');
	const total = window ? Number(window[2]) : slice.length;
	const header = (end: number) => `[Lines ${start}-${end} of ${total} in ${path}]\n`;
	const all = header(start - 1 + slice.length) + slice.join('\n') + note;
	if (all.length <= SUMMARY_HARD_CAP) return all;
	const outline = whole && /\.md$/i.test(path) ? markdownOutline(path, slice, note) : null;
	if (outline) return outline;

	// step: stop at the last whole line that fits, so reading on from the next one skips nothing
	const readOn = (next: number) => `\n[Read on with offset=${next}.]`;
	let body = '';
	let end = start - 1;
	for (const line of slice) {
		const grown = end < start ? line : `${body}\n${line}`;
		if (header(end + 1).length + grown.length + note.length + readOn(end + 2).length > SUMMARY_HARD_CAP) break;
		body = grown;
		end += 1;
	}
	if (end >= start) return header(end) + body + note + readOn(end + 1);

	const first = slice[0];
	const cut = (kept: number) => `\n[Line ${start} cut to its first ${kept} of ${first.length} characters.${start < total ? ` Read on with offset=${start + 1}.` : ''}]`;
	const kept = Math.max(0, SUMMARY_HARD_CAP - header(start).length - note.length - cut(first.length).length);
	return header(start) + first.slice(0, kept) + note + cut(kept);
}

// =============================================================================
// FILESYSTEM TOOLKIT
// =============================================================================

/** File tools over a host-supplied workspace view. */
export class FilesystemTools extends AgentToolkit {
	readonly name = 'filesystem';
	readonly instructions = FILESYSTEM_INSTRUCTIONS;

	/** The host's virtual tree — all I/O goes through it. */
	private readonly vfs: IWorkspaceFileSystem;

	/** Each file this run read or changed: its version and hash then, and what the run did to it. */
	readonly tracker = new FileTracker();

	/** What this run's changes replaced and left, so Undo can put the files back. */
	readonly undo: UndoRecord;

	/** The secret values this run's reads hid, each with its marker; writes put them back. */
	readonly secrets = new SecretMarkers();

	private readonly afterSave?: (path: string, content: string) => Promise<string>;

	private readonly unsaved?: UnsavedOptions;

	/** The store's own listing, which skips no folder; absent, the folder checks see only what the view lists (folderFiles). */
	private readonly listStored?: StoredLister;

	/** The link to a generated file; absent, the toolkit offers no file_url. */
	private readonly links?: StoredLinks;

	/**
	 * @param vfs - The host's workspace view: the SAME instance its editors register
	 *   overlays on, so agent reads see unsaved buffers and the dirty guard protects them.
	 * @param afterSave - Called with the canonical path and the saved text after each save that worked;
	 *   its text is appended to the tool result.
	 * @param unsaved - How to ask about unsaved changes; without it a dirty path is refused.
	 * @param listStored - The host's listing of the store that skips no folder (AgentHost.listStored), for the
	 *   `.env` check of a folder move or delete inside the build trees the view does not list.
	 * @param links - The link to a stored file (the client's fsGetUrl) and the files generate_media returned in
	 *   this run, the only ones it links, for file_url; without it the toolkit offers no file_url.
	 */
	constructor(vfs: IWorkspaceFileSystem, afterSave?: (path: string, content: string) => Promise<string>, unsaved?: UnsavedOptions, listStored?: StoredLister, links?: StoredLinks) {
		super();
		this.vfs = vfs;
		this.undo = new UndoRecord(vfs);
		this.afterSave = afterSave;
		this.unsaved = unsaved;
		this.listStored = listStored;
		this.links = links;
	}

	// ── Internals ────────────────────────────────────────────────────────

	/** The paths the user holds dirty at or under some paths (a folder move or delete takes its files along). */
	private dirtyUnder(paths: string[]): string[] {
		const all = [...this.vfs.dirtyPaths()];
		return [...new Set(paths.flatMap((path) => (this.vfs.isDirty(path) ? [path] : all.filter((p) => p.startsWith(`${path}/`)))))];
	}

	/** Refuses a mutation while the user holds a path dirty. Synchronous, so the caller's write in the same block leaves no gap for typing. */
	private refuseDirty(paths: string[], op: string, changed = false): void {
		const dirty = this.dirtyUnder(paths);
		if (dirty.length > 0) {
			throw refusal(`${op} refused: ${dirty[0]} has unsaved editor changes. Ask the user to save or discard them first.`, changed);
		}
	}

	/** Whether settleUnsaved can ask about every dirty path at or under some paths. */
	private canSettle(paths: string[]): boolean {
		const dirty = this.dirtyUnder(paths);
		return dirty.length === 0 || (this.unsaved !== undefined && dirty.every((p) => this.unsaved?.editor(p) != null));
	}

	/**
	 * Settles the user's unsaved changes before a mutation: their editors save or drop them, or the call is
	 * refused (always, with no way to ask or no editor). Returns null when nothing was dirty.
	 */
	private async settleUnsaved(paths: string[], op: string, action: string): Promise<{ choice: 'save' | 'discard'; dirty: string[] } | null> {
		const dirty = this.dirtyUnder(paths);
		if (dirty.length === 0) return null;
		const editors = dirty.map((p) => this.unsaved?.editor(p) ?? null);
		if (!this.unsaved || editors.includes(null)) this.refuseDirty(paths, op);
		const message = dirty.length === 1 && dirty[0] === paths[0] ? `The agent wants to ${action}, which has unsaved changes.` : `The agent wants to ${action}, which takes along unsaved changes in ${listPaths(dirty)}.`;
		const choice = await (this.unsaved as UnsavedOptions).choose(UNSAVED_TITLE, message);
		if (choice === 'keep') throw new RefusedError(kept(dirty));
		if (choice === 'unasked') throw new RefusedError(unasked(dirty));
		const versions = dirty.map((p) => this.vfs.version(p));
		let stored = false;
		try {
			for (const editor of editors as EditorControl[]) {
				if (choice === 'save') await editor.save(() => (stored = true));
				else await editor.discard();
			}
		} catch (err) {
			// step: the view counts a write when it is called. A failed save that moved a version may still have landed; one that moved none sent
			// nothing. A save that joined a Ctrl+S already on its way moved none either, so a save that landed counts on its own
			const sent = stored || dirty.some((p, i) => this.vfs.version(p) !== versions[i]);
			if (err instanceof SaveDroppedError) throw refusal(`${op} refused: the unsaved changes in ${listPaths(dirty)} were not saved. While the save waited its turn, the user reloaded, discarded or closed them, or saved newer changes over them. Read ${listPaths(dirty)} again, then ask the user how to proceed.`, sent);
			throw refusal(`${op} refused: ${choice === 'save' ? 'saving' : 'discarding'} the unsaved changes in ${listPaths(dirty)} failed (${err instanceof Error ? err.message : String(err)}). Ask the user how to proceed; do not retry.`, sent);
		}
		return { choice, dirty };
	}

	/** Refuses a call that names a `.env` file. Nothing has changed yet, so it is a RefusedError. */
	private refuseEnv(op: string, ...paths: string[]): void {
		const env = paths.find(isEnvFile);
		if (env !== undefined) throw new RefusedError(`${op} refused: ${envRefusal(env)}`);
	}

	/**
	 * Refuses a change that names a path by an alias a store may take for another path: a name ending in a
	 * dot or a space (`apps/x-ui./a.ts`, which a Windows store drops to `apps/x-ui/a.ts`), or an existing
	 * file or folder in other letter case (`apps/X-UI/a.ts` while `apps/x-ui` exists, which a store that
	 * ignores case lands in `apps/x-ui`). The view, the approvals' records of the agent's changes and the
	 * loop's ordering would name the alias, so the change would not count against the app it changed.
	 * Refused rather than folded, so every record keeps one spelling. Each folder on the way is listed until
	 * a name is new. Reads are not checked: they change nothing. Nothing has changed yet, so it is a RefusedError.
	 */
	private async refuseAlias(op: string, ...paths: string[]): Promise<void> {
		for (const path of paths) {
			if (path.split('/').some((segment) => /[. ]$/.test(segment))) {
				throw new RefusedError(`${op} refused: ${path} has a name ending in a dot or a space, which the store may drop, so it would name another path. Spell it without the trailing dot or space.`);
			}
			let parent = '';
			for (const segment of path.split('/')) {
				let entries: Array<{ name: string }>;
				try {
					entries = await this.vfs.list(parent);
				} catch {
					// a folder that cannot be listed holds nothing to alias
					break;
				}
				if (entries.some((e) => e.name === segment)) {
					parent = parent ? `${parent}/${segment}` : segment;
					continue;
				}
				const other = entries.find((e) => e.name.toLowerCase() === segment.toLowerCase());
				if (other) {
					const existing = parent ? `${parent}/${other.name}` : other.name;
					throw new RefusedError(`${op} refused: ${path} spells ${existing} with other letter case, which the store may take for the same path. Use ${existing} as list_directory gives it.`);
				}
				break;
			}
		}
	}

	/**
	 * The files a move or delete of a folder takes along, refused when one is a `.env` file. The name decides,
	 * so nothing is read, and no folder is skipped: a `.env` file inside node_modules moves with it too.
	 * The workspace view does not list inside the build trees (node_modules, dist, build, .git: the app's
	 * CachedVfs never walks them), so from such a folder down the walk lists the store itself
	 * (AgentHost.listStored). A host without that listing leaves the check blind inside those trees: a
	 * `.env` file there is not seen and moves or goes with its folder.
	 *
	 * @returns Every file at or under the folder.
	 * @throws RefusedError when a file is a `.env` file, the folder is too large or too deep to check, its
	 *   listing took longer than FOLDER_CHECK_MAX_MS, or a folder in it could not be listed.
	 */
	private async folderToCheck(op: 'rename' | 'delete_file', dir: string): Promise<string[]> {
		const checks = op === 'rename' ? '.env files and keys' : '.env files';
		const instead = op === 'rename' ? 'Move' : 'Delete';
		let files: string[] | 'large' | 'slow';
		try {
			files = await this.folderFiles(dir);
		} catch (err) {
			throw new RefusedError(`${op} refused: ${dir} could not be listed in full to check for ${checks} (${err instanceof Error ? err.message : String(err)}). ${instead} its files individually instead.`);
		}
		if (files === 'large') throw new RefusedError(`${op} refused: ${dir} is too large to check for ${checks} (more than ${FOLDER_CHECK_MAX_ENTRIES} entries, or folders nested more than ${FOLDER_CHECK_MAX_DEPTH} deep). ${instead} its files individually instead.`);
		if (files === 'slow') throw new RefusedError(`${op} refused: ${dir} took longer than ${FOLDER_CHECK_MAX_MS / 1000} s to list in full, so the check for ${checks} did not finish. ${instead} its subfolders individually, or ask the user to ${op === 'rename' ? 'move' : 'delete'} it.`);
		this.refuseEnvHeld(op, dir, files);
		return files;
	}

	/** Refuses a move or delete of a folder when one of the files it takes along is a `.env` or credentials file. Synchronous. */
	private refuseEnvHeld(op: 'rename' | 'delete_file', dir: string, files: string[]): void {
		const env = files.find(isEnvFile);
		if (env !== undefined) throw new RefusedError(`${op} refused: ${dir} holds ${env}. ${envRefusal(env)}`);
	}

	/**
	 * Refuses a move when what it takes along changed after the checks (folderToCheck, refuseSecretMove):
	 * a file saved or removed since its version was taken, or a file that appeared in the folder since it
	 * was listed (a `.env` file refused as one). Synchronous, so the caller's rename call in the same block
	 * moves exactly what was checked: the view counts a save at its call, and the check's reads waited for
	 * every save called before the versions were taken.
	 *
	 * @param checked - Each file the checks covered, with its version taken before they read it.
	 */
	private refuseChangedSinceCheck(oldPath: string, newPath: string, type: 'file' | 'dir' | null, checked: Map<string, number>): void {
		const now = type === 'dir' ? this.vfs.listEntries().flatMap((entry) => (entry.type === 'file' && entry.path.startsWith(`${oldPath}/`) ? [entry.path] : [])) : [];
		this.refuseEnvHeld('rename', oldPath, now);
		const changed = now.find((path) => !checked.has(path)) ?? [...checked].find(([path, version]) => this.vfs.version(path) !== version)?.[0];
		if (changed === undefined) return;
		const holder = changed === oldPath ? changed : `${changed} (inside ${oldPath})`;
		throw new RefusedError(`rename refused: ${holder} changed while the move was being checked for keys, so the check did not cover what would move. Read ${changed} again, then ask the user whether to move ${oldPath} to ${newPath}.`);
	}

	/**
	 * Every file at or under a folder, with no folder skipped, within FOLDER_CHECK_MAX_ENTRIES entries and
	 * FOLDER_CHECK_MAX_DEPTH levels. From a build tree (SKIP_DIRS) down, which the view lists as empty, it
	 * lists the store (listStored) when the host gives that listing; without it those trees read as empty.
	 * It lists a level at a time, FOLDER_CHECK_LISTS_AT_ONCE folders at once, and gives the files in
	 * depth-first order, each folder's entries as listed. The whole walk has FOLDER_CHECK_MAX_MS: a listing
	 * still out then is left to end on its own, unread.
	 *
	 * @returns The files' paths; 'large' when the folder is over either cap, 'slow' when the walk ran out of time.
	 * @throws When the store could not list a folder inside a build tree.
	 */
	private async folderFiles(dir: string): Promise<string[] | 'large' | 'slow'> {
		type Listed = Array<{ name: string; type: 'file' | 'dir' }>;
		const stored = this.listStored;
		const list = (folder: string, inBuildTree: boolean): Promise<Listed> => (inBuildTree && stored ? stored(folder) : this.vfs.list(folder));
		const listed = new Map<string, Listed>();
		let entries = 0;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const expired = new Promise<'slow'>((resolve) => {
			timer = setTimeout(() => resolve('slow'), FOLDER_CHECK_MAX_MS);
		});
		try {
			// step: a folder named inside a build tree is not listed by the view either
			let level = [{ folder: dir, depth: 0, inBuildTree: dir.split('/').some((segment) => SKIP_DIRS.has(segment)) }];
			while (level.length > 0) {
				const next: typeof level = [];
				for (let i = 0; i < level.length; i += FOLDER_CHECK_LISTS_AT_ONCE) {
					const batch = level.slice(i, i + FOLDER_CHECK_LISTS_AT_ONCE);
					const lists = await Promise.race([Promise.all(batch.map(({ folder, inBuildTree }) => list(folder, inBuildTree))), expired]);
					if (lists === 'slow') return 'slow';
					for (const [k, { folder, depth, inBuildTree }] of batch.entries()) {
						entries += lists[k].length;
						if (entries > FOLDER_CHECK_MAX_ENTRIES) return 'large';
						listed.set(folder, lists[k]);
						for (const entry of lists[k]) {
							if (entry.type !== 'dir') continue;
							if (depth + 1 > FOLDER_CHECK_MAX_DEPTH) return 'large';
							next.push({ folder: `${folder}/${entry.name}`, depth: depth + 1, inBuildTree: inBuildTree || SKIP_DIRS.has(entry.name) });
						}
					}
				}
				level = next;
			}
		} finally {
			clearTimeout(timer);
		}
		const files: string[] = [];
		const collect = (folder: string): void => {
			for (const entry of listed.get(folder) ?? []) {
				const path = `${folder}/${entry.name}`;
				if (entry.type !== 'dir') files.push(path);
				else collect(path);
			}
		};
		collect(dir);
		return files;
	}

	/**
	 * Refuses moving a file whose text holds a hidden key: a marker goes back only into the file that holds
	 * its value, and a move would take the key wherever the model chose. Reads the files as they are now,
	 * after any unsaved changes were settled. A text file that cannot be read, or is too long to check,
	 * refuses too, since it may hold one.
	 *
	 * @param files - What the move takes along: the file, or every file of the folder (see folderToCheck).
	 */
	private async refuseSecretMove(oldPath: string, newPath: string, files: string[]): Promise<void> {
		if (oldPath === newPath || isReferencePath(oldPath)) return;
		const found = await this.uncheckedOrSecret(oldPath, files);
		if (found === null) return;
		const where = found.path === oldPath ? '' : ` (inside ${oldPath})`;
		const holder = `${found.path}${where}`;
		if (found.why === 'key') throw new RefusedError(`rename refused: ${holder} holds a key in plain text (a value hidden from you), and moving it would take the key to ${newPath}. Ask the user to move the key into Agent Connections and take it out of the file first.`);
		if (found.why === 'many') throw new RefusedError(`rename refused: ${oldPath} holds more than ${SECRET_CHECK_MAX_FILES} text files outside node_modules, dist, build and .git, more than the check for keys reads. Move its subfolders individually, or ask the user to move it.`);
		const why = found.why === 'unread' ? 'could not be read' : `is longer than ${SECRET_CHECK_MAX_CHARS} characters`;
		throw new RefusedError(`rename refused: ${holder} ${why}, so it could not be checked for a key, and a key in it would move to ${newPath}. Move the other files individually, or ask the user to move this one.`);
	}

	/**
	 * The first of a move's files whose text holds a hidden key, or that is text and cannot be checked.
	 * Binary files (by extension, see isTextLike) are not read; neither is anything in a platform-owned
	 * build tree below the folder moved, as search does. Reads go in batches of SEARCH_READ_BATCH, and
	 * more than SECRET_CHECK_MAX_FILES files to read stops the move before any is read.
	 *
	 * @param root - The path moved; build trees are looked for below it only.
	 * @returns The file and why (`many`: the root, with too many files to read), or null when every file is clear.
	 */
	private async uncheckedOrSecret(root: string, files: string[]): Promise<{ path: string; why: 'key' | 'unread' | 'large' | 'many' } | null> {
		const inBuildTree = (path: string) =>
			path
				.slice(root.length + 1)
				.split('/')
				.slice(0, -1)
				.some((segment) => SKIP_DIRS.has(segment));
		const toRead = files.filter((path) => isTextLike(path) && !inBuildTree(path));
		if (toRead.length > SECRET_CHECK_MAX_FILES) return { path: root, why: 'many' };
		for (let i = 0; i < toRead.length; i += SEARCH_READ_BATCH) {
			const batch = toRead.slice(i, i + SEARCH_READ_BATCH);
			const read = await this.vfs.readMany(batch);
			for (const path of batch) {
				// step: readMany omits a file it could not read
				if (!Object.hasOwn(read, path)) return { path, why: 'unread' };
				const text = String(read[path]);
				if (text.length > SECRET_CHECK_MAX_CHARS) return { path, why: 'large' };
				if (this.secrets.holds(path, text)) return { path, why: 'key' };
			}
		}
		return null;
	}

	/** Refuses an edit or overwrite of a file the agent has not read this run. */
	private requireRead(path: string, op: string): { readVersion?: number; readHash: string } {
		const seen = this.tracker.get(path);
		if (seen?.readHash === undefined) {
			throw new RefusedError(`${op} refused: read ${path} first — edits must start from its current content.`);
		}
		return { readVersion: seen.readVersion, readHash: seen.readHash };
	}

	/** The refusal for a file that changed since the run last saw it; `saved` when the user's save in this call changed it. */
	private staleRefusal(op: string, path: string, seen: number | undefined, now: number, saved = false): Error {
		const writer = this.vfs.lastWriter(path);
		const versions = seen !== undefined && seen !== now ? ` (version ${seen}, now ${now}${writer ? `; last writer: ${writer}` : ''})` : '';
		const why = saved ? `the user saved their unsaved changes in ${path} first, so it changed since you read it` : `${path} changed since you read it`;
		return refusal(`${op} refused: ${why}${versions}. Read it again, then redo the change from the current content.`, saved);
	}

	/**
	 * Writes a file at the version it was computed from; the dirty and version checks share one synchronous
	 * block. If the server's copy moved on, the cache is dropped so the next read gets it. `before` is the
	 * content at `expect` (null for no file), for Undo.
	 */
	private async writeAt(path: string, content: string, expect: number, before: string | null, op: string, existed: boolean, saved = false): Promise<number> {
		this.refuseDirty([path], op, saved);
		const writing = this.vfs.write(path, content, AGENT_ORIGIN, expect);
		// The agent's writes are marked for good, as its moves and deletes are: a user's later save over the
		// file makes the user its last writer, but the agent's change is still in it, so no grant covers it
		markAgentPath(this.vfs, path);
		const mine = this.vfs.version(path);
		try {
			await writing;
		} catch (err) {
			if (err instanceof StaleVersionError) throw this.staleRefusal(op, path, err.expected, err.actual, saved);
			if (err instanceof StaleWriteError) {
				this.vfs.invalidate(path);
				throw refusal(`${op} refused: ${path} changed on the server since you read it (another tab or a teammate). Read it again, then redo the change from the current content.`, saved);
			}
			// step: the write may have landed in part, so Undo cannot say what to put back
			this.undo.failed(path, before, expect);
			throw err;
		}
		this.tracker.wrote(path, mine, await sha256Hex(content), existed);
		await this.undo.landed(path, before, expect, { version: mine, content });
		// a file that held something not text has `before` null, as a new one does: its counts are unknown
		this.countChange(path, existed && before === null ? undefined : before, content);
		return mine;
	}

	/**
	 * Counts a landed change's lines on the tracker. While Undo keeps what the file held before the turn, the count is
	 * the net change against that (an edit and its revert count 0, a delete counts what the file had); otherwise this
	 * change's own lines add to what was counted, an estimate once Undo is unavailable (renamed files count this way too).
	 *
	 * @param before - What the change replaced (null: no file); undefined when it was not text, so the counts are unknown.
	 * @param after - What it left (null: deleted).
	 */
	private countChange(path: string, before: string | null | undefined, after: string | null): void {
		const change = this.tracker.get(path)?.change;
		if (change === undefined) return;
		if (before === undefined || (after !== null && !isText(after))) return this.tracker.count(path, undefined, true);
		const base = this.undo.base(path);
		if (typeof base === 'string' || (base === null && change === 'added')) return this.tracker.count(path, lineCounts(base, after), true);
		this.tracker.count(path, lineCounts(before, after), change === 'deleted');
	}

	/**
	 * Undo puts back text only. The store decodes every file as UTF-8, so a binary file still reads as a
	 * string (U+FFFD or NUL characters) that would not write back as its bytes; null marks it, and the turn
	 * cannot be undone.
	 */
	private undoText(content: unknown): string | null {
		if (isText(content)) return content;
		this.undo.unavailable('this turn changed a file that is not text');
		return null;
	}

	/** The host's note for a save that worked; a throwing hook adds nothing, since the save already happened. */
	private async noteAfterSave(path: string, content: string): Promise<string> {
		if (!this.afterSave) return '';
		try {
			return await this.afterSave(path, content);
		} catch {
			return '';
		}
	}

	/**
	 * A file's text as the model sees it: secret values as markers, plus the read's note. Guides under
	 * .rocketride/ are server text no tool can change, so they show as served. Every tool result still
	 * passes through redactText.
	 */
	private shown(path: string, text: string): { text: string; note: string } {
		return isReferencePath(path) ? { text, note: '' } : this.secrets.hide(path, text);
	}

	/**
	 * Collects searchable files under a directory ('' for the root) within the skip list, text-extension
	 * filter and file budget. A whole-workspace search skips the root's .rocketride/ guides.
	 */
	private async collectSearchFiles(dir: string, out: string[]): Promise<void> {
		if (out.length >= SEARCH_MAX_FILES) return;
		const entries = await this.vfs.list(dir);
		for (const entry of entries) {
			if (out.length >= SEARCH_MAX_FILES) return;
			const path = dir ? `${dir}/${entry.name}` : entry.name;
			if (entry.type === 'dir') {
				if (SKIP_DIRS.has(entry.name) || (dir === '' && entry.name === ROCKETRIDE_ROOT)) continue;
				await this.collectSearchFiles(path, out);
			} else {
				const ext = entry.name.includes('.') ? entry.name.slice(entry.name.lastIndexOf('.') + 1).toLowerCase() : '';
				// a .env file is never read, so a search passes over it
				if (TEXT_EXTENSIONS.has(ext) && !isEnvFile(path)) out.push(path);
			}
		}
	}

	/** A file as read_file shows it, counted as read, for a tool that hands the model a file it made. */
	async page(path: string): Promise<string> {
		return readPage(await this.readFile(path), { path });
	}

	// ── Executors ────────────────────────────────────────────────────────

	/**
	 * read_file: the whole file or a line window of it, stored whole in run memory so a
	 * reference to it copies the file; readPage builds the page the model is shown.
	 * Overlays win over the cache so unsaved buffers are what the agent sees.
	 *
	 * @param offset - Optional 1-based first line of a partial read.
	 * @param limit - Optional line count of a partial read.
	 * @returns The file, or a window under its `[Lines a-b of N in path]` header; either ends with the hidden-secret note, if any.
	 */
	private async readFile(rawPath: unknown, offset?: number, limit?: number): Promise<string> {
		const path = this.readablePath('read_file', rawPath);
		// step: under unsaved typing, also the stored copy a delete is based on. Both reads start together, so no save lands between them
		const dirty = this.vfs.isDirty(path);
		const [read, stored] = await Promise.all([this.vfs.readVersioned(path), dirty ? this.vfs.readVersioned(path, { stored: true }).catch(() => null) : null]);
		let text = String(read.content);
		// step: record the whole file's version and hash, windowed or not — they are what edits are checked against
		const hash = await sha256Hex(text);
		this.tracker.read(path, read.version, hash, stored ? await sha256Hex(String(stored.content)) : hash);
		// step: hide secret values before any window — a window could cut one in half, and half a key no longer matches
		const hidden = this.shown(path, text);
		text = hidden.text;
		const note = hidden.note ? `\n[${hidden.note}]` : '';
		if (offset === undefined && limit === undefined) return text + note;

		const lines = text.split('\n');
		const start = Math.max(1, Math.floor(offset ?? 1));
		const count = Math.max(1, Math.floor(limit ?? lines.length));
		const slice = lines.slice(start - 1, start - 1 + count);
		if (slice.length === 0) return `[EMPTY WINDOW: ${path} has ${lines.length} lines; requested from line ${start}]`;
		return `[Lines ${start}-${start - 1 + slice.length} of ${lines.length} in ${path}]\n${slice.join('\n')}${note}`;
	}

	/**
	 * write_file: whole-file replacement through the VFS. A new file needs no
	 * read; replacing an existing one follows the read-before-edit rule, and
	 * is refused when the file changed since the run last saw it.
	 */
	private async writeFile(rawPath: unknown, content: string): Promise<string> {
		const path = normalizePath(rawPath);
		this.refuseEnv('write_file', path);
		await this.refuseAlias('write_file', path);
		// step: a new file needs no read; replacing an existing one must start from what was read
		let expect = this.vfs.version(path);
		// stat forces no tree load, and asks the backend when the cache can't
		const existed = (await this.vfs.stat(path)) === 'file';
		const seen = existed ? this.requireRead(path, 'write_file') : undefined;
		// step: after Save mine first the file changed in this call, so a refusal still counts as a change (see refusal())
		const saved = (await this.settleUnsaved([path], 'write_file', `change ${path}`))?.choice === 'save';
		let before: string | null = null;
		let text: string | null = null;
		if (seen) {
			const current = await this.vfs.readVersioned(path);
			text = String(current.content);
			if (seen.readVersion !== current.version || seen.readHash !== (await sha256Hex(text))) throw this.staleRefusal('write_file', path, seen.readVersion, current.version, saved);
			expect = current.version;
			before = this.undoText(current.content);
		}
		// step: the cap and what the model is told count the content as it wrote it, markers in place. Counted after
		// the values go back, a write padded to the cap's edge would give away each value's length
		const written = new TextEncoder().encode(content).length;
		if (written > WRITE_MAX_BYTES) {
			throw new Error(`write_file caps at ${WRITE_MAX_BYTES} bytes per file (got ${written}).`);
		}
		// step: the model writes markers; the file gets the values they stand for
		content = this.secrets.reveal(content, path, text, (why) => refusal(`write_file refused: ${why}`, saved));
		await this.writeAt(path, content, expect, before, 'write_file', existed, saved);
		return `Wrote ${written} bytes to ${path}.${await this.noteAfterSave(path, content)}`;
	}

	/**
	 * edit_file: anchored find/replace against the cached content — the
	 * partial-update surface. Refused when the file was not read this run,
	 * and when the anchor is missing or ambiguous, with recovery guidance in
	 * the error.
	 *
	 * @param oldString - Exact text to replace.
	 * @param replaceAll - Replace every occurrence instead of requiring uniqueness.
	 * @returns A confirmation naming the occurrence count.
	 */
	private async editFile(rawPath: unknown, oldString: string, newString: string, replaceAll: boolean): Promise<string> {
		const path = normalizePath(rawPath);
		this.refuseEnv('edit_file', path);
		await this.refuseAlias('edit_file', path);
		// step: a path the view refuses, such as the read-only .rocketride/, is refused before any anchor is matched
		this.vfs.assertWritable?.(path);
		if (!oldString) throw new Error('edit_file needs a non-empty oldString anchor.');
		if (oldString === newString) throw new Error('oldString and newString are identical — nothing to change.');
		const seen = this.requireRead(path, 'edit_file');
		const choice = (await this.settleUnsaved([path], 'edit_file', `change ${path}`))?.choice ?? null;
		const saved = choice === 'save';
		const { content, version } = await this.vfs.readVersioned(path);
		const text = String(content);
		// step: refuse a marker this file does not hold; the replacement's markers become the values they stand for
		const refuse = (why: string): Error => refusal(`edit_file refused: ${why}`, saved);
		this.secrets.reveal(oldString, path, text, refuse, true);
		this.secrets.reveal(newString, path, text, refuse, true);
		const stale = seen.readVersion !== version || seen.readHash !== (await sha256Hex(text));

		// step: match the anchor against the file as the model sees it, markers in place, so an anchor cannot test a guess at a hidden value
		const found = this.secrets.anchors(path, text, oldString);

		// step: count anchors — zero is a miss, several without replaceAll is ambiguous. On a
		// file that changed since the read, only an anchor that names one place still applies
		const occurrences = found.length;
		if (stale && occurrences !== 1) throw this.staleRefusal('edit_file', path, seen.readVersion, version, saved);
		if (occurrences === 0) {
			throw new Error(`edit_file: oldString not found in ${path}. Re-read the file — the anchor must match exactly, including whitespace.`);
		}
		if (occurrences > 1 && !replaceAll) {
			throw new Error(`edit_file: oldString matches ${occurrences} places in ${path}. Extend the anchor to make it unique, or pass replaceAll: true.`);
		}

		// step: splice the replacement in as written, so '$&' and '$$' in newString stay literal; a value put back where a read of the new text would show it is refused
		const updated = this.secrets.revealEdit(path, text, replaceAll ? found : found.slice(0, 1), newString, refuse);
		// step: the cap counts the new text as a read would show it, markers in place, so an edit to the cap's edge cannot measure a value
		const size = new TextEncoder().encode(this.shown(path, updated).text).length;
		if (size > WRITE_MAX_BYTES) {
			throw new Error(`edit_file result exceeds the ${WRITE_MAX_BYTES}-byte file cap.`);
		}
		const writer = this.vfs.lastWriter(path);
		await this.writeAt(path, updated, version, this.undoText(content), 'edit_file', true, saved);
		const note = stale ? ` ${this.appliedNote(choice, writer, path)}` : '';
		return `Replaced ${occurrences} occurrence(s) in ${path}.${note}${await this.noteAfterSave(path, updated)}`;
	}

	/** What an edit result adds when the file had changed since the read and the anchor still matched once. */
	private appliedNote(choice: 'save' | 'discard' | null, writer: string | undefined, path: string): string {
		if (choice === 'save') return `The user saved their unsaved changes first; your anchor still matched once in the saved text, so the edit was applied on top of it. Read ${path} again before further edits.`;
		if (choice === 'discard') return `The user discarded their unsaved changes; your anchor still matched once in the stored file, so the edit was applied there. Read ${path} again before further edits.`;
		return `The file had changed since you read it${writer ? ` (last writer: ${writer})` : ''}; your anchor still matched once, so the edit was applied to the current content. Read it again before further edits.`;
	}

	/**
	 * list_directory: one directory's entries, from the cache or the backend.
	 *
	 * @param rawPath - Agent-supplied directory path ('' for the root).
	 * @returns JSON entries [{name, type}].
	 */
	private async listDirectory(rawPath: unknown): Promise<string> {
		const entries = await this.vfs.list(normalizePath(rawPath, true));
		return JSON.stringify(entries, null, 1);
	}

	/**
	 * stat_file: existence and kind, from the cache or the backend.
	 *
	 * @returns JSON {exists, type?}.
	 */
	private async statFile(rawPath: unknown): Promise<string> {
		const path = normalizePath(rawPath);
		const type = await this.vfs.stat(path);
		return JSON.stringify(type === null ? { exists: false } : { exists: true, type });
	}

	/**
	 * The path a read names, checked as every read checks it: a path the store takes, and no `.env` file.
	 * read_file and file_url both read a file as stored, so one check serves both.
	 *
	 * @param op - The tool, for the refusal's words.
	 * @param rawPath - The path as the model passed it.
	 * @returns The canonical path.
	 * @throws normalizePath's error for a path the store refuses; a RefusedError for a `.env` file.
	 */
	private readablePath(op: string, rawPath: unknown): string {
		const path = normalizePath(rawPath);
		this.refuseEnv(op, path);
		return path;
	}

	/**
	 * file_url: the link to one generated file, as the server signs it. Only a file generate_media returned in
	 * this run (this turn) gets one: a link serves the file as stored, so it would not hide what a read hides;
	 * the host signs the path as an account-store path, untranslated, so any other path could name a store file
	 * no read tool reads (`.projects/.appdev/<app>/...`); and the caller's own `.tmp` also holds the person's
	 * attachments and what other pipelines wrote, of any type (an `.svg` or `.html` runs script where it is
	 * opened). The path is checked as a read's is first (`.env`, refused characters, traversal), then refused
	 * unless it is under the caller's own `.tmp` exactly as the model wrote it and is one generate_media
	 * returned, before anything is asked of the host. Rated free (approval.ts).
	 *
	 * @param links - Gives the link, and holds the files generate_media returned (the toolkit offers the tool only with them).
	 * @param rawPath - The file's path, as a tool returned it.
	 * @returns The step: its act, and the run that answers JSON {url, validForSeconds}.
	 * @throws normalizePath's error or a RefusedError for a path a read refuses; a RefusedError for any path but a file generate_media returned in this run.
	 */
	private async prepareUrl(links: StoredLinks, rawPath: unknown): Promise<ToolStep> {
		const path = this.readablePath('file_url', rawPath);
		// step: the caller's own top-level .tmp, as written (not `.tmp` itself, not a team's or a subfolder's .tmp, nothing normalizePath had to change), and a file generate_media returned this turn
		if (rawPath !== path || !path.startsWith(GENERATED_FOLDER) || path.length === GENERATED_FOLDER.length || !links.generated.has(path)) {
			throw new RefusedError(`file_url refused: ${path} is not a file generate_media returned in this turn. file_url links only those (the exact path generate_media returned, under ${GENERATED_FOLDER}); name any other file to the user by its path instead. An item made in an earlier turn is still shown in the chat.`);
		}
		return {
			act: { name: FILE_URL_TOOL, params: [path] },
			run: async () => JSON.stringify({ url: await links.sign(path, FILE_URL_SECONDS), validForSeconds: FILE_URL_SECONDS }),
		};
	}

	/**
	 * search_files: literal (default) or regex content search, walking and
	 * reading through the VFS so results include unsaved buffers and warm
	 * the cache as they go.
	 *
	 * @param pattern - The text or regex to find.
	 * @param rawPath - Optional directory to search under, or one file to search ('' = whole tree).
	 * @param isRegex - Treat pattern as a JavaScript regular expression.
	 * @param maxResults - Result cap (clamped to SEARCH_MAX_RESULTS).
	 * @returns Matches as path:line:text rows, or a no-match message.
	 */
	private async searchFiles(pattern: string, rawPath?: unknown, isRegex?: boolean, maxResults?: number): Promise<string> {
		if (!pattern) throw new Error('search_files needs a pattern.');
		const cap = Math.min(Math.max(1, maxResults ?? SEARCH_DEFAULT_RESULTS), SEARCH_MAX_RESULTS);
		// step: compile once — literal searches are case-insensitive substring
		let matcher: (line: string) => boolean;
		if (isRegex) {
			let re: RegExp;
			try {
				re = new RegExp(pattern);
			} catch (err) {
				throw new Error(`Invalid regular expression: ${(err as Error).message}`);
			}
			matcher = (line) => re.test(line);
		} else {
			const needle = pattern.toLowerCase();
			matcher = (line) => line.toLowerCase().includes(needle);
		}

		// step: bounded walk, then read through the cache; a file path searches that one file
		const root = normalizePath(rawPath ?? '', true);
		const files: string[] = [];
		if (root && (await this.vfs.stat(root)) === 'file') {
			this.refuseEnv('search_files', root);
			files.push(root);
		} else await this.collectSearchFiles(root, files);
		const contents: Array<[file: string, content: string]> = [];
		for (let i = 0; i < files.length; i += SEARCH_READ_BATCH) {
			// step: one batched read per chunk — unreadable files come back omitted
			const batch = files.slice(i, i + SEARCH_READ_BATCH);
			const read = await this.vfs.readMany(batch);
			for (const file of batch) {
				const raw = Object.hasOwn(read, file) ? read[file] : undefined;
				if (raw !== undefined && String(raw).length <= SEARCH_MAX_FILE_CHARS) contents.push([file, String(raw)]);
			}
		}

		// step: hide every file once before scanning any — a value that only a later file names as a secret must not show in an earlier one
		for (const [file, content] of contents) this.shown(file, content);
		const matches: string[] = [];
		for (const [file, content] of contents) {
			if (matches.length >= cap) break;
			// step: match and clip the text with its secrets hidden, so no line shows one and no pattern can probe one
			const lines = this.shown(file, content).text.split('\n');
			for (let n = 0; n < lines.length && matches.length < cap; n++) {
				if (matcher(lines[n])) matches.push(`${file}:${n + 1}: ${lines[n].trim().slice(0, 200)}`);
			}
		}

		if (matches.length === 0) return `No matches for '${pattern}' in ${files.length} files searched.`;
		const header = matches.length >= cap ? `Showing first ${cap} matches (cap reached — narrow the pattern or path):` : `${matches.length} match(es):`;
		return `${header}\n${matches.join('\n')}`;
	}

	/**
	 * rename: move within the tree; the backend enforces any structural
	 * rules about what may move where. A `.env` file moves neither in nor
	 * out, nor inside a folder, and a file holding a hidden key, or a folder with one inside, stays put,
	 * as does one whose text cannot be checked (see refuseSecretMove).
	 */
	private async rename(rawOld: unknown, rawNew: unknown): Promise<string> {
		const oldPath = normalizePath(rawOld);
		const newPath = normalizePath(rawNew);
		this.refuseEnv('rename', oldPath, newPath);
		await this.refuseAlias('rename', oldPath, newPath);
		// step: what the move takes along, by name first; a folder holding a .env file stops here
		const type = await this.vfs.stat(oldPath);
		const takenAlong = type === 'dir' ? await this.folderToCheck('rename', oldPath) : type === 'file' ? [oldPath] : [];
		// step: both ends — the target's dirty buffer would be overwritten too
		const settled = await this.settleUnsaved([oldPath, newPath], 'rename', `move ${oldPath} to ${newPath}`);
		// step: the user's text landed, so the move the agent planned is out of date
		if (settled?.choice === 'save') throw new Error(`rename refused: the user saved their unsaved changes in ${listPaths(settled.dirty)} first, so the files changed since you planned the move. Read ${listPaths(settled.dirty)} again, then ask the user whether to move ${oldPath} to ${newPath}.`);
		// step: checked on the text that would move, once unsaved changes are settled; the versions are taken before the check reads, so a save after it shows at the move
		const checked = new Map(takenAlong.map((path) => [path, this.vfs.version(path)]));
		await this.refuseSecretMove(oldPath, newPath, takenAlong);
		const ends = await this.undoEnds(oldPath, newPath);
		this.refuseDirty([oldPath, newPath], 'rename');
		this.refuseChangedSinceCheck(oldPath, newPath, type, checked);
		const from = { old: this.vfs.version(oldPath), new: this.vfs.version(newPath) };
		const moving = this.vfs.rename(oldPath, newPath, AGENT_ORIGIN);
		// step: the old path is gone from the listing, so the approvals learn of the move here (agentMarkedUnder); marked at the call, as the view counts it
		markAgentPath(this.vfs, oldPath);
		const left = { old: this.vfs.version(oldPath), new: this.vfs.version(newPath) };
		try {
			await moving;
		} catch (err) {
			// step: a rename the view counted may have moved the file in part
			if (ends && left.old !== from.old) {
				this.undo.failed(oldPath, ends.old.content, from.old);
				this.undo.failed(newPath, ends.new.content, from.new);
			}
			throw err;
		}
		this.tracker.renamed(oldPath, newPath, (p) => this.vfs.version(p));
		if (ends) {
			await this.undo.landed(oldPath, ends.old.content, from.old, { version: left.old, content: null }, ends.old.version);
			await this.undo.landed(newPath, ends.new.content, from.new, { version: left.new, content: ends.old.content }, ends.new.version);
		}
		return `Renamed ${oldPath} to ${newPath}.`;
	}

	/**
	 * What both ends of a rename hold before it, for Undo. A folder's move
	 * cannot be undone, and neither can a move onto a folder.
	 *
	 * @returns Each end's content (null for no file) and the version it was read at; null when Undo cannot cover the rename.
	 */
	private async undoEnds(oldPath: string, newPath: string): Promise<{ old: { content: string; version: number }; new: { content: string | null; version: number } } | null> {
		const [fromType, toType] = [await this.vfs.stat(oldPath), await this.vfs.stat(newPath)];
		if (fromType === 'dir' || toType === 'dir') this.undo.unavailable('this turn moved a folder');
		if (fromType !== 'file' || toType === 'dir') return null;
		const source = await this.vfs.readVersioned(oldPath, { stored: true });
		const target = toType === 'file' ? await this.vfs.readVersioned(newPath, { stored: true }) : { content: null, version: this.vfs.version(newPath) };
		const content = this.undoText(source.content);
		const replaced = target.content === null ? null : this.undoText(target.content);
		if (content === null || (target.content !== null && replaced === null)) return null;
		return { old: { content, version: source.version }, new: { content: replaced, version: target.version } };
	}

	private async createDirectory(rawPath: unknown): Promise<string> {
		const path = normalizePath(rawPath);
		await this.refuseAlias('create_directory', path);
		await this.vfs.mkdir(path, AGENT_ORIGIN);
		return `Created directory ${path}.`;
	}

	/**
	 * delete_file, made ready. The act names the target for the approval list, since a delete does not go
	 * through the client. The root and paths the view refuses are refused before the user is asked; unsaved
	 * changes are asked about in the run, after the card, because a prepare only reads.
	 * @param recursive - Required true to remove a directory and its contents.
	 */
	private async prepareDelete(rawPath: unknown, recursive: boolean): Promise<ToolStep> {
		const path = normalizePath(rawPath);
		this.refuseEnv('delete_file', path);
		await this.refuseAlias('delete_file', path);
		this.vfs.assertWritable?.(path);
		const type = await this.vfs.stat(path);
		if (type === null) throw new Error(`No such path: ${path}`);
		if (type === 'dir' && !recursive) {
			throw new Error(`${path} is a directory — pass recursive: true to delete it and its contents.`);
		}
		if (type === 'dir') await this.folderToCheck('delete_file', path);
		if (!this.canSettle([path])) this.refuseDirty([path], 'delete_file');
		return {
			act: { name: type === 'dir' ? 'delete_folder' : 'delete_file', params: [path] },
			run: () => this.undo.track(this.deleteNow(path, type)),
		};
	}

	/**
	 * delete_file's run, once its act is let through.
	 *
	 * @param type - What the prepare found there.
	 */
	private async deleteNow(path: string, type: 'file' | 'dir'): Promise<string> {
		// step: the user may have typed while the card waited
		const settled = await this.settleUnsaved([path], 'delete_file', `delete ${path}`);
		// step: the user's text landed, so the delete the agent planned is out of date
		if (settled?.choice === 'save') throw new Error(`delete_file refused: the user saved their unsaved changes in ${listPaths(settled.dirty)} first, so ${path} changed since you decided to delete it. Read it again, then ask the user whether to delete it.`);
		// step: a .env file saved into the folder while the card waited goes with it, so the prepare's check runs again
		if (type === 'dir') await this.folderToCheck('delete_file', path);
		// step: what Undo needs: the file's content before the delete; a folder's delete cannot be undone
		if (type === 'dir') this.undo.unavailable('this turn deleted a folder');
		const read = type === 'file' ? await this.deletedContent(path) : null;
		const before = read ? this.undoText(read.content) : null;
		this.refuseDirty([path], 'delete_file');
		// step: the files a folder holds go with it, read or not, so each is a deletion of its own
		const held = type === 'dir' ? this.vfs.listEntries().flatMap((entry) => (entry.type === 'file' && entry.path.startsWith(`${path}/`) ? [entry.path] : [])) : [];
		// step: and on the view's listing in the delete's own block, for one saved while that walk listed
		this.refuseEnvHeld('delete_file', path, held);
		const from = this.vfs.version(path);
		const deleting = this.vfs.delete(path, AGENT_ORIGIN, this.tracker.get(path)?.storedHash);
		// step: a deleted path is gone from the listing, so the approvals learn of the delete here (agentMarkedUnder); marked at the call, as the view counts it
		markAgentPath(this.vfs, path);
		const mine = this.vfs.version(path);
		try {
			await deleting;
		} catch (err) {
			if (err instanceof StaleWriteError) throw new RefusedError(`delete_file refused: ${path} changed since you read it. Read it again, then ask the user whether to delete it.`);
			// step: a delete the view counted may have landed
			if (read && before !== null && mine !== from) this.undo.failed(path, before, from);
			throw err;
		}
		this.tracker.deleted(path, mine, held);
		if (read && before !== null) await this.undo.landed(path, before, from, { version: mine, content: null }, read.version);
		// a file's delete counts the lines it removed; a folder's leaves its files uncounted
		if (type === 'file') this.countChange(path, read && before !== null ? before : undefined, null);
		return `Deleted ${path}.`;
	}

	/**
	 * What a delete of a file replaces, for Undo: the staged content while the change is staged, otherwise
	 * the server's copy read afresh, since the cache may predate a teammate's change.
	 */
	private async deletedContent(path: string): Promise<{ content: unknown; version: number }> {
		const staged = this.vfs.changedPaths?.().has(path) === true;
		// step: drop the cached copy, so the read takes the server's
		if (!staged) this.vfs.invalidate(path);
		return this.vfs.readVersioned(path, { stored: true });
	}

	// ── Toolkit surface ──────────────────────────────────────────────────

	/** file_url, where the host can give a stored file's link. */
	private urlTools(): AgentTool[] {
		const links = this.links;
		if (!links) return [];
		return [
			new AgentTool({
				name: FILE_URL_TOOL,
				description: `The URL of one generated file: an image, audio clip or video generate_media stored under ${GENERATED_FOLDER} in this turn, given the path it returned exactly. It works for no other file: workspace files and files of earlier turns are refused, so name those to the user by their path. The URL opens or plays the file in a browser and stops working after ${FILE_URL_SECONDS / 60} minutes, so give it to the user or use it now; never write it into a file.`,
				parameters: {
					type: 'object',
					properties: { path: { type: 'string', description: `The generated file's path as generate_media returned it (${GENERATED_FOLDER}<name>)` } },
					required: ['path'],
					additionalProperties: false,
				},
				prepare: (a) => this.prepareUrl(links, a.path),
			}),
		];
	}

	tools(): AgentTool[] {
		return [
			new AgentTool({
				name: 'read_file',
				description: `Read one file as UTF-8 text, or a line window of it via offset/limit (1-based). Reads see unsaved editor buffers. One read shows at most about ${SUMMARY_HARD_CAP} characters of whole lines; a longer file or window comes back as its first part, ending with the offset to read on from, and a whole read of a long Markdown file returns its section outline with line ranges.`,
				parameters: {
					type: 'object',
					properties: {
						path: { type: 'string', description: 'Workspace-relative file path' },
						offset: { type: 'number', description: 'Optional 1-based first line of a partial read' },
						limit: { type: 'number', description: 'Optional number of lines to return' },
					},
					required: ['path'],
					additionalProperties: false,
				},
				execute: (a) => this.readFile(a.path, numberArg(a, 'offset', true), numberArg(a, 'limit', true)),
				show: readPage,
			}),
			new AgentTool({
				name: 'list_directory',
				description: "List one directory's entries ('' lists the workspace root). Entries carry name and type.",
				parameters: {
					type: 'object',
					properties: { path: { type: 'string', description: "Workspace-relative directory path; '' for the root" } },
					additionalProperties: false,
				},
				execute: (a) => this.listDirectory(a.path ?? ''),
			}),
			new AgentTool({
				name: 'stat_file',
				description: 'Whether a path exists and whether it is a file or a directory.',
				parameters: {
					type: 'object',
					properties: { path: { type: 'string', description: 'Workspace-relative path' } },
					required: ['path'],
					additionalProperties: false,
				},
				execute: (a) => this.statFile(a.path),
			}),
			...this.urlTools(),
			new AgentTool({
				name: 'search_files',
				description: `Search file contents across the workspace (or one subtree or file). Literal case-insensitive by default; set isRegex for a JavaScript regex. Returns path:line:text matches, capped at ${SEARCH_MAX_RESULTS}. Build trees are skipped, and so are the .rocketride/ guides unless path names them.`,
				parameters: {
					type: 'object',
					properties: {
						pattern: { type: 'string', description: 'Text or regex to find' },
						path: { type: 'string', description: 'Optional directory to search under, or one file to search; omit for the whole workspace' },
						isRegex: { type: 'boolean', description: 'Treat pattern as a regular expression' },
						maxResults: { type: 'number', description: `Match cap (default ${SEARCH_DEFAULT_RESULTS}, max ${SEARCH_MAX_RESULTS})` },
					},
					required: ['pattern'],
					additionalProperties: false,
				},
				execute: (a) => this.searchFiles(String(a.pattern), a.path, a.isRegex === true, numberArg(a, 'maxResults', true)),
			}),
			new AgentTool({
				name: 'edit_file',
				description: 'PREFERRED way to change an existing file: replace an exact text anchor. oldString must match the file exactly (including whitespace) and be unique unless replaceAll is true. Refused unless you read the file this run. If the file changed since, the edit applies only when oldString matches exactly one place in the current content. A file with unsaved editor changes asks the user first.',
				parameters: {
					type: 'object',
					properties: {
						path: { type: 'string', description: 'Workspace-relative path to edit' },
						oldString: { type: 'string', description: 'Exact existing text to replace' },
						newString: { type: 'string', description: 'The replacement text' },
						replaceAll: { type: 'boolean', description: 'Replace every occurrence instead of requiring a unique anchor' },
					},
					required: ['path', 'oldString', 'newString'],
					additionalProperties: false,
				},
				execute: (a) => this.undo.track(this.editFile(a.path, String(a.oldString), String(a.newString), a.replaceAll === true)),
			}),
			new AgentTool({
				name: 'write_file',
				description: `Create a file or replace one COMPLETELY with new UTF-8 content (for targeted changes use edit_file instead). Creates missing parent directories. Cap ${WRITE_MAX_BYTES} bytes. Replacing an existing file is refused unless you read it this run and it has not changed since; a new file needs no read. A file with unsaved editor changes asks the user first.`,
				parameters: {
					type: 'object',
					properties: {
						path: { type: 'string', description: 'Workspace-relative path to write' },
						content: { type: 'string', description: 'The complete new file content' },
					},
					required: ['path', 'content'],
					additionalProperties: false,
				},
				execute: (a) => this.undo.track(this.writeFile(a.path, String(a.content))),
			}),
			new AgentTool({
				name: 'rename',
				description: 'Move or rename a file or directory.',
				parameters: {
					type: 'object',
					properties: {
						oldPath: { type: 'string', description: 'Current workspace-relative path' },
						newPath: { type: 'string', description: 'New workspace-relative path' },
					},
					required: ['oldPath', 'newPath'],
					additionalProperties: false,
				},
				execute: (a) => this.undo.track(this.rename(a.oldPath, a.newPath)),
			}),
			new AgentTool({
				name: 'create_directory',
				description: 'Create a directory (parents included).',
				parameters: {
					type: 'object',
					properties: { path: { type: 'string', description: 'Workspace-relative directory path to create' } },
					required: ['path'],
					additionalProperties: false,
				},
				execute: (a) => this.createDirectory(a.path),
			}),
			new AgentTool({
				name: 'delete_file',
				description: 'Delete a file, or a directory with recursive: true.',
				parameters: {
					type: 'object',
					properties: {
						path: { type: 'string', description: 'Workspace-relative path to delete' },
						recursive: { type: 'boolean', description: 'Required true to delete a directory and its contents' },
					},
					required: ['path'],
					additionalProperties: false,
				},
				prepare: (a) => this.prepareDelete(a.path, a.recursive === true),
			}),
		];
	}
}
