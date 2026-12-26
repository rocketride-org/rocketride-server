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

/**
 * For tests only: a media settings store (AgentHost.media) held in memory, for the suites that run a chat, a
 * start screen or the model panel over the person's media settings. A write lands at once and tells every
 * listener, as rocket-ui's settings feed does once the workspace has stored it. A `*.testkit.ts` file, like
 * tools/pipelines/connectionStandIns.testkit.ts: imported by tests only, so no bundle reaches it, and not a
 * test file itself, since the runners take only `*.test.ts` and `*.test.tsx`.
 */

import type { MediaSettingsStore } from './host';
import type { MediaChoice, MediaKind, MediaSettings } from './model';

/** For tests only: a media settings store in memory, with the writes it took, in order (undefined: the kind cleared). */
export interface TestMediaSettings extends MediaSettingsStore {
	readonly writes: Array<[MediaKind, MediaChoice | undefined]>;
}

/**
 * For tests only: a media settings store in memory.
 *
 * @param initial - The settings it starts with.
 * @returns The store.
 */
export function testMediaSettings(initial: MediaSettings = {}): TestMediaSettings {
	let settings = initial;
	const listeners = new Set<() => void>();
	const writes: Array<[MediaKind, MediaChoice | undefined]> = [];
	return {
		writes,
		read: () => settings,
		subscribe: (listener) => {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
		write: (kind, setting) => {
			writes.push([kind, setting]);
			const next: Partial<Record<MediaKind, MediaChoice>> = { ...settings };
			if (setting) next[kind] = setting;
			else delete next[kind];
			settings = next;
			for (const listener of [...listeners]) listener();
		},
	};
}
