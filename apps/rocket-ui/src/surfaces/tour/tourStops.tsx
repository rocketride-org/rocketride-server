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
// TOUR STOPS — what each mode's tour shows
// =============================================================================
//
// Coder mode: the way back to the desktop, then what the toolbar, the
// sidebar, the editor area, the Documentation link, the account menu and the
// status bar are. Builder mode: the start screen (prompt box, model
// connection, starting points, your apps), the sessions list (or, with the
// panel closed as the app opens, the rail tab that opens it), the mode switch
// and the account menu where Settings lives.
//
// Stops point at elements marked `data-rr-tour`. The Coder list is fixed and
// the tour passes over a stop whose element is not on the screen. The Builder
// list is cut to what is on the screen when the tour opens, so its step count
// is true for the screen it covers. On a narrow window the sidebar is a drawer
// that, closed, keeps its size off to the side but is hidden: both lists leave
// out the stops inside it then.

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
/** The start screen's connect chip (in the prompt box, while no model is ready). */
export const BUILDER_CONNECT = '[data-rr-tour="builder-connect"]';
/** A start screen's prompt box while the screen still settles (disconnected, or its models not read yet). */
export const BUILDER_SETTLING = '[data-rr-tour="builder-prompt"][data-rr-tour-settling]';
/** The start screen's starting points. */
export const BUILDER_IDEAS = '[data-rr-tour="builder-ideas"]';
/** The start screen's "Your apps" list (only once the user has an app). */
export const BUILDER_APPS = '[data-rr-tour="builder-apps"]';
/** The sessions list in the open sidebar panel. */
export const BUILDER_SESSIONS = '#rr-shell-sidebar [data-rr-tour="sessions"]';
/**
 * What opens the sessions list while the panel is closed: the rail's Agent
 * tab, or the sidebar's expand button where there is no rail. At most one shows.
 */
export const BUILDER_SESSIONS_CLOSED = '#rr-shell-sidebar [role="tab"][data-rr-view="agent"], #rr-shell-sidebar [data-rr-tour="sidebar-expand"]';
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
	selector: BUILDER_SESSIONS_CLOSED,
	title: 'Your sessions',
	text: 'Each chat is a session. They are in the Agent panel: open it here to start a new one or go back.',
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

/**
 * The Builder tour's stops for the screen as it is: a stop whose element is
 * not on view is left out, the starting points stop also covers "Your apps"
 * when that list shows, and the sessions stop lights the list when the panel
 * is open, else what opens it.
 *
 * @param onScreen - Whether a selector matches an element on view.
 * @returns At most six stops, in order.
 */
export function builderStops(onScreen: (selector: string) => boolean): IGuidedTourStop[] {
	const ideas = onScreen(BUILDER_APPS) ? IDEAS_AND_APPS_STOP : IDEAS_STOP;
	const sessions = onScreen(BUILDER_SESSIONS) ? SESSIONS_STOP : SESSIONS_CLOSED_STOP;
	return [PROMPT_STOP, CONNECT_STOP, ideas, sessions, MODE_STOP, SETTINGS_STOP].filter((stop) => (stop === ideas ? onScreen(BUILDER_IDEAS) : onScreen(stop.selector)));
}

/** One mode's tour: its stops, its two cards, and whether it can be skipped. */
export interface ModeTour {
	stops: readonly IGuidedTourStop[];
	welcome: IGuidedTourCard;
	finish: IGuidedTourCard;
	skippable: boolean;
}

/**
 * The Builder finish card for the screen as it is: while the connect card is
 * on view its button leads there, else to the prompt box. Read again when the
 * finish card comes up, since a model can be connected while the tour runs.
 *
 * @param onScreen - Whether a selector matches an element on view.
 * @returns The finish card.
 */
export function builderFinish(onScreen: (selector: string) => boolean): IGuidedTourCard {
	return onScreen(BUILDER_CONNECT) ? BUILDER_FINISH_CONNECT : BUILDER_FINISH;
}

/**
 * The Coder tour's stops for the screen as it is: a stop whose elements are
 * all hidden (the closed compact sidebar) is left out. One with no element yet
 * is kept: the tour waits for it and passes it over itself. The home stop is
 * the exception: its button is drawn only while the sidebar panel is open, so
 * with the panel closed it never comes, and the tour would open on step 2.
 *
 * @param putAway - Whether a selector matches only hidden elements.
 * @param absent - Whether a selector matches no element at all.
 * @returns The stops, in order.
 */
export function coderStops(putAway: (selector: string) => boolean, absent: (selector: string) => boolean = isAbsent): IGuidedTourStop[] {
	return CODER_STOPS.filter((stop) => !putAway(stop.selector) && !(stop.id === 'home' && absent(stop.selector)));
}

/**
 * The tour for a mode.
 *
 * @param mode - The mode on screen.
 * @param onScreen - Whether a selector matches an element on view (Builder).
 * @param putAway - Whether a selector matches only hidden elements (Coder).
 * @returns The stops and cards. The Coder tour can be skipped; the Builder tour cannot.
 */
export function tourFor(mode: RocketMode, onScreen: (selector: string) => boolean, putAway: (selector: string) => boolean = isPutAway): ModeTour {
	// step: a first Coder tour can come days into using the app, mid-task, so it can be skipped; the Builder tour cannot
	if (mode === 'coder') return { stops: coderStops(putAway), welcome: CODER_WELCOME, finish: CODER_FINISH, skippable: true };
	return { stops: builderStops(onScreen), welcome: BUILDER_WELCOME, finish: builderFinish(onScreen), skippable: false };
}

/**
 * Whether an element is hidden though it may keep its box, as everything in
 * the closed compact sidebar is (`visibility` is inherited).
 *
 * @param el - An element.
 * @returns True when hidden.
 */
function isHidden(el: Element): boolean {
	return getComputedStyle(el).visibility === 'hidden';
}

/**
 * Whether a selector matches an element that takes space on the page (a tab
 * kept mounted behind another takes none), is not hidden, and is not wholly
 * off to the left (the compact drawer still sliding shut).
 *
 * @param selector - A CSS selector.
 * @returns True when some match is on view.
 */
export function isOnScreen(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	return Array.prototype.some.call(document.querySelectorAll(selector), (el: Element) => {
		const r = el.getBoundingClientRect();
		return r.width > 0 && r.height > 0 && r.right > 0 && !isHidden(el);
	});
}

/**
 * Whether a selector matches no element at all. False without a page.
 *
 * @param selector - A CSS selector.
 * @returns True when nothing matches.
 */
export function isAbsent(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	return document.querySelectorAll(selector).length === 0;
}

/**
 * Whether a selector matches elements and every one is hidden: a stop for it
 * would light nothing. False when nothing matches yet.
 *
 * @param selector - A CSS selector.
 * @returns True when every match is hidden.
 */
export function isPutAway(selector: string): boolean {
	if (typeof document === 'undefined') return false;
	const matches = document.querySelectorAll(selector);
	return matches.length > 0 && Array.prototype.every.call(matches, isHidden);
}
