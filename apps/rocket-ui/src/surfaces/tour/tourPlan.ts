// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// When the RocketRide app's tour is due, and what closing it records. Each mode
// has its own tour, seen once. Three keys of the shell's first-use record carry it:
//
//   APP_ID      the app's own key, set whenever a tour closes. The account
//               menu's "Tour" clears it, so a cleared APP_ID with a mode's
//               tour already seen means the menu asked for a replay.
//   BUILDER_KEY the Builder tour has been seen.
//   CODER_KEY   the Coder tour has been seen.
//
// An account from before the split has only APP_ID set: it saw the one tour
// there was, today's Coder tour, so it counts as having seen Coder.

import type { RocketMode } from '../mode/rocketMode';

export const APP_ID = 'rocketride.pipeBuilder';
export const BUILDER_KEY = `${APP_ID}:builder`;
export const CODER_KEY = `${APP_ID}:coder`;

/** Which keys are set. */
export interface TourSeen {
	app: boolean;
	builder: boolean;
	coder: boolean;
}

/** The menu's "Tour" asked for a replay: APP_ID cleared while a mode's tour is seen. */
export function isReplay(seen: TourSeen): boolean {
	return !seen.app && (seen.builder || seen.coder);
}

/** Only APP_ID is set: a record from before the tour had one key per mode. */
export function isLegacy(seen: TourSeen): boolean {
	return seen.app && !seen.builder && !seen.coder;
}

/** The tour for the mode on screen should open: its first visit, or the menu's "Tour". */
export function tourDue(mode: RocketMode, seen: TourSeen): boolean {
	const modeSeen = mode === 'coder' ? seen.coder || isLegacy(seen) : seen.builder;
	return isReplay(seen) || !modeSeen;
}

/** A first Builder tour waits for a start screen, so it never covers a session; a replay opens at once. */
export function tourWaitsForStart(mode: RocketMode, seen: TourSeen): boolean {
	return mode === 'builder' && !isReplay(seen);
}

/** What closing a mode's tour sets, in order (APP_ID first). */
export function keysOnClose(mode: RocketMode, seen: TourSeen): string[] {
	const keys = [APP_ID, mode === 'coder' ? CODER_KEY : BUILDER_KEY];
	// step: a record from before the split keeps Coder seen once BUILDER_KEY ends its legacy state
	if (mode === 'builder' && isLegacy(seen)) keys.push(CODER_KEY);
	return keys;
}
