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
// there was, today's Coder tour, so it counts as having seen Coder. CODER_KEY
// is written for it as soon as the record is read, before a menu replay can
// clear APP_ID and erase the only sign of that history.
//
// The one-time hints (FirstHint.tsx) keep their own keys in the same record.

import type { RocketMode } from '../mode/rocketMode';

export const APP_ID = 'rocketride.pipeBuilder';
export const BUILDER_KEY = `${APP_ID}:builder`;
export const CODER_KEY = `${APP_ID}:coder`;

/**
 * Coder's tour is put away for now: it never opens, on a first visit or from the menu, and the account menu
 * offers no "Tour" in Coder. Its stops and cards are kept (tourStops.tsx); true brings it back as it was.
 */
export const CODER_TOUR_ENABLED: boolean = false;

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

/** The mode's own tour has been seen (Coder's also by a record from before the split). */
function modeSeen(mode: RocketMode, seen: TourSeen): boolean {
	return mode === 'coder' ? seen.coder || isLegacy(seen) : seen.builder;
}

/** Whether the mode has a tour to show at all: Builder always, Coder only while its tour is on. */
export function modeHasTour(mode: RocketMode, coderTour: boolean = CODER_TOUR_ENABLED): boolean {
	return mode === 'builder' || coderTour;
}

/** The tour for the mode on screen should open: its first visit, or the menu's "Tour". Never in a mode with no tour. */
export function tourDue(mode: RocketMode, seen: TourSeen, coderTour: boolean = CODER_TOUR_ENABLED): boolean {
	return modeHasTour(mode, coderTour) && (isReplay(seen) || !modeSeen(mode, seen));
}

/** The menu asked to see again a tour this mode has shown before; a mode's first tour is never a replay, whatever the other mode has seen. */
export function isReplayOf(mode: RocketMode, seen: TourSeen): boolean {
	return isReplay(seen) && modeSeen(mode, seen);
}

/** A first Builder tour waits for a settled start screen, so it never covers a chat; a replay of it opens at once. */
export function tourWaitsForStart(mode: RocketMode, seen: TourSeen): boolean {
	return mode === 'builder' && !seen.builder;
}

/**
 * What the FIRST read of the record sets, once per page (never a later state: a close half written looks
 * like a record from before the split). CODER_KEY for a record from before the split. APP_ID for a replay
 * mark that was already there: the menu asked for it in a visit that ended, so it is put back, not played.
 */
export function keysOnRead(seen: TourSeen): string[] {
	if (isLegacy(seen)) return [CODER_KEY];
	return isReplay(seen) ? [APP_ID] : [];
}

/** One page's reader of the record: what its first read sets (keysOnRead), and nothing on any read after. */
export function recordReader(): (seen: TourSeen) => string[] {
	let read = false;
	return (seen) => {
		if (read) return [];
		read = true;
		return keysOnRead(seen);
	};
}

/** What rrTour() clears, in order (APP_ID last, so no step on the way reads as a menu replay). */
export const KEYS_ON_RESET = [BUILDER_KEY, CODER_KEY, APP_ID] as const;

/** What closing a mode's tour sets, in order (APP_ID first). */
export function keysOnClose(mode: RocketMode): string[] {
	return [APP_ID, mode === 'coder' ? CODER_KEY : BUILDER_KEY];
}
