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
 * deploy door (`ai.account.file_store.is_env_file`).
 */

/** Trailing dots and spaces, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const WINDOWS_TRAILING = /[. ]+$/;

/** Name prefixes that make a file a `.env` file (`.env.local`, `.env-production`, `.env_local`, `.env~`). */
const ENV_FILE_PREFIXES = ['.env.', '.env-', '.env_', '.env~'] as const;

/** Whole names that are `.env` files without the `.env` stem's prefixes or suffix. */
const ENV_FILE_NAMES = new Set(['.env', '.envrc', '.flaskenv']);

/** Whole names of the credentials files refused beside them: Wrangler's `.dev.vars`, `.netrc` logins (R469). */
const CREDENTIALS_FILE_NAMES = new Set(['.dev.vars', '.netrc']);

/** The conventionally secret-free templates a project commits beside its `.env` files. */
const ENV_FILE_TEMPLATES = new Set(['.env.example', '.env.sample', '.env.template']);

/**
 * Whether a path is a `.env` file, or lies inside a folder named `.env`.
 *
 * The path is split on `/` or `\`; each segment is read without its trailing
 * dots and spaces, in any case. The name matches when it is `.env`, `.envrc`
 * or `.flaskenv`, starts with `.env.`, `.env-`, `.env_` or `.env~`, or ends
 * with `.env` (`prod.env`); any folder segment named `.env` matches the whole
 * path. The secret-free templates `.env.example`, `.env.sample` and
 * `.env.template` are not env files (outside a `.env` folder). `.environment`,
 * `.envoy.yaml` and `environment.ts` are not env files either.
 *
 * The credentials files `.dev.vars` and `.netrc` are refused too (exact
 * names, R469; `isCredentialsFile` words their refusal). A token-free `.npmrc`
 * is legitimate registry config and is not refused by name; a token-bearing
 * one is a follow-up content check.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the path is a `.env` file, a credentials file, or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	const segments = pathSegments(path);
	const name = segments.pop();
	if (name === undefined) return false;
	if (segments.includes('.env') || CREDENTIALS_FILE_NAMES.has(name)) return true;
	if (ENV_FILE_TEMPLATES.has(name)) return false;
	return ENV_FILE_NAMES.has(name) || ENV_FILE_PREFIXES.some((prefix) => name.startsWith(prefix)) || name.endsWith('.env');
}

/**
 * Whether a path's file name is `.dev.vars` or `.netrc`, a credentials file no
 * upload carries (R469).
 *
 * Exact names, read as `isEnvFile` reads them (any case, trailing dots and
 * spaces dropped). `isEnvFile` refuses these too; this test only picks the
 * wording, since neither is a `.env` file. A token-free `.npmrc` is legitimate
 * registry config and is not refused by name.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the file name is a credentials file name.
 */
export function isCredentialsFile(path: string): boolean {
	const name = pathSegments(path).pop();
	return name !== undefined && CREDENTIALS_FILE_NAMES.has(name);
}

/** A path's segments, split on `/` or `\`, each without trailing dots and spaces, lowercased, empties dropped. */
function pathSegments(path: string): string[] {
	return path
		.split(/[\\/]/)
		.map((segment) => segment.replace(WINDOWS_TRAILING, '').toLowerCase())
		.filter((segment) => segment.length > 0);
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
