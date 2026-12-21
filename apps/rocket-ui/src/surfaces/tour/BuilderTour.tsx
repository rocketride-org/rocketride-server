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
// holds the rules, tourStops.tsx the content); the account menu's "Tour"
// shows it again. A first Builder tour waits for a settled start screen, and
// no tour opens over a shell overlay or another modal dialog. The stops are
// taken from the screen when the tour opens; the finish card is read again as
// it goes, since a model can be connected while it runs.

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { GuidedTour, useAppTour, useFirstUse } from 'shell';
import { useRocketMode, type RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, REPLAY_KEY, isLegacy, keysOnClose, tourDue, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_PROMPT, BUILDER_SETTLING, OPEN_OVERLAY, builderFinish, isOnScreen, tourFor, type ModeTour } from './tourStops';
import { openConnect } from '../start/ConnectModelCard';

/** How often a tour that is due looks again at the page. */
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
 * Rocket Builder's tour for the mode on screen; renders nothing once seen.
 *
 * @returns The tour, or null.
 */
function BuilderTourOn(): React.ReactElement | null {
	// Registers the app's tour, which puts "Tour" in the account menu. Held
	// always: whether it opens is decided below, per mode.
	useAppTour(APP_ID, true);
	const { ready, isFirstUse, markUsed, resetUsed } = useFirstUse();
	const { mode, ready: modeReady } = useRocketMode();

	const seen = useMemo<TourSeen>(() => ({ app: !isFirstUse(APP_ID), builder: !isFirstUse(BUILDER_KEY), coder: !isFirstUse(CODER_KEY), replay: !isFirstUse(REPLAY_KEY) }), [isFirstUse]);
	const due = ready && modeReady && tourDue(mode, seen);
	const waits = tourWaitsForStart(mode, seen);

	// step: an account from before the split keeps its "Coder seen" as its own key, so a replay that clears APP_ID cannot lose it
	const legacy = ready && isLegacy(seen);
	useEffect(() => {
		if (legacy) markUsed(CODER_KEY);
	}, [legacy, markUsed]);

	const [tour, setTour] = useState<OpenTour | null>(null);
	// The mode of the tour last closed, until the record says it is no longer
	// due, so a write still landing cannot open it a second time. Cleared then,
	// or it would hold back the menu's next "Tour".
	const [closed, setClosed] = useState<RocketMode | null>(null);
	useEffect(() => {
		if (!due && closed) setClosed(null);
	}, [due, closed]);

	useEffect(() => {
		if (tour || !due || closed === mode) return undefined;
		const check = (): boolean => {
			// step: never over Settings or another dialog, whose own Escape would close with the tour's
			if (isOnScreen(OPEN_OVERLAY)) return false;
			// step: a first Builder tour waits for a start screen on view that has settled, so the connect card is counted right
			if (waits && (!isOnScreen(BUILDER_PROMPT) || isOnScreen(BUILDER_SETTLING))) return false;
			setTour({ mode, ...tourFor(mode, isOnScreen) });
			return true;
		};
		if (check()) return undefined;
		const id = window.setInterval(() => {
			if (check()) window.clearInterval(id);
		}, WAIT_MS);
		return () => window.clearInterval(id);
	}, [due, closed, tour, waits, mode]);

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
			for (const [key, set] of Object.entries(keysOnClose(tour.mode, seen))) (set ? markUsed : resetUsed)(key);
			setTour(null);
			setClosed(tour.mode);
			// step: the Builder finish card's button leads straight to the connect card's key field, or the prompt box
			if (completed && tour.mode === 'builder') window.setTimeout(focusStart, 0);
		},
		[tour, seen, markUsed, resetUsed]
	);

	if (!tour) return null;
	return <GuidedTour stops={tour.stops} welcome={tour.welcome} finish={tour.finish} skippable={tour.skippable} onStop={onStop} onClose={onClose} />;
}

/** The tour on a host that has it; nothing on one that does not. */
export const BuilderTour: React.FC = HAS_TOUR ? BuilderTourOn : () => null;
