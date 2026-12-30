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
// shows it again. Coder's is the shell's tour card. Builder's is the mascot
// guide: it does not dim or block the page, so a first Builder tour opens
// only on a settled start screen that nobody is using (an empty box, the
// model tray closed), and stays due until there is one. It never opens over
// a chat; a replay from the menu during a chat shows the stops that are on
// view there. Text in the box ends it. No tour opens over a shell overlay or
// another modal dialog.

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { GuidedTour, useAppTour, useFirstUse, useReport } from 'shell';
import { MascotGuide, type GuideStop } from 'shared/components/guide';
import { useRocketMode, type RocketMode } from '../mode/rocketMode';
import { APP_ID, BUILDER_KEY, CODER_KEY, CODER_TOUR_ENABLED, KEYS_ON_RESET, isReplay, isReplayOf, keysOnClose, modeHasTour, recordReader, tourDue, tourWaitsForStart, type TourSeen } from './tourPlan';
import { BUILDER_CONNECT, BUILDER_PROMPT, BUILDER_TRAY_OPEN, COMPACT_MENU_OPEN, OPEN_OVERLAY, builderDock, builderStops, coderTour, firstOnScreen, isOnScreen, startIsIdle, useStartView, type ModeTour } from './tourStops';
import { HINT_KEYS, ModeHint, holdHints } from './FirstHint';
import { openConnect } from '../start/ConnectModelCard';

/** How often a tour that is due looks again at the page: for an overlay to close, for the start screen to be idle. */
const WAIT_MS = 400;
/** How often an open Builder tour looks at the model tray. */
const TRAY_MS = 300;

/** The tour on screen, fixed when it opened. */
type OpenTour = { mode: 'coder'; tour: ModeTour } | { mode: 'builder' };
/** The Builder guide last opened: it stays mounted after it closes, so its mascot can go to rest. */
interface BuilderGuide {
	stops: GuideStop[];
	replay: boolean;
}

// A shell host from before the guided tour has none of these members: the
// tour is then simply absent. Decided once per page, so the hooks below are
// always or never called.
const HAS_TOUR = typeof GuidedTour === 'function' && typeof useAppTour === 'function' && typeof useFirstUse === 'function';
/** The app's reporter; nothing on a host from before it. */
const useTourReport: typeof useReport = typeof useReport === 'function' ? useReport : () => () => undefined;

/** Puts the narrow layout's drawer away, as the person's own Escape does: the shell closes it on that key and offers an app no other way. */
function closeDrawer(): void {
	document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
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
	const { mode, ready: modeReady } = useRocketMode();
	// Registers the app's tour, which puts "Tour" in the account menu. Held
	// always: whether it opens is decided below, per mode. A mode with no tour
	// (Coder, while CODER_TOUR_ENABLED is off) registers none, so its menu has no "Tour".
	useAppTour(modeReady && !modeHasTour(mode) ? '' : APP_ID, true);
	const { ready, isFirstUse, markUsed, resetUsed } = useFirstUse();
	const startView = useStartView();
	const report = useTourReport();

	const seen = useMemo<TourSeen>(() => ({ app: !isFirstUse(APP_ID), builder: !isFirstUse(BUILDER_KEY), coder: !isFirstUse(CODER_KEY) }), [isFirstUse]);
	const due = ready && modeReady && tourDue(mode, seen);
	const waits = tourWaitsForStart(mode, seen);
	const replay = isReplay(seen);

	// step: the record's first read, once per page: a record from before the split gets CODER_KEY (so a menu replay
	// clearing APP_ID keeps Coder seen), and a replay mark left by a visit that ended is put back, not played.
	// Never from a later state: a close half written looks like a record from before the split
	const [firstRead, setFirstRead] = useState<'unread' | 'putting-back' | 'read'>('unread');
	const [readRecord] = useState(recordReader);
	useEffect(() => {
		if (!ready || firstRead !== 'unread') return;
		const keys = readRecord(seen);
		for (const key of keys) markUsed(key);
		const next = keys.includes(APP_ID) ? 'putting-back' : 'read';
		setFirstRead((was) => (was === 'unread' ? next : was));
	}, [ready, firstRead, readRecord, seen, markUsed]);
	// the mark is back once the record says so (a write lands a moment after it is made)
	useEffect(() => {
		if (firstRead === 'putting-back' && !replay) setFirstRead('read');
	}, [firstRead, replay]);

	const [tour, setTour] = useState<OpenTour | null>(null);
	const [guide, setGuide] = useState<BuilderGuide | null>(null);
	// The mode of the tour last closed, so an echo of its own writes cannot
	// open it a second time. Cleared by the menu's next "Tour" (a mode switch
	// passes it, as it holds only the closed mode).
	const [closed, setClosed] = useState<RocketMode | null>(null);
	// the stop last shown, for the report of how the tour ended
	const lastStop = useRef<string | null>(null);
	// step: the guide steps aside while the model tray is open (its card would sit on the tray), whoever opened it,
	// and comes back when it closes: at the stop after connecting if a model is connected now, else where it was
	const [aside, setAside] = useState(false);
	const connect = useCallback((): false => {
		const chip = firstOnScreen(BUILDER_CONNECT) as HTMLElement | null;
		if (chip) {
			openConnect(chip);
			setAside(true);
		}
		return false;
	}, []);
	const builderTour = tour?.mode === 'builder';
	useEffect(() => {
		if (!builderTour) {
			setAside(false);
			return undefined;
		}
		const id = window.setInterval(() => setAside(isOnScreen(BUILDER_TRAY_OPEN)), TRAY_MS);
		return () => window.clearInterval(id);
	}, [builderTour]);

	// Typed in the browser console, rrTour() plays this app's first tours again with no reload: it forgets
	// that this person has seen the Builder and Coder tours and their hints, and nothing else, so it ships
	// in every build. The Desktop's twin is rrFirstUse().
	useEffect(() => {
		if (!ready) return;
		const host = window as unknown as { rrTour?: () => string };
		const hook = (): string => {
			for (const key of [...HINT_KEYS, ...KEYS_ON_RESET]) resetUsed(key);
			setClosed(null);
			return `Tour reset. Builder: it opens on an empty start screen, so with a chat on view, or text in the box, open a new chat. ${CODER_TOUR_ENABLED ? 'Coder: it plays the first time you switch to Coder. ' : ''}Wait a second before you reload, or the reset is lost.`;
		};
		host.rrTour = hook;
		return () => {
			if (host.rrTour === hook) delete host.rrTour;
		};
	}, [ready, resetUsed]);
	useEffect(() => {
		if (closed && replay) setClosed(null);
	}, [closed, replay]);

	const again = isReplayOf(mode, seen);
	useEffect(() => {
		if (tour || !due || firstRead !== 'read' || closed === mode) return undefined;
		// step: a first Builder tour waits for a start screen on view that has settled, however long that takes: it never opens over a chat
		if (waits && startView !== 'settled') return undefined;
		let askedDrawer = false;
		// the page is looked at again until the tour can open
		const check = (): boolean => {
			// step: never over Settings or another dialog, whose own Escape would close with the tour's
			if (isOnScreen(OPEN_OVERLAY)) return false;
			if (mode === 'coder') {
				report('tour:start', { mode, first: !again });
				setTour({ mode, tour: coderTour() });
				return true;
			}
			// step: a first tour opens on a start screen nobody is using: no text in the box, the model tray closed
			if (waits && !startIsIdle()) return false;
			// step: on a narrow window the menu's "Tour" is pressed inside the drawer, which covers the page: it is put away first
			if (isOnScreen(COMPACT_MENU_OPEN)) {
				if (!askedDrawer) closeDrawer();
				askedDrawer = true;
				return false;
			}
			const stops = builderStops(connect);
			if (!stops.some((stop) => stop.when?.() !== false)) return false;
			lastStop.current = null;
			report('tour:start', { mode, first: !again });
			setGuide({ stops, replay: again });
			setTour({ mode });
			return true;
		};
		if (check()) return undefined;
		const id = window.setInterval(() => {
			if (check()) window.clearInterval(id);
		}, WAIT_MS);
		return () => window.clearInterval(id);
	}, [due, closed, tour, waits, startView, firstRead, mode, again, connect, report]);

	/** A tour ends: seen from now on, however it ended. */
	const end = useCallback(
		(completed: boolean, why?: string) => {
			if (!tour) return;
			for (const key of keysOnClose(tour.mode)) markUsed(key);
			report('tour:end', { mode: tour.mode, completed, last_stop: lastStop.current, ...(why ? { why } : {}) });
			setTour(null);
			setClosed(tour.mode);
		},
		[tour, markUsed, report]
	);

	// step: no hint opens while a tour is on view
	const open = tour !== null;
	useEffect(() => {
		holdHints('tour', open);
		return () => holdHints('tour', false);
	}, [open]);

	// step: the person gets on with it: text in the box (typed, or an idea picked) ends Builder's tour, which
	// counts as seen. A switch to Coder puts it away unrecorded: it is due again back in Builder
	useEffect(() => {
		if (!builderTour) return undefined;
		const onInput = (e: Event): void => {
			const box = e.target;
			if (box instanceof HTMLTextAreaElement && box.value !== '' && box.closest(BUILDER_PROMPT)) end(false, 'typed');
		};
		document.addEventListener('input', onInput, true);
		return () => document.removeEventListener('input', onInput, true);
	}, [builderTour, end]);
	useEffect(() => {
		if (!builderTour || mode === 'builder') return;
		report('tour:end', { mode: 'builder', completed: false, last_stop: lastStop.current, why: 'mode' });
		setTour(null);
	}, [builderTour, mode, report]);

	const onGuideStop = useCallback(
		(id: string, index: number, total: number) => {
			lastStop.current = id;
			report('tour:stop', { mode: 'builder', stop: id, index, of: total });
		},
		[report]
	);
	const onGuideClose = useCallback((reason: 'finished' | 'skipped') => end(reason === 'finished'), [end]);
	const onCoderStop = useCallback(
		(id: string | null) => {
			if (!id) return;
			lastStop.current = id;
			report('tour:stop', { mode: 'coder', stop: id });
		},
		[report]
	);

	if (tour?.mode === 'coder') return <GuidedTour stops={tour.tour.stops} welcome={tour.tour.welcome} finish={tour.tour.finish} onStop={onCoderStop} onClose={end} />;
	// kept mounted after it closes (while Builder is on screen), so the mascot can go to rest
	if (!guide || mode !== 'builder') return null;
	return <MascotGuide stops={guide.stops} open={builderTour && !aside} startAt={lastStop.current} onClose={onGuideClose} onStop={onGuideStop} dock={builderDock} replay={guide.replay} colour label="Tour of RocketRide" />;
}

/** The tour and the mode switch's one-time hint. */
const BuilderTourAndHints: React.FC = () => (
	<>
		<BuilderTourOn />
		<ModeHint />
	</>
);

/** The tour on a host that has it; nothing on one that does not. */
export const BuilderTour: React.FC = HAS_TOUR ? BuilderTourAndHints : () => null;
