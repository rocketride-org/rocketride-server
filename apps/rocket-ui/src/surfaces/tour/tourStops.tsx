// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// What each mode's tour shows. Stops point at elements marked `data-rr-tour`.
// The Coder list is fixed, and the tour passes over a stop whose element is
// not on the screen. The Builder list is cut to what is on the screen when the
// tour opens, so its step count is true. Both leave out the stops inside the
// closed compact sidebar drawer, which keeps its size but is hidden.

import { useSyncExternalStore } from 'react';
import { AppWindow, ArrowLeftRight, BookOpen, Check, CircleUser, FolderTree, Home, Lightbulb, MessagesSquare, PanelsTopLeft, PenLine, Plug, Settings, SquareStack, Wifi } from 'lucide-react';
import { RocketRideMark } from 'shell';
import type { IGuidedTourCard, IGuidedTourStop } from 'shell';
import type { RocketMode } from '../mode/rocketMode';

const ICON = 22;

// =============================================================================
// SELECTORS
// =============================================================================

/** The start screen's prompt box. */
export const BUILDER_PROMPT = '[data-rr-tour="builder-prompt"]';
/**
 * The start screen's connect chip, while no model is ready. The same chip names the model once one is
 * (ConnectChip marks it so), and then the connect stop and the connect finish do not apply.
 */
export const BUILDER_CONNECT = '[data-rr-tour="builder-connect"]:not([data-rr-model-ready])';
/** The start screen's starting points. */
export const BUILDER_IDEAS = '[data-rr-tour="builder-ideas"]';
/** The start screen's "Your apps" list (only once the user has an app). */
export const BUILDER_APPS = '[data-rr-tour="builder-apps"]';
/** The sessions list in the open sidebar panel. */
export const BUILDER_SESSIONS = '#rr-shell-sidebar [data-rr-tour="sessions"]';
/**
 * What opens the sessions list while the panel is closed; the first on screen counts: the rail's Agent
 * tab, the Sessions entry of Builder's menu, the menu itself (the sidebar is open on another list), or
 * the sidebar's expand button.
 */
export const BUILDER_SESSIONS_CLOSED = ['#rr-shell-sidebar [role="tab"][aria-label="Agent"]', '#rr-shell-sidebar [data-rr-tour="builder-menu"] [aria-label="Sessions"]', '#rr-shell-sidebar [data-rr-tour="builder-menu"]', '#rr-shell-sidebar [aria-label="Expand sidebar"]'] as const;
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

// =============================================================================
// BUILDER MODE
// =============================================================================

const PROMPT_STOP: IGuidedTourStop = {
	id: 'builder-prompt',
	selector: BUILDER_PROMPT,
	title: 'Describe your app',
	text: 'Type what you want here and press Enter to start.',
	icon: <PenLine size={ICON} />,
};

const CONNECT_STOP: IGuidedTourStop = {
	id: 'builder-connect',
	selector: BUILDER_CONNECT,
	title: 'Connect a model',
	text: 'The agent needs a model. Press here to add a key or use a connection you have.',
	icon: <Plug size={ICON} />,
};

const IDEAS_STOP: IGuidedTourStop = {
	id: 'builder-ideas',
	selector: BUILDER_IDEAS,
	title: 'Starting points',
	text: 'Pick one to start a sentence in the box, then finish it in your own words.',
	icon: <Lightbulb size={ICON} />,
};

/** The starting points stop once "Your apps" is on screen: one spotlight over both. */
const IDEAS_AND_APPS_STOP: IGuidedTourStop = {
	id: 'builder-ideas',
	selector: `${BUILDER_IDEAS}, ${BUILDER_APPS}`,
	title: 'Starting points and your apps',
	text: 'Start a sentence here, or open an app you have already made.',
	icon: <AppWindow size={ICON} />,
};

const SESSIONS_STOP: IGuidedTourStop = {
	id: 'sessions',
	selector: BUILDER_SESSIONS,
	title: 'Your sessions',
	text: 'Each chat is a session. Start a new one here, or go back to an earlier one.',
	icon: <MessagesSquare size={ICON} />,
};

/** The sessions stop while the panel is closed (the app opens with it closed): it lights what opens the panel. */
const SESSIONS_CLOSED_STOP: IGuidedTourStop = {
	id: 'sessions',
	selector: BUILDER_SESSIONS_CLOSED[0],
	title: 'Your sessions',
	text: 'Each chat is a session. Open the list here to start a new one, or to go back to an earlier one.',
	icon: <MessagesSquare size={ICON} />,
};

const MODE_STOP: IGuidedTourStop = {
	id: 'mode-switch',
	selector: '[data-rr-tour="mode-switch"]',
	title: 'Builder and Coder modes',
	text: 'Switch to Coder for access to workspace files, pipeline canvas, dev tools, and code editor.',
	icon: <ArrowLeftRight size={ICON} />,
};

const SETTINGS_STOP: IGuidedTourStop = {
	id: 'account',
	selector: '#rr-shell-sidebar [data-rr-tour="account"]',
	title: 'Settings',
	text: 'Keys and connections live in Settings, in this menu.',
	icon: <Settings size={ICON} />,
};

export const BUILDER_WELCOME: IGuidedTourCard = {
	title: 'Welcome to RocketRide',
	text: 'A quick look around before you build your first app.',
	icon: <RocketRideMark size={46} />,
	action: 'Show me around',
	dismiss: 'Skip the tour',
};

export const BUILDER_FINISH: IGuidedTourCard = {
	title: 'Ready when you are',
	text: 'Describe your first app in the box and press Enter.',
	icon: <Check size={40} color="var(--rr-brand)" />,
	action: 'Start building',
};

/** The finish card while no model is connected: its button leads to the connect card's key field. */
export const BUILDER_FINISH_CONNECT: IGuidedTourCard = {
	title: 'Ready when you are',
	text: 'Connect a model first. Then describe your first app in the box and press Enter.',
	icon: <Check size={40} color="var(--rr-brand)" />,
	action: 'Connect a model',
};

/** The Builder tour's stops for the screen as it is: those on view, with the ideas and sessions variants it shows. */
export function builderStops(onScreen: (selector: string) => boolean): IGuidedTourStop[] {
	const ideas = onScreen(BUILDER_APPS) ? IDEAS_AND_APPS_STOP : IDEAS_STOP;
	const sessions = onScreen(BUILDER_SESSIONS) ? SESSIONS_STOP : { ...SESSIONS_CLOSED_STOP, selector: BUILDER_SESSIONS_CLOSED.find(onScreen) ?? SESSIONS_CLOSED_STOP.selector };
	return [PROMPT_STOP, CONNECT_STOP, ideas, sessions, MODE_STOP, SETTINGS_STOP].filter((stop) => (stop === ideas ? onScreen(BUILDER_IDEAS) : onScreen(stop.selector)));
}

/** One mode's tour: its stops and its two cards. */
export interface ModeTour {
	stops: readonly IGuidedTourStop[];
	welcome: IGuidedTourCard;
	finish: IGuidedTourCard;
}

/** The Builder finish card: it leads to the connect chip while that is on view, else to the prompt box. */
function builderFinish(onScreen: (selector: string) => boolean): IGuidedTourCard {
	return onScreen(BUILDER_CONNECT) ? BUILDER_FINISH_CONNECT : BUILDER_FINISH;
}

/**
 * The tour for a mode. Coder leaves out a stop whose elements are all hidden,
 * but keeps one with no element yet (the tour waits for it). Either can be skipped.
 */
export function tourFor(mode: RocketMode, onScreen: (selector: string) => boolean): ModeTour {
	if (mode === 'coder') return { stops: CODER_STOPS.filter((stop) => !isPutAway(stop.selector)), welcome: CODER_WELCOME, finish: CODER_FINISH };
	return { stops: builderStops(onScreen), welcome: BUILDER_WELCOME, finish: builderFinish(onScreen) };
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

/** Some match takes space (a tab kept mounted behind another takes none), is not hidden and not wholly off to the left (the drawer sliding shut). */
export function isOnScreen(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	return Array.prototype.some.call(document.querySelectorAll(selector), (el: Element) => {
		const r = el.getBoundingClientRect();
		return r.width > 0 && r.height > 0 && r.right > 0 && !isHidden(el);
	});
}

/** Something matches and all of it is hidden; false while nothing matches yet. */
export function isPutAway(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	const matches = document.querySelectorAll(selector);
	return matches.length > 0 && Array.prototype.every.call(matches, isHidden);
}
