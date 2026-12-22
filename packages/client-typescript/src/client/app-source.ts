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

// =============================================================================
// APP SOURCE RULES — what a manifest may name, before any file is read
// =============================================================================
//
// PURE: no Node imports, so the Node packer (`rocketride/app-pack`) and the
// browser App Builder judge an app's icon, readme and `include` by one rule.
// The caller looks the path up; the Python twin is `rocketride._app_pack`.
// =============================================================================

import { serverStrip } from './server-strip.js';

/**
 * The characters the SERVER allows in a manifest asset path, mirrored from `_safe_asset_rel`
 * (ai/account/app_build.py). A path using anything else is refused there and the asset is
 * skipped, so it is refused here instead, where the developer can still fix it.
 */
const SERVER_ASSET_CHARS = /^[A-Za-z0-9_\-./ ]+$/;

/**
 * The app-folder-relative path the server will look for when a manifest declares an icon or
 * readme, or why it would look for none.
 *
 * Asked of the declaration as the manifest wrote it, before anything is resolved: the pack carries
 * it as written, and the server validates it again (`_safe_asset_rel`) and SKIPS an asset it
 * refuses without a word, so the app publishes without the icon its manifest promises. Resolving
 * first hid two of these: `missing/../icon.png` collapses into a file that does exist, and an
 * absolute path pointing INSIDE the folder resolves to itself.
 *
 * @param declared - The path as the manifest wrote it, with or without a leading `./`.
 * @returns The path as the server reads it, or the reason as a fragment that follows the asset name.
 */
export function appAssetPath(declared: string): { rel: string; why?: undefined } | { rel?: undefined; why: string } {
	const spelled = serverStrip(declared.replace(/\\/g, '/'));
	const segments = spelled.split('/').filter((part) => part !== '' && part !== '.');
	if (spelled.startsWith('/') || spelled.includes(':')) {
		return { why: 'is an absolute path, and the server carries only a path inside the app folder' };
	}
	if (segments.includes('..')) {
		return { why: 'has a ".." segment, which the server refuses, so the asset would be dropped' };
	}
	if (spelled !== '' && !SERVER_ASSET_CHARS.test(spelled)) {
		return {
			why:
				'uses a character the server refuses in an asset path, which carries letters, digits, ' +
				'"_", "-", ".", "/" and spaces',
		};
	}
	if (segments.length === 0) return { why: 'is the app folder itself, not a file' };
	return { rel: segments.join('/') };
}

/**
 * Why what stands at a declared asset's path is not an asset.
 *
 * @param declared - The path as the manifest wrote it.
 * @param rel - The path `appAssetPath` read from it.
 * @param kind - What is there: null for nothing, 'other' for neither a file nor a folder.
 * @returns The reason as a fragment that follows the asset name, or undefined for a file.
 */
export function appAssetProblem(declared: string, rel: string, kind: 'file' | 'dir' | 'other' | null): string | undefined {
	if (kind === 'file') return undefined;
	if (kind === 'dir') return 'is a folder, not a file';
	if (kind === 'other') return 'is not a regular file';
	// Say which name was looked for, or a developer whose file is plainly there is left to guess
	return rel !== declared.replace(/^\.\//, '') ? `does not exist in the app folder (the server reads the path as "${rel}")` : 'does not exist in the app folder';
}

/**
 * One `appManifest.include` entry as the packer reads it, and what is wrong with it.
 *
 * Normalization and validation travel together on purpose. They were split once -- preflight
 * repeated the normalization and left the validation behind -- and the result ACCEPTED an entry
 * the pack refuses: an entry of a single backslash normalizes to nothing, so both of preflight's
 * checks then asked about the workspace root itself and passed. A preflight that approves what the
 * deploy will reject is worse than one that is merely strict.
 *
 * @param item - The entry exactly as the manifest spells it.
 * @returns The normalized entry, and `problem` naming why it is unusable, or null when it is fine.
 */
export function readIncludeEntry(item: string): { entry: string; problem: string | null } {
	const entry = item.replace(/[\\]/g, '/').replace(/[/]+$/, '');
	if (!entry) {
		return { entry, problem: 'appManifest.include contains an empty entry.' };
	}
	// workspace-relative means RELATIVE — no absolute paths, no drive letters, and no `..` escapes
	const parts = entry.split('/');
	if (entry.startsWith('/') || entry.includes(':') || parts.includes('..') || parts.includes('.')) {
		return {
			entry,
			problem: `appManifest.include entry "${item}" must be a plain workspace-relative path (no absolute paths, drive letters, "." or "..").`,
		};
	}
	// An interior `//` is not a segment: the filesystem reads `apps//clock` as `apps/clock`, and
	// so does the deploy, but the pack used the entry's own TEXT as the zip name, so the zip
	// carried `apps//clock/...` and verify -- comparing the clean path -- reported the asset
	// missing from an app that deploys correctly. Dropped here, AFTER the checks above, so a
	// leading slash is still refused as the absolute path it is rather than filtered away.
	return { entry: parts.filter(Boolean).join('/'), problem: null };
}
