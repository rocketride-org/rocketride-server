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
// APP LAYOUT — the one app-root layout component
// =============================================================================
//
// Every app renders this as the root of its single `app` mount and declares
// its layout with props:
//
//   <AppLayout>                                  one column, full client area
//   <AppLayout sidebar={<Nav/>}>                 two columns (sidebar + client)
//   <AppLayout sidebar={<Nav/>} showStatus>      + status bar
//
// The sidebar prop is the SCROLLING PORTION of the sidebar column — the fixed
// chrome around it (app-switcher header, account/connection footer) is the
// platform's guaranteed navigation and is rendered by the layout machinery,
// never by apps. The status bar's connection identity is likewise stock;
// `status` adds app content after it, and `statusCenter` adds content
// centred on the bar.
//
// Because the sidebar and status nodes are ordinary children of the app's own
// tree, the app is ONE program: state, module singletons, and callbacks are
// shared naturally between sidebar and client area. React context is the
// exception: the shell renders the nodes in its chrome, so the app scope (the
// client that stamps the app's id on its runs) is carried onto them here.
//
// TODAY this bridges the nodes into the shell's chrome slots. When apps move
// to owning the full screen (one frame per app), this same component renders
// the chrome in place — app code written against it does not change.
// =============================================================================

import React, { CSSProperties, useCallback, useMemo } from 'react';
import type { ReactNode } from 'react';
import { useSidebarContent, useStatusBarContent } from './HostChromeContext';
import { useStampedApp, withAppScope } from '../../connection/appClient';
import { useReport, withReporter } from '../../telemetry/TelemetryContext';
import type { ShellSidebarMode, SidebarViewContainer } from '../../types/sidebarChrome';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The app's client-area root: fill the space the shell grants, clip
	// overflow, and give children a proper flex column to lay out in.
	screen: {
		width: '100%',
		height: '100%',
		minHeight: 0,
		minWidth: 0,
		display: 'flex',
		flexDirection: 'column',
		overflow: 'hidden',
	} as CSSProperties,
};

// =============================================================================
// TYPES
// =============================================================================

/** Props for {@link AppLayout}. */
export interface AppLayoutProps {
	/** The scrolling portion of the sidebar column. Present = two-column app;
	    absent = one-column app spanning the full client area. Components
	    inside read `useSidebarCollapsed()` to choose their collapsed
	    (icon-rail) form. */
	sidebar?: ReactNode;
	/** The sidebar chrome this app asks for. With a non-empty `sidebarViews`
	    an omitted mode renders the 'vscode' workbench; without declared views
	    the shell always clamps to 'rocketride' (the classic column — today's
	    behavior, untouched). 'cursor' is the tab-strip panel. The user's
	    `rocketride.general.sidebar` setting overrides the app's request. */
	sidebarMode?: ShellSidebarMode;
	/** The app's sidebar view containers — the data behind the richer
	    chromes. A container WITHOUT its own `content` shares the `sidebar`
	    node, which reads `useSidebarActiveView()` to present the selected
	    view (one data owner behind N rail icons). Ignored by 'rocketride'. */
	sidebarViews?: SidebarViewContainer[];
	/** What the classic sidebar shows at its foot, above the account row.
	    'plan' is the signed-in org's plan and tokens with the platform's
	    announcements behind it; where the server sells no plans the foot
	    stays as it is without this. The rail chromes ignore it. */
	sidebarFoot?: 'plan';
	/** Show the status bar (stock connection identity). Defaults to false. */
	showStatus?: boolean;
	/** App content for the status bar's app slot, after the connection
	    identity (in the left column when `statusCenter` is set). Providing it
	    implies `showStatus`. */
	status?: ReactNode;
	/** App content for the status bar's centred column (e.g. a mode switch).
	    It stays put whatever the `status` slot shows. Providing it implies
	    `showStatus`. */
	statusCenter?: ReactNode;
	/** The app's client-area content. */
	children: ReactNode;
}

// =============================================================================
// APP LAYOUT
// =============================================================================

/**
 * The app-root layout. See the file header for the three layouts and the
 * sidebar/status contracts.
 *
 * @param props - See {@link AppLayoutProps}.
 */
export const AppLayout: React.FC<AppLayoutProps> = ({ sidebar, sidebarMode, sidebarViews, sidebarFoot, showStatus, status, statusCenter, children }) => {
	// The shell chrome renders these nodes OUTSIDE the app's subtree, so they
	// carry the app's scope and its reporter with them: the client a sidebar or
	// status-bar component gets stamps the app's id on its runs, and useReport()
	// there reports as the app, as the client area's does. Memoized, because
	// the slots dedupe registrations by identity.
	const app = useStampedApp();
	const reporter = useReport();
	const carry = useCallback((node: ReactNode) => withAppScope(withReporter(node, reporter), app), [app, reporter]);
	const scopedSidebar = useMemo(() => carry(sidebar ?? null), [sidebar, carry]);
	const scopedViews = useMemo(() => sidebarViews?.map((view) => (view.content == null ? view : { ...view, content: carry(view.content) })) ?? null, [sidebarViews, carry]);
	const scopedStatus = useMemo(() => carry(status ?? (showStatus || statusCenter != null ? <></> : null)), [status, showStatus, statusCenter, carry]);
	const scopedStatusCenter = useMemo(() => (statusCenter == null ? null : carry(statusCenter)), [statusCenter, carry]);

	// Bridge the declared chrome nodes into the shell slots. A non-null
	// status registration is what summons the bar, so a bare `showStatus`
	// registers an empty fragment (stock identity only). The view-container,
	// mode and foot declarations ride the same sidebar registration; the frame
	// clamps the mode to what the declared data supports.
	useSidebarContent(scopedSidebar, { views: scopedViews, mode: sidebarMode ?? null, foot: sidebarFoot ?? null });
	useStatusBarContent(scopedStatus, { center: scopedStatusCenter });
	return <div style={styles.screen}>{children}</div>;
};
