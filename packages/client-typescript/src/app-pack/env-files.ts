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

/**
 * Whole names that are `.env` files without the `.env` stem's prefixes or suffix, plus the
 * credential files that sit beside them (`.npmrc` registry tokens, Wrangler's `.dev.vars`,
 * `.netrc` logins) (R469).
 */
const ENV_FILE_NAMES = new Set(['.env', '.envrc', '.flaskenv', '.npmrc', '.dev.vars', '.netrc']);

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
 * The credential files `.npmrc`, `.dev.vars` and `.netrc` count as env files
 * too (exact names, R469). `.npmrc` is often committed for registry config, so
 * the scaffold's `.gitignore` does not list it: only this refusal keeps it out
 * of an upload.
 *
 * @param path - A file path, relative or absolute, with `/` or `\` separators.
 * @returns True when the path is a `.env` file or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	const segments = path
		.split(/[\\/]/)
		.map((segment) => segment.replace(WINDOWS_TRAILING, '').toLowerCase())
		.filter((segment) => segment.length > 0);
	const name = segments.pop();
	if (name === undefined) return false;
	if (segments.includes('.env')) return true;
	if (ENV_FILE_TEMPLATES.has(name)) return false;
	return ENV_FILE_NAMES.has(name) || ENV_FILE_PREFIXES.some((prefix) => name.startsWith(prefix)) || name.endsWith('.env');
}

/**
 * The refusal for a pack that would carry a `.env` file, worded as the
 * server's deploy door words its own.
 *
 * @param path - The packed path that is a `.env` file.
 * @returns The message, naming the file.
 */
export function envFileRefusal(path: string): string {
	return `${path} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. Credentials live in Agent Connections; public build-time settings do not come from .env files; put them in the app's own source (a config module).`;
}
