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
// UPDATE STORED JSON — read, change and write back one JSON file of the store
// =============================================================================

import type { RocketRideClient } from 'shell';
import { provenAbsent, versionMismatch } from '../modules/vfs/staging';

/** The client calls an update makes. */
type VersionedJsonClient = Pick<RocketRideClient, 'fsReadJsonVersioned' | 'fsWriteJsonVersioned'>;

/** How many times an update is tried when other writers keep changing the file. */
const MAX_ATTEMPTS = 8;

/**
 * Changes one JSON file of the user's store without losing what another tab,
 * window or app wrote to it: reads the file, applies the change to what is
 * stored NOW, and writes only while the file is still the one it read. When
 * another writer got there first, it reads again and applies the change to
 * the newer file.
 *
 * Only a file PROVEN absent is passed on as `undefined`. A read that fails, or
 * a file that is not JSON, rejects and nothing is written. A file that is JSON
 * of the wrong shape is the caller's to refuse, by throwing from `change`:
 * treating it as empty would erase it.
 *
 * `change` may run more than once, and once more over its own result (a write
 * whose answer was lost), so it changes by id (upsert, remove) and never
 * appends blindly. A server that predates file versions writes unconditionally.
 *
 * @param client - The connected client.
 * @param path - The file's store path.
 * @param change - From the stored value (undefined: no file) to the value to
 *                 store; undefined writes nothing.
 * @returns The value written, or undefined when nothing was.
 */
export async function updateStoredJson<T>(client: VersionedJsonClient, path: string, change: (stored: unknown) => T | undefined | Promise<T | undefined>): Promise<T | undefined> {
	for (let attempt = 1; ; attempt += 1) {
		// step: what is stored now, and the condition that it still is when the write lands
		let stored: unknown;
		let ifVersion: string | null | undefined;
		try {
			const read = await client.fsReadJsonVersioned<unknown>(path);
			stored = read.value;
			// a null version is a file whose version the server cannot tell; sent as a condition it would mean "no file"
			ifVersion = read.version ?? undefined;
		} catch (err) {
			if (!provenAbsent(err)) throw err;
			ifVersion = null;
		}

		const next = await change(stored);
		if (next === undefined) return undefined;

		try {
			await client.fsWriteJsonVersioned(path, next, ifVersion === undefined ? undefined : { ifVersion });
			return next;
		} catch (err) {
			// step: another writer changed the file since the read: apply the change to theirs
			if (!versionMismatch(err) || attempt >= MAX_ATTEMPTS) throw err;
		}
	}
}
