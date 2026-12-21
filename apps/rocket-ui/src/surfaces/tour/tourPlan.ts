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
// TOUR PLAN — when Rocket Builder's tour is due, and what closing it records
// =============================================================================
//
// Each mode has its own tour, seen once: a new account (Builder by default)
// sees the Builder tour, and the first visit to Coder shows the Coder tour.
// Three keys of the shell's first-use record carry it:
//
//   APP_ID      the app's own key. The account menu's "Tour" entry clears it
//               (useTourMenu's replay), so it doubles as "show the tour
//               again": cleared while a mode's tour has been seen = replay.
//   BUILDER_KEY the Builder tour has been seen.
//   CODER_KEY   the Coder tour has been seen.
//
// The menu's "Tour" also sets REPLAY_KEY, so a replay is known even on an
// account that has seen no tour yet. A shell from before that key only
// clears APP_ID, and the rule above still covers it.
//
// An account from before the split has only APP_ID set: it saw the one tour
// there was, which is today's Coder tour. It counts as having seen Coder, and
// sees the Builder tour once. CODER_KEY is written for it as soon as the
// record is read, so a replay that clears APP_ID cannot lose that.

import type { RocketMode } from '../mode/rocketMode';

/** This app's id: the key the account menu's "Tour" entry clears. */
export const APP_ID = 'rocketride.pipeBuilder';
/** Set once the Builder mode tour has been seen. */
export const BUILDER_KEY = `${APP_ID}:builder`;
/** Set once the Coder mode tour has been seen. */
export const CODER_KEY = `${APP_ID}:coder`;
/** Set by the account menu's "Tour" (useTourMenu's replay); cleared when the replayed tour closes. */
export const REPLAY_KEY = `${APP_ID}:replay`;

/** Which of the three keys are set. */
export interface TourSeen {
	/** APP_ID is set: no replay has been asked for. */
	app: boolean;
	/** BUILDER_KEY is set. */
	builder: boolean;
	/** CODER_KEY is set. */
	coder: boolean;
	/** REPLAY_KEY is set: the account menu asked for the tour. Absent on a shell that does not write it. */
	replay?: boolean;
}

/**
 * Whether the account menu asked to see the tour again.
 *
 * @param seen - The keys.
 * @returns True when the menu set REPLAY_KEY, or cleared APP_ID after some mode's tour was seen.
 */
export function isReplay(seen: TourSeen): boolean {
	return !!seen.replay || (!seen.app && (seen.builder || seen.coder));
}

/**
 * Whether the record is from before the tour had one key per mode.
 *
 * @param seen - The keys.
 * @returns True when only APP_ID is set.
 */
export function isLegacy(seen: TourSeen): boolean {
	return seen.app && !seen.builder && !seen.coder;
}

/**
 * Whether a mode's tour has been seen.
 *
 * @param mode - The mode.
 * @param seen - The keys.
 * @returns True when that mode's tour needs no first showing.
 */
function modeSeen(mode: RocketMode, seen: TourSeen): boolean {
	return mode === 'coder' ? seen.coder || isLegacy(seen) : seen.builder;
}

/**
 * Whether the tour for the mode on screen should open.
 *
 * @param mode - The mode on screen.
 * @param seen - The keys.
 * @returns True on a mode's first visit, and after the menu's "Tour".
 */
export function tourDue(mode: RocketMode, seen: TourSeen): boolean {
	return isReplay(seen) || !modeSeen(mode, seen);
}

/**
 * Whether the tour waits for a start screen before it opens. A first
 * showing in Builder waits until a start screen is on view, so it never
 * covers a session in progress; a replay from the menu opens at once.
 *
 * @param mode - The mode on screen.
 * @param seen - The keys.
 * @returns True when the tour should wait for the start screen.
 */
export function tourWaitsForStart(mode: RocketMode, seen: TourSeen): boolean {
	return mode === 'builder' && !isReplay(seen);
}

/**
 * The keys to set when a mode's tour closes, finished or skipped.
 *
 * @param mode - The mode whose tour closed.
 * @param seen - The keys as they were.
 * @returns APP_ID, the mode's key, and CODER_KEY for an account from before the split.
 */
export function tourKeysToMark(mode: RocketMode, seen: TourSeen): string[] {
	const keys = [APP_ID, mode === 'coder' ? CODER_KEY : BUILDER_KEY];
	// step: the old single key stood for the Coder tour: keep it seen once BUILDER_KEY ends the legacy state
	if (mode === 'builder' && isLegacy(seen)) keys.push(CODER_KEY);
	return keys;
}

/**
 * The keys to clear when a mode's tour closes: the menu's replay request, once it has been shown.
 *
 * @param seen - The keys as they were.
 * @returns REPLAY_KEY when it was set, else nothing.
 */
export function tourKeysToClear(seen: TourSeen): string[] {
	return seen.replay ? [REPLAY_KEY] : [];
}

/**
 * The keys a reset clears (the browser console's tour command): afterwards
 * the record reads as a new account's, no tour seen and no replay asked,
 * whatever it held before.
 *
 * @returns APP_ID, both mode keys and REPLAY_KEY.
 */
export function tourKeysToReset(): string[] {
	return [APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY];
}

/**
 * Whether a tour that was just closed still holds back the tour for the mode
 * on screen. Closing suppresses only that same mode's tour, until the record
 * says it is no longer due: a tour closed in the other mode never blocks this one.
 *
 * @param closedMode - The mode of the tour last closed, or null.
 * @param mode - The mode on screen.
 * @returns True while this mode's tour must not open again.
 */
export function closedHoldsBack(closedMode: RocketMode | null, mode: RocketMode): boolean {
	return closedMode === mode;
}
