// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import type React from 'react';

/** One stop of a guide: the thing it is about and what the mascot says there. */
export interface GuideStop {
	id: string;
	/** The element the stop is about: a CSS selector, or a function returning the element (or null when it is not on the page). */
	target: string | (() => Element | null);
	title: string;
	body: React.ReactNode;
	/** An optional action on the card itself, e.g. "Connect a model". Pressing it runs and then advances unless it returns false. */
	action?: { label: string; run: () => void | boolean | Promise<void | boolean> };
	/** Skip this stop when this returns false (e.g. a model is already connected). Read when the tour starts and before each move. */
	when?: () => boolean;
	/** Where the card prefers to sit relative to the target. Default 'auto'. */
	side?: 'auto' | 'top' | 'bottom' | 'left' | 'right';
	/** Keep the card right beside the target, even when it covers something there: for a small control on a busy screen. */
	near?: boolean;
}

/** Props for the no-overlay tour. */
export interface MascotGuideProps {
	stops: readonly GuideStop[];
	open: boolean;
	/** The id of the stop to open at, or the next one that applies after it. Default: the first. */
	startAt?: string | null;
	/** Called once when the person finishes the last stop, skips, or presses Escape. reason says which. */
	onClose: (reason: 'finished' | 'skipped') => void;
	/** Called when a stop comes on view (for reporting), with its id and index among the stops shown. */
	onStop?: (id: string, index: number, total: number) => void;
	/** Where the tour lives, e.g. the menu that can start it again (a selector or element getter). When the tour ends the mascot walks into it and fades; on a replay it comes out of it. Optional. */
	dock?: string | (() => Element | null);
	/** A replay: the mascot starts out of the dock and Skip reads "Close". Default false. */
	replay?: boolean;
	/** Turn on the mascot's colour (blush). Default false. */
	colour?: boolean;
	/** aria-label for the guide region. */
	label: string;
}

/** What the mascot is feeling. */
export type GuideMood = 'idle' | 'watching' | 'glad' | 'carrying';

/** Props for the mascot alone. */
export interface GuideMascotProps {
	mood?: GuideMood;
	size?: number;
	colour?: boolean;
	/** A viewport point the eyes turn toward. */
	lookAt?: { x: number; y: number } | null;
}
