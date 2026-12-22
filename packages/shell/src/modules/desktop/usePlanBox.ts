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
 * usePlanBox: whether the Desktop's plan box is minimised to its ring, and
 * how it gets there. The person's choice lasts for this browser session only
 * (sessionStorage), never in the workspace's saved prefs. Until a press this
 * session the box takes the default for the window's width (`isMinimised`).
 */

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { RefObject } from 'react';
import { isMinimised } from './planLayout';

/** The session key that holds the choice ('true' or 'false'). */
const PLAN_BOX_SESSION_KEY = 'rr:shell:planBoxMinimised';

// The last press, for storage that throws or refused it (the choice then lasts for this page)
let pressed: boolean | undefined;
// The last press could not be stored: what storage holds is older than it
let unsaved = false;
const listeners = new Set<() => void>();

/**
 * The choice made this session.
 *
 * @returns True or false after a press, else undefined.
 */
function readChoice(): boolean | undefined {
	if (unsaved) return pressed;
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
		unsaved = false;
	} catch {
		// Kept for this page only
		unsaved = true;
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

/** What the Desktop passes its plan box, and the choice it lays out by. */
export interface PlanBoxFold {
	/** True when the box shows only its ring. */
	minimised: boolean;
	/** This session's choice, undefined before a press: the Desktop's motion reads it. */
	pref: boolean | undefined;
	/** True while a fold or open the window's width made is drawn: at once, without the morph. */
	instant: boolean;
	/** Records a press: true minimises, false opens. */
	onMinimise: (next: boolean) => void;
	/** Takes the box's fold button, which keeps the focus after a press moves the box. */
	foldRef: RefObject<HTMLButtonElement>;
}

/**
 * The plan box's fold for a window's width. A fold or open the width makes
 * (no press this session) is drawn at once; the flag holds until a frame
 * has drawn the new state, so the next press moves again. After a press,
 * the focus stays on the fold button, which may now be in another place.
 *
 * @param windowWidth - The window's width in px.
 * @returns {@link PlanBoxFold}.
 */
export function usePlanBox(windowWidth: number): PlanBoxFold {
	const pref = useSyncExternalStore(subscribe, readChoice, readChoice);
	const minimised = isMinimised(pref, windowWidth);
	const drawn = useRef({ minimised, instant: false });
	if (drawn.current.minimised !== minimised) drawn.current = { minimised, instant: pref === undefined };
	const [, redraw] = useState(0);
	const press = useRef(false);
	const foldRef = useRef<HTMLButtonElement>(null);

	const onMinimise = useCallback((next: boolean) => {
		press.current = true;
		setChoice(next);
	}, []);

	useEffect(() => {
		if (press.current) {
			press.current = false;
			const fold = foldRef.current;
			if (fold && document.activeElement !== fold) fold.focus();
		}
		if (!drawn.current.instant || typeof requestAnimationFrame !== 'function') return;
		let next = 0;
		const first = requestAnimationFrame(() => {
			next = requestAnimationFrame(() => {
				drawn.current.instant = false;
				redraw((n) => n + 1);
			});
		});
		return () => {
			cancelAnimationFrame(first);
			cancelAnimationFrame(next);
		};
	}, [minimised]);

	return { minimised, pref, instant: drawn.current.instant, onMinimise, foldRef };
}
