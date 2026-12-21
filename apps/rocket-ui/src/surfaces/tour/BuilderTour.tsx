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
// BUILDER TOUR — the first-run guided tour of Rocket Builder
// =============================================================================
//
// Shown once per account, the first time the builder opens: the way back to
// the desktop, then what the toolbar, the sidebar, the editor area, the
// Documentation link, the account menu and the status bar are. The tour
// itself is the shell's GuidedTour; this file is only Rocket Builder's stops.
// That it has been seen is the shell's first-use record, under this app's
// id, and the account menu's "Tour" entry shows it again (useAppTour).
//
// Most stops point at shell chrome, which marks its tourable parts with
// `data-rr-tour` (as RocketApp marks the editor area). A stop whose element is not on the screen (a sidebar style
// with no toolbar, a collapsed panel) is passed over by the tour.

import React from 'react';
import { BookOpen, Check, CircleUser, FolderTree, Home, PanelsTopLeft, SquareStack, Wifi } from 'lucide-react';
import { GuidedTour, RocketRideMark, useAppTour } from 'shell';
import type { IGuidedTourCard, IGuidedTourStop } from 'shell';

// =============================================================================
// CONSTANTS
// =============================================================================

/** This app's id: the key its tour is remembered under. */
const APP_ID = 'rocketride.pipeBuilder';

const ICON = 22;

export const BUILDER_TOUR_STOPS: readonly IGuidedTourStop[] = [
	{
		id: 'home',
		selector: '#rr-shell-sidebar [aria-label="Go to home"]',
		title: 'Back to your desktop',
		text: 'Clicking Rocket Builder here takes you back to your desktop, where all your apps and agents are.',
		icon: <Home size={ICON} />,
	},
	{
		id: 'toolbar',
		selector: '#rr-shell-sidebar [data-rr-tab-strip], #rr-shell-sidebar [role="tablist"]',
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

const WELCOME: IGuidedTourCard = {
	title: 'Welcome to Rocket Builder',
	text: 'A one-minute look around, so you know where everything is before you build.',
	icon: <RocketRideMark size={46} />,
	chips: ['Your modules', 'Your files', 'Your editors'],
	action: 'Show me around',
	dismiss: 'Skip the tour',
};

const FINISH: IGuidedTourCard = {
	title: 'You’re all set',
	text: 'Open a pipeline from the Explorer, or create a new one, to get started.',
	icon: <Check size={40} color="var(--rr-brand)" />,
	action: 'Get started',
};

// A shell host from before the guided tour has neither member: the tour is
// then simply absent. Decided once per page, so the hook below is always or
// never called.
const HAS_TOUR = typeof GuidedTour === 'function' && typeof useAppTour === 'function';

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Rocket Builder's first-run tour; renders nothing once it has been seen.
 *
 * @returns The tour, or null.
 */
function BuilderTourOn(): React.ReactElement | null {
	const tour = useAppTour(APP_ID);
	if (!tour.open) return null;
	return <GuidedTour stops={BUILDER_TOUR_STOPS} welcome={WELCOME} finish={FINISH} onClose={tour.close} />;
}

/** The tour on a host that has it; nothing on one that does not. */
export const BuilderTour: React.FC = HAS_TOUR ? BuilderTourOn : () => null;
