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
 * its values (secretMarkers).
 */

/** Trailing dots and spaces, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const WINDOWS_TRAILING = /[. ]+$/;

/** A name that starts like a dotenv variant: `.env.local`, `.env-production`, `.env_local`, `.env~`. */
const ENV_PREFIX = /^\.env[.\-_~]/;

/** The other names dotenv tools load: direnv's and Flask's. */
const ENV_NAMES = new Set(['.env', '.envrc', '.flaskenv']);

/** Credential files refused like a `.env` file, by exact name: Wrangler's local secrets and machine logins. */
const CREDENTIAL_NAMES = new Set(['.dev.vars', '.netrc']);

/**
 * The templates a project commits beside its `.env` file. By convention they hold the variable names with
 * placeholder values and no secrets, so they are not env files here (unless they sit in a `.env` folder).
 */
const ENV_TEMPLATES = new Set(['.env.example', '.env.sample', '.env.template']);

/**
 * Whether a path is a `.env` file. The path is split on `/` or `\`, and each
 * segment is read without its trailing dots and spaces (a Windows store opens
 * `.env ` and `.env.` as `.env`), in any case. It is one when:
 * - any folder on the way is named `.env`; or
 * - its name is `.env`, `.envrc` or `.flaskenv`, starts with `.env.`, `.env-`,
 *   `.env_` or `.env~` (`.env.local`, `.env-prod`), or ends with `.env`
 *   (`prod.env`); or
 * - its name is one of the credential files `.dev.vars` or `.netrc` (exact
 *   names, so `.netrc.bak` and `x.netrc` are not);
 * except `.env.example`, `.env.sample` and `.env.template` (see ENV_TEMPLATES).
 * So `.environment` and `.envoy.yaml` are not env files.
 *
 * @param path - A workspace path, with `/` or `\` separators; leading and trailing whitespace is ignored.
 * @returns True when the path is a `.env` file or credential file, or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	return envFileKind(path) !== null;
}

/**
 * Which kind of refused file a path is (isEnvFile), so a refusal can name it rightly: `'credentials'` for
 * the credential files `.dev.vars` and `.netrc` by name, `'env'` for every other `.env` file (a credential
 * file inside a `.env` folder included), null for a path that is neither.
 *
 * @param path - A workspace path, read as isEnvFile reads it.
 */
export function envFileKind(path: string): 'env' | 'credentials' | null {
	const segments = path
		.trim()
		.split(/[\\/]/)
		.map((segment) => segment.replace(WINDOWS_TRAILING, '').toLowerCase())
		.filter((segment) => segment.length > 0);
	const name = segments.pop();
	if (name === undefined) return null;
	if (segments.includes('.env')) return 'env';
	if (ENV_TEMPLATES.has(name)) return null;
	if (CREDENTIAL_NAMES.has(name)) return 'credentials';
	return ENV_NAMES.has(name) || ENV_PREFIX.test(name) || name.endsWith('.env') ? 'env' : null;
}
