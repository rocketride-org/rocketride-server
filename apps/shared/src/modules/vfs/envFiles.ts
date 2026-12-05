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
 * never read, write, move or delete one) and the deploy pack (which never
 * carries one). Credentials live in Agent Connections, not in files.
 */

/** Trailing dots and spaces, which a Windows store drops when it opens a name (`.env ` and `.env.` open `.env`). */
const WINDOWS_TRAILING = /[. ]+$/;

/**
 * Whether a path is a `.env` file, or sits inside a folder named `.env`. Each
 * segment is read without its trailing dots and spaces, in any case. The name
 * matches when it starts with `.env` (`.env`, `.env.local`, `.env-production`,
 * `.env_local`, `.env~`, `.envrc`), ends with `.env` (`prod.env`), or is
 * `.flaskenv`.
 *
 * @param path - A workspace path, with `/` or `\` separators.
 * @returns True when the path is a `.env` file or lies under a `.env` folder.
 */
export function isEnvFile(path: string): boolean {
	const segments = path
		.split(/[\\/]/)
		.map((segment) => segment.replace(WINDOWS_TRAILING, '').toLowerCase())
		.filter((segment) => segment.length > 0);
	const name = segments.pop();
	if (name === undefined) return false;
	if (name.startsWith('.env') || name.endsWith('.env') || name === '.flaskenv') return true;
	return segments.includes('.env');
}
