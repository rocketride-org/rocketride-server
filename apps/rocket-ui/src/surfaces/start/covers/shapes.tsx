// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What the covers are drawn with: the few shapes, and the paints they take. The app's screen is painted in its accent
 * (the svg's own `color`) and two tints of it, the mascot and what he holds in ink, all on paper.
 */

import React from 'react';

/** Paints by name. A shape has one: a fill, a line, or an outlined fill. */
export type Paint =
	/** fills: the accent, its two tints, the cover's ground, paper, ink, and what is written on the accent */
	| 'accent' | 'tint' | 'faint' | 'ground' | 'paper' | 'ink' | 'on'
	/** lines */
	| 'accent-line' | 'tint-line' | 'ground-line' | 'paper-line' | 'ink-line' | 'on-line'
	/** paper with an outline, and ink with one */
	| 'accent-edged' | 'ink-edged' | 'ink-solid' | 'ink-soft'
	/** the air kept around the mascot, in the colour of what he stands on */
	| 'air' | 'air-line';

/** The class of what the mascot stands on, so the air around him has its colour; on the cover's ground none is needed. */
export type Stand = 'on-paper' | 'on-faint' | 'on-accent';

const STYLE_ID = 'rr-cover-css';

/**
 * A browser without color-mix gets the theme's own greys for the tints (a custom property cannot fall back by itself),
 * and one without oklch the class's colour for the accent.
 */
const COVER_CSS = `
.rr-cover{color:var(--rr-chart-1);--rr-cover-ink:var(--rr-text-primary);--rr-cover-paper:var(--rr-bg-card);--rr-cover-ground:var(--rr-bg-paper);--rr-cover-tint:var(--rr-border-hover);--rr-cover-faint:var(--rr-bg-paper);--rr-cover-soft:var(--rr-bg-surface-alt);--rr-cover-air:var(--rr-cover-ground)}
@supports (color:color-mix(in oklab,red 50%,blue)){
.rr-cover{--rr-cover-ground:color-mix(in oklab,currentColor 21%,var(--rr-cover-paper));--rr-cover-tint:color-mix(in oklab,currentColor 46%,var(--rr-cover-paper));--rr-cover-faint:color-mix(in oklab,currentColor 16%,var(--rr-cover-paper));--rr-cover-soft:color-mix(in oklab,var(--rr-cover-ink) 16%,var(--rr-cover-paper))}
}
.rr-cover *{stroke-linecap:round;stroke-linejoin:round}
.rr-cover .rr-cover-butt{stroke-linecap:butt}
.rr-cover-accent{fill:currentColor}
.rr-cover-tint{fill:var(--rr-cover-tint)}
.rr-cover-faint{fill:var(--rr-cover-faint)}
.rr-cover-ground{fill:var(--rr-cover-ground)}
.rr-cover-paper{fill:var(--rr-cover-paper)}
.rr-cover-ink{fill:var(--rr-cover-ink)}
.rr-cover-on{fill:var(--rr-bg-default)}
.rr-cover-accent-line,.rr-cover-tint-line,.rr-cover-ground-line,.rr-cover-paper-line,.rr-cover-ink-line,.rr-cover-on-line,.rr-cover-air-line{fill:none}
.rr-cover-accent-line,.rr-cover-accent-edged{stroke:currentColor}
.rr-cover-tint-line{stroke:var(--rr-cover-tint)}
.rr-cover-ground-line{stroke:var(--rr-cover-ground)}
.rr-cover-paper-line{stroke:var(--rr-cover-paper)}
.rr-cover-ink-line,.rr-cover-ink-edged,.rr-cover-ink-solid,.rr-cover-ink-soft{stroke:var(--rr-cover-ink)}
.rr-cover-on-line{stroke:var(--rr-bg-default)}
.rr-cover-accent-edged,.rr-cover-ink-edged{fill:var(--rr-cover-paper)}
.rr-cover-ink-solid{fill:var(--rr-cover-ink)}
.rr-cover-ink-soft{fill:var(--rr-cover-soft)}
.rr-cover-air{fill:var(--rr-cover-air)}
.rr-cover-air-line{stroke:var(--rr-cover-air)}
.rr-cover-blush{stop-color:#f29bb4}
.rr-cover-blush stop{stop-color:inherit}
.rr-cover-on-paper{--rr-cover-air:var(--rr-cover-paper)}
.rr-cover-on-faint{--rr-cover-air:var(--rr-cover-faint)}
.rr-cover-on-accent{--rr-cover-air:currentColor}
.rr-cover-terminal{--rr-cover-ink:#ffffff;--rr-cover-paper:#141414;--rr-cover-air:#141414;--rr-cover-tint:#5a5a5a}
@supports (color:color-mix(in oklab,red 50%,blue)){.rr-cover-terminal{color:color-mix(in oklab,currentColor 72%,#ffffff);--rr-cover-tint:color-mix(in oklab,currentColor 38%,#141414)}}
`;

/** Injects the stylesheet once (found by id); a no-op outside the DOM. At module load, as AgentMascot does. */
function injectStyles(): void {
	if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
	const el = document.createElement('style');
	el.id = STYLE_ID;
	el.textContent = COVER_CSS;
	document.head.appendChild(el);
}
injectStyles();

interface ShapeProps {
	paint: Paint;
	/** The width of its line or outline. */
	line?: number;
	opacity?: number;
}

const paintClass = (paint: Paint): string => `rr-cover-${paint}`;

/** A box: its left, top, width and height, and the radius of its corners. */
export const Box: React.FC<ShapeProps & { at: readonly [number, number, number, number]; r?: number; dash?: string }> = ({ at: [x, y, width, height], r = 0, paint, line, opacity, dash }) => (
	<rect x={x} y={y} width={width} height={height} rx={r} className={paintClass(paint)} strokeWidth={line} opacity={opacity} strokeDasharray={dash} />
);

/** A circle: its centre and radius. */
export const Dot: React.FC<ShapeProps & { at: readonly [number, number]; r: number }> = ({ at: [cx, cy], r, paint, line, opacity }) => (
	<circle cx={cx} cy={cy} r={r} className={paintClass(paint)} strokeWidth={line} opacity={opacity} />
);

/** Any other shape. `butt`: its line ends flat. */
export const Shape: React.FC<ShapeProps & { d: string; dash?: string; butt?: boolean }> = ({ d, paint, line, opacity, dash, butt }) => (
	<path d={d} className={paintClass(paint) + (butt ? ' rr-cover-butt' : '')} strokeWidth={line} opacity={opacity} strokeDasharray={dash} />
);

/** Lines of text, too small to read: the left, top and width of each. */
export const Words: React.FC<{ lines: ReadonlyArray<readonly [number, number, number]>; paint: Paint; size?: number }> = ({ lines, paint, size = 4 }) => (
	<>
		{lines.map(([x, y, width]) => (
			<Box key={`${x} ${y}`} at={[x, y, width, size]} r={size / 2} paint={paint} />
		))}
	</>
);

export const Tick: React.FC<{ at: readonly [number, number]; paint: Paint; line?: number }> = ({ at: [x, y], paint, line = 2.6 }) => <Shape d={`M${x} ${y}l3.6 3.8l6.6 -8`} paint={paint} line={line} />;
