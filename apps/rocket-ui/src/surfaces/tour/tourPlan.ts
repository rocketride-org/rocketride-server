// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// When Rocket Builder's tour is due, and what closing it records. Each mode has
// its own tour, seen once. Four keys of the shell's first-use record carry it:
//
//   APP_ID      the app's own key. The account menu's "Tour" clears it; a
//               cleared APP_ID with a mode's tour already seen means a replay
//               (all an older shell, without REPLAY_KEY, does).
//   BUILDER_KEY the Builder tour has been seen.
//   CODER_KEY   the Coder tour has been seen.
//   REPLAY_KEY  set by the menu's "Tour", so a replay is known even on an
//               account that has seen no tour; cleared once the tour closes.
//
// An account from before the split has only APP_ID set: it saw the one tour
// there was, today's Coder tour. It counts as having seen Coder, and BuilderTour
// writes CODER_KEY for it as soon as the record is read.

import type { RocketMode } from '../mode/rocketMode';

export const APP_ID = 'rocketride.pipeBuilder';
export const BUILDER_KEY = `${APP_ID}:builder`;
export const CODER_KEY = `${APP_ID}:coder`;
export const REPLAY_KEY = `${APP_ID}:replay`;

/** Which keys are set (`replay` is absent on a shell that does not write it). */
export interface TourSeen {
	app: boolean;
	builder: boolean;
	coder: boolean;
	replay?: boolean;
}

function isReplay(seen: TourSeen): boolean {
	return !!seen.replay || (!seen.app && (seen.builder || seen.coder));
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

/** What closing a mode's tour writes, in order: true sets a key, false clears it. */
export function keysOnClose(mode: RocketMode, seen: TourSeen): Record<string, boolean> {
	const keys: Record<string, boolean> = { [APP_ID]: true, [mode === 'coder' ? CODER_KEY : BUILDER_KEY]: true };
	// step: a record from before the split keeps Coder seen once BUILDER_KEY ends its legacy state (BuilderTour also writes it on load)
	if (mode === 'builder' && isLegacy(seen)) keys[CODER_KEY] = true;
	if (seen.replay) keys[REPLAY_KEY] = false;
	return keys;
}
