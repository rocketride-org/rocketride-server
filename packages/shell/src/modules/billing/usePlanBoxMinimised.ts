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
 * to its ring. The choice lasts for this browser session only (sessionStorage),
 * never in the workspace's saved prefs. Undefined until a press this session:
 * the box then takes the default for the window's width (`isMinimised` in
 * planBox.ts).
 */

import { useSyncExternalStore } from 'react';

/** The session key that holds the choice ('true' or 'false'). */
export const PLAN_BOX_SESSION_KEY = 'rr:shell:planBoxMinimised';

// The last press, for storage that throws (the choice then lasts for this page)
let pressed: boolean | undefined;
const listeners = new Set<() => void>();

/**
 * The choice made this session.
 *
 * @returns True or false after a press, else undefined.
 */
function readChoice(): boolean | undefined {
	try {
		const raw = sessionStorage.getItem(PLAN_BOX_SESSION_KEY);
		if (raw === 'true') return true;
		if (raw === 'false') return false;
	} catch {
		// No storage here, or it refused: the last press stands
	}
	return pressed;
}

/**
 * Record a press, and tell every reader.
 *
 * @param next - True to minimise, false to open.
 */
function setChoice(next: boolean): void {
	pressed = next;
	try {
		sessionStorage.setItem(PLAN_BOX_SESSION_KEY, String(next));
	} catch {
		// Kept for this page only
	}
	for (const listener of listeners) listener();
}

/**
 * Follow the choice.
 *
 * @param listener - Called when a press changes it.
 * @returns The unsubscribe.
 */
function subscribe(listener: () => void): () => void {
	listeners.add(listener);
	return () => listeners.delete(listener);
}

/**
 * This session's minimise choice, live, and its writer.
 *
 * @returns The choice (undefined before a press this session) and a setter.
 */
export function usePlanBoxMinimised(): readonly [boolean | undefined, (next: boolean) => void] {
	return [useSyncExternalStore(subscribe, readChoice, readChoice), setChoice] as const;
}
