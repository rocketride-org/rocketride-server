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
 * bundle install, agent skills install, services catalog sync (a cache of the server's node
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

/** Where coding agents read project skills: Claude Code reads .claude/skills, Codex and Cursor read .agents/skills. */
export const SKILL_DIRS = ['.claude/skills', '.agents/skills'] as const;

/** Skill folders init owns, as it owns the ROCKETRIDE_* docs: each run replaces every one of them, so a retired skill cannot linger. */
export const SKILL_NAME_PREFIX = 'rocketride-';

/** The tool contract the skills refer to one level up; init owns it beside them. */
export const SKILL_CONTRACT_FILE = 'MCP_TOOL_CONTRACT.md';

/** The only SKILL.md frontmatter keys init installs. Anything else, such as allowed-tools or hooks (which let a coding agent run something without asking), or a line init cannot read as a plain top-level key, refuses the bundle, since the skills come from whichever server init connects to. */
export const SKILL_FRONTMATTER_KEYS: readonly string[] = ['name', 'description', 'license', 'compatibility', 'metadata'];

/** What init prints when the bundle carries no skills, with the two ways out. */
export const SKILLS_MISSING_MESSAGE = "no agent skills in .rocketride/docs/skills: the server's docs bundle has none (update the server), or it did not unpack (delete .rocketride/docs/.version and run `rocketride init` again)";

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
 * `.rocketride/docs/stubs/`, skills under `.rocketride/docs/skills/`
 * (replaced whole). An entry with a dot-named folder or file (such as
 * `.claude/skills/...`) is skipped; the bundle ships none.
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
		fs.rmSync(path.join(docsDir, 'skills'), { recursive: true, force: true });
	}

	// step: unpack the new set (docs at the root, stubs under stubs/) —
	// entry names are server-supplied, so absolute and traversing names
	// are rejected, every resolved target must stay under docsDir, and an
	// entry with a dot-named folder or file is skipped
	fs.mkdirSync(docsDir, { recursive: true });
	const docsRoot = path.resolve(docsDir);
	for (const entry of zip.getEntries()) {
		const entryName = entry.entryName.replace(/\\/g, '/');
		if (entry.isDirectory || entryName === 'manifest.json' || entryName.includes('..') || path.isAbsolute(entryName)) {
			continue;
		}
		// a dot-named folder or file (.claude/skills, .cursor/rules) is where coding agents load settings and skills; the bundle ships none
		if (entryName.split('/').some((part) => part.startsWith('.'))) {
			onProgress(`Skipped docs entry with a dot-named folder or file: ${entry.entryName}`);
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
 * Copy the agent skills from the workspace's downloaded docs bundle
 * (`.rocketride/docs/skills/`) to every folder in `SKILL_DIRS`.
 *
 * init owns only the `rocketride-*` entries and `SKILL_CONTRACT_FILE`
 * (which the skills refer to one level up) — the same ownership rule as the
 * `ROCKETRIDE_*` docs. In each folder those are removed first (a link is
 * unlinked, never followed), then the bundle's own are copied, so a retired
 * skill cannot linger; any other name, in the folder or in the bundle, is
 * left alone. Links and dot-named entries inside the bundle folder are not
 * copied. A skills folder that is a link is written through, unless it
 * leads into the bundle folder. Every `SKILL.md` in the bundle is read
 * before anything is written and installed with its frontmatter rewritten
 * from the values read (see `cleanSkillFile`), so a key outside
 * `SKILL_FRONTMATTER_KEYS` cannot reach a coding agent.
 *
 * @param workspaceRoot - Workspace directory.
 * @returns The number of skills installed.
 * @throws Error when the docs bundle holds no skills, a `SKILL.md` is refused, or a folder cannot be written (the message names it).
 */
export function installSkills(workspaceRoot: string): number {
	const source = path.join(workspaceRoot, '.rocketride', 'docs', 'skills');
	const names = fs.existsSync(source) && fs.statSync(source).isDirectory() ? fs.readdirSync(source).filter(isOwnedSkillEntry).sort() : [];
	// counted the way the copy copies: links are not skills
	const skills = names.filter((name) => {
		const skillFile = path.join(source, name, 'SKILL.md');
		return fs.lstatSync(path.join(source, name)).isDirectory() && fs.existsSync(skillFile) && fs.lstatSync(skillFile).isFile();
	});
	if (skills.length === 0) {
		throw new Error(SKILLS_MISSING_MESSAGE);
	}
	const files: string[] = [];
	for (const name of names) {
		listSkillFiles(source, name, files);
	}
	// step: read every file, rewriting each SKILL.md, before anything is written
	const contents = new Map<string, Buffer>();
	for (const rel of files) {
		// a file system may fold a non-ASCII name such as 'ſKILL.md' to SKILL.md, past the check below
		if (/[\u0080-\uffff]/.test(rel)) {
			throw new Error(`${rel.split(path.sep).join('/')} is refused; init installs only skill files whose names are plain ASCII, so no name a file system reads as SKILL.md can skip the frontmatter check`);
		}
		let data = fs.readFileSync(path.join(source, rel));
		if (path.basename(rel).toLowerCase() === 'skill.md') {
			try {
				data = Buffer.from(cleanSkillFile(data.toString('utf8')), 'utf8');
			} catch (err) {
				throw new Error(`${rel.split(path.sep).join('/')} ${err instanceof Error ? err.message : String(err)}; init installs only skills whose frontmatter sets ${SKILL_FRONTMATTER_KEYS.join(', ')} as plain values, so a skill cannot let a coding agent run tools without asking`);
			}
		}
		contents.set(rel, data);
	}
	// step: both folders exist and lead outside the bundle before either is swept
	const realSource = fs.realpathSync(source);
	for (const skillDir of SKILL_DIRS) {
		const target = path.join(workspaceRoot, skillDir);
		let realTarget: string;
		try {
			fs.mkdirSync(target, { recursive: true });
			realTarget = fs.realpathSync(target);
		} catch (err) {
			throw new Error(`could not write ${skillDir}: ${err instanceof Error ? err.message : String(err)}`);
		}
		if (realTarget === realSource || realTarget.startsWith(realSource + path.sep)) {
			throw new Error(`could not write ${skillDir}: it leads into .rocketride/docs/skills`);
		}
	}
	const written: string[] = [];
	for (const skillDir of SKILL_DIRS) {
		const target = path.join(workspaceRoot, skillDir);
		try {
			for (const name of fs.readdirSync(target).filter(isOwnedSkillEntry)) {
				// rmSync removes a link itself, never what it points to
				fs.rmSync(path.join(target, name), { recursive: true, force: true });
			}
			for (const [rel, data] of contents) {
				fs.mkdirSync(path.dirname(path.join(target, rel)), { recursive: true });
				fs.writeFileSync(path.join(target, rel), data);
			}
		} catch (err) {
			const partly = written.length ? ` (${written.join(', ')} was updated)` : '';
			throw new Error(`could not write ${skillDir}${partly}: ${err instanceof Error ? err.message : String(err)}`);
		}
		written.push(skillDir);
	}
	return skills.length;
}

/** Whether init owns this entry of a skills folder: a `rocketride-*` skill or the tool contract. */
function isOwnedSkillEntry(name: string): boolean {
	return name.startsWith(SKILL_NAME_PREFIX) || name === SKILL_CONTRACT_FILE;
}

/** Append the regular files at or under `source/rel` to `files`; links and dot-named entries are skipped. */
function listSkillFiles(source: string, rel: string, files: string[]): void {
	const entry = fs.lstatSync(path.join(source, rel));
	if (entry.isDirectory()) {
		for (const name of fs.readdirSync(path.join(source, rel)).sort()) {
			if (!name.startsWith('.')) {
				listSkillFiles(source, path.join(rel, name), files);
			}
		}
	} else if (entry.isFile()) {
		files.push(rel);
	}
}

/** Characters refused in skill frontmatter: controls (tab aside), and the Unicode line breaks and BOM a YAML parser and a line splitter can disagree on. */
// eslint-disable-next-line no-control-regex -- the control characters are what it refuses
const SKILL_REFUSED_CHARS = /[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\ufeff]/;

/** A `key: value` frontmatter line. */
const SKILL_ENTRY_LINE = /^([A-Za-z0-9_-]+):(?:[ \t]+(.*?))?[ \t]*$/;

/** A single-quoted YAML scalar on one line. */
const SKILL_SINGLE_QUOTED = /^'((?:[^']|'')*)'$/;

/**
 * A `SKILL.md` with its frontmatter rewritten from the values read, or an Error saying why it is refused.
 *
 * The file must open with a `---` line and close it with another. Each
 * frontmatter line is blank, a `#` comment, `key: value` with a key in
 * `SKILL_FRONTMATTER_KEYS`, or, under `metadata:`, a two-space indented
 * `key: value`. A value is a single-line plain, single-quoted or
 * double-quoted (JSON) string. Anything else, a repeated key, or a control
 * or Unicode line-break character is refused. The frontmatter is then
 * written back as JSON strings, so what a YAML parser reads is what was
 * checked, and the body is kept as is.
 */
function cleanSkillFile(text: string): string {
	text = text.replace(/^\uFEFF+/, '');
	const opening = /^---[ \t]*\r?\n/.exec(text);
	if (!opening) {
		throw new Error('does not open with a --- frontmatter line');
	}
	let rest = text.slice(opening[0].length);
	const lines: string[] = [];
	for (;;) {
		const end = rest.indexOf('\n');
		const line = (end < 0 ? rest : rest.slice(0, end)).replace(/\r$/, '');
		rest = end < 0 ? '' : rest.slice(end + 1);
		if (line.replace(/[ \t]+$/, '') === '---') {
			break;
		}
		if (end < 0) {
			throw new Error('does not close its frontmatter with a --- line');
		}
		lines.push(line);
	}
	const entries: [string, string | [string, string][]][] = [];
	let metadata: [string, string][] | undefined;
	for (const line of lines) {
		if (SKILL_REFUSED_CHARS.test(line)) {
			throw new Error('has a control or line-break character in its frontmatter');
		}
		if (!line.replace(/^[ \t]+/, '') || line.replace(/^[ \t]+/, '').startsWith('#')) {
			continue;
		}
		if (line[0] === ' ' || line[0] === '\t') {
			if (!metadata || !line.startsWith('  ') || line[2] === ' ' || line[2] === '\t') {
				throw new Error(`has a frontmatter line init cannot read: '${line.trim().slice(0, 40)}'`);
			}
			const [key, value] = skillEntry(line.slice(2), false);
			if (metadata.some(([seen]) => seen === key)) {
				throw new Error(`sets metadata ${key} twice`);
			}
			metadata.push([key, value as string]);
			continue;
		}
		const [key, value] = skillEntry(line, true);
		if (entries.some(([seen]) => seen === key)) {
			throw new Error(`sets ${key} twice`);
		}
		metadata = value === undefined ? [] : undefined;
		entries.push([key, value === undefined ? (metadata as [string, string][]) : value]);
	}
	const out = ['---'];
	for (const [key, value] of entries) {
		if (Array.isArray(value)) {
			out.push(value.length ? `${key}:` : `${key}: {}`);
			out.push(...value.map(([sub, item]) => `  ${sub}: ${JSON.stringify(item)}`));
		} else {
			out.push(`${key}: ${JSON.stringify(value)}`);
		}
	}
	return out.join('\n') + '\n---\n' + rest;
}

/**
 * The key and value of a frontmatter line, or an Error.
 *
 * The value is undefined for an empty `metadata:` (a block of metadata lines
 * follows). A top-level key outside `SKILL_FRONTMATTER_KEYS` is refused.
 */
function skillEntry(line: string, top: boolean): [string, string | undefined] {
	const match = SKILL_ENTRY_LINE.exec(line);
	if (!match) {
		throw new Error(`has a frontmatter line init cannot read: '${line.trim().slice(0, 40)}'`);
	}
	const key = match[1];
	const raw = match[2] ?? '';
	if (top && !SKILL_FRONTMATTER_KEYS.includes(key)) {
		throw new Error(`sets ${key} in its frontmatter`);
	}
	if (top && key === 'metadata' && !raw) {
		return [key, undefined];
	}
	let value: unknown;
	const quoted = SKILL_SINGLE_QUOTED.exec(raw);
	if (raw.startsWith('"')) {
		try {
			value = JSON.parse(raw);
		} catch {
			value = undefined;
		}
	} else if (quoted) {
		value = quoted[1].replace(/''/g, "'");
	} else if (raw && !'-?:,[]{}#&*!|>\'"%@`'.includes(raw[0]) && !/[ \t]#|:[ \t]|:$/.test(raw)) {
		value = raw;
	}
	// an escape can spell a character the line itself may not carry
	if (typeof value !== 'string' || key.includes('---') || value.includes('---') || /[\ud800-\udfff]/u.test(value) || SKILL_REFUSED_CHARS.test(value)) {
		throw new Error(`has a ${key} value init cannot read`);
	}
	return [key, value];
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
	/**
	 * Cancels the sync, as cancelling its task does in Python: once aborted, no further node is fetched, and a
	 * sync whose fetches end after the abort throws the signal's reason and writes and removes nothing.
	 */
	signal?: AbortSignal;
}

/**
 * What one sync did: the counts of nodes fetched and kept and of
 * schema-folder entries removed, the nodes that failed (each keeps its
 * previous file, or has none, until a later sync succeeds), what was
 * skipped (an entry of the schema folder left alone for its name, or a
 * list name no file can be made for), and the schema-folder entries that
 * should have gone and could not be removed (`notRemoved`: a locked file,
 * a permission), which leave the catalog incomplete until a later sync
 * removes them.
 */
export interface ServiceCatalogSyncResult {
	fetched: number;
	kept: number;
	removed: number;
	failed: string[];
	skipped: string[];
	notRemoved: string[];
}

/** Workspace file recording which node versions the schema files hold. */
export const SERVICES_SYNC_FILE = 'services-sync.json';

/** How many node definitions the sync asks the server for at once. */
export const SERVICE_FETCH_CONCURRENCY = 4;

/**
 * The shape of services-sync.json this code writes and reads. A sidecar of
 * another shape (one written before records carried the hash of their
 * file, or by a newer client) is read as no record at all, so every node is
 * fetched again.
 */
export const SERVICES_SYNC_FORMAT = 2;

/** The largest services-sync.json or schema file the sync reads (bytes); a larger one is not trusted. */
const MAX_CACHE_FILE = 16 * 1024 * 1024;

/** The ending of the temporary file each file the sync writes goes to before it replaces the file. */
const TEMP_SUFFIX = '.rr-sync-tmp';

/**
 * The temporary files this sync makes beside the catalog and the sidecar
 * ({@link writeCacheFile}): only these are cleaned up when a sync that
 * stopped half-way left one.
 */
const OWN_TEMP_NAME = /^\.(services-catalog|services-sync)\.json\.\d+-[0-9a-f]{8}\.rr-sync-tmp$/;

/**
 * The sidecar's record of one node: the digest its schema file was fetched
 * at, the list version it was fetched under, and the SHA-256 of the bytes
 * written to the file.
 */
interface SyncRecord {
	sha256: string;
	version: unknown;
	fileSha256: string;
}

/**
 * The sync refused to run: `.rocketride` or its schema folder is a link,
 * is not a folder, or does not resolve to its place in the workspace, or
 * was replaced while the sync fetched. Nothing was written.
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
 * Read the sidecar. A missing, unreadable or unrecognised one is no record
 * at all, so every node is fetched again. A record without the hash of its
 * file, or a sidecar of another `format`, counts as none.
 *
 * @param sidecarPath - Path of `.rocketride/services-sync.json`.
 * @returns The recorded top-level version and the per-node records.
 */
function readSyncRecord(sidecarPath: string): { version: unknown; nodes: Record<string, SyncRecord> } {
	const data = readRegular(sidecarPath);
	let parsed: unknown;
	try {
		parsed = data === undefined ? undefined : JSON.parse(data.toString('utf-8'));
	} catch {
		return { version: null, nodes: {} };
	}
	if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return { version: null, nodes: {} };
	const record = parsed as Record<string, unknown>;
	if (record.format !== SERVICES_SYNC_FORMAT) return { version: null, nodes: {} };
	const nodes: Record<string, SyncRecord> = {};
	if (record.nodes && typeof record.nodes === 'object' && !Array.isArray(record.nodes)) {
		for (const [name, node] of Object.entries(record.nodes as Record<string, unknown>)) {
			const digest = digestOf(node);
			const fileHash = (node as Record<string, unknown>)?.fileSha256;
			if (!digest || typeof fileHash !== 'string' || !fileHash) continue;
			nodes[name] = { sha256: digest, version: (node as Record<string, unknown>).version ?? null, fileSha256: fileHash };
		}
	}
	return { version: record.version ?? null, nodes };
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
 * Read a file the sync owns, or undefined when it is not a regular file of
 * up to {@link MAX_CACHE_FILE} bytes. A link, a folder, a device or a pipe
 * at the name is never opened as a file: a pipe would block the read. The
 * open does not follow a link nor wait on a pipe where the platform has
 * those flags, and the opened handle is checked again.
 *
 * @param target - The path.
 * @returns The bytes, or undefined.
 */
function readRegular(target: string): Buffer | undefined {
	let fd: number;
	try {
		const stat = fs.lstatSync(target);
		if (!stat.isFile() || stat.size > MAX_CACHE_FILE) return undefined;
		fd = fs.openSync(target, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0) | (fs.constants.O_NONBLOCK ?? 0));
	} catch {
		return undefined;
	}
	try {
		if (!fs.fstatSync(fd).isFile()) return undefined;
		const chunks: Buffer[] = [];
		let size = 0;
		for (;;) {
			const chunk = Buffer.alloc(1 << 20);
			const count = fs.readSync(fd, chunk, 0, chunk.length, null);
			if (count === 0) return Buffer.concat(chunks);
			size += count;
			if (size > MAX_CACHE_FILE) return undefined;
			chunks.push(chunk.subarray(0, count));
		}
	} catch {
		return undefined;
	} finally {
		fs.closeSync(fd);
	}
}

/**
 * The SHA-256 of a regular file's bytes ({@link readRegular}), or undefined when it cannot be read as one.
 *
 * @param target - The path.
 * @returns The hex digest, or undefined.
 */
function fileSha256(target: string): string | undefined {
	const data = readRegular(target);
	return data === undefined ? undefined : crypto.createHash('sha256').update(data).digest('hex');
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
			try {
				removeEntry(path.join(target, child.name), child);
			} catch (err) {
				// Gone since the listing (another sync clearing the same folder): what
				// this one wanted, and its siblings are still removed
				if ((err as NodeJS.ErrnoException).code !== 'ENOENT') throw err;
			}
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
 * A folder's identity on its volume (device and inode, or volume and file
 * index on Windows), not following it.
 *
 * @param folder - The folder.
 * @returns Its identity as text.
 */
function identityOf(folder: string): string {
	const stat = fs.lstatSync(folder, { bigint: true });
	return `${stat.dev}:${stat.ino}`;
}

/**
 * Refuse the sync when `.rocketride` or its schema folder is no longer the
 * folder it checked at its start.
 *
 * @param workspaceRoot - The workspace, as {@link checkWorkspaceCache} returned it.
 * @param folders - Each folder and its identity ({@link identityOf}) at the start.
 * @param onProgress - Told the refusal, if any.
 * @throws ServiceCatalogSyncRefused when a folder became a link, or was replaced by another folder.
 */
function checkUnchanged(workspaceRoot: string, folders: Map<string, string>, onProgress: ProgressSink): void {
	checkWorkspaceCache(workspaceRoot, onProgress);
	for (const [folder, identity] of folders) {
		let same: boolean;
		try {
			same = identityOf(folder) === identity;
		} catch {
			same = false;
		}
		if (!same) {
			const refusal = `${folder} was replaced while the service catalog was synced; the service catalog is not synced.`;
			onProgress(refusal);
			throw new ServiceCatalogSyncRefused(refusal);
		}
	}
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
 * already holds the content is not rewritten; the old file is read no
 * further than the sync reads any of its files ({@link readRegular}), and
 * one it cannot read is simply replaced.
 *
 * @param target - The file's path (its folder exists).
 * @param content - The bytes.
 * @returns True when the file was written.
 * @throws Error when the write or the rename failed; the temporary file is gone and the target is as it was.
 */
function writeCacheFile(target: string, content: Buffer): boolean {
	if (isOwnFile(target) && readRegular(target)?.equals(content)) {
		return false;
	}
	const temp = path.join(path.dirname(target), `.${path.basename(target)}.${process.pid}-${crypto.randomBytes(4).toString('hex')}${TEMP_SUFFIX}`);
	const flags = fs.constants.O_WRONLY | fs.constants.O_CREAT | fs.constants.O_EXCL | (fs.constants.O_NOFOLLOW ?? 0);
	const fd = fs.openSync(temp, flags, 0o644);
	try {
		try {
			// writeSync may take only part of the buffer (a full disk, a file-size limit): the rest is written
			// until every byte is, and a call that takes none fails the file
			for (let offset = 0; offset < content.length; ) {
				const count = fs.writeSync(fd, content, offset, content.length - offset);
				if (count <= 0) throw new Error(`could not write ${path.basename(target)}: the write took no bytes`);
				offset += count;
			}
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

/**
 * Sync the services catalog + per-component schemas into .rocketride/.
 *
 * The workspace is a cache of what the server serves, keyed by each
 * node's digest (`sha256` on the list entry). A node's full definition is
 * fetched, one node per request and at most
 * {@link SERVICE_FETCH_CONCURRENCY} at a time, unless its schema file is
 * current: the sidecar (`.rocketride/services-sync.json`) holds a record of
 * it with the list's digest and `version`, and the file's bytes hash to the
 * record's `fileSha256`, the hash of the bytes the sync wrote. A node the
 * list gives no digest (a server that predates the digests) is fetched
 * every time, and so is a file edited by hand. A node whose fetch fails
 * keeps its schema file and its old record, so the next sync retries it.
 *
 * The definitions are fetched first and held in memory; the folders are
 * then checked again and every write and removal follows, with no wait
 * between them. Each file is written before its record, so a sync that
 * stops half-way leaves a file whose bytes no record matches, and that
 * file is fetched again.
 *
 * There is no lock. Two syncs of one workspace at once (a CLI and an
 * editor) cannot leave a file trusted under a record it does not match,
 * because a record only counts when the file's bytes hash to it. What two
 * such syncs can still do: fetch the same node twice; leave the catalog
 * index of whichever wrote last until the next sync; and one sync's cleanup
 * can remove the other's temporary file before it is renamed, which fails
 * that node until the next sync, or fails the other sync with an error
 * when the file is the catalog's or the sidecar's.
 *
 * The sync owns three things and nothing else: the schema folder, which
 * after a sync holds exactly what the server serves (one file per node,
 * every older file and folder removed, a link unlinked and never
 * followed; an entry the platform will not let go of is named and the
 * sync goes on), and `services-catalog.json` (name, classType,
 * first-sentence description, lanes, and the optional invoke and sha256)
 * and `services-sync.json`, both rewritten whole from the list each run.
 * The sync never works through a link: a `.rocketride` or schema folder
 * that is a link, or resolves outside its place in the workspace, is
 * refused before anything is read, created, written or removed; an entry
 * whose name ends in a dot or a space is named and left alone; a node
 * whose name is held by something that could not be removed fails, with
 * nothing written to it; and every file is written whole to a temporary
 * file and renamed over its target, which replaces a link or a hard link
 * at the target instead of writing through it.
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
 * @param options - The list's `version`, and the signal that cancels the sync.
 * @returns What the sync did (also told to `onProgress` in one summary line).
 * @throws ServiceCatalogSyncRefused when `.rocketride` or its schema folder is a link, not a folder, or resolves
 *   elsewhere, at the start (nothing was touched) or when it is checked again before the writes (nothing was
 *   written); the reason is also sent to `onProgress`. The signal's reason when the sync was cancelled (nothing
 *   was written or removed).
 */
export async function syncServiceCatalog(workspaceRoot: string, services: Record<string, unknown>, fetchService: ServiceFetcher, onProgress: ProgressSink = () => {}, options: SyncServiceCatalogOptions = {}): Promise<ServiceCatalogSyncResult> {
	// step: the boundary, before anything is read, created, written or removed
	const root = checkWorkspaceCache(workspaceRoot, onProgress);
	const cacheDir = path.join(root, '.rocketride');
	const schemaDir = path.join(cacheDir, 'schema');
	fs.mkdirSync(schemaDir, { recursive: true });
	const folders = new Map([cacheDir, schemaDir].map((folder) => [folder, identityOf(folder)]));
	const sidecarPath = path.join(cacheDir, SERVICES_SYNC_FILE);
	const listVersion = options.engineVersion ?? null;
	const skipped: string[] = [];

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

	// step: decide per component whether its schema file is current: its
	// record matches the list, and the file holds the very bytes the record
	// was written for
	const toFetch: string[] = [];
	for (const [name, schemaPath] of schemaPaths) {
		const digest = digestOf(services[name]);
		const record = recorded.nodes[name];
		if (!digest || !record || record.sha256 !== digest || record.version !== listVersion || !isOwnFile(schemaPath) || fileSha256(schemaPath) !== record.fileSha256) {
			toFetch.push(name);
		}
	}

	// step: fetch the stale components, a few at a time, into memory;
	// nothing is written while a fetch is awaited
	const fetchedBytes = new Map<string, Buffer>();
	const served = new Map<string, string>();
	const failed = new Set<string>();
	let next = 0;
	let stopped = false;
	const signal = options.signal;
	const worker = async (): Promise<void> => {
		while (!stopped && !signal?.aborted && next < toFetch.length) {
			const name = toFetch[next++];
			let reason = 'the server returned no definition';
			try {
				const answer: unknown = await fetchService(name);
				if (answer && typeof answer === 'object' && !Array.isArray(answer)) {
					// The digest of the version the server served rides beside the
					// definition: it is recorded, not written, so the schema file is
					// the definition as served
					let definition = answer as Record<string, unknown>;
					const servedDigest = digestOf(definition);
					if (servedDigest) {
						served.set(name, servedDigest);
						definition = Object.fromEntries(Object.entries(definition).filter(([key]) => key !== 'sha256'));
					}
					fetchedBytes.set(name, Buffer.from(JSON.stringify(definition, null, 2), 'utf-8'));
					continue;
				}
			} catch (err) {
				reason = reasonOf(err);
			}
			// A cancelled sync names no node: it ends cancelled, as a cancelled task does in Python
			if (signal?.aborted) return;
			failed.add(name);
			const kept = isOwnFile(schemaPaths.get(name) as string) ? 'kept its previous schema file' : 'it has no schema file';
			onProgress(`Could not fetch the definition of ${name} (${reason}); ${kept}.`);
		}
	};
	// An error that escapes one worker (a progress sink that throws) stops
	// the others from taking another name, and every one has ended before the
	// sync goes on or throws: no fetch outlives it
	const outcomes = await Promise.allSettled(
		Array.from({ length: Math.min(SERVICE_FETCH_CONCURRENCY, toFetch.length) }, () =>
			worker().catch((err: unknown) => {
				stopped = true;
				throw err;
			})
		)
	);
	const escaped = outcomes.find((outcome): outcome is PromiseRejectedResult => outcome.status === 'rejected');
	if (escaped) throw escaped.reason;
	// A sync cancelled while it fetched ends here, before any write or removal; nothing awaits from here on, so
	// a cancel can land only during the fetches
	signal?.throwIfAborted();

	// step: the folders again, by identity, right before the writes and
	// removals. The check is not atomic with them: it stops a workspace that
	// arrives with a link in it (a cloned repository) and a folder swapped
	// while the definitions were fetched; a process that can write inside the
	// workspace while the sync runs has the user's own rights and is outside
	// what this check can stop
	checkUnchanged(root, folders, onProgress);

	// step: a temporary file a sync that stopped half-way left beside the
	// catalog or the sidecar: only the names this sync gives its own
	// temporary files, never another file that happens to end the same way
	for (const entry of fs.readdirSync(cacheDir, { withFileTypes: true })) {
		const leftover = path.join(cacheDir, entry.name);
		if (OWN_TEMP_NAME.test(entry.name) && isOwnFile(leftover)) {
			try {
				fs.unlinkSync(leftover);
			} catch {
				// Left for the next sync
			}
		}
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
	const notRemoved: string[] = [];
	const entries = fs.readdirSync(schemaDir, { withFileTypes: true });
	const listed = new Set(entries.map((entry) => entry.name));
	const byLower = new Map([...expected].map((name) => [name.toLowerCase(), name]));
	// A listed name that differs from a node's file name only in case
	// (OCR.json for ocr.json) is that node's file when the folder ignores
	// case: the node's own name is then missing from the listing, yet it
	// opens the listed file, the one the decision above read and kept. Where
	// the folder tells case apart the node's name is listed or opens nothing,
	// and OCR.json is a stray. The folder decides, not the platform: a
	// case-sensitive folder on Windows or macOS and a case-insensitive one on
	// Linux both exist
	const ownName = (entryName: string): string | undefined => {
		if (expected.has(entryName)) return entryName;
		const name = byLower.get(entryName.toLowerCase());
		return name && !listed.has(name) && isOwnFile(path.join(schemaDir, name)) ? name : undefined;
	};
	for (const entry of entries) {
		const entryName = entry.name;
		if (unsafeEntryName(entryName)) {
			onProgress(`Skipped '${entryName}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on Windows; remove it by hand.`);
			skipped.push(entryName);
			continue;
		}
		const held = ownName(entryName);
		if (held && entry.isFile()) continue;
		try {
			removeEntry(path.join(schemaDir, entryName), entry);
			removed++;
		} catch (err) {
			// An entry gone since the listing is already what the sync wants
			if ((err as NodeJS.ErrnoException).code === 'ENOENT') continue;
			// One entry the platform will not let go of (locked, a permission) does not stop the sync
			onProgress(`Could not remove ${entryName} from .rocketride/schema (${reasonOf(err)}).`);
			notRemoved.push(entryName);
			// Something that is not a schema file holds a node's name: nothing is written through it
			if (held) blocked.add(held);
		}
	}

	// step: write each fetched definition, the file before its record
	const written = new Map<string, string>();
	for (const [name, schemaPath] of schemaPaths) {
		if (failed.has(name)) continue;
		if (blocked.has(path.basename(schemaPath))) {
			// A write would go through whatever holds the name (a link it could not unlink): the node fails
			failed.add(name);
			onProgress(`Could not write the schema file of ${name}: what holds its name could not be removed.`);
			continue;
		}
		const data = fetchedBytes.get(name);
		if (data === undefined) continue;
		try {
			// A write the platform refuses fails this node alone, and leaves its previous file whole
			writeCacheFile(schemaPath, data);
			written.set(name, crypto.createHash('sha256').update(data).digest('hex'));
		} catch (err) {
			failed.add(name);
			const kept = isOwnFile(schemaPath) ? 'kept its previous schema file' : 'it has no schema file';
			onProgress(`Could not fetch the definition of ${name} (${reasonOf(err)}); ${kept}.`);
		}
	}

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
	writeCacheFile(path.join(cacheDir, 'services-catalog.json'), Buffer.from(JSON.stringify(catalog, null, 2), 'utf-8'));

	// step: the sidecar, last: for each node whose file this sync wrote, the
	// digest of the version written (the served one when the server sends
	// it, so a list read before a publish never names newer bytes), the list
	// version it was fetched under and the hash of the bytes written; a kept
	// or failed node keeps its old record, which the next sync checks against
	// the file again
	const nodes: Record<string, SyncRecord> = {};
	for (const name of schemaPaths.keys()) {
		const fileHash = written.get(name);
		if (fileHash !== undefined) {
			const digest = served.get(name) ?? digestOf(services[name]);
			if (digest) nodes[name] = { sha256: digest, version: listVersion, fileSha256: fileHash };
		} else if (recorded.nodes[name]) {
			nodes[name] = recorded.nodes[name];
		}
	}
	// The top-level version is the list's only when no node failed: a reader
	// that looks at it alone is never told a catalog is current while a node
	// still holds an older version's file
	const version = failed.size === 0 ? listVersion : recorded.version;
	writeCacheFile(sidecarPath, Buffer.from(JSON.stringify({ format: SERVICES_SYNC_FORMAT, version, nodes }, null, 2), 'utf-8'));

	const kept = schemaPaths.size - written.size - failed.size;
	onProgress(`Service catalog synced (${catalog.length} components): ${written.size} fetched, ${kept} kept, ${removed} removed, ${failed.size} failed.`);
	return { fetched: written.size, kept, removed, failed: [...failed].sort(), skipped: [...skipped].sort(), notRemoved: [...notRemoved].sort() };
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
