// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The "Coder [slider] Builder" control at the foot of Rocket Builder's
 * sidebar, in the same place in both modes and in every module.
 */

import React from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { useRocketMode } from './rocketMode';
import type { RocketMode } from './rocketMode';

// =============================================================================
// STYLES
// =============================================================================

const TRACK_WIDTH = 24;
const TRACK_HEIGHT = 12;
const KNOB = 8;
const KNOB_INSET = (TRACK_HEIGHT - KNOB) / 2;

const styles = {
	bar: {
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		gap: 6,
		padding: '4px 12px',
		flexShrink: 0,
		fontFamily: 'var(--rr-font-family)',
		fontSize: 11,
	} as CSSProperties,
	label: (on: boolean): CSSProperties => ({
		border: 'none',
		background: 'none',
		padding: '2px 2px',
		cursor: 'pointer',
		font: 'inherit',
		color: on ? 'var(--rr-text-primary)' : 'var(--rr-text-secondary)',
		fontWeight: on ? 600 : 400,
	}),
	track: {
		position: 'relative',
		width: TRACK_WIDTH,
		height: TRACK_HEIGHT,
		borderRadius: TRACK_HEIGHT / 2,
		border: 'none',
		padding: 0,
		cursor: 'pointer',
		flexShrink: 0,
		background: 'var(--rr-brand)',
	} as CSSProperties,
	knob: (right: boolean): CSSProperties => ({
		position: 'absolute',
		top: KNOB_INSET,
		left: right ? TRACK_WIDTH - KNOB - KNOB_INSET : KNOB_INSET,
		width: KNOB,
		height: KNOB,
		borderRadius: '50%',
		background: '#ffffff',
		boxShadow: '0 1px 2px rgba(0, 0, 0, 0.3)',
		transition: 'left 120ms ease',
	}),
	/** A module body with the slider under it: the body scrolls, the slider stays. */
	column: {
		display: 'flex',
		flexDirection: 'column',
		height: '100%',
		minHeight: 0,
	} as CSSProperties,
	columnBody: {
		flex: 1,
		minHeight: 0,
		overflow: 'auto',
	} as CSSProperties,
};

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * The slider itself: Coder on the left, Builder on the right. The track flips
 * the mode; each label chooses its own.
 */
export const ModeSlider: React.FC = () => {
	const { mode, setMode } = useRocketMode();
	const other: RocketMode = mode === 'builder' ? 'coder' : 'builder';
	// Raw elements: the shell has no switch control (ToggleGroup is a row of buttons, not a slider), and its
	// Button draws a bordered control where these two labels are plain text beside the track.
	return (
		<div style={styles.bar}>
			<button type="button" style={styles.label(mode === 'coder')} onClick={() => setMode('coder')}>Coder</button>
			<button
				type="button"
				role="switch"
				aria-checked={mode === 'builder'}
				aria-label="Builder mode"
				title={`Switch to ${other === 'builder' ? 'Builder' : 'Coder'} mode`}
				style={styles.track}
				onClick={() => setMode(other)}
			>
				<span aria-hidden style={styles.knob(mode === 'builder')} />
			</button>
			<button type="button" style={styles.label(mode === 'builder')} onClick={() => setMode('builder')}>Builder</button>
		</div>
	);
};

/**
 * A sidebar module that brings its own body (Files, Source Control), with the
 * slider at its foot.
 *
 * @param props.children - The module's body.
 */
export const WithModeSlider: React.FC<{ children: ReactNode }> = ({ children }) => (
	<div style={styles.column}>
		<div style={styles.columnBody}>{children}</div>
		<ModeSlider />
	</div>
);
