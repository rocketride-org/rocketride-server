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
 * usePlanBoxMinimised: whether the person minimised the Desktop's plan box
 * to its ring, kept in the shell's workspace prefs so the choice follows
 * them. Undefined until a choice is saved: the box then takes the default
 * for the window's width (`isMinimised` in planBox.ts).
 */

import { useCallback, useMemo } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { realmPrefsHub, typedPrefs } from '../../components/workspace/prefsStore';
import type { ShellPrefsMap } from '../../components/workspace/prefsStore';
import { usePref } from '../../components/workspace/usePref';

/**
 * The saved minimise choice, live, and its writer.
 *
 * @returns The choice (undefined when none is saved) and a setter.
 */
export function usePlanBoxMinimised(): readonly [boolean | undefined, (next: boolean) => void] {
	// The shell partition's store, through the realm's one prefs hub (as useFirstUse)
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const pref = usePref(prefs, 'planBoxMinimised');
	const set = useCallback(
		(next: boolean) => {
			// A refused write only loses the choice; it must never break the Desktop
			try {
				const result: unknown = prefs.set('planBoxMinimised', next);
				if (result instanceof Promise) result.catch(() => {});
			} catch {
				// Keep the box as it is
			}
		},
		[prefs],
	);
	return [pref, set] as const;
}
