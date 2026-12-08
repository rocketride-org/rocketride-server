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
// ENV FILES — which workspace paths are .env files
// =============================================================================

/**
 * The one test for a `.env` file, shared by the agent's file tools (which
 * never read, write, move or delete one), rocketride_client's `{filepath}`,
 * and the deploy pack (which never carries one, for the agent's deploy_app and
 * the user's own Deploy alike). Credentials live in Agent Connections, not in
 * files. Two credential files that hold the same kind of secret (`.dev.vars`,
 * `.netrc`) count as env files here, so they are refused alike. `.npmrc` is not:
 * one with no token is plain registry config, so it is protected only by hiding
 * its values (secretMarkers). This module sees names only; the SDK packers and
 * the server's deploy door refuse an `.npmrc` holding a registry credential by
 * its content (R469).
 */

/**
 * The whitespace a segment is read without, at either end: JavaScript's `\s` and Python's `str.isspace()`
 * together, spelled out so the four copies of this test (see isEnvFile) read the same characters.
 */
const SPACE = ' \\t\\n\\v\\f\\r\\u001c-\\u001f\\u0085\\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff';

/** Leading whitespace. */
const LEADING = new RegExp(`^[${SPACE}]+`);

/** Trailing dots and whitespace, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const TRAILING = new RegExp(`[.${SPACE}]+$`);

/** An NTFS stream suffix, from the first colon on, line breaks included: `.env::$DATA` and `.env:x` open (a stream of) `.env`. */
const NTFS_STREAM = /:[\s\S]*$/;

/**
 * An 8.3 short name, by which a Windows store also opens a long name: a stem (which may hold a `~`), `~` and
 * a number, and an extension of at most three characters (`ENV~1` for `.env`, `ENV~1.LOC` for `.env.local`,
 * `ENV~~1` for `.env~`).
 */
const SHORT_NAME = /^([^.]{1,7})~\d+(?:\.([^.]{1,3}))?$/;

/**
 * Short-name stems only an env file's long name gives: `ENV…` (`.env`, `.env.local`, `.env-prod`,
 * `.env.local.bak` as `ENVLOC~1.BAK`) and `FLASKE…` (`.flaskenv`), and the hashed form a store falls back to
 * after `~4`, which keeps the first two letters (`EN3F2A~1`).
 */
const ENV_SHORT_STEM = /^(?:env|flaske|(?:en|fl)[0-9a-f]{4}$)/;

/** Short-name stems of the credential files: `NETRC~1` (`.netrc`), and `DEV~1.VAR` (`.dev.vars`) with its extension. */
const NETRC_SHORT_STEM = /^(?:netrc|ne[0-9a-f]{4}$)/;
const DEV_VARS_SHORT_STEM = /^(?:dev|de[0-9a-f]{4})$/;

/** A name that starts like a dotenv variant: `.env.local`, `.env-production`, `.env_local`, `.env~`. */
const ENV_PREFIX = /^\.env[.\-_~]/;

/** The other names dotenv tools load: direnv's and Flask's. */
const ENV_NAMES = new Set(['.env', '.envrc', '.flaskenv']);

/**
 * A `.env` file's name without its leading dot, followed by one or more known mode suffixes (`env.local`,
 * `env.production`, `env.development.local`); `env.ts` and `env.example` are not (R469).
 */
const BARE_ENV_NAME = /^env(?:\.(?:local|dev|development|prod|production|stage|staging|test|testing|ci|qa|uat|preview|preprod))+$/;

/** The name suffix of a JSON env file (`x.env.json`, `prod.env.json`) (R469). */
const ENV_JSON_SUFFIX = '.env.json';

/** Credential files refused like a `.env` file, by exact name: Wrangler's local secrets and machine logins. */
const CREDENTIAL_NAMES = new Set(['.dev.vars', '.netrc']);

/**
 * The templates a project commits beside its `.env` file. By convention they hold the variable names with
 * placeholder values and no secrets, so they are not env files here (unless they sit in a `.env` folder).
 */
const ENV_TEMPLATES = new Set(['.env.example', '.env.sample', '.env.template']);

/**
 * Whether a path is a `.env` file. The path is split on `/` or `\`, and each
 * segment is read twice, in any case and without leading whitespace or
 * trailing dots and whitespace (`.env ` and `.env.` open `.env`): as written
 * (a POSIX store, where a colon is an ordinary character) and without an NTFS
 * stream suffix (`.env::$DATA`, `.env:x`); a segment matches when either
 * reading does. It is one when:
 * - any folder on the way is named `.env`, or has a short name only `.env`
 *   can have (`ENV~1`); or
 * - its name is `.env`, `.envrc` or `.flaskenv`, starts with `.env.`, `.env-`,
 *   `.env_` or `.env~` (`.env.local`, `.env-prod`), ends with `.env`
 *   (`prod.env`) or `.env.json` (`x.env.json`), is `env.` without the leading
 *   dot followed by known mode suffixes (`env.local`, `env.production`), or is
 *   a short name whose stem only such a name gives (`ENV~1.LOC`, `FLASKE~1`); or
 * - its name is one of the credential files `.dev.vars` or `.netrc` (exact
 *   names, so `.netrc.bak` and `x.netrc` are not), or their short names
 *   (`NETRC~1`, `DEV~1.VAR`);
 * except `.env.example`, `.env.sample` and `.env.template` (see ENV_TEMPLATES).
 * So `.environment`, `.envoy.yaml`, `env.ts` and `env.example` are not env files. A short name is
 * refused even when its long name may be harmless (`ENVIRO~1.TS` may be
 * `environment.ts`, `ENV~1.EXA` may be `.env.example`): the long name always
 * works. The cases are pinned in `testdata/contracts/env_file_cases.json`,
 * which the client packers' and the server's copies are tested against too.
 *
 * @param path - A workspace path, with `/` or `\` separators; leading and trailing whitespace is ignored.
 * @returns True when the path is a `.env` file or credential file, or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	return envFileKind(path) !== null;
}

/**
 * Which kind of refused file a path is (isEnvFile), so a refusal can name it rightly: `'credentials'` for
 * the credential files `.dev.vars` and `.netrc` by name or short name, `'env'` for every other `.env` file (a credential
 * file inside a `.env` folder included), null for a path that is neither.
 *
 * @param path - A workspace path, read as isEnvFile reads it.
 */
export function envFileKind(path: string): 'env' | 'credentials' | null {
	const segments = path
		.split(/[\\/]/)
		.map(readings)
		.filter((read) => read.length > 0);
	const name = segments.pop();
	if (name === undefined) return null;
	if (segments.some((folder) => folder.some((read) => read === '.env' || isEnvShortName(read)))) return 'env';
	if (name.some(isCredentialName)) return 'credentials';
	return name.some(isEnvName) ? 'env' : null;
}

/**
 * The ways a store may read one segment, each lowercased and without leading whitespace or trailing dots and
 * whitespace: as written (a POSIX store, where a colon is an ordinary character: `db:prod.env` is a file
 * named so), and without an NTFS stream suffix (a Windows store: `.env::$DATA` opens `.env`). A segment is
 * the file the test looks for when either reading is.
 *
 * @param segment - One path segment.
 * @returns The distinct non-empty readings.
 */
function readings(segment: string): string[] {
	const clean = (s: string): string => s.replace(LEADING, '').replace(TRAILING, '').toLowerCase();
	const read = [clean(segment), clean(segment.replace(NTFS_STREAM, ''))].filter((s) => s.length > 0);
	return read.length === 2 && read[0] === read[1] ? [read[0]] : read;
}

/**
 * Whether one reading of a name (see readings) is an env file's name.
 *
 * @param name - The reading.
 */
function isEnvName(name: string): boolean {
	if (ENV_TEMPLATES.has(name)) return false;
	return ENV_NAMES.has(name) || ENV_PREFIX.test(name) || name.endsWith('.env') || name.endsWith(ENV_JSON_SUFFIX) || BARE_ENV_NAME.test(name) || isEnvShortName(name);
}

/**
 * Whether one reading of a name (see readings) is a credential file's name or short name.
 *
 * @param name - The reading.
 */
function isCredentialName(name: string): boolean {
	return CREDENTIAL_NAMES.has(name) || isCredentialShortName(name);
}

/**
 * Whether a segment (already lowercased) is an 8.3 short name only an env file's long name gives.
 *
 * @param segment - One path segment, read as envFileKind reads it.
 */
function isEnvShortName(segment: string): boolean {
	const short = SHORT_NAME.exec(segment);
	return short !== null && ENV_SHORT_STEM.test(short[1]);
}

/**
 * Whether a name (already lowercased) is an 8.3 short name of `.netrc` or `.dev.vars`.
 *
 * @param name - The last path segment, read as envFileKind reads it.
 */
function isCredentialShortName(name: string): boolean {
	const short = SHORT_NAME.exec(name);
	if (short === null) return false;
	return NETRC_SHORT_STEM.test(short[1]) ? short[2] === undefined : DEV_VARS_SHORT_STEM.test(short[1]) && short[2] === 'var';
}
