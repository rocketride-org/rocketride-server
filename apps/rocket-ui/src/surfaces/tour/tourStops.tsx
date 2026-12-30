// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// What each mode's tour shows. Stops point at elements marked `data-rr-tour`.
// Coder's tour is the shell's tour card over a fixed list, and passes over a
// stop whose element is not on the screen. Builder's is the mascot guide
// (shared/components/guide): three stops at most, each shown only while the
// thing it is about is on view, so a replay during a chat shows what is there.

import React, { useEffect, useState, useSyncExternalStore } from 'react';
import { BookOpen, Check, CircleUser, FolderTree, Home, PanelsTopLeft, SquareStack, Wifi } from 'lucide-react';
import { RocketRideMark } from 'shell';
import type { IGuidedTourCard, IGuidedTourStop } from 'shell';
import type { GuideStop } from 'shared/components/guide';

const ICON = 22;

// =============================================================================
// SELECTORS
// =============================================================================

/** The start screen's prompt box. */
export const BUILDER_PROMPT = '[data-rr-tour="builder-prompt"]';
/**
 * The start screen's connect chip, while no model is ready. The same chip names the model once one is
 * (ConnectChip marks it so), and then the connect stop does not apply.
 */
export const BUILDER_CONNECT = '[data-rr-tour="builder-connect"]:not([data-rr-model-ready])';
/** The start screen's model chip with its tray (or, once a model is ready, its menu) open, or with a key being saved. */
export const BUILDER_TRAY_OPEN = '[data-rr-tour="builder-connect"][aria-expanded="true"], [data-rr-tour="builder-connect"][aria-disabled="true"]';
/** The start screen's question and its box together: what the "say what you want" stop points at. */
const BUILDER_ASK = '[data-rr-tour="builder-ask"]';
/** The start screen's own mascot: where the guide's goes to rest. */
const BUILDER_MASCOT ='[data-rr-tour="builder-hero"] svg';
/** Builder's menu in the sidebar: Chats, Apps and the rest, as rows or, collapsed, as icons. */
export const BUILDER_NAV = '#rr-shell-sidebar [data-rr-tour="builder-menu"]';
/** The sessions list in the open sidebar panel. */
export const BUILDER_SESSIONS = '#rr-shell-sidebar [data-rr-tour="sessions"]';
/** The account row at the foot of the sidebar. */
const BUILDER_ACCOUNT ='#rr-shell-sidebar [data-rr-tour="account"]';
/** The narrow layout's menu button: below 1024 px the sidebar is a drawer behind it. */
export const COMPACT_MENU = '[aria-label="Open navigation"]';
/** The same button while its drawer is open. */
export const COMPACT_MENU_OPEN = `${COMPACT_MENU}[aria-expanded="true"]`;
/**
 * Where chats and apps are kept, the first on screen counts: Builder's menu, the sessions list, the
 * sidebar's expand button, and on a narrow window the menu button the drawer is behind.
 */
export const BUILDER_KEPT = [BUILDER_NAV, BUILDER_SESSIONS, '#rr-shell-sidebar [aria-label="Expand sidebar"]', COMPACT_MENU] as const;
/**
 * A shell overlay (Settings, Account) or a modal dialog that is not the tour's
 * own: a tour waits until none is on view. The compact sidebar is a dialog
 * whenever the layout is narrow, so it does not count.
 */
export const OPEN_OVERLAY = '[data-rr-overlay-root], [role="dialog"][aria-modal="true"]:not(#rr-shell-sidebar):not(.rr-tour-card):not(.rr-tour-tip)';

// =============================================================================
// CODER MODE
// =============================================================================

export const CODER_STOPS: readonly IGuidedTourStop[] = [
	{
		id: 'home',
		selector: '#rr-shell-sidebar [aria-label="Go to home"]',
		title: 'Back to your desktop',
		text: 'Clicking RocketRide here takes you back to your desktop, where all your apps and agents are.',
		icon: <Home size={ICON} />,
	},
	{
		id: 'toolbar',
		selector: '#rr-shell-sidebar [role="tablist"]',
		title: 'Your modules',
		text: 'Each icon opens a different module in the sidebar. Point at one to see its name.',
		icon: <SquareStack size={ICON} />,
	},
	{
		id: 'sidebar',
		selector: '#rr-shell-sidebar',
		title: 'Explorer',
		text: 'Your workspace: pipelines holds your agents, apps holds your apps and nodes holds your own nodes. Click a file to open it.',
		icon: <FolderTree size={ICON} />,
	},
	{
		id: 'editors',
		selector: '[data-rr-tour="editors"]',
		title: 'Editors',
		text: 'Whatever you open shows here, each in its own tab.',
		icon: <PanelsTopLeft size={ICON} />,
	},
	{
		id: 'docs',
		selector: '#rr-shell-sidebar [data-rr-tour="docs"]',
		title: 'Documentation',
		text: 'Guides and reference for building with RocketRide.',
		icon: <BookOpen size={ICON} />,
	},
	{
		id: 'account',
		selector: '#rr-shell-sidebar [data-rr-tour="account"]',
		title: 'Your account',
		text: 'Your account menu: settings and sign out.',
		icon: <CircleUser size={ICON} />,
	},
	{
		id: 'status-bar',
		selector: '[data-rr-tour="status-bar"]',
		title: 'Status bar',
		text: 'Shows whether you are connected to the server, and what the builder is doing.',
		icon: <Wifi size={ICON} />,
	},
];

export const CODER_WELCOME: IGuidedTourCard = {
	title: 'This is Coder',
	text: 'Coder is the full workspace: your files, the pipeline canvas, the code editor and developer tools. A one-minute look at where everything is.',
	icon: <RocketRideMark size={46} />,
	chips: ['Your modules', 'Your files', 'Your editors'],
	action: 'Show me around',
	dismiss: 'Skip the tour',
};

export const CODER_FINISH: IGuidedTourCard = {
	title: 'You’re all set',
	text: 'Open a pipeline from the Explorer, or create a new one, to get started.',
	icon: <Check size={40} color="var(--rr-brand)" />,
	action: 'Get started',
};

/** Coder's tour: its stops and its two cards. */
export interface ModeTour {
	stops: readonly IGuidedTourStop[];
	welcome: IGuidedTourCard;
	finish: IGuidedTourCard;
}

/** Coder's tour. It leaves out a stop whose elements are all hidden, but keeps one with no element yet (the tour waits for it). */
export function coderTour(): ModeTour {
	return { stops: CODER_STOPS.filter((stop) => !isPutAway(stop.selector)), welcome: CODER_WELCOME, finish: CODER_FINISH };
}

// =============================================================================
// BUILDER MODE
// =============================================================================

/** The words of the last stop: where things are kept, or on a narrow window, which button they are behind. */
const KEPT_TEXT ='Come back to a chat, or open an app you built. Settings are under your name.';
const KEPT_TEXT_MENU ='Open this menu to come back to a chat or to open an app you built. Settings are in it too.';

/** What is on screen now of where chats and apps are kept; null when none of it is. */
export function keptTarget(shown: (selector: string) => Element | null = firstOnScreen): Element | null {
	for (const selector of BUILDER_KEPT) {
		const el = shown(selector);
		if (el) return el;
	}
	return null;
}

/** The last stop's words for the screen as it is now: a window made narrow mid-tour changes them with the target. */
const KeptText: React.FC = () => {
	const [, redraw] = useState(0);
	useEffect(() => {
		const onResize = (): void => redraw((n) => n + 1);
		window.addEventListener('resize', onResize);
		return () => window.removeEventListener('resize', onResize);
	}, []);
	return <>{keptTarget()?.matches(COMPACT_MENU) ? KEPT_TEXT_MENU : KEPT_TEXT}</>;
};

/**
 * The connect stop's card stays right under the chip, its pointer on it. Left to itself the guide stands a card
 * up to 280 px further out to cover less, and under the chip are the apps and ideas, so with apps on the screen
 * the card ended far from the button it is about. `near` is the guide's word for "do not stand off"; it is
 * spread in, so a guide from before it knew the word still takes the stop (and places it as before).
 */
const BESIDE = { near: true } as const;

/**
 * Builder's tour, for the mascot guide. No welcome and no finish: each stop is read where it stands, and only
 * while what it is about is on view, so with a chat on view (a replay from the menu) only the last one shows.
 *
 * @param connect - Opens the connect tray from the first stop's button. It returns false: the guide does not
 *   move on by itself, it steps aside while the tray is open and comes back to the stop that then applies.
 */
export function builderStops(connect: () => false): GuideStop[] {
	return [
		{
			id: 'builder-connect',
			target: () => firstOnScreen(BUILDER_CONNECT),
			title: 'Connect a model',
			body: 'The agent needs a model to build with. Add a key, or use a connection you already have.',
			action: { label: 'Connect a model', run: connect },
			when: () => isOnScreen(BUILDER_CONNECT),
			side: 'bottom',
			...BESIDE,
		},
		{
			// the box and the ideas under it are one thing: the card sits above the question, clear of both
			id: 'builder-prompt',
			target: () => firstOnScreen(BUILDER_ASK) ?? firstOnScreen(BUILDER_PROMPT),
			title: 'Say what you want to build',
			// short on purpose: a taller card no longer fits above the question in an 800 px window
			body: 'Describe your app and press Enter. Or pick an idea below.',
			when: () => isOnScreen(BUILDER_PROMPT),
			side: 'top',
		},
		{
			id: 'builder-kept',
			target: () => keptTarget(),
			title: 'Your chats and apps are kept here',
			body: <KeptText />,
			when: () => keptTarget() !== null,
		},
	];
}

/** Where the guide's mascot goes when the tour ends: the start screen's own mascot, or with a chat on view, the account row the Tour lives under. */
export function builderDock(): Element | null {
	return firstOnScreen(BUILDER_MASCOT) ?? firstOnScreen(BUILDER_ACCOUNT) ?? firstOnScreen(COMPACT_MENU);
}

/**
 * The start screen is on view and nobody is using it: the box is empty, and neither the model tray nor the
 * model menu is open. What a first Builder tour waits for, so it never opens over what the person is typing.
 */
export function startIsIdle(): boolean {
	const box = firstOnScreen(`${BUILDER_PROMPT} textarea`) as HTMLTextAreaElement | null;
	return !!box && box.value === '' && !isOnScreen(BUILDER_TRAY_OPEN);
}

// =============================================================================
// A SETTLED START SCREEN
// =============================================================================

/** The start screens on view (several session tabs can each draw one), and whether each has settled. */
const startsOnView = new Map<object, 'loading' | 'settled'>();
const startListeners = new Set<() => void>();

/**
 * A start screen (`token`) reports itself: on view and still loading, on view and settled (connected,
 * its models and apps read), or null when it is off view or gone.
 */
export function setStartState(token: object, state: 'loading' | 'settled' | null): void {
	if ((startsOnView.get(token) ?? null) === state) return;
	if (state) startsOnView.set(token, state);
	else startsOnView.delete(token);
	startListeners.forEach((listener) => listener());
}

const subscribeStarts = (listener: () => void): (() => void) => {
	startListeners.add(listener);
	return () => void startListeners.delete(listener);
};
const startView = (): 'none' | 'loading' | 'settled' => {
	const states = [...startsOnView.values()];
	return states.includes('settled') ? 'settled' : states.length ? 'loading' : 'none';
};

/** Whether a start screen is on view and has settled: what a first Builder tour waits for. */
export function useStartView(): 'none' | 'loading' | 'settled' {
	return useSyncExternalStore(subscribeStarts, startView, startView);
}

/** Hidden though it may keep its box, as everything in the closed compact sidebar is. */
function isHidden(el: Element): boolean {
	return getComputedStyle(el).visibility === 'hidden';
}

/** Takes space (a tab kept mounted behind another takes none), is not hidden and not wholly off to the left (the drawer sliding shut). */
function isShown(el: Element): boolean {
	const r = el.getBoundingClientRect();
	return r.width > 0 && r.height > 0 && r.right > 0 && !isHidden(el);
}

/** The first match that is on screen; null when none is. */
export function firstOnScreen(selector: string): Element | null {
	if (typeof document === 'undefined') return null;
	return (Array.prototype.find.call(document.querySelectorAll(selector), isShown) as Element | undefined) ?? null;
}

/** Some match is on screen. */
export function isOnScreen(selector: string): boolean {
	return firstOnScreen(selector) !== null;
}

/** Something matches and all of it is hidden; false while nothing matches yet. */
export function isPutAway(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	const matches = document.querySelectorAll(selector);
	return matches.length > 0 && Array.prototype.every.call(matches, isHidden);
}
