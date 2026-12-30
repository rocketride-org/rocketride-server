// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The Builder / Coder switch in the centre of the RocketRide app's status bar, in
 * the same place in both modes and whatever module the sidebar shows. A
 * two-segment switch: the active side is filled with the theme's link colour. It is
 * shorter than the bar (26px in a 32px bar), so the bar stays as tall as it was.
 */

import React from 'react';
import type { CSSProperties } from 'react';
import { CodeXml } from 'lucide-react';
import { AgentMascot } from 'shared/tools/agent/AgentMascot';
import { useRocketMode } from './rocketMode';
import type { RocketMode } from './rocketMode';

// =============================================================================
// STYLES
// =============================================================================

/** Segment height; plus 2px padding and a 1px border each side = 26px. */
const SEGMENT_HEIGHT = 20;
const ICON = 13;
/** The mascot needs 16px, cropped in, before its planet, ring and eyes read. */
const MASCOT = 16;
const MASCOT_ZOOM = 1.2;

/** Below this viewport width (the shell status bar's own) the switch shows icons only; the labels are clipped, not removed, so each radio keeps its name. */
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
	// the checked side's transparent border (1px less padding) is what forced colors paint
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
		// the theme's own button pair, so the checked side is the colour of every primary button in the chosen theme
		background: on ? 'var(--rr-bg-button)' : 'transparent',
		color: on ? 'var(--rr-fg-button)' : 'var(--rr-text-primary)',
	}),
	// the icon's margin goes with its label on a narrow window
	icon: { display: 'inline-flex', marginRight: `min(5px, ${LABEL_ROOM})`, flexShrink: 0 } as CSSProperties,
	label: { overflow: 'hidden', maxWidth: LABEL_ROOM } as CSSProperties,
};

// =============================================================================
// MODES
// =============================================================================

const OPTIONS = [
	{ mode: 'builder', label: 'Builder', title: 'Builder: the agent and your apps', icon: <AgentMascot size={MASCOT} zoom={MASCOT_ZOOM} still /> },
	{ mode: 'coder', label: 'Coder', title: 'Coder: every tool (files, pipelines, source control, nodes)', icon: <CodeXml size={ICON} aria-hidden /> },
] as const;

// =============================================================================
// COMPONENTS
// =============================================================================

/**
 * The switch itself: Builder on the left, Coder on the right. Each segment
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
		// a held arrow flips the mode once, not on every repeat
		if (e.repeat) return;
		const next: RocketMode = mode === 'builder' ? 'coder' : 'builder';
		setMode(next);
		const target = e.currentTarget.querySelector<HTMLButtonElement>(`[data-mode="${next}"]`);
		target?.focus();
	};
	return (
		<div role="radiogroup" aria-label="Mode" data-rr-tour="mode-switch" style={styles.group} onKeyDown={onKeyDown}>
			{OPTIONS.map(({ mode: value, label, title, icon }, i) => {
				const on = mode === value;
				return (
					<button key={value} type="button" role="radio" aria-checked={on} data-mode={value} tabIndex={on ? 0 : -1} title={title} style={styles.segment(on, i === 0)} onClick={() => setMode(value)}>
						<span style={styles.icon}>{icon}</span>
						<span style={styles.label}>{label}</span>
					</button>
				);
			})}
		</div>
	);
};
