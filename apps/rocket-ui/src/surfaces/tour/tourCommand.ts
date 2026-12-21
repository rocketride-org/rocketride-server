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
// TOUR COMMAND — the guided tour on demand, from the browser console
// =============================================================================
//
// For trying the tour out:
//
//   __rrTour.start()           the tour for the mode on screen
//   __rrTour.start('builder')  switches to Builder if needed, then its tour
//   __rrTour.start('coder')    switches to Coder if needed, then its tour
//   __rrTour.reset()           the record reads as a new account's again
//   __rrTour.status()          the mode, the open tour and the record
//
// A started tour opens through the same path a due one takes, so it never
// opens over Settings or a dialog; closing it records it as seen, as any
// showing does. Nothing calls these but a person typing them: no key, URL or
// stored flag reaches them, and installing does nothing. Unlike the shell's
// dev hooks it is present in production builds: it can do nothing the
// account menu's Tour entry cannot. It exists while the tour is mounted, in
// the window (or frame) the app runs in.

import type { RocketMode } from '../mode/rocketMode';
import { tourKeysToReset, type TourSeen } from './tourPlan';

/** The global the command is installed under. */
export const TOUR_COMMAND = '__rrTour';

/** What the command shows of the tour. */
export interface TourStatus {
	/** The mode on screen. */
	mode: RocketMode;
	/** The workspace and the mode have been read. */
	ready: boolean;
	/** The mode of the tour on screen, or null. */
	open: RocketMode | null;
	/** The mode of a tour asked for here that has not opened yet, or null. */
	asked: RocketMode | null;
	/** The tour for the mode on screen is due by the record. */
	due: boolean;
	/** The record's keys. */
	seen: { app: boolean; builder: boolean; coder: boolean; replay: boolean };
}

/** The tour as the command reads it: the latest render's values. */
export interface TourCommandState {
	ready: boolean;
	mode: RocketMode;
	open: RocketMode | null;
	asked: RocketMode | null;
	due: boolean;
	seen: TourSeen;
}

/** What the command may ask the tour to do. */
export interface TourCommandActs {
	/** Switches mode, as the status bar's mode switch does. */
	setMode(mode: RocketMode): void;
	/** Opens a mode's tour once that mode is on screen. */
	ask(mode: RocketMode): void;
	/** Clears one key of the first-use record. */
	resetUsed(key: string): void;
	/** Lets a tour that was just closed show again. */
	release(): void;
}

/** What each call does, its argument already read. */
export interface TourCommandHandlers {
	start(mode: RocketMode | undefined): string;
	reset(): string;
	status(): TourStatus;
}

/** What a person types. */
export interface TourCommand {
	start(mode?: unknown): string;
	reset(): string;
	status(): TourStatus;
}

/** The calls, as the usage text lists them. */
export const TOUR_USAGE = `${TOUR_COMMAND}.start(), .start('builder'), .start('coder'), .reset(), .status()`;

/**
 * Reads start()'s argument.
 *
 * @param arg - What was typed.
 * @returns The mode; undefined for the mode on screen; null when the argument is not one.
 */
export function tourModeArg(arg: unknown): RocketMode | undefined | null {
	if (arg === undefined) return undefined;
	return arg === 'builder' || arg === 'coder' ? arg : null;
}

/**
 * What each call does to the tour.
 *
 * @param read - The tour's state as of the latest render.
 * @param act - What the command may ask the tour to do.
 * @returns The handlers; each returns a sentence saying what it did, or why it did nothing.
 */
export function tourCommandHandlers(read: () => TourCommandState, act: TourCommandActs): TourCommandHandlers {
	return {
		start(want) {
			const s = read();
			if (!s.ready) return 'The workspace is still loading.';
			if (s.open) return `The ${s.open} tour is already open.`;
			const target = want ?? s.mode;
			if (target !== s.mode) act.setMode(target);
			act.ask(target);
			return `Opening the ${target} tour.`;
		},
		reset() {
			const s = read();
			if (!s.ready) return 'The workspace is still loading.';
			if (s.open) return 'Close the tour first.';
			for (const key of tourKeysToReset()) act.resetUsed(key);
			act.release();
			return 'Tour record cleared: each mode shows its tour as for a new account.';
		},
		status() {
			const s = read();
			return { mode: s.mode, ready: s.ready, open: s.open, asked: s.asked, due: s.due, seen: { app: s.seen.app, builder: s.seen.builder, coder: s.seen.coder, replay: !!s.seen.replay } };
		},
	};
}

/**
 * Puts the command on a window (or any object, in tests): hidden from
 * enumeration and not writable.
 *
 * @param target - Where to put it.
 * @param handlers - What each call does.
 * @returns The function that takes it off again, unless another install has replaced it since.
 */
export function installTourCommand(target: object, handlers: TourCommandHandlers): () => void {
	const command: TourCommand = Object.freeze({
		start: (mode?: unknown) => {
			const parsed = tourModeArg(mode);
			return parsed === null ? `Usage: ${TOUR_USAGE}` : handlers.start(parsed);
		},
		reset: () => handlers.reset(),
		status: () => handlers.status(),
	});
	Object.defineProperty(target, TOUR_COMMAND, { value: command, configurable: true, enumerable: false, writable: false });
	return () => {
		if ((target as Record<string, unknown>)[TOUR_COMMAND] === command) delete (target as Record<string, unknown>)[TOUR_COMMAND];
	};
}
