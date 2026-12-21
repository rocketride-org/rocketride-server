// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Coder / Builder switch in the centre of Rocket Builder's status bar, in
 * the same place in both modes and whatever module the sidebar shows. A
 * two-segment switch: the active side is filled with the theme's link colour. It is
 * shorter than the bar (26px in a 32px bar), so the bar stays as tall as it was.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { CodeXml, Sparkles } from 'lucide-react';
import { useRocketMode } from './rocketMode';
import type { RocketMode } from './rocketMode';

// =============================================================================
// STYLES
// =============================================================================

/** Segment height; plus 2px padding and a 1px border each side = 26px. */
const SEGMENT_HEIGHT = 20;
const ICON = 13;

/**
 * Below this viewport width the switch shows its icons only: beside an app's
 * actions, a labelled switch does not fit a 300px status bar. The labels are
 * clipped to 0 width, not removed, so each radio keeps its accessible name,
 * and its title still names the mode. The shell's status bar tightens at the
 * same width.
 */
const LABELS_MIN_VIEWPORT = 520;
/** 0 below LABELS_MIN_VIEWPORT, no limit from it up (max() is Chrome 79, Safari 11.1, Firefox 75; the factor stays small enough for any screen). */
const LABEL_ROOM = `max(0px, calc((100vw - ${LABELS_MIN_VIEWPORT - 0.2}px) * 1000))`;

const styles = {
	group: {
		display: 'inline-flex',
		alignItems: 'center',
		padding: 2,
		borderRadius: 6,
		flexShrink: 0,
		background: 'var(--rr-bg-input)',
		border: '1px solid var(--rr-border)',
		fontFamily: 'var(--rr-font-family)',
		fontSize: 12,
	} as CSSProperties,
	// the checked segment carries a transparent 1px border (padding 1px less, so both segments keep one
	// size): forced colors paint it, so the checked side stays visible without its fill
	segment: (on: boolean, first: boolean): CSSProperties => ({
		display: 'inline-flex',
		alignItems: 'center',
		boxSizing: 'border-box',
		height: SEGMENT_HEIGHT,
		marginLeft: first ? 0 : 2,
		padding: on ? '0 7px' : '0 8px',
		border: on ? '1px solid transparent' : 'none',
		borderRadius: 4,
		cursor: on ? 'default' : 'pointer',
		font: 'inherit',
		lineHeight: 1,
		whiteSpace: 'nowrap',
		fontWeight: on ? 600 : 500,
		// the checked side is the theme's link colour as a fill, labelled in the bar's own paper: a pair that
		// reads at AA in every theme (the button pair does not: white on cyan in RocketRide Dark); the other
		// side keeps primary text, which the track never dims below AA
		background: on ? 'var(--rr-text-link)' : 'transparent',
		color: on ? 'var(--rr-bg-paper)' : 'var(--rr-text-primary)',
	}),
	// the icon's margin goes with its label on a narrow window
	icon: { marginRight: `min(5px, ${LABEL_ROOM})`, flexShrink: 0 } as CSSProperties,
	label: { overflow: 'hidden', maxWidth: LABEL_ROOM } as CSSProperties,
};

// =============================================================================
// MODES
// =============================================================================

interface ModeOption {
	mode: RocketMode;
	label: string;
	title: string;
	Icon: typeof CodeXml;
}

const OPTIONS: readonly ModeOption[] = [
	{ mode: 'coder', label: 'Coder', title: 'Coder: every tool (files, pipelines, source control, nodes)', Icon: CodeXml },
	{ mode: 'builder', label: 'Builder', title: 'Builder: the agent and your apps', Icon: Sparkles },
];

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * The switch itself: Coder on the left, Builder on the right. Each segment
 * chooses its own mode; arrow keys move between them, as in a radio group.
 */
export const ModeSlider: React.FC = () => {
	const { mode, setMode } = useRocketMode();
	// Raw elements: the shell's ToggleGroup draws bordered buttons, not a
	// two-segment switch that fits inside the status bar.
	const onKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
		if (e.altKey || e.ctrlKey || e.metaKey) return;
		if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight' && e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
		e.preventDefault();
		const next: RocketMode = mode === 'builder' ? 'coder' : 'builder';
		setMode(next);
		const target = e.currentTarget.querySelector<HTMLButtonElement>(`[data-mode="${next}"]`);
		target?.focus();
	};
	return (
		<div role="radiogroup" aria-label="Mode" data-rr-tour="mode-switch" style={styles.group} onKeyDown={onKeyDown}>
			{OPTIONS.map(({ mode: value, label, title, Icon }, i) => {
				const on = mode === value;
				return (
					<button key={value} type="button" role="radio" aria-checked={on} data-mode={value} tabIndex={on ? 0 : -1} title={title} style={styles.segment(on, i === 0)} onClick={() => setMode(value)}>
						<Icon size={ICON} aria-hidden style={styles.icon} />
						<span style={styles.label}>{label}</span>
					</button>
				);
			})}
		</div>
	);
};
