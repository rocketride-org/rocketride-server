// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * staged-release.ts — moving a downloaded server into place.
 *
 * The installer extracts a release into a staging folder beside engine/ and
 * moves it in only once all of it is there. Pure of VS Code, so src/test
 * proves it (stagedRelease.test.ts).
 */

import * as fs from 'fs';
import * as path from 'path';

/**
 * Renames src to dest, retrying while Windows holds a file just written (an antivirus scan),
 * as graceful-fs does for Windows renames.
 */
export async function renameRetrying(src: string, dest: string, delayMs = 500): Promise<void> {
	for (let attempt = 1; ; attempt++) {
		try {
			return await fs.promises.rename(src, dest);
		} catch (err) {
			const code = (err as NodeJS.ErrnoException).code ?? '';
			if (attempt >= 10 || !['EPERM', 'EACCES', 'EBUSY'].includes(code)) throw err;
			await new Promise((resolve) => setTimeout(resolve, delayMs));
		}
	}
}

/**
 * Refuses a staged release that needs a node archive beside the server: an earlier server reads its
 * Python nodes from `rocketride-nodes-v<version>.zip`, named in `nodes/index.json`, and nothing
 * installs that archive any more. Called before the installed server is touched.
 *
 * @param stagedEngine - The folder the release was extracted into.
 * @param tag - The release's tag, for the message.
 * @throws When the release names a node archive.
 */
export function refuseArchiveBackedRelease(stagedEngine: string, tag: string): void {
	if (!fs.existsSync(path.join(stagedEngine, 'nodes', 'index.json'))) return;
	throw new Error(`Server ${tag} reads its nodes from a separate node archive, which this version of the extension does not install. ` + 'Install a newer server, or use the extension version released with that server.');
}

/**
 * Moves a staged release into place once all of it is downloaded: the server's files into
 * engineDir, already cleared.
 */
export async function commitStagedRelease(stagedEngine: string, engineDir: string): Promise<void> {
	fs.mkdirSync(engineDir, { recursive: true });
	for (const entry of fs.readdirSync(stagedEngine)) {
		await renameRetrying(path.join(stagedEngine, entry), path.join(engineDir, entry));
	}
}
