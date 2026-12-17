/**
 * MIT License
 *
 * Copyright (c) 2026 Aparavi Software AG
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

/**
 * Workspace provisioning operations shared by every RocketRide client
 * front-end (the CLI executable and the VS Code extension): agent docs
 * bundle install, services catalog sync (a cache of the server's node
 * definitions keyed by each node's digest), stub marker merge, gitignore
 * entries, and `/client/*` artifact vendoring.
 *
 * Everything here is plain node fs + fetch — no IDE APIs — so any
 * consumer can compile it in like a library. Progress reporting is a
 * caller-supplied callback; consumers adapt it to their own logger.
 *
 * Behavioral twin of `client-common/python`'s `provision.py` — changes
 * here must be mirrored there.
 */

import * as crypto from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import AdmZip from 'adm-zip';

/** Marker protocol delimiting the managed section of agent stub files. */
export const MARKER_BEGIN = '<!-- ROCKETRIDE:BEGIN -->';
export const MARKER_END = '<!-- ROCKETRIDE:END -->';

/** Filename shape of installed agent docs — the install sweep's scope. */
export const DOC_FILE_PATTERN = /^ROCKETRIDE_.*\.md$/;

/** Workspace stamp file holding the installed bundle's content hash. */
export const DOCS_STAMP_FILE = '.version';

/**
 * Gitignore entries every provisioned workspace carries: the vendored docs
 * and every `.env` and credentials file name an upload refuses (`.npmrc`
 * excepted: a token-free one is registry config), then the re-includes of the
 * three secret-free templates (last: git's last matching pattern wins). The
 * VS Code extension appends this same list (`agents/agent-manager.ts`). An
 * entry counts as present only as the exact unanchored line: a root-only
 * `/.env.*` or `!/.env.sample` does not reach `apps/<app>/`.
 */
export const GITIGNORE_ENTRIES = ['.rocketride/', '.env', '.env.*', '*.env', '.env-*', '.env_*', '.env~*', '.envrc', '.flaskenv', '.dev.vars', '.netrc', '!.env.example', '!.env.sample', '!.env.template'] as const;

/** Progress line sink; consumers route it to their own output/logger. */
export type ProgressSink = (line: string) => void;

/**
 * Normalize a connect URI to an http(s) base URL for /client/* downloads.
 *
 * The SDK carries its own copy of this transform (client-typescript
 * src/client/deploy.ts, createApp) because the vendored client package is
 * self-contained and cannot import this library — keep the two in sync.
 *
 * @param uri - The DAP connect URI (ws/wss/http/https).
 * @returns The http(s) origin with path noise stripped.
 */
export function toHttpBase(uri: string): string {
	return uri
		.replace(/^ws:/i, 'http:')
		.replace(/^wss:/i, 'https:')
		.replace(/\/task\/service\/?$/i, '')
		.replace(/\/+$/, '');
}

/**
 * Write a file only when its content changed. Creates parent dirs.
 *
 * @param filePath - Destination path.
 * @param content - New content (string or bytes).
 * @returns True when the file was written.
 */
export function writeIfChanged(filePath: string, content: string | Buffer): boolean {
	const next = typeof content === 'string' ? Buffer.from(content, 'utf-8') : content;
	if (fs.existsSync(filePath) && next.equals(fs.readFileSync(filePath))) {
		return false;
	}
	fs.mkdirSync(path.dirname(filePath), { recursive: true });
	fs.writeFileSync(filePath, next);
	return true;
}

/**
 * Download one /client/* artifact from the server.
 *
 * @param base - The server's http(s) base URL.
 * @param route - Route under the base (e.g. `client/shell`).
 * @param label - Human label for error messages.
 * @param timeoutMs - Request timeout in milliseconds.
 * @returns The artifact bytes.
 */
export async function fetchArtifact(base: string, route: string, label: string, timeoutMs: number = 60_000): Promise<Buffer> {
	const res = await fetch(new URL(route, `${base}/`), { signal: AbortSignal.timeout(timeoutMs) });
	if (!res.ok) {
		throw new Error(`${base} does not serve the ${label} (HTTP ${res.status})`);
	}
	return Buffer.from(await res.arrayBuffer());
}

/**
 * Install the agent docs bundle into `<workspace>/.rocketride/docs` with
 * the sweep rule.
 *
 * Downloads GET /client/docs (docs.zip), compares its manifest hash to
 * the workspace stamp, and on change deletes every `ROCKETRIDE_*` doc
 * before unpacking the new set — renamed/retired docs cannot linger,
 * while non-matching files a user added survive. Stubs land under
 * `.rocketride/docs/stubs/`.
 *
 * @param workspaceRoot - Workspace directory.
 * @param base - The server's http(s) base URL.
 * @param onProgress - Progress line sink.
 * @returns True when docs were installed or refreshed.
 */
export async function installDocsBundle(workspaceRoot: string, base: string, onProgress: ProgressSink = () => {}): Promise<boolean> {
	const docsDir = path.join(workspaceRoot, '.rocketride', 'docs');
	const stampPath = path.join(docsDir, DOCS_STAMP_FILE);

	// step: download and read the bundle manifest
	const bundle = await fetchArtifact(base, 'client/docs', 'agent docs bundle (docs.zip)');
	const zip = new AdmZip(bundle);
	const manifestEntry = zip.getEntry('manifest.json');
	const manifest = manifestEntry ? JSON.parse(manifestEntry.getData().toString('utf-8')) : { hash: '', files: [] };
	const hash = String(manifest.hash || '');

	// step: unchanged bundle — stamp matches, nothing to do
	if (hash && fs.existsSync(stampPath) && fs.readFileSync(stampPath, 'utf-8').trim() === hash) {
		onProgress('Agent docs already up to date.');
		return false;
	}

	// step: sweep — remove every ROCKETRIDE_* doc so renamed/retired docs
	// cannot fossilize; anything else in the directory survives
	if (fs.existsSync(docsDir)) {
		for (const fileName of fs.readdirSync(docsDir)) {
			if (DOC_FILE_PATTERN.test(fileName)) {
				fs.rmSync(path.join(docsDir, fileName));
			}
		}
	}

	// step: unpack the new set (docs at the root, stubs under stubs/) —
	// entry names are server-supplied, so absolute and traversing names
	// are rejected and every resolved target must stay under docsDir
	fs.mkdirSync(docsDir, { recursive: true });
	const docsRoot = path.resolve(docsDir);
	for (const entry of zip.getEntries()) {
		const entryName = entry.entryName.replace(/\\/g, '/');
		if (entry.isDirectory || entryName === 'manifest.json' || entryName.includes('..') || path.isAbsolute(entryName)) {
			continue;
		}
		const target = path.resolve(docsDir, entryName);
		if (target !== docsRoot && !target.startsWith(docsRoot + path.sep)) {
			onProgress(`Skipped docs entry outside the workspace: ${entry.entryName}`);
			continue;
		}
		fs.mkdirSync(path.dirname(target), { recursive: true });
		fs.writeFileSync(target, entry.getData());
	}
	if (hash) {
		fs.writeFileSync(stampPath, hash + '\n', 'utf-8');
	}
	onProgress(`Agent docs installed (${(manifest.files || []).length} files).`);
	return true;
}

/**
 * Extract the first sentence from an HTML description string.
 *
 * Strips HTML tags first. The strip loops until idempotent so nested or
 * malformed tags like `<scri<x>pt>` collapse fully — a single regex pass
 * would leave `<script>` behind after consuming only the inner `<x>`.
 * Defense-in-depth: the output lands in a JSON catalog file, not
 * rendered as HTML, but the consumer surface may grow.
 *
 * @param description - Raw (possibly HTML) description.
 * @returns The first sentence, tags stripped.
 */
function firstSentence(description: string | undefined): string {
	if (!description) return '';
	let stripped = description;
	let prev: string;
	do {
		prev = stripped;
		stripped = stripped.replace(/<[^>]*>/g, '');
	} while (stripped !== prev);
	const text = stripped.trim();
	// Take first sentence (ends with . ! or ?)
	const match = text.match(/^[^.!?]*[.!?]/);
	return match ? match[0].trim() : text;
}

/**
 * Encode a service name so it is safe - and unique - as a filename.
 * Only `[a-zA-Z0-9._-]` characters survive literally; every other character
 * becomes the percent-escape of its UTF-8 bytes, and each leading dot becomes
 * `%2E` so no schema file is hidden or traversing. The encoding is reversible,
 * hence collision-free: names that differ (`a/b` vs `a_b`) can never land on
 * the same schema file and silently overwrite each other. The Python twin
 * encodes identically so both clients produce the same workspace contents.
 *
 * @param name - Raw service name from the server.
 * @returns Filename-safe name.
 */
function sanitizeServiceName(name: string): string {
	// The /u flag makes each match a whole code point, so astral characters
	// are encoded as one UTF-8 sequence rather than two lone surrogates
	const encoded = name.replace(/[^a-zA-Z0-9._-]/gu, (char) => Array.from(new TextEncoder().encode(char), (byte) => `%${byte.toString(16).toUpperCase().padStart(2, '0')}`).join(''));
	return encoded.replace(/^\.+/, (match) => '%2E'.repeat(match.length));
}

/**
 * Asks the server for one node's full definition (`getService(name)`).
 * Resolves to undefined when the server has no definition for it.
 */
export type ServiceFetcher = (name: string) => Promise<Record<string, unknown> | undefined>;

/** Options of {@link syncServiceCatalog}. */
export interface SyncServiceCatalogOptions {
	/** The list's `version` (the engine's services version). */
	engineVersion?: number;
}

/**
 * What one sync did: the counts of nodes fetched and kept and of
 * schema-folder entries removed, the nodes that failed (each keeps its
 * previous file, or has none, until a later sync succeeds), and what was
 * skipped (an entry of the schema folder left alone for its name, or a
 * list name no file can be made for).
 */
export interface ServiceCatalogSyncResult {
	fetched: number;
	kept: number;
	removed: number;
	failed: string[];
	skipped: string[];
}

/** Workspace file recording which node versions the schema files hold. */
export const SERVICES_SYNC_FILE = 'services-sync.json';

/** How many node definitions the sync asks the server for at once. */
export const SERVICE_FETCH_CONCURRENCY = 4;

/** Workspace file one sync holds while it runs, so a CLI and an editor never sync one workspace at once. */
export const SERVICES_SYNC_LOCK_FILE = 'services-sync.lock';

/** How long a sync waits for another one's lock, in ms. */
export const SERVICE_SYNC_LOCK_WAIT_MS = 10_000;

/** How often a waiting sync looks at the lock again, in ms. */
export const SERVICE_SYNC_LOCK_RETRY_MS = 500;

/** The age, in ms, at which a lock whose holder never removed it is taken over. */
export const SERVICE_SYNC_LOCK_STALE_MS = 300_000;

/** The ending of the temporary file each file the sync writes goes to before it replaces the file. */
const TEMP_SUFFIX = '.rr-sync-tmp';

/** The sidecar's record of one node: the digest its schema file was fetched at and the list version it was fetched under. */
interface SyncRecord {
	sha256: string;
	version: unknown;
}

/**
 * The sync refused to run, and touched nothing: `.rocketride` or its
 * schema folder is a link, is not a folder, or does not resolve to its
 * place in the workspace; or another sync of the workspace held its lock
 * for longer than the sync waits.
 */
export class ServiceCatalogSyncRefused extends Error {
	constructor(message: string) {
		super(message);
		this.name = 'ServiceCatalogSyncRefused';
	}
}

/**
 * The digest an entry carries (a list entry, a single-node answer, a
 * sidecar record), or undefined for none. Every node of a current server
 * has one (a published node its row's, a node the engine serves itself a
 * digest of its definition); only a server that predates the digests
 * sends none, and such a node is fetched on every sync.
 *
 * @param entry - The entry.
 * @returns The digest, or undefined.
 */
function digestOf(entry: unknown): string | undefined {
	const digest = entry && typeof entry === 'object' ? (entry as Record<string, unknown>).sha256 : undefined;
	return typeof digest === 'string' && digest ? digest : undefined;
}

/**
 * Read the sidecar. A missing or unreadable one is an empty record, so
 * every node is fetched again. A node's record that names no version of
 * its own takes the sidecar's top-level `version`.
 *
 * @param sidecarPath - Path of `.rocketride/services-sync.json`.
 * @returns The recorded top-level version and the per-node records.
 */
function readSyncRecord(sidecarPath: string): { version: unknown; nodes: Record<string, SyncRecord> } {
	let parsed: unknown;
	try {
		parsed = JSON.parse(fs.readFileSync(sidecarPath, 'utf-8'));
	} catch {
		return { version: null, nodes: {} };
	}
	if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { version: null, nodes: {} };
	const record = parsed as Record<string, unknown>;
	const topVersion = record.version ?? null;
	const nodes: Record<string, SyncRecord> = {};
	if (record.nodes && typeof record.nodes === 'object' && !Array.isArray(record.nodes)) {
		for (const [name, node] of Object.entries(record.nodes as Record<string, unknown>)) {
			const digest = digestOf(node);
			if (!digest) continue;
			const own = (node as Record<string, unknown>).version;
			nodes[name] = { sha256: digest, version: own === undefined ? topVersion : own };
		}
	}
	return { version: topVersion, nodes };
}

/**
 * Whether a path is a regular file of its own: not a link, and not a hard
 * link shared with another name. A shared file is not taken as current:
 * the sync replaces it, so nothing it writes later goes through to the
 * other name.
 *
 * @param target - The path.
 * @returns True for a regular file with one name.
 */
function isOwnFile(target: string): boolean {
	try {
		const stat = fs.lstatSync(target);
		return stat.isFile() && stat.nlink <= 1;
	} catch {
		return false;
	}
}

/**
 * Whether a listed name cannot be addressed safely on Windows: one that
 * ends in a dot or a space. Windows trims those from the last part of an
 * ordinary path, so such an entry would be read, listed or removed as a
 * different one. It is named and left alone on every platform, so both
 * clients treat a workspace alike; no schema file the sync writes has
 * such a name.
 *
 * @param name - The entry's name in its folder's listing.
 * @returns True for a name the sync does not touch.
 */
function unsafeEntryName(name: string): boolean {
	return name.endsWith('.') || name.endsWith(' ');
}

/**
 * Remove one entry the sync owns, never following a link: a link (a
 * symlink or a junction) is unlinked and what it points at stays, a folder
 * is emptied the same way entry by entry (a link found deeper is unlinked
 * too) and removed, anything else is deleted. What an entry is comes from
 * its folder's listing, never from a path rebuilt from its name.
 *
 * @param target - The entry's absolute path, built from its folder's listing.
 * @param entry - The entry as that listing gives it.
 */
function removeEntry(target: string, entry: fs.Dirent): void {
	if (entry.isSymbolicLink()) {
		// Removes the link itself, a link to a folder and a junction included
		fs.unlinkSync(target);
	} else if (entry.isDirectory()) {
		for (const child of fs.readdirSync(target, { withFileTypes: true })) {
			removeEntry(path.join(target, child.name), child);
		}
		fs.rmdirSync(target);
	} else {
		fs.unlinkSync(target);
	}
}

/**
 * Why the sync must not run through one of its folders, or undefined when
 * the folder is safe (or absent).
 *
 * @param folder - `<workspace>/.rocketride` or its `schema` folder.
 * @param expectedReal - The path the folder must resolve to: the same relative path under the workspace's real path.
 * @returns The refusal, or undefined.
 */
function checkCatalogFolder(folder: string, expectedReal: string): string | undefined {
	const stat = fs.lstatSync(folder, { throwIfNoEntry: false });
	if (!stat) return undefined;
	if (stat.isSymbolicLink()) return `${folder} is a link; the service catalog is not synced through a link.`;
	if (!stat.isDirectory()) return `${folder} is not a folder; the service catalog is not synced.`;
	const real = fs.realpathSync.native(folder);
	const same = process.platform === 'win32' || process.platform === 'darwin' ? real.toLowerCase() === expectedReal.toLowerCase() : real === expectedReal;
	if (!same) return `${folder} resolves to ${real}, not ${expectedReal}; the service catalog is not synced through a link.`;
	return undefined;
}

/**
 * The boundary every writer under `.rocketride` checks first (the catalog
 * sync, `rocketride init`, the editor's docs install): `.rocketride` and
 * `.rocketride/schema` must each be a folder of its own, or absent. A link
 * there, or a folder that resolves elsewhere, would carry every write and
 * removal to where it points. A workspace folder not created yet has no
 * links under it to resolve.
 *
 * @param workspaceRoot - Workspace directory.
 * @param onProgress - Told the refusal, if any.
 * @returns The workspace's absolute path.
 * @throws ServiceCatalogSyncRefused when either folder is a link, not a folder, or resolves elsewhere.
 */
export function checkWorkspaceCache(workspaceRoot: string, onProgress: ProgressSink = () => {}): string {
	const root = path.resolve(workspaceRoot);
	const realRoot = fs.existsSync(root) ? fs.realpathSync.native(root) : root;
	for (const relative of [['.rocketride'], ['.rocketride', 'schema']]) {
		const refusal = checkCatalogFolder(path.join(root, ...relative), path.join(realRoot, ...relative));
		if (refusal) {
			onProgress(refusal);
			throw new ServiceCatalogSyncRefused(refusal);
		}
	}
	return root;
}

/**
 * The platform's reason for a refused operation.
 *
 * @param err - What the operation threw.
 * @returns Its message.
 */
function reasonOf(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

/**
 * Write one file the sync owns, whole or not at all, never through a link.
 *
 * The content goes to a new temporary file beside the target, created
 * exclusively and flushed to disk, which is then renamed over the target.
 * The rename replaces whatever has the target's name (a symlink, a hard
 * link shared with a file elsewhere) instead of writing through it, and a
 * write that fails leaves the previous file whole. A file of its own that
 * already holds the content is not rewritten.
 *
 * @param target - The file's path (its folder exists).
 * @param content - The text, written as UTF-8.
 * @returns True when the file was written.
 * @throws Error when the write or the rename failed; the temporary file is gone and the target is as it was.
 */
function writeCacheFile(target: string, content: string): boolean {
	const next = Buffer.from(content, 'utf-8');
	if (isOwnFile(target) && next.equals(fs.readFileSync(target))) {
		return false;
	}
	const temp = path.join(path.dirname(target), `.${path.basename(target)}.${process.pid}-${crypto.randomBytes(4).toString('hex')}${TEMP_SUFFIX}`);
	const flags = fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | (fs.constants.O_NOFOLLOW ?? 0);
	const fd = fs.openSync(temp, flags, 0o644);
	try {
		try {
			fs.writeSync(fd, next);
			fs.fsyncSync(fd);
		} finally {
			fs.closeSync(fd);
		}
		fs.renameSync(temp, target);
	} catch (err) {
		try {
			fs.unlinkSync(temp);
		} catch {
			// Already gone
		}
		throw err;
	}
	return true;
}

/** The content of a sync lock: the process holding it and when it was taken (ms since the epoch). */
interface SyncLock {
	pid: number;
	timestamp: number;
}

/**
 * Whether a process of this id runs on this machine; true when that cannot be told.
 *
 * @param pid - The process id a lock names.
 * @returns False only for a process known to be gone (or an id no process can have).
 */
function pidAlive(pid: unknown): boolean {
	if (typeof pid !== 'number' || !Number.isInteger(pid) || pid <= 0) return false;
	if (pid === process.pid) return true;
	try {
		// Signal 0 delivers nothing: it only asks whether the process exists
		process.kill(pid, 0);
		return true;
	} catch (err) {
		return (err as NodeJS.ErrnoException).code !== 'ESRCH';
	}
}

/**
 * The lock's content, or undefined when it is gone or holds no such content.
 *
 * @param lockPath - The lock file.
 * @returns What it holds.
 */
function readLock(lockPath: string): Record<string, unknown> | undefined {
	try {
		const parsed: unknown = JSON.parse(fs.readFileSync(lockPath, 'utf-8').slice(0, 4096));
		return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : undefined;
	} catch {
		return undefined;
	}
}

/**
 * Whether a lock found in place was left by a sync that is gone: older
 * than {@link SERVICE_SYNC_LOCK_STALE_MS}, or its process no longer runs.
 * A lock that cannot be read counts as stale once it is older than the
 * wait, so one still being written is never taken.
 *
 * @param lockPath - The lock file.
 * @param holder - Its content as read, or undefined when it could not be read as a lock.
 * @returns True for a stale lock.
 */
function lockIsStale(lockPath: string, holder: Record<string, unknown> | undefined): boolean {
	const now = Date.now();
	if (!holder) {
		try {
			return now - fs.lstatSync(lockPath).mtimeMs > SERVICE_SYNC_LOCK_WAIT_MS;
		} catch {
			return false;
		}
	}
	const timestamp = holder.timestamp;
	if (typeof timestamp !== 'number' || now - timestamp > SERVICE_SYNC_LOCK_STALE_MS) return true;
	return !pidAlive(holder.pid);
}

/**
 * Take the workspace's sync lock, waiting a little for another sync to
 * finish and taking over a stale lock.
 *
 * @param lockPath - `.rocketride/services-sync.lock`.
 * @param onProgress - Progress line sink.
 * @returns The lock's content as written, which {@link releaseSyncLock} matches before removing it.
 * @throws ServiceCatalogSyncRefused when another sync of the workspace still holds the lock after the wait.
 */
async function acquireSyncLock(lockPath: string, onProgress: ProgressSink): Promise<SyncLock> {
	const deadline = Date.now() + SERVICE_SYNC_LOCK_WAIT_MS;
	const flags = fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | (fs.constants.O_NOFOLLOW ?? 0);
	for (;;) {
		const mine: SyncLock = { pid: process.pid, timestamp: Date.now() };
		let fd: number;
		try {
			fd = fs.openSync(lockPath, flags, 0o644);
		} catch (err) {
			if ((err as NodeJS.ErrnoException).code !== 'EEXIST') throw err;
			const holder = readLock(lockPath);
			// Taken over only if it is still the lock judged stale: another sync may have taken it meanwhile
			if (lockIsStale(lockPath, holder) && JSON.stringify(readLock(lockPath)) === JSON.stringify(holder)) {
				try {
					fs.unlinkSync(lockPath);
					continue;
				} catch (unlinkErr) {
					if ((unlinkErr as NodeJS.ErrnoException).code === 'ENOENT') continue;
				}
			}
			if (Date.now() >= deadline) {
				const pid = holder?.pid;
				const message = `Another sync of this workspace is running (process ${pid === undefined || pid === null ? 'unknown' : String(pid)}); the service catalog was not synced.`;
				onProgress(message);
				throw new ServiceCatalogSyncRefused(message);
			}
			await new Promise((resolve) => setTimeout(resolve, SERVICE_SYNC_LOCK_RETRY_MS));
			continue;
		}
		try {
			fs.writeSync(fd, JSON.stringify(mine));
		} finally {
			fs.closeSync(fd);
		}
		return mine;
	}
}

/**
 * Remove the sync lock, if it is still the one this sync wrote (a stale
 * takeover may have replaced it).
 *
 * @param lockPath - The lock file.
 * @param mine - The content this sync wrote.
 */
function releaseSyncLock(lockPath: string, mine: SyncLock): void {
	const held = readLock(lockPath);
	if (held && held.pid === mine.pid && held.timestamp === mine.timestamp) {
		try {
			fs.unlinkSync(lockPath);
		} catch {
			// Already gone
		}
	}
}

/**
 * Sync the services catalog + per-component schemas into .rocketride/.
 *
 * The workspace is a cache of what the server serves, keyed by each
 * node's digest (`sha256` on the list entry). A node's full definition is
 * fetched, one node per request and at most
 * {@link SERVICE_FETCH_CONCURRENCY} at a time, only when it has no schema
 * file, the sidecar (`.rocketride/services-sync.json`) has no record of
 * it, its digest differs from the recorded one, the list version it was
 * fetched under differs from the list's `version` (an engine upgrade can
 * change an expansion without changing a digest), or the list gives it no
 * digest (a server that predates the digests). Every other schema file is
 * left untouched. A node whose fetch fails keeps its schema file and its
 * old record, so the next sync retries it.
 *
 * The sidecar records, per node, the digest of the version the server
 * actually served (the `sha256` the single-node answer carries; the
 * list's digest from a server that sends none) and the list version it
 * was fetched under; its top-level `version` is the list's only when no
 * node failed.
 *
 * The sync owns three things and nothing else: the schema folder, which
 * after a sync holds exactly what the server serves (one file per node,
 * every older file and folder removed, a link unlinked and never
 * followed; an entry the platform will not let go of is named and the
 * sync goes on), and `services-catalog.json` (name, classType,
 * first-sentence description, lanes, and the optional invoke and sha256)
 * and `services-sync.json`, both rewritten whole from the list each run.
 * Nothing else under `.rocketride/` or in the workspace is touched but the
 * sync's lock file (`services-sync.lock`), held while it runs so one
 * workspace is synced by one process at a time. The sync never works
 * through a link: a `.rocketride` or schema folder that is a link, or
 * resolves outside its place in the workspace, is refused before anything
 * is read, created, written or removed; an entry whose name ends in a dot
 * or a space is named and left alone; a node whose name is held by
 * something that could not be removed fails, with nothing written to it;
 * and every file is written whole to a temporary file and renamed over its
 * target, which replaces a link or a hard link at the target instead of
 * writing through it.
 *
 * The schema file is the fetched definition as served (less the digest
 * that rides beside it, which the sidecar records): the node's
 * configuration schema as `getService(name)` answers it for this
 * connection, which is what anything writing a `.pipe` — a generator, a
 * builder, an agent — reads to know what a component takes.
 *
 * @param workspaceRoot - Workspace directory.
 * @param services - The services map from the client's getServices().
 * @param fetchService - Asks the server for one node's full definition (`client.getService`).
 * @param onProgress - Progress line sink.
 * @param options - The list's `version`.
 * @returns What the sync did (also told to `onProgress` in one summary line).
 * @throws ServiceCatalogSyncRefused when `.rocketride` or its schema folder is a link, not a folder, or resolves
 *   elsewhere, or another sync of the workspace holds its lock; the reason is also sent to `onProgress`, and
 *   nothing was touched.
 */
export async function syncServiceCatalog(workspaceRoot: string, services: Record<string, unknown>, fetchService: ServiceFetcher, onProgress: ProgressSink = () => {}, options: SyncServiceCatalogOptions = {}): Promise<ServiceCatalogSyncResult> {
	// step: the boundary, before anything is read, created, written or removed
	const root = checkWorkspaceCache(workspaceRoot, onProgress);
	const cacheDir = path.join(root, '.rocketride');
	const schemaDir = path.join(cacheDir, 'schema');
	const lockPath = path.join(cacheDir, SERVICES_SYNC_LOCK_FILE);
	fs.mkdirSync(cacheDir, { recursive: true });

	// step: one sync of a workspace at a time, across processes: two would
	// read one record and each write files the other's record does not describe
	const mine = await acquireSyncLock(lockPath, onProgress);
	try {
		fs.mkdirSync(schemaDir, { recursive: true });
		return await syncLocked(cacheDir, schemaDir, services, fetchService, onProgress, options.engineVersion ?? null);
	} finally {
		releaseSyncLock(lockPath, mine);
	}
}

/**
 * The sync itself, run while the workspace's sync lock is held (see {@link syncServiceCatalog}).
 *
 * @param cacheDir - `<workspace>/.rocketride`, checked and present.
 * @param schemaDir - Its schema folder, checked and present.
 * @param services - The services map from the list.
 * @param fetchService - Asks the server for one node's full definition.
 * @param onProgress - Progress line sink.
 * @param listVersion - The list's `version`, or null.
 * @returns What the sync did.
 */
async function syncLocked(cacheDir: string, schemaDir: string, services: Record<string, unknown>, fetchService: ServiceFetcher, onProgress: ProgressSink, listVersion: number | null): Promise<ServiceCatalogSyncResult> {
	const sidecarPath = path.join(cacheDir, SERVICES_SYNC_FILE);
	const skipped: string[] = [];

	// step: a temporary file a sync that stopped half-way left beside the catalog or the sidecar
	for (const entry of fs.readdirSync(cacheDir, { withFileTypes: true })) {
		const leftover = path.join(cacheDir, entry.name);
		if (entry.name.endsWith(TEMP_SUFFIX) && isOwnFile(leftover)) {
			try {
				fs.unlinkSync(leftover);
			} catch {
				// Left for the next sync
			}
		}
	}

	const recorded = readSyncRecord(sidecarPath);

	// step: the schema file each component the list names is written to
	const expected = new Set<string>();
	const schemaPaths = new Map<string, string>();
	for (const name of Object.keys(services)) {
		const safeName = sanitizeServiceName(name);
		const schemaPath = path.join(schemaDir, `${safeName}.json`);
		// Defense-in-depth after sanitization: the resolved path must stay
		// strictly inside the schema directory
		if (!path.resolve(schemaPath).startsWith(path.resolve(schemaDir) + path.sep)) {
			onProgress(`Skipped schema write for unsafe service name: ${name}`);
			skipped.push(name);
			continue;
		}
		expected.add(`${safeName}.json`);
		schemaPaths.set(name, schemaPath);
	}

	// step: the folder holds exactly what the server serves. Every direct
	// child that is not an expected schema FILE goes, by its name from the
	// listing: a file of a node no longer served (a rename leaves one), a
	// stray file, a temporary file a stopped sync left, a folder with
	// everything in it, a link (never followed), and an expected name
	// present as a folder. An older entry left beside the current ones
	// would be read as a node the server serves.
	// What each entry is comes from the listing itself, never from a path
	// rebuilt from its name
	let removed = 0;
	const blocked = new Set<string>();
	for (const entry of fs.readdirSync(schemaDir, { withFileTypes: true })) {
		const entryName = entry.name;
		if (unsafeEntryName(entryName)) {
			onProgress(`Skipped '${entryName}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on Windows; remove it by hand.`);
			skipped.push(entryName);
			continue;
		}
		if (expected.has(entryName) && entry.isFile()) continue;
		try {
			removeEntry(path.join(schemaDir, entryName), entry);
			removed++;
		} catch (err) {
			// One entry the platform will not let go of (locked, a permission) does not stop the sync
			onProgress(`Could not remove ${entryName} from .rocketride/schema (${reasonOf(err)}).`);
			// Something that is not a schema file holds a node's name: nothing is written through it
			if (expected.has(entryName)) blocked.add(entryName);
		}
	}

	// step: decide per component whether its schema file is current
	const toFetch: string[] = [];
	const fetched = new Set<string>();
	const failed = new Set<string>();
	const served = new Map<string, string>();
	for (const [name, schemaPath] of schemaPaths) {
		if (blocked.has(path.basename(schemaPath))) {
			// A write would go through whatever holds the name (a link it could not unlink): the node fails
			failed.add(name);
			onProgress(`Could not write the schema file of ${name}: what holds its name could not be removed.`);
			continue;
		}
		const digest = digestOf(services[name]);
		const record = recorded.nodes[name];
		if (!digest || !record || record.sha256 !== digest || record.version !== listVersion || !isOwnFile(schemaPath)) {
			toFetch.push(name);
		}
	}

	// step: fetch the stale components, a few at a time
	let next = 0;
	const worker = async (): Promise<void> => {
		while (next < toFetch.length) {
			const name = toFetch[next++];
			const schemaPath = schemaPaths.get(name) as string;
			let reason = 'the server returned no definition';
			let written = false;
			try {
				const answer: unknown = await fetchService(name);
				if (answer && typeof answer === 'object' && !Array.isArray(answer)) {
					// The digest of the version the server served rides beside the
					// definition: it is recorded, not written, so the schema file is
					// the definition as served
					let definition = answer as Record<string, unknown>;
					const servedDigest = digestOf(definition);
					if (servedDigest) {
						definition = Object.fromEntries(Object.entries(definition).filter(([key]) => key !== 'sha256'));
					}
					// Inside the try: a write the platform refuses (a folder that
					// would not go) fails this node alone, not the sync, and leaves
					// its previous file whole
					writeCacheFile(schemaPath, JSON.stringify(definition, null, 2));
					if (servedDigest) served.set(name, servedDigest);
					written = true;
				}
			} catch (err) {
				reason = reasonOf(err);
			}
			if (written) {
				fetched.add(name);
			} else {
				failed.add(name);
				const kept = isOwnFile(schemaPath) ? 'kept its previous schema file' : 'it has no schema file';
				onProgress(`Could not fetch the definition of ${name} (${reason}); ${kept}.`);
			}
		}
	};
	await Promise.all(Array.from({ length: Math.min(SERVICE_FETCH_CONCURRENCY, toFetch.length) }, worker));

	// step: the master catalog
	const catalog = Object.keys(services).map((name) => {
		const svc = services[name] as Record<string, unknown>;
		const entry: Record<string, unknown> = {
			name,
			classType: svc.classType ?? [],
			description: firstSentence(svc.description as string | undefined),
			lanes: svc.lanes ?? {},
		};
		if (svc.invoke !== undefined) {
			entry.invoke = svc.invoke;
		}
		const digest = digestOf(svc);
		if (digest) {
			entry.sha256 = digest;
		}
		return entry;
	});
	writeCacheFile(path.join(cacheDir, 'services-catalog.json'), JSON.stringify(catalog, null, 2));

	// step: the sidecar, last: for each node whose file is current, the
	// digest of the version written (the served one when the server sends
	// it, so a list read before a publish never names newer bytes) and the
	// list version it was fetched under; a failed node keeps its old record,
	// so it differs next time and the node is fetched again
	const nodes: Record<string, SyncRecord> = {};
	for (const name of schemaPaths.keys()) {
		if (failed.has(name)) {
			if (recorded.nodes[name]) nodes[name] = recorded.nodes[name];
			continue;
		}
		if (fetched.has(name)) {
			const digest = served.get(name) ?? digestOf(services[name]);
			if (digest) nodes[name] = { sha256: digest, version: listVersion };
		} else if (recorded.nodes[name]) {
			nodes[name] = recorded.nodes[name];
		}
	}
	// The top-level version is the list's only when no node failed: a reader
	// that looks at it alone is never told a catalog is current while a node
	// still holds an older version's file
	const version = failed.size === 0 ? listVersion : recorded.version;
	writeCacheFile(sidecarPath, JSON.stringify({ version, nodes }, null, 2));

	const kept = schemaPaths.size - fetched.size - failed.size;
	onProgress(`Service catalog synced (${catalog.length} components): ${fetched.size} fetched, ${kept} kept, ${removed} removed, ${failed.size} failed.`);
	return { fetched: fetched.size, kept, removed, failed: [...failed].sort(), skipped: [...skipped].sort() };
}

/**
 * Merge stub content into existing file content using the marker
 * protocol: replace between markers when present, else append with a
 * separator, else the stub alone.
 *
 * @param existing - Current target file content ('' when absent).
 * @param stubContent - The stub template (with or without markers).
 * @returns The merged file content.
 */
export function mergeStubContent(existing: string, stubContent: string): string {
	const hasMarkers = stubContent.includes(MARKER_BEGIN) && stubContent.includes(MARKER_END);
	const block = hasMarkers ? stubContent.substring(stubContent.indexOf(MARKER_BEGIN), stubContent.indexOf(MARKER_END) + MARKER_END.length) : `${MARKER_BEGIN}\n${stubContent}\n${MARKER_END}`;

	if (existing === '') {
		return hasMarkers ? stubContent : block + '\n';
	}
	const beginIdx = existing.indexOf(MARKER_BEGIN);
	const endIdx = existing.indexOf(MARKER_END);
	if (beginIdx !== -1 && endIdx !== -1 && endIdx > beginIdx) {
		// Replace the existing marked section
		return existing.substring(0, beginIdx) + block + existing.substring(endIdx + MARKER_END.length);
	}
	// Append with separator
	return existing.trimEnd() + '\n\n' + block + '\n';
}

/**
 * Remove the marked block (markers + content between) from a string.
 *
 * @param content - The file content.
 * @returns The content without the managed block, whitespace-collapsed.
 */
export function stripStubContent(content: string): string {
	const beginIdx = content.indexOf(MARKER_BEGIN);
	const endIdx = content.indexOf(MARKER_END);
	if (beginIdx === -1 || endIdx === -1 || endIdx <= beginIdx) {
		return content;
	}
	const before = content.substring(0, beginIdx);
	const after = content.substring(endIdx + MARKER_END.length);
	return (before + after).replace(/\n{3,}/g, '\n\n').trim();
}

/**
 * Install one agent stub from the workspace's downloaded docs bundle.
 *
 * Reads `.rocketride/docs/stubs/<stubSource>` and merges it into
 * `<workspace>/<stubTarget>` via the marker protocol. Line-ending
 * normalized change detection avoids dirtying the repo.
 *
 * @param workspaceRoot - Workspace directory.
 * @param stubSource - Stub filename inside the bundle's stubs/ dir.
 * @param stubTarget - Target path relative to the workspace root.
 * @returns True when the target was created or updated.
 * @throws Error when the stub is not present in the docs bundle.
 */
export function installStub(workspaceRoot: string, stubSource: string, stubTarget: string): boolean {
	const stubPath = path.join(workspaceRoot, '.rocketride', 'docs', 'stubs', stubSource);
	if (!fs.existsSync(stubPath)) {
		throw new Error(`Stub ${stubSource} is not present in the docs bundle — connect to a server to sync docs first`);
	}
	const stubContent = fs.readFileSync(stubPath, 'utf-8');
	const targetPath = path.join(workspaceRoot, stubTarget);
	const existing = fs.existsSync(targetPath) ? fs.readFileSync(targetPath, 'utf-8') : '';
	const next = mergeStubContent(existing, stubContent);
	if (next.replace(/\r\n/g, '\n') === existing.replace(/\r\n/g, '\n')) {
		return false;
	}
	fs.mkdirSync(path.dirname(targetPath), { recursive: true });
	fs.writeFileSync(targetPath, next, 'utf-8');
	return true;
}

/**
 * Ensure the standard entries are git-ignored (the `.env` family, with the
 * committed templates re-included). Creates `.gitignore` when absent;
 * appends only missing entries.
 *
 * The re-includes (`!` lines) must follow every ignore line that could match
 * a template, as git's last match wins: when any ignore line is appended,
 * all of the re-includes are appended after it, even those the file already
 * holds earlier (a repeated line is harmless; a re-include left above a new
 * `.env.*` would no longer apply).
 *
 * @param workspaceRoot - Workspace directory.
 * @returns True when `.gitignore` was created or updated.
 */
export function ensureGitignore(workspaceRoot: string): boolean {
	const gitignorePath = path.join(workspaceRoot, '.gitignore');
	const existing = fs.existsSync(gitignorePath) ? fs.readFileSync(gitignorePath, 'utf-8') : '';
	const lines = existing.split(/\r?\n/).map((line) => line.trim());
	const ignores = GITIGNORE_ENTRIES.filter((entry) => !entry.startsWith('!') && !lines.includes(entry));
	const negations = GITIGNORE_ENTRIES.filter((entry) => entry.startsWith('!') && (ignores.length > 0 || !lines.includes(entry)));
	const missing = [...ignores, ...negations];
	if (missing.length === 0) {
		return false;
	}
	const next = (existing.trimEnd() + '\n' + missing.join('\n') + '\n').replace(/^\n/, '');
	fs.writeFileSync(gitignorePath, next, 'utf-8');
	return true;
}
