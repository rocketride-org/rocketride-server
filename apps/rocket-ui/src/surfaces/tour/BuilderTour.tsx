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
// BUILDER TOUR — the first-run guided tour of Rocket Builder, one per mode
// =============================================================================
//
// Each mode has its own tour, shown on that mode's first visit (tourPlan.ts
// holds the rules, tourStops.tsx the content). The tour itself is the shell's
// GuidedTour. That a tour has been seen is the shell's first-use record, and
// the account menu's "Tour" entry shows the tour for the mode on screen again.
//
// A first Builder tour waits until a start screen is on view and settled
// (connected, its models read): it never opens over a startup still in
// progress or a session already under way. No tour opens while a shell
// overlay or another modal dialog is up. Its list of stops is taken from the
// screen once, when it opens; whether its finish leads to the connect card or
// the prompt box is read again as it goes, since a model can be connected
// while it runs.
//
// For trying it out, the browser console has `__rrTour` (see tourCommand.ts).

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { GuidedTour, useAppTour, useFirstUse } from 'shell';
import { useRocketMode, type RocketMode } from '../mode/rocketMode';
import { installTourCommand, tourCommandHandlers, type TourCommandState } from './tourCommand';
import { APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY, closedHoldsBack, isLegacy, tourDue, tourKeysToClear, tourKeysToMark, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_PROMPT, BUILDER_SETTLING, OPEN_OVERLAY, builderFinish, isOnScreen, tourFor, type ModeTour } from './tourStops';
import { waitUntil } from './waitUntil';
import { openConnect } from '../start/ConnectModelCard';

/** The least time between two looks at a page that keeps changing while a tour waits. */
const WAIT_MS = 400;

/** The tour on screen, fixed when it opened. */
interface OpenTour extends ModeTour {
	mode: RocketMode;
}

// A shell host from before the guided tour has none of these members: the
// tour is then simply absent. Decided once per page, so the hooks below are
// always or never called.
const HAS_TOUR = typeof GuidedTour === 'function' && typeof useAppTour === 'function' && typeof useFirstUse === 'function';

/** The first element a selector matches that takes space on the page (a tab kept mounted behind another takes none). */
function firstOnScreen<T extends HTMLElement>(selector: string): T | undefined {
	return Array.prototype.find.call(document.querySelectorAll<T>(selector), (el: T) => el.getBoundingClientRect().width > 0) as T | undefined;
}

/**
 * Where the Builder finish card's button leads: with no model connected, the connect tray (the chip opens
 * it, and it focuses its first control; an open one is focused, not closed); else the prompt box.
 */
function focusStart(): void {
	const chip = firstOnScreen<HTMLElement>(BUILDER_CONNECT);
	if (chip) {
		openConnect(chip);
		return;
	}
	firstOnScreen<HTMLTextAreaElement>(`${BUILDER_PROMPT} textarea`)?.focus();
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Rocket Builder's tour for the mode on screen; renders nothing once seen.
 *
 * @returns The tour, or null.
 */
function BuilderTourOn(): React.ReactElement | null {
	// Registers the app's tour, which puts "Tour" in the account menu. Held
	// always: whether it opens is decided below, per mode.
	useAppTour(APP_ID, true);
	const { ready, isFirstUse, markUsed, resetUsed } = useFirstUse();
	const { mode, ready: modeReady, setMode } = useRocketMode();

	const seen = useMemo<TourSeen>(() => ({ app: !isFirstUse(APP_ID), builder: !isFirstUse(BUILDER_KEY), coder: !isFirstUse(CODER_KEY), replay: !isFirstUse(REPLAY_KEY) }), [isFirstUse]);
	const due = ready && modeReady && tourDue(mode, seen);
	const waits = tourWaitsForStart(mode, seen);

	// step: an account from before the split keeps its "Coder seen" as its own key, so a replay that clears APP_ID cannot lose it
	const legacy = ready && isLegacy(seen);
	useEffect(() => {
		if (legacy) markUsed(CODER_KEY);
	}, [legacy, markUsed]);

	const [tour, setTour] = useState<OpenTour | null>(null);
	// The mode of the tour last closed, until the record says the tour for the
	// mode on screen is no longer due, so a write still landing cannot open it
	// a second time. It holds back only that mode's tour.
	const [closed, setClosed] = useState<RocketMode | null>(null);
	// step: also once a tour started from the console closes while not due, or it would hold back the menu's next "Tour"
	useEffect(() => {
		if (!due && closed) setClosed(null);
	}, [due, closed]);
	const heldBack = closedHoldsBack(closed, mode);

	// A tour asked for from the browser console (tourCommand.ts): its mode,
	// until it opens. Dropped when the mode on screen moves off it, so it can
	// never open much later.
	const [asked, setAsked] = useState<RocketMode | null>(null);
	useEffect(() => {
		setAsked((want) => (want && want !== mode ? null : want));
	}, [mode]);

	useEffect(() => {
		// step: a tour asked for from the console opens once its mode is on screen, with no wait for the start screen
		const wanted = asked === mode;
		if (tour || !(wanted || (due && !heldBack))) return undefined;
		return waitUntil(() => {
			// step: never over Settings or another dialog, whose own Escape would close with the tour's
			if (isOnScreen(OPEN_OVERLAY)) return false;
			// step: a first Builder tour waits for a start screen on view that has settled, so the connect card is counted right
			if (!wanted && waits && (!isOnScreen(BUILDER_PROMPT) || isOnScreen(BUILDER_SETTLING))) return false;
			setAsked(null);
			setTour({ mode, ...tourFor(mode, isOnScreen) });
			return true;
		}, WAIT_MS);
	}, [due, heldBack, tour, waits, mode, asked]);

	// step: the finish card follows the screen: a model connected mid-tour (in another tab, or by an admin) takes away the connect card
	const onStop = useCallback(() => {
		setTour((open) => {
			if (!open || open.mode !== 'builder') return open;
			const finish = builderFinish(isOnScreen);
			return finish === open.finish ? open : { ...open, finish };
		});
	}, []);

	const onClose = useCallback(
		(completed: boolean) => {
			if (!tour) return;
			for (const key of tourKeysToMark(tour.mode, seen)) markUsed(key);
			for (const key of tourKeysToClear(seen)) resetUsed(key);
			setTour(null);
			setClosed(tour.mode);
			// step: the Builder finish card's button leads straight to the connect card's key field, or the prompt box
			if (completed && tour.mode === 'builder') window.setTimeout(focusStart, 0);
		},
		[tour, seen, markUsed, resetUsed]
	);

	// The console command reads the latest render, so it is installed once per mount
	const latest = useRef<{ state: TourCommandState; setMode: (mode: RocketMode) => void; resetUsed: (key: string) => void }>();
	latest.current = { state: { ready: ready && modeReady, mode, open: tour?.mode ?? null, asked, due, seen }, setMode, resetUsed };
	useEffect(
		() =>
			installTourCommand(
				window,
				tourCommandHandlers(() => latest.current!.state, {
					setMode: (next) => latest.current!.setMode(next),
					ask: setAsked,
					resetUsed: (key) => latest.current!.resetUsed(key),
					release: () => setClosed(null),
				})
			),
		[]
	);

	if (!tour) return null;
	return <GuidedTour stops={tour.stops} welcome={tour.welcome} finish={tour.finish} skippable={tour.skippable} onStop={onStop} onClose={onClose} />;
}

/** The tour on a host that has it; nothing on one that does not. */
export const BuilderTour: React.FC = HAS_TOUR ? BuilderTourOn : () => null;
