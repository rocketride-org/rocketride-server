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
// BUILDER TOUR — the first-run guided tour of the RocketRide app, one per mode
// =============================================================================
//
// Each mode has its own tour, shown on that mode's first visit (tourPlan.ts
// holds the rules, tourStops.tsx the content); the account menu's "Tour"
// shows it again. A first Builder tour waits for a settled start screen, and
// no tour opens over a shell overlay or another modal dialog. The stops and
// cards are taken from the screen when the tour opens.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { GuidedTour, useAppTour, useFirstUse } from 'shell';
import { useRocketMode, type RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, isReplay, keysOnClose, keysOnRead, tourDue, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_PROMPT, OPEN_OVERLAY, isOnScreen, tourFor, useStartView, type ModeTour } from './tourStops';
import { openConnect } from '../start/ConnectModelCard';

/** How often a tour that is due looks again for a shell overlay to close. */
const WAIT_MS = 400;
/** How long a first Builder tour waits for a start screen to come on view before opening without one. */
const NO_START_MS = 1500;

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

/** Where the Builder finish card's button leads: the connect tray while no model is connected, else the prompt box. */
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
 * The RocketRide app's tour for the mode on screen; renders nothing once seen.
 *
 * @returns The tour, or null.
 */
function BuilderTourOn(): React.ReactElement | null {
	// Registers the app's tour, which puts "Tour" in the account menu. Held
	// always: whether it opens is decided below, per mode.
	useAppTour(APP_ID, true);
	const { ready, isFirstUse, markUsed } = useFirstUse();
	const { mode, ready: modeReady } = useRocketMode();
	const startView = useStartView();

	const seen = useMemo<TourSeen>(() => ({ app: !isFirstUse(APP_ID), builder: !isFirstUse(BUILDER_KEY), coder: !isFirstUse(CODER_KEY) }), [isFirstUse]);
	const due = ready && modeReady && tourDue(mode, seen);
	const waits = tourWaitsForStart(mode, seen);

	// step: a record from before the split gets CODER_KEY as soon as it is read, so a menu replay clearing APP_ID keeps Coder seen
	useEffect(() => {
		if (!ready) return;
		for (const key of keysOnRead(seen)) markUsed(key);
	}, [ready, seen, markUsed]);

	const [tour, setTour] = useState<OpenTour | null>(null);
	// The mode of the tour last closed, so an echo of its own writes cannot
	// open it a second time. Cleared by the menu's next "Tour" (a mode switch
	// passes it, as it holds only the closed mode).
	const [closed, setClosed] = useState<RocketMode | null>(null);
	const replay = isReplay(seen);
	useEffect(() => {
		if (closed && replay) setClosed(null);
	}, [closed, replay]);

	// step: with no start screen on view (restored tabs keep it behind a session), a first Builder tour
	// stops waiting after a moment, so it, and the menu's "Tour", still open
	const [noStart, setNoStart] = useState(false);
	useEffect(() => {
		setNoStart(false);
		if (!due || !waits || startView !== 'none') return undefined;
		const id = window.setTimeout(() => setNoStart(true), NO_START_MS);
		return () => window.clearTimeout(id);
	}, [due, waits, startView]);
	const waiting = waits && startView !== 'settled' && !(startView === 'none' && noStart);

	useEffect(() => {
		// step: a first Builder tour waits for a start screen on view that has settled, so the connect card is counted right
		if (tour || !due || closed === mode || waiting) return undefined;
		// step: never over Settings or another dialog, whose own Escape would close with the tour's; looked at
		// again only while one is open
		const check = (): boolean => {
			if (isOnScreen(OPEN_OVERLAY)) return false;
			setTour({ mode, ...tourFor(mode, isOnScreen) });
			return true;
		};
		if (check()) return undefined;
		const id = window.setInterval(() => {
			if (check()) window.clearInterval(id);
		}, WAIT_MS);
		return () => window.clearInterval(id);
	}, [due, closed, tour, waiting, mode]);

	const onClose = useCallback(
		(completed: boolean) => {
			if (!tour) return;
			for (const key of keysOnClose(tour.mode)) markUsed(key);
			setTour(null);
			setClosed(tour.mode);
			// step: the Builder finish card's button leads straight to the connect card's key field, or the prompt box
			if (completed && tour.mode === 'builder') window.setTimeout(focusStart, 0);
		},
		[tour, markUsed]
	);

	if (!tour) return null;
	return <GuidedTour stops={tour.stops} welcome={tour.welcome} finish={tour.finish} onClose={onClose} />;
}

/** The tour on a host that has it; nothing on one that does not. */
export const BuilderTour: React.FC = HAS_TOUR ? BuilderTourOn : () => null;
