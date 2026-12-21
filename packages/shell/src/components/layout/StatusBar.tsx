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
	/** Added to the identity's name, dot and state label; none in the row layout. */
	name?: CSSProperties;
	dot?: CSSProperties;
	label?: CSSProperties;
	/** Added to the status message and to "Ready"/"Offline"; none in the row layout. */
	text?: CSSProperties;
}

/** Shrinks a flex-item span below its text and ends the text with an ellipsis. */
const ELLIPSIS: CSSProperties = { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis' };

/**
 * Text that takes only the room its row has left: a 0 width (it adds nothing
 * to the bar's minimum, so it never moves the centre) that grows into free
 * space and ends in an ellipsis.
 */
const GIVE_WAY: CSSProperties = { ...ELLIPSIS, width: 0, flexGrow: 1 };

/**
 * A length that is 0 on a viewport narrower than `px` and no limit from `px`
 * up: calc() scales the viewport's excess past any text, max() floors it at 0.
 * As a max-width it clips a part away on a narrow window (clipped, the text
 * stays in the accessibility tree; display: none would drop it); inside
 * min(n, …) it switches a margin between n and 0. max()/min() are Chrome 79,
 * Safari 11.1 and Firefox 75, so the bar keeps to inline styles. The factor
 * stays at 1000: a larger one passes the largest length a browser keeps on a
 * wide screen. `px - 0.2`: a fractional viewport (zoom, hidpi) at the
 * boundary counts as `px`.
 *
 * @param px - The narrowest viewport, in CSS pixels, at which the part shows.
 * @returns The CSS length.
 */
function fromViewport(px: number): string {
	return `max(0px, calc((100vw - ${px - 0.2}px) * 1000))`;
}

/** Below this viewport width the identity drops its name; its state label stays. */
const NAME_MIN_VIEWPORT = 600;

/**
 * Below this viewport width the identity is the dot alone (titled with the
 * state, which "Ready"/"Offline" also shows) and the bar's padding and gaps
 * tighten, so an app's actions (two small buttons) and a compact centre (a
 * switch that shows its icons only) still fit a 300px window.
 */
const LABEL_MIN_VIEWPORT = 520;

/** 12px from LABEL_MIN_VIEWPORT up, 8px below it: the centred bar's side padding and column gaps. */
const TIGHT_GAP = `max(8px, min(12px, ${fromViewport(LABEL_MIN_VIEWPORT)}))`;

/** No centre content: identity, app slot and status in one row. */
const ROW_LAYOUT: BarLayout = { bar: styles.bar, left: styles.left, app: styles.app, right: styles.right };

/**
 * With centre content: three columns. The two sides share what the centre
 * leaves equally, so the centre column is centred on the bar itself (not on
 * the gap between the sides), as long as the left content fits in half the
 * bar. The left column never shrinks below its content (its minimum is
 * `auto`, and it does not clip). When the identity and the app slot need more
 * than half, the left column takes what they need and the centre moves right.
 * The app slot is not capped: its minimum is its content's, so an app's fixed
 * content (buttons) always shows. Text that should give way adds nothing to
 * that minimum (GIVE_WAY; the slot applies it to plain text), so it ends with
 * an ellipsis before the centre moves. On a narrow window the identity gives
 * way by viewport width: its name below NAME_MIN_VIEWPORT, its state label
 * below LABEL_MIN_VIEWPORT. The right column shrinks to nothing first and
 * clips its text with an ellipsis. The app slot joins the left column after
 * the identity. Margins, not flex gap (Chrome 84 / Safari 14.1), space the
 * identity, so a part that gives way takes its spacing with it.
 */
const CENTRED_LAYOUT: BarLayout = {
	bar: { ...styles.bar, display: 'grid', gridTemplateColumns: 'minmax(auto, 1fr) auto minmax(0, 1fr)', justifyContent: 'normal', padding: `0 ${TIGHT_GAP}`, columnGap: TIGHT_GAP, overflow: 'hidden' },
	left: { display: 'flex', alignItems: 'center', whiteSpace: 'nowrap' },
	name: { overflow: 'hidden', maxWidth: fromViewport(NAME_MIN_VIEWPORT) },
	dot: { flexShrink: 0, marginLeft: `min(8px, ${fromViewport(NAME_MIN_VIEWPORT)})` },
	label: { overflow: 'hidden', maxWidth: fromViewport(LABEL_MIN_VIEWPORT), marginLeft: `min(8px, ${fromViewport(LABEL_MIN_VIEWPORT)})` },
	app: { ...styles.app, padding: `0 0 0 max(8px, min(20px, ${fromViewport(LABEL_MIN_VIEWPORT)}))` },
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
	    connection identity and the shell status message. In the centred
	    layout, text that should give way on a narrow bar has a 0 width and
	    grows (as GIVE_WAY), so it adds nothing to the bar's minimum. */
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
	// In the centred layout, plain text from the app gives way (GIVE_WAY);
	// element content is the app's own to lay out, and is clipped.
	const appText = typeof appContent === 'string' || typeof appContent === 'number';
	// App slot — present only when the active app registered content.
	const appSlot = appContent != null && <div style={layout.app}>{centred && appText ? <span style={GIVE_WAY}>{appContent}</span> : appContent}</div>;
	return (
		<div data-rr-tour="status-bar" style={layout.bar}>
			<div style={layout.left}>
				<span style={{ cursor: 'pointer', ...layout.name }} onClick={onToggleBottomPanel}>
					{appName}
				</span>
				<span style={{ ...styles.dot(state), ...layout.dot }} title={centred ? STATE_LABELS[state] : undefined} />
				<span style={layout.label}>{STATE_LABELS[state]}</span>
				{centred && appSlot}
			</div>
			{!centred && appSlot}
			{centred && <div style={CENTER_STYLE}>{centerContent}</div>}
			<div style={layout.right}>
				{isAuthenticated && (
					<>
						{statusMessage && <span style={layout.text}>{statusMessage}</span>}
						<span style={{ ...styles.readyLabel(isConnected), ...layout.text }}>{isConnected ? 'Ready' : 'Offline'}</span>
					</>
				)}
			</div>
		</div>
	);
};

export default StatusBar;
