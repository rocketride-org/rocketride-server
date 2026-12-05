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
 * files.
 */

/** Trailing dots and spaces, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const WINDOWS_TRAILING = /[. ]+$/;

/** A name that starts like a dotenv variant: `.env.local`, `.env-production`, `.env_local`, `.env~`. */
const ENV_PREFIX = /^\.env[.\-_~]/;

/** The other names dotenv tools load: direnv's and Flask's. */
const ENV_NAMES = new Set(['.env', '.envrc', '.flaskenv']);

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
 *   (`prod.env`);
 * except `.env.example`, `.env.sample` and `.env.template` (see ENV_TEMPLATES).
 * So `.environment` and `.envoy.yaml` are not env files.
 *
 * @param path - A workspace path, with `/` or `\` separators; leading and trailing whitespace is ignored.
 * @returns True when the path is a `.env` file or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	const segments = path
		.trim()
		.split(/[\\/]/)
		.map((segment) => segment.replace(WINDOWS_TRAILING, '').toLowerCase())
		.filter((segment) => segment.length > 0);
	const name = segments.pop();
	if (name === undefined) return false;
	if (segments.includes('.env')) return true;
	if (ENV_TEMPLATES.has(name)) return false;
	return ENV_NAMES.has(name) || ENV_PREFIX.test(name) || name.endsWith('.env');
}
