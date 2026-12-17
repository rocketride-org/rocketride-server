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

/** Workspace file recording which node versions the schema files hold. */
export const SERVICES_SYNC_FILE = 'services-sync.json';

/** How many node definitions the sync asks the server for at once. */
export const SERVICE_FETCH_CONCURRENCY = 4;

/** The sidecar's record of one node: the digest its schema file was fetched at. */
interface SyncRecord {
	sha256: string;
}

/**
 * The digest the list gives a node, or undefined for a node with none.
 * Every node of a current server has one (a published node its row's, a
 * node the engine serves itself a digest of its definition); only a
 * server that predates the digests sends none, and such a node is
 * fetched on every sync.
 *
 * @param entry - The node's list entry.
 * @returns The digest, or undefined.
 */
function digestOf(entry: unknown): string | undefined {
	const digest = entry && typeof entry === 'object' ? (entry as Record<string, unknown>).sha256 : undefined;
	return typeof digest === 'string' && digest ? digest : undefined;
}

/**
 * Read the sidecar. A missing or unreadable one is an empty record, so
 * every node is fetched again.
 *
 * @param sidecarPath - Path of `.rocketride/services-sync.json`.
 * @returns The recorded list version and the per-node records.
 */
function readSyncRecord(sidecarPath: string): { version: unknown; nodes: Record<string, SyncRecord> } {
	try {
		const parsed = JSON.parse(fs.readFileSync(sidecarPath, 'utf-8'));
		const nodes: Record<string, SyncRecord> = {};
		if (parsed && typeof parsed === 'object' && parsed.nodes && typeof parsed.nodes === 'object' && !Array.isArray(parsed.nodes)) {
			for (const [name, record] of Object.entries(parsed.nodes as Record<string, unknown>)) {
				const digest = digestOf(record);
				if (digest) nodes[name] = { sha256: digest };
			}
		}
		return { version: parsed && typeof parsed === 'object' ? (parsed.version ?? null) : null, nodes };
	} catch {
		return { version: null, nodes: {} };
	}
}

/**
 * Whether a path is a regular file itself (a link to one is not).
 *
 * @param target - The path.
 * @returns True for a regular file.
 */
function isRegularFile(target: string): boolean {
	try {
		return fs.lstatSync(target).isFile();
	} catch {
		return false;
	}
}

/** The sync refused to run: the workspace's catalog folder is a link or does not resolve inside the workspace. */
export class ServiceCatalogSyncRefused extends Error {
	constructor(message: string) {
		super(message);
		this.name = 'ServiceCatalogSyncRefused';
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
 * The platform's reason for a refused removal.
 *
 * @param err - What the removal threw.
 * @returns Its message.
 */
function reasonOf(err: unknown): string {
	return err instanceof Error ? err.message : String(err);
}

/**
 * Sync the services catalog + per-component schemas into .rocketride/.
 *
 * The workspace is a cache of what the server serves, keyed by each
 * node's digest (`sha256` on the list entry). A node's full definition is
 * fetched, one node per request and at most
 * {@link SERVICE_FETCH_CONCURRENCY} at a time, only when it has no schema
 * file, the sidecar (`.rocketride/services-sync.json`) has no record of
 * it, its digest differs from the recorded one, the list gives it no
 * digest (a server that predates the digests), or the list's `version` differs from the recorded one (an
 * engine upgrade can change an expansion without changing a digest).
 * Every other schema file is left untouched. A node whose fetch fails
 * keeps its schema file and its old record, so the next sync retries it.
 *
 * The sync owns three things and nothing else: the schema folder, which
 * after a sync holds exactly what the server serves (one file per node,
 * every older file and folder removed, a link unlinked and never
 * followed; an entry the platform will not let go of is named and the
 * sync goes on), and `services-catalog.json` (name, classType,
 * first-sentence description, lanes, and the optional invoke, sourceKind,
 * capabilities and sha256) and `services-sync.json`, both rewritten whole
 * from the list each run. Nothing else under `.rocketride/` or in the
 * workspace is touched. The sync never works through a link: a
 * `.rocketride` or schema folder that is a link, or resolves outside its
 * place in the workspace, is refused before anything is read, written or
 * removed; an entry whose name ends in a dot or a space is named and left
 * alone; and a node whose name is held by something that could not be
 * removed fails, with nothing written to it.
 *
 * The schema file is the fetched definition VERBATIM: the node's
 * configuration schema as `getService(name)` answers it for this
 * connection, which is what anything writing a `.pipe` — a generator, a
 * builder, an agent — reads to know what a component takes.
 *
 * @param workspaceRoot - Workspace directory.
 * @param services - The services map from the client's getServices().
 * @param fetchService - Asks the server for one node's full definition.
 * @param onProgress - Progress line sink.
 * @param options - The list's `version`.
 * @throws ServiceCatalogSyncRefused when `.rocketride` or its schema folder is a link, not a folder, or resolves
 *   elsewhere; the reason is also sent to `onProgress`, and nothing was touched.
 */
export async function syncServiceCatalog(workspaceRoot: string, services: Record<string, unknown>, fetchService: ServiceFetcher, onProgress: ProgressSink = () => {}, options: SyncServiceCatalogOptions = {}): Promise<void> {
	const root = path.resolve(workspaceRoot);
	const cacheDir = path.join(root, '.rocketride');
	const schemaDir = path.join(cacheDir, 'schema');
	const sidecarPath = path.join(cacheDir, SERVICES_SYNC_FILE);

	// step: the boundary, before anything is read, written or removed. A
	// .rocketride or schema folder that is a link (or resolves elsewhere)
	// would carry every write and every removal of the sync to where it points
	// A workspace folder not created yet has no links under it to resolve
	const realRoot = fs.existsSync(root) ? fs.realpathSync.native(root) : root;
	for (const [folder, relative] of [
		[cacheDir, ['.rocketride']],
		[schemaDir, ['.rocketride', 'schema']],
	] as const) {
		const refusal = checkCatalogFolder(folder, path.join(realRoot, ...relative));
		if (refusal) {
			onProgress(refusal);
			throw new ServiceCatalogSyncRefused(refusal);
		}
	}
	fs.mkdirSync(schemaDir, { recursive: true });

	const recorded = readSyncRecord(sidecarPath);
	const listVersion = options.engineVersion ?? null;
	const versionChanged = recorded.version !== listVersion;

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
			continue;
		}
		expected.add(`${safeName}.json`);
		schemaPaths.set(name, schemaPath);
	}

	// step: the folder holds exactly what the server serves. Every direct
	// child that is not an expected schema FILE goes, by its name from the
	// listing: a file of a node no longer served (a rename leaves one), a
	// stray file, a folder with everything in it, a link (never followed),
	// and an expected name present as a folder. An older entry left beside
	// the current ones would be read as a node the server serves
	// What each entry is comes from the listing itself, never from a path
	// rebuilt from its name
	let removed = 0;
	const blocked = new Set<string>();
	for (const entry of fs.readdirSync(schemaDir, { withFileTypes: true })) {
		const entryName = entry.name;
		if (unsafeEntryName(entryName)) {
			onProgress(`Skipped '${entryName}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on Windows; remove it by hand.`);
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
	for (const [name, schemaPath] of schemaPaths) {
		if (blocked.has(path.basename(schemaPath))) {
			// A write would go through whatever holds the name (a link it could not unlink): the node fails
			failed.add(name);
			onProgress(`Could not write the schema file of ${name}: what holds its name could not be removed.`);
			continue;
		}
		const digest = digestOf(services[name]);
		const record = recorded.nodes[name];
		if (versionChanged || !digest || !record || record.sha256 !== digest || !isRegularFile(schemaPath)) {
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
				const definition: unknown = await fetchService(name);
				if (definition && typeof definition === 'object' && !Array.isArray(definition)) {
					// Inside the try: a write the platform refuses (a folder that
					// would not go) fails this node alone, not the sync
					writeIfChanged(schemaPath, JSON.stringify(definition, null, 2));
					written = true;
				}
			} catch (err) {
				reason = err instanceof Error ? err.message : String(err);
			}
			if (written) {
				fetched.add(name);
			} else {
				failed.add(name);
				const kept = isRegularFile(schemaPath) ? 'kept its previous schema file' : 'it has no schema file';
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
		// How work reaches a source, and the engine flags a component
		// declares: a chooser cannot derive either from the fields above
		if (svc.sourceKind !== undefined) {
			entry.sourceKind = svc.sourceKind;
		}
		if (svc.capabilities !== undefined) {
			entry.capabilities = svc.capabilities;
		}
		const digest = digestOf(svc);
		if (digest) {
			entry.sha256 = digest;
		}
		return entry;
	});
	writeIfChanged(path.join(cacheDir, 'services-catalog.json'), JSON.stringify(catalog, null, 2));

	// step: the sidecar, last: a record only for a node whose file now
	// matches its digest; a failed node keeps its old record so its digest
	// still differs next time and it is fetched again
	const nodes: Record<string, SyncRecord> = {};
	for (const name of schemaPaths.keys()) {
		const digest = digestOf(services[name]);
		if (failed.has(name)) {
			if (recorded.nodes[name]) nodes[name] = recorded.nodes[name];
		} else if (digest) {
			nodes[name] = { sha256: digest };
		}
	}
	// A refetch of everything for a new list version that did not complete
	// keeps the old version, so the next sync refetches everything again: the
	// old record of a node that failed would otherwise match its digest
	const version = versionChanged && failed.size > 0 ? recorded.version : listVersion;
	writeIfChanged(sidecarPath, JSON.stringify({ version, nodes }, null, 2));

	const kept = schemaPaths.size - fetched.size - failed.size;
	onProgress(`Service catalog synced (${catalog.length} components): ${fetched.size} fetched, ${kept} kept, ${removed} removed, ${failed.size} failed.`);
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
