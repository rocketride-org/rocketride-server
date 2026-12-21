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
// STATUS BAR — bottom shell bar: connection identity + app slot (+ centre) + status
// =============================================================================

import React, { CSSProperties } from 'react';
import type { ReactNode } from 'react';

// =============================================================================
// Styles
// =============================================================================

const styles = {
	bar: {
		height: '32px',
		flexShrink: 0,
		backgroundColor: 'var(--rr-bg-paper)',
		color: 'var(--rr-text-secondary)',
		fontSize: 'var(--rr-font-size-widget)',
		fontWeight: 500,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'space-between',
		padding: '0 12px',
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,
	left: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	// App-declared content region — flexible middle, clipped, never pushes the
	// shell-owned identity (left) or status (right) sections out of the bar.
	app: { display: 'flex', alignItems: 'center', gap: 8, flex: 1, minWidth: 0, overflow: 'hidden', padding: '0 12px' } as CSSProperties,
	right: { display: 'flex', alignItems: 'center', gap: 8 } as CSSProperties,
	dot: (state: ConnectionState): CSSProperties => ({
		width: 8,
		height: 8,
		borderRadius: '50%',
		backgroundColor: DOT_TOKENS[state],
		display: 'inline-block',
	}),
	readyLabel: (connected: boolean): CSSProperties => ({
		color: connected ? 'var(--rr-brand)' : 'var(--rr-text-secondary)',
		fontWeight: 600,
	}),
};

/** The sections' styles for one of the bar's two layouts. */
interface BarLayout {
	bar: CSSProperties;
	left: CSSProperties;
	app: CSSProperties;
	right: CSSProperties;
	/** Added to the status message; none in the row layout. */
	text?: CSSProperties;
}

/** Shrinks a flex-item span below its text and ends the text with an ellipsis. */
const ELLIPSIS: CSSProperties = { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' };

/** No centre content: identity, app slot and status in one row. */
const ROW_LAYOUT: BarLayout = { bar: styles.bar, left: styles.left, app: styles.app, right: styles.right };

/**
 * Room the centred layout keeps for everything beside the app slot: the
 * identity, the centre content, the status column's "Ready", the column gaps
 * and the bar's padding. The app slot never asks for more than the viewport
 * minus this, so on a narrow window its own content gives way (text with an
 * ellipsis) instead of pushing the centre off the bar.
 */
const APP_SLOT_RESERVE = 440;

/**
 * With centre content: three columns. While the left content fits in half
 * the bar, the two sides share what is left equally, so the centre column is
 * centred on the bar itself (not on the gap between the sides). The left
 * column never shrinks below its content (its minimum is `auto`, and it does
 * not clip): when the identity and the app slot need more than half, the
 * left column takes what they need and the centre moves right, the way the
 * app slot had the whole middle of the bar in the row layout. Only the app
 * slot's width is capped (by the viewport, see APP_SLOT_RESERVE), so a long
 * app message ends with an ellipsis instead. The right column shrinks to
 * nothing first and clips its text with an ellipsis. The app slot joins the
 * left column after the identity.
 */
const CENTRED_LAYOUT: BarLayout = {
	bar: { ...styles.bar, display: 'grid', gridTemplateColumns: 'minmax(auto, 1fr) auto minmax(0, 1fr)', justifyContent: 'normal', columnGap: 12, overflow: 'hidden' },
	left: { ...styles.left, whiteSpace: 'nowrap' },
	app: { ...styles.app, padding: '0 0 0 12px', maxWidth: `calc(100vw - ${APP_SLOT_RESERVE}px)` },
	right: { ...styles.right, justifyContent: 'flex-end', minWidth: 0, overflow: 'hidden', whiteSpace: 'nowrap' },
	text: ELLIPSIS,
};

/** The centre column: auto-sized to its content, full bar height. */
const CENTER_STYLE: CSSProperties = { display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100%' };

// =============================================================================
// Types
// =============================================================================

/** The identity section's three states: a signed-in session with a live
 *  socket, a session with no identity at all, and a signed-in session whose
 *  socket is down. */
type ConnectionState = 'connected' | 'signedOut' | 'disconnected';

/** Dot color per state: green / yellow / red. */
const DOT_TOKENS: Record<ConnectionState, string> = {
	connected: 'var(--rr-color-success)',
	signedOut: 'var(--rr-color-warning)',
	disconnected: 'var(--rr-color-error)',
};

/** Identity label per state. */
const STATE_LABELS: Record<ConnectionState, string> = {
	connected: 'Connected',
	signedOut: 'Not signed in',
	disconnected: 'Not connected',
};

interface StatusBarProps {
	appName: string;
	isConnected: boolean;
	/** Whether the session has a signed-in identity — picks the identity
	 *  section's state together with isConnected. */
	isAuthenticated: boolean;
	statusMessage: string | null;
	onToggleBottomPanel: () => void;
	/** App-declared content (via useStatusBarContent), mounted between the
	    connection identity and the shell status message. */
	appContent?: ReactNode | null;
	/** App-declared centre content (via useStatusBarContent's `center`),
	    mounted in the bar's centred column. Without it the bar keeps its
	    one-row layout. */
	centerContent?: ReactNode | null;
}

// =============================================================================
// Component
// =============================================================================

/**
 * The shell's bottom status bar: connection identity on the left, the active
 * app's registered content in the flexible middle, shell status on the right.
 * When the app also registers centre content, the bar becomes three columns:
 * identity and app content on the left, the centre content centred on the
 * bar, shell status on the right.
 *
 * @param props - See {@link StatusBarProps}.
 */
const StatusBar: React.FC<StatusBarProps> = ({ appName, isConnected, isAuthenticated, statusMessage, onToggleBottomPanel, appContent, centerContent }) => {
	// The identity section always renders — a hidden indicator reads as a bug
	// and silently masks the anonymous-session state. Signed-out wins over
	// disconnected: an anonymous session has no socket to be "down".
	const state: ConnectionState = !isAuthenticated ? 'signedOut' : isConnected ? 'connected' : 'disconnected';
	const centred = centerContent != null;
	const layout = centred ? CENTRED_LAYOUT : ROW_LAYOUT;
	// In the capped app slot, plain text from the app ends with an ellipsis;
	// element content is the app's own to lay out, and is clipped.
	const appText = typeof appContent === 'string' || typeof appContent === 'number';
	// App slot — present only when the active app registered content.
	const appSlot = appContent != null && <div style={layout.app}>{centred && appText ? <span style={ELLIPSIS}>{appContent}</span> : appContent}</div>;
	return (
		<div data-rr-tour="status-bar" style={layout.bar}>
			<div style={layout.left}>
				<span style={{ cursor: 'pointer' }} onClick={onToggleBottomPanel}>{appName}</span>
				<span style={styles.dot(state)} />
				<span>{STATE_LABELS[state]}</span>
				{centred && appSlot}
			</div>
			{!centred && appSlot}
			{centred && <div style={CENTER_STYLE}>{centerContent}</div>}
			<div style={layout.right}>
				{isAuthenticated && (
					<>
						{statusMessage && <span style={layout.text}>{statusMessage}</span>}
						<span style={styles.readyLabel(isConnected)}>
							{isConnected ? 'Ready' : 'Offline'}
						</span>
					</>
				)}
			</div>
		</div>
	);
};

export default StatusBar;
