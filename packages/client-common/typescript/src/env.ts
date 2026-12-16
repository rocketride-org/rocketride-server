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
 * Workspace `.env` handling shared by every RocketRide client front-end
 * (the CLI executable and the VS Code extension).
 *
 * The reader loads the workspace `.env` into `process.env` without
 * overriding the real environment (same precedence as the Python SDK's
 * loader). The writer is line-preserving: credential updates rewrite
 * only the keys they own and leave every other line of the user's
 * `.env` (comments, unrelated variables, ordering) untouched.
 *
 * Behavioral twin of `client-common/python`'s `env.py` — changes here
 * must be mirrored there.
 */

import { spawnSync } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';

/** The two connection pairs the clients read and write. */
export const ENV_DEV_URI = 'ROCKETRIDE_URI';
export const ENV_DEV_APIKEY = 'ROCKETRIDE_APIKEY';
export const ENV_DEPLOY_URI = 'ROCKETRIDE_DEPLOY_URI';
export const ENV_DEPLOY_APIKEY = 'ROCKETRIDE_DEPLOY_APIKEY';

/**
 * The connection settings for which an empty value in the environment is never the setting: a blank one is
 * unset, so the workspace `.env` fills it. The rule is not general: for any other variable an empty value can
 * be the setting (a blank proxy variable is no proxy), so the environment's blank stands there.
 */
export const BLANK_IS_UNSET_NAMES: ReadonlySet<string> = new Set([ENV_DEV_URI, ENV_DEV_APIKEY, ENV_DEPLOY_URI, ENV_DEPLOY_APIKEY]);

/** The standard hard-stop message for a missing deploy pair. */
export const NO_DEPLOY_TARGET_MESSAGE = 'No deployment target configured. Set ROCKETRIDE_DEPLOY_URI / ROCKETRIDE_DEPLOY_APIKEY (or pass --uri/--apikey) - the development connection is never a deploy fallback.';

/** The standard hard-stop message for a deploy target URI with no deploy API key. */
export const NO_DEPLOY_APIKEY_MESSAGE = 'No deployment API key configured. Set ROCKETRIDE_DEPLOY_APIKEY (or pass --apikey) - the development key is never a deploy fallback.';

/**
 * Parse one `.env` line into a key/value pair.
 *
 * Supports `KEY=VALUE`, an optional `export ` prefix, single or double
 * quotes around the value, and `#` comment lines.
 *
 * @param line - Raw line from the file.
 * @returns The parsed pair, or null when the line is not an assignment.
 */
export function parseEnvLine(line: string): { key: string; value: string } | null {
	const trimmed = line.trim();
	if (!trimmed || trimmed.startsWith('#')) {
		return null;
	}
	const withoutExport = trimmed.startsWith('export ') ? trimmed.slice(7).trim() : trimmed;
	const eq = withoutExport.indexOf('=');
	if (eq <= 0) {
		return null;
	}
	const key = withoutExport.slice(0, eq).trim();
	let value = withoutExport.slice(eq + 1).trim();
	// Strip one matching pair of surrounding quotes
	if (value.length >= 2 && ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'")))) {
		value = value.slice(1, -1);
	}
	return { key, value };
}

/**
 * Load `<cwd>/.env` into `process.env` without overriding variables the
 * caller's real environment already defines (real environment wins).
 *
 * A connection setting (`BLANK_IS_UNSET_NAMES`) the environment sets to
 * nothing, or to whitespace alone, is unset: the file fills it, so a blank
 * `ROCKETRIDE_APIKEY=` in a shell never hides the key the `.env` holds. Any
 * other variable the environment sets stands, even when empty.
 *
 * @param cwd - Directory holding the `.env` file (default: process.cwd()).
 */
export function loadDotEnv(cwd: string = process.cwd()): void {
	// step: the reader decides what the file sets over the environment; this only applies it
	Object.assign(process.env, readDotEnv(cwd, process.env));
}

/**
 * The variables `<cwd>/.env` sets over `environ`, by the loader's own rule.
 *
 * This is the loader's reader: `loadDotEnv` applies what it returns to
 * `process.env`, so a check that reads the file through it (with no
 * `environ`: the file alone) resolves a repeated key exactly as every
 * command loads it. An assignment fills a variable that is unset, and a
 * connection setting (`BLANK_IS_UNSET_NAMES`) that is blank; so of a
 * repeated key the first assignment counts, and for a connection setting
 * the first non-blank one.
 *
 * @param cwd - Directory holding the `.env` file (default: process.cwd()).
 * @param environ - The variables already set (default: none).
 * @returns The variables the file sets, empty when there is no file.
 */
export function readDotEnv(cwd: string = process.cwd(), environ: Record<string, string | undefined> = {}): Record<string, string> {
	const envPath = path.join(cwd, '.env');
	const values: Record<string, string> = {};
	if (!fs.existsSync(envPath)) {
		return values;
	}
	// step: parse every assignment line; it fills a variable that is unset, or a connection setting that is
	// blank, counting the file's own earlier assignments, as a loop setting each line into the environment would
	for (const line of fs.readFileSync(envPath, 'utf-8').split(/\r?\n/)) {
		const pair = parseEnvLine(line);
		if (!pair) continue;
		const current = Object.prototype.hasOwnProperty.call(values, pair.key) ? values[pair.key] : environ[pair.key];
		if (current === undefined || (BLANK_IS_UNSET_NAMES.has(pair.key) && !current.trim())) {
			values[pair.key] = pair.value;
		}
	}
	return values;
}

/**
 * Whether git tracks `<cwd>/.env`, so a key written into it would go out
 * with the next commit. Git missing, or `git rev-parse --is-inside-work-tree`
 * not answering `true` (no repository), answers false. Inside a work tree,
 * `git ls-files --error-unmatch .env` decides: exit 0 is tracked (true),
 * exit 1 is not tracked (false), and any other exit code or a timeout is
 * unknown (null), which a caller treats as refusing the write.
 *
 * @param cwd - Directory holding the `.env` file (default: process.cwd()).
 * @returns True when git tracks the file, false when it does not or there is no repository, null when git could not be asked.
 */
export function dotEnvTrackedByGit(cwd: string = process.cwd()): boolean | null {
	// step: a folder outside a work tree has nothing that could commit the file; a git that is not
	// installed fails to spawn with ENOENT, and one that did not answer (a timeout) leaves no status
	const inside = spawnSync('git', ['rev-parse', '--is-inside-work-tree'], { cwd, encoding: 'utf-8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 10000, windowsHide: true });
	if ((inside.error as NodeJS.ErrnoException | undefined)?.code === 'ENOENT') return false;
	if (inside.error || inside.status === null) return null;
	if (inside.status !== 0 || String(inside.stdout ?? '').trim() !== 'true') return false;

	// step: --error-unmatch exits 1 for a path git does not track; only exit 0 and exit 1 are an answer
	const listed = spawnSync('git', ['ls-files', '--error-unmatch', '--', '.env'], { cwd, stdio: 'ignore', timeout: 10000, windowsHide: true });
	if (listed.status === 0) return true;
	if (listed.status === 1) return false;
	return null;
}

/**
 * Update keys in `<cwd>/.env`, preserving every other line verbatim.
 *
 * Existing assignments to the given keys are rewritten in place; keys
 * with no existing assignment are appended at the end. Creates the file
 * when absent, readable by its owner only (0600) where the platform has
 * POSIX permissions; an existing file keeps its own.
 *
 * @param updates - Key/value pairs to persist.
 * @param cwd - Directory holding the `.env` file (default: process.cwd()).
 * @returns The path of the file written.
 */
export function writeDotEnv(updates: Record<string, string>, cwd: string = process.cwd()): string {
	const envPath = path.join(cwd, '.env');
	const pending = new Map(Object.entries(updates));
	const lines: string[] = fs.existsSync(envPath) ? fs.readFileSync(envPath, 'utf-8').split(/\r?\n/) : [];
	// The file's final line break ends its last line and opens none: the write below puts it back,
	// so a rewrite in place leaves the file's length as it was (as Python's splitlines reads it)
	if (lines.length > 0 && lines[lines.length - 1] === '') {
		lines.pop();
	}

	// step: rewrite lines that assign one of the updated keys
	const output = lines.map((line) => {
		const pair = parseEnvLine(line);
		if (pair && pending.has(pair.key)) {
			const value = pending.get(pair.key)!;
			pending.delete(pair.key);
			return `${pair.key}=${value}`;
		}
		return line;
	});

	// step: append keys that had no existing assignment
	if (pending.size > 0) {
		// Drop trailing blank lines so appends stay adjacent
		while (output.length > 0 && output[output.length - 1].trim() === '') {
			output.pop();
		}
		for (const [key, value] of pending) {
			output.push(`${key}=${value}`);
		}
	}

	// step: write the file; the mode applies only when this creates it, since it holds credentials.
	// Windows takes only the read-only bit from a mode, which 0600 leaves clear, so its ACLs stay as they are
	fs.writeFileSync(envPath, output.join('\n') + '\n', { encoding: 'utf-8', mode: 0o600 });
	return envPath;
}
