// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

/**
 * ENV FILES — which packed paths are `.env` files (R456).
 *
 * The one client-side test the deploy pack applies before it zips anything:
 * an app upload never carries a developer env file, because every file of a
 * deployed version's source is readable by store reviewers. Credentials live
 * in Agent Connections, not in files. The Python SDK mirrors this rule in
 * `rocketride._app_pack.is_env_file`, and the server applies it again at the
 * deploy door (`ai.account.file_store.is_env_file`). An `.npmrc` is refused by
 * its content instead, when it holds a registry credential (`npmrcHoldsToken`).
 */

/**
 * The whitespace a segment is read without, at either end: JavaScript's `\s` and Python's `str.isspace()`
 * together, spelled out so every copy of this test reads the same characters.
 */
const SPACE = ' \\t\\n\\v\\f\\r\\u001c-\\u001f\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff';

/** Leading whitespace. */
const LEADING = new RegExp(`^[${SPACE}]+`);

/** Trailing dots and whitespace, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const TRAILING = new RegExp(`[.${SPACE}]+$`);

/** An NTFS stream suffix, from the first colon on, line breaks included: `.env::$DATA` and `.env:x` open (a stream of) `.env` (R464). */
const NTFS_STREAM = /:[\s\S]*$/;

/**
 * An 8.3 short name, by which a Windows store also opens a long name: a stem (which may hold a `~`), `~` and
 * a number, and an extension of at most three characters (`ENV~1` for `.env`, `ENV~1.LOC` for `.env.local`,
 * `ENV~~1` for `.env~`) (R464).
 */
const SHORT_NAME = /^([^.]{1,7})~\d+(?:\.([^.]{1,3}))?$/;

/**
 * Short-name stems only an env file's long name gives: `ENV…` (`.env`, `.env.local`, `.env-prod`,
 * `.env.local.bak` as `ENVLOC~1.BAK`) and `FLASKE…` (`.flaskenv`), and the hashed form a store falls back to
 * after `~4`, which keeps the first two letters (`EN3F2A~1`).
 */
const ENV_SHORT_STEM = /^(?:env|flaske|(?:en|fl)[0-9a-f]{4}$)/;

/** Short-name stems of the credentials files: `NETRC~1` (`.netrc`), and `DEV~1.VAR` (`.dev.vars`) with its extension. */
const NETRC_SHORT_STEM = /^(?:netrc|ne[0-9a-f]{4}$)/;
const DEV_VARS_SHORT_STEM = /^(?:dev|de[0-9a-f]{4})$/;

/** Short-name stem of `.npmrc` (`NPMRC~1`), whose content check reads it by that name too. */
const NPMRC_SHORT_STEM = /^(?:npmrc|np[0-9a-f]{4}$)/;

/** Name prefixes that make a file a `.env` file (`.env.local`, `.env-production`, `.env_local`, `.env~`). */
const ENV_FILE_PREFIXES = ['.env.', '.env-', '.env_', '.env~'] as const;

/** Whole names that are `.env` files without the `.env` stem's prefixes or suffix. */
const ENV_FILE_NAMES = new Set(['.env', '.envrc', '.flaskenv']);

/**
 * A `.env` file's name without its leading dot, followed by one or more known mode suffixes (`env.local`,
 * `env.production`, `env.development.local`); `env.ts` and `env.example` are not.
 */
const BARE_ENV_NAME = /^env(?:\.(?:local|dev|development|prod|production|stage|staging|test|testing|ci|qa|uat|preview|preprod))+$/;

/** The name suffix of a JSON env file (`x.env.json`, `prod.env.json`). */
const ENV_JSON_SUFFIX = '.env.json';

/** Whole names of the credentials files refused beside them: Wrangler's `.dev.vars`, `.netrc` logins (R469). */
const CREDENTIALS_FILE_NAMES = new Set(['.dev.vars', '.netrc']);

/**
 * A line npm's ini parser skips as a comment: whitespace, then `;` or `#`. JavaScript's `\s` is the set
 * `String.prototype.trim` drops, which ini trims keys and values of; the Python copies spell that set out.
 */
const INI_COMMENT = /^\s*[;#]/;

/** A comment line's leading whitespace and markers. */
const INI_COMMENT_MARKERS = /^[\s;#]+/;

/** A section header line (`[name]`), which sets no key. */
const INI_SECTION = /^\[[^\]]*\]$/;

/** An escape pair of ini's unquoted text: a backslash and whatever character follows it. */
const INI_ESCAPE_PAIR = /\\[\s\S]/g;

/** An inline comment's marker. */
const INI_MARKER = /[;#]/;

/** ini's unescaping of the text before an inline comment: `\;`, `\#` and `\\` drop the backslash, any other pair stays as written. */
const INI_UNESCAPE = /\\([\\;#])|(\\[^\\;#])/g;

/**
 * A piece of a line between unescaped comment markers that holds an `=`, matched on the line with its escape pairs
 * and its quoted key or value masked, from the start of a piece only (so a piece without `=` is scanned once).
 */
const INI_PIECE_WITH_KEY = /(?:^|(?<=[;#]))[^;#]*=[^;#]*/g;

/** JSON nested deeper than this counts as not parsing, so no copy depends on its language's recursion limit. */
const JSON_MAX_DEPTH = 100;

/**
 * Text that can hold a credential key at all: `auth` or `password` written out (any case), or a JSON `\u` escape
 * that may spell one. ini's unescaping only drops a backslash before `\`, `;` or `#`, and String() joins array
 * items with `,`, so neither can put a credential key's letters together; a line or piece without this cannot set
 * one and is not read further (it only saves work: every answer is the same).
 */
const NPMRC_MAY_HOLD_KEY = /auth|password|\\u/i;

/**
 * The credential keys of an `.npmrc`, matched against the last `:`-separated segment of a key
 * (`//registry.npmjs.org/:_authToken`), in any (ASCII) case.
 */
const NPMRC_CREDENTIAL_KEY = /^(?:_authtoken|_auth|_password)$/i;

/** A value that is exactly an environment reference, which npm fills in when it reads the file: it holds no secret. */
const NPMRC_ENV_REFERENCE = /^\$\{[A-Za-z_][A-Za-z0-9_]*\}$/;

/** The conventionally secret-free templates a project commits beside its `.env` files. */
const ENV_FILE_TEMPLATES = new Set(['.env.example', '.env.sample', '.env.template']);

/**
 * Whether a path is a `.env` file, or lies inside a folder named `.env`.
 *
 * The path is split on `/` or `\`; each segment is read twice, in any case
 * and without leading whitespace or trailing dots and whitespace: as written
 * (a POSIX store, where a colon is an ordinary character) and without an NTFS
 * stream suffix (`.env::$DATA`, `.env:x`); it matches when either reading
 * does. The name matches when it is
 * `.env`, `.envrc` or `.flaskenv`, starts with `.env.`, `.env-`, `.env_` or
 * `.env~`, ends with `.env` (`prod.env`) or `.env.json` (`x.env.json`), is
 * `env.` without the leading dot followed by known mode suffixes
 * (`env.local`, `env.production`, `env.development.local`), or is an
 * 8.3 short name whose stem only such a name gives (`ENV~1`, `ENV~1.LOC`,
 * `FLASKE~1`); any folder segment named `.env`, or with such a short name,
 * matches the whole path. The secret-free templates `.env.example`,
 * `.env.sample` and `.env.template` are not env files (outside a `.env`
 * folder). `.environment`, `.envoy.yaml`, `environment.ts`, `env.ts` and
 * `env.example` are not env files either; a short name is refused even when
 * its long name may be harmless (`ENVIRO~1.TS`), since the long name always
 * works.
 *
 * The credentials files `.dev.vars` and `.netrc` are refused too (exact
 * names or their short names `NETRC~1` and `DEV~1.VAR`, R469;
 * `isCredentialsFile` words their refusal). A token-free `.npmrc` is
 * legitimate registry config and is not refused by name; one holding a
 * registry credential refuses the pack by its content (`isNpmrcFile`,
 * `npmrcHoldsToken`). The cases are pinned in
 * `testdata/contracts/env_file_cases.json`, shared with the Python SDK, the
 * server and the agent's predicate.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the path is a `.env` file, a credentials file, or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	const segments = pathSegments(path);
	const name = segments.pop();
	if (name === undefined) return false;
	if (segments.some((folder) => folder.some((read) => read === '.env' || isEnvShortName(read))) || name.some(isCredentialsName)) return true;
	return name.some(isEnvName);
}

/**
 * Whether one reading of a name (see pathSegments) is an env file's name.
 *
 * @param name - The reading.
 * @returns True for `.env`, `.env.local`, `prod.env`, `x.env.json`, `env.local`, `env~1.loc` and the like; false for the templates.
 */
function isEnvName(name: string): boolean {
	if (ENV_FILE_TEMPLATES.has(name)) return false;
	return ENV_FILE_NAMES.has(name) || ENV_FILE_PREFIXES.some((prefix) => name.startsWith(prefix)) || name.endsWith('.env') || name.endsWith(ENV_JSON_SUFFIX) || BARE_ENV_NAME.test(name) || isEnvShortName(name);
}

/**
 * Whether a path's file name is `.dev.vars` or `.netrc`, a credentials file no
 * upload carries (R469).
 *
 * Exact names or their 8.3 short names, read as `isEnvFile` reads them (any
 * case, either reading of the name, without leading whitespace or trailing dots and whitespace). `isEnvFile`
 * refuses these too; this test only picks the wording, since neither is a
 * `.env` file. A token-free `.npmrc` is legitimate registry config and is not
 * refused by name; a token-bearing one is refused by its content
 * (`isNpmrcFile`, `npmrcHoldsToken`).
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the file name is a credentials file name.
 */
export function isCredentialsFile(path: string): boolean {
	const name = pathSegments(path).pop();
	return name !== undefined && name.some(isCredentialsName);
}

/**
 * Whether a path's file name is `.npmrc`, the one file a pack is refused for
 * by its content.
 *
 * Read as `isEnvFile` reads a name (any case, either reading of the name,
 * without leading whitespace or trailing dots and whitespace), and by its 8.3
 * short name (`NPMRC~1`). The name alone refuses nothing: an `.npmrc` is
 * refused only when `npmrcHoldsToken` finds a registry credential in it.
 * Mirrors the Python SDK's and the server's `is_npmrc_file`.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the file name is `.npmrc`.
 */
export function isNpmrcFile(path: string): boolean {
	const name = pathSegments(path).pop();
	if (name === undefined) return false;
	return name.some((read) => {
		if (read === '.npmrc') return true;
		const short = SHORT_NAME.exec(read);
		return short !== null && short[2] === undefined && NPMRC_SHORT_STEM.test(short[1]);
	});
}

/**
 * Whether an `.npmrc`'s content holds a registry credential, which refuses
 * the pack carrying it.
 *
 * The content is read as npm reads it (UTF-8, ini 2.0.0's `decode`): lines
 * split at `\r` and `\n`; a key is the text before a line's first `=`, the
 * value the text after it; each is trimmed of every whitespace JavaScript's
 * `trim` drops (tab, form feed, vertical tab, NBSP, U+FEFF, the other Unicode
 * spaces), unquoted from a matching pair of `"` or `'` (then JSON-parsed when
 * it parses, and used as `String()` gives it: `'["_authToken"]'` is the key
 * `_authToken`), and otherwise cut at an inline `;` or `#` comment; a key
 * ending `[]` is an array key. A credential is a key whose last
 * `:`-separated segment is `_authToken`, `_auth` or `_password` (any case),
 * bare or under a registry scope (`//registry.npmjs.org/:_authToken=...`),
 * quoted or not. A value that is exactly an environment reference after that
 * reading (`${NPM_TOKEN}`, `"${NPM_TOKEN}"`, `'${NPM_TOKEN}'`) holds no secret
 * and is not one; `${NPM_TOKEN}x`, `$NPM_TOKEN` and a literal value are. A
 * commented-out credential ships in the file all the same, so a comment line
 * is read without its markers, and every piece of a line between unescaped
 * comment markers is read as a line too, however many markers stand before
 * it (one pass, linear in the line's length). An `.npmrc` without one is
 * plain registry config and packs. Mirrors the Python SDK's and the server's
 * `npmrc_holds_token`.
 *
 * @param content - The file's bytes.
 * @returns True when a line sets one of the credential keys.
 */
export function npmrcHoldsToken(content: Uint8Array): boolean {
	const text = new TextDecoder('utf-8', { ignoreBOM: true }).decode(content);
	for (const raw of text.split(/[\r\n]+/)) {
		if (!NPMRC_MAY_HOLD_KEY.test(raw)) continue;
		const line = INI_COMMENT.test(raw) ? raw.replace(INI_COMMENT_MARKERS, '') : raw;
		if (readNpmrcLine(line) || npmrcHiddenLines(line).some(readNpmrcLine)) return true;
	}
	return false;
}

/**
 * Whether one `.npmrc` line, read as npm's ini parser reads it, sets a
 * credential.
 *
 * A section header or a line without a key before an `=` sets nothing. The
 * key and the value are read by iniUnsafe; a key that reads as a string
 * ending `[]` (an array key) is read without it. A key or value that parsed
 * as JSON is used as `String()` gives it, as ini uses it. The line sets a
 * credential when the key's last `:`-separated segment is `_authToken`,
 * `_auth` or `_password` (any case) and the value is anything but exactly
 * `${NAME}`.
 *
 * @param line - One line, without its line break.
 * @returns True when the line sets a credential.
 */
function readNpmrcLine(line: string): boolean {
	if (INI_SECTION.test(line)) return false;
	const eq = line.indexOf('=');
	if (eq < 1) return false;
	const keyRead = iniUnsafe(line.slice(0, eq));
	const value = iniUnsafe(line.slice(eq + 1));
	const key = typeof keyRead === 'string' && keyRead.length > 2 && keyRead.endsWith('[]') ? keyRead.slice(0, -2) : keyRead;
	return NPMRC_CREDENTIAL_KEY.test(String(key).split(':').pop() ?? '') && !NPMRC_ENV_REFERENCE.test(String(value));
}

/**
 * The pieces of a line between its unescaped comment markers that hold an
 * `=`, each to be read as a line.
 *
 * ini drops the text after a key's or value's first unescaped `;` or `#`; a
 * credential commented out that way still ships in the file. The line is cut
 * at every unescaped marker in one pass, so text behind any number of markers
 * is read: escape pairs (`\;`, `\#`, `\\`) never cut, and neither does a
 * marker inside the line's key or value when ini reads that key or value as
 * quoted. A piece without `=`, or without a credential key's word
 * (NPMRC_MAY_HOLD_KEY), sets nothing and is not returned. The work is linear
 * in the line's length.
 *
 * @param line - One line, without its line break.
 * @returns The pieces holding an `=`, or an empty list when the line has no unescaped marker.
 */
function npmrcHiddenLines(line: string): string[] {
	const eq = line.indexOf('=');
	if (eq < 0) return [];
	let masked = line.replace(INI_ESCAPE_PAIR, '\0\0');
	for (const [start, end] of [
		[0, eq],
		[eq + 1, line.length],
	]) {
		const part = line.slice(start, end);
		const inner = part.trim();
		if (inner.length > 0 && inner[0] === inner[inner.length - 1] && (inner[0] === '"' || inner[0] === "'")) {
			const first = start + part.length - part.trimStart().length;
			const last = first + inner.length;
			masked = masked.slice(0, first) + masked.slice(first, last).replace(/[;#]/g, '\0') + masked.slice(last);
		}
	}
	if (!INI_MARKER.test(masked)) return [];
	const pieces: string[] = [];
	for (const piece of masked.matchAll(INI_PIECE_WITH_KEY)) {
		const text = line.slice(piece.index, piece.index + piece[0].length);
		if (NPMRC_MAY_HOLD_KEY.test(text)) pieces.push(text);
	}
	return pieces;
}

/**
 * How deeply a parsed JSON value nests arrays and objects, counted without
 * recursion (stops past the cap).
 *
 * @param value - The parsed value.
 * @returns The nesting depth, or a number past JSON_MAX_DEPTH once it is exceeded.
 */
function jsonDepth(value: unknown): number {
	let deepest = 0;
	const stack: Array<[unknown, number]> = [[value, 0]];
	while (stack.length > 0) {
		const [item, depth] = stack.pop() as [unknown, number];
		if (item === null || typeof item !== 'object') continue;
		deepest = Math.max(deepest, depth + 1);
		if (deepest > JSON_MAX_DEPTH) break;
		for (const child of Array.isArray(item) ? item : Object.values(item)) stack.push([child, depth + 1]);
	}
	return deepest;
}

/**
 * A key or a value as npm's ini parser reads it (its `unsafe`).
 *
 * The text is trimmed. Wrapped in a matching pair of `"` or `'` it is
 * unquoted: single quotes are dropped, then the text is JSON-parsed when it
 * parses (JSON escapes are decoded; `["_auth"]` reads as an array; JSON
 * nested deeper than JSON_MAX_DEPTH counts as not parsing). Otherwise it ends
 * at the first unescaped `;` or `#` (`\;`, `\#` and `\\` are escapes, any
 * other backslash stays) and is trimmed again.
 *
 * @param raw - The key (the text before a line's first `=`) or the value (the text after it).
 * @returns The text as read, or the JSON value it parsed to.
 */
function iniUnsafe(raw: string): unknown {
	let val = raw.trim();
	if (val.length > 0 && val[0] === val[val.length - 1] && (val[0] === '"' || val[0] === "'")) {
		if (val[0] === "'") val = val.slice(1, -1);
		let parsed: unknown;
		try {
			parsed = JSON.parse(val);
		} catch {
			return val;
		}
		return jsonDepth(parsed) <= JSON_MAX_DEPTH ? parsed : val;
	}
	const cut = INI_MARKER.exec(val.replace(INI_ESCAPE_PAIR, '\0\0'));
	const text = cut === null ? val : val.slice(0, cut.index);
	return text.replace(INI_UNESCAPE, '$1$2').trim();
}

/**
 * A path's segments, split on `/` or `\`, each as the readings a store may make of it, empties dropped.
 * Each reading is lowercased and without leading whitespace or trailing dots and whitespace: the segment as
 * written (a POSIX store, where a colon is an ordinary character: `db:prod.env` is a file named so), and the
 * segment without an NTFS stream suffix (a Windows store: `.env::$DATA` opens `.env`). A segment is the file
 * the test looks for when either reading is.
 */
function pathSegments(path: string): string[][] {
	const clean = (s: string): string => s.replace(LEADING, '').replace(TRAILING, '').toLowerCase();
	return path
		.split(/[\\/]/)
		.map((segment) => {
			const read = [clean(segment), clean(segment.replace(NTFS_STREAM, ''))].filter((s) => s.length > 0);
			return read.length === 2 && read[0] === read[1] ? [read[0]] : read;
		})
		.filter((read) => read.length > 0);
}

/**
 * Whether a segment (already read by pathSegments) is an 8.3 short name only an env file's long name gives.
 *
 * @param segment - One path segment.
 * @returns True for `env~1`, `env~1.loc`, `flaske~1`, `en3f2a~1` and the like.
 */
function isEnvShortName(segment: string): boolean {
	const short = SHORT_NAME.exec(segment);
	return short !== null && ENV_SHORT_STEM.test(short[1]);
}

/**
 * Whether a file name (already read by pathSegments) is `.dev.vars` or `.netrc`, or one of their 8.3 short names.
 *
 * @param name - The last path segment.
 * @returns True for `.netrc`, `.dev.vars`, `netrc~1`, `dev~1.var` and the like.
 */
function isCredentialsName(name: string): boolean {
	if (CREDENTIALS_FILE_NAMES.has(name)) return true;
	const short = SHORT_NAME.exec(name);
	if (short === null) return false;
	return NETRC_SHORT_STEM.test(short[1]) ? short[2] === undefined : DEV_VARS_SHORT_STEM.test(short[1]) && short[2] === 'var';
}

/**
 * The refusal for a pack that would carry a `.env` file, worded as the
 * server's deploy door words its own. A credentials file (`.dev.vars`,
 * `.netrc`; R469) is not a `.env` file and is named as what it is.
 *
 * @param path - The packed path that `isEnvFile` refuses.
 * @returns The message, naming the file.
 */
export function envFileRefusal(path: string): string {
	if (isCredentialsFile(path)) return `${path} is a credentials file: uploads never include it. Remove it or add it to .gitignore. Credentials live in Agent Connections.`;
	return `${path} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. Credentials live in Agent Connections; public build-time settings do not come from .env files; put them in the app's own source (a config module).`;
}

/**
 * The refusal for a pack that would carry an `.npmrc` holding a registry
 * credential, worded as the server's deploy door words its own.
 *
 * @param path - The packed path whose content `npmrcHoldsToken` refuses.
 * @returns The message, naming the file.
 */
export function npmrcTokenRefusal(path: string): string {
	return `${path} holds a registry credential (_authToken, _auth or _password): uploads never include one. Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.`;
}
