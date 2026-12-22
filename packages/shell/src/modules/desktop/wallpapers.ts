// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// WALLPAPERS: the pictures behind the Desktop
// =============================================================================
//
// Every wallpaper ships with the shell and is drawn in CSS and small inline
// SVG (wallpapers.css.ts): no image files, no network, no motion. The choice
// is one key of the shell partition (ShellPrefsMap `desktopWallpaper`).
//
// This file is pure: no React, no DOM.

/** One wallpaper: its id (stored), the name people see, and its family. */
export interface Wallpaper {
	id: string;
	label: string;
	group: 'Built-in' | 'Paper' | 'Ambient' | 'Space';
}

/** The id of the wallpaper that draws nothing. */
export const PLAIN = 'plain';

/** Every wallpaper, in the order the pickers show them. */
export const WALLPAPERS: readonly Wallpaper[] = [
	{ id: PLAIN, label: 'Plain', group: 'Built-in' },
	{ id: 'grid', label: 'Dotted', group: 'Built-in' },
	{ id: 'paper', label: 'Paper', group: 'Paper' },
	{ id: 'halftone', label: 'Halftone', group: 'Paper' },
	{ id: 'horizon', label: 'Horizon', group: 'Ambient' },
	{ id: 'dunes', label: 'Dunes', group: 'Ambient' },
	{ id: 'contours', label: 'Contours', group: 'Ambient' },
	{ id: 'arcs', label: 'Arcs', group: 'Ambient' },
	{ id: 'shapes', label: 'Shapes', group: 'Ambient' },
	{ id: 'rays', label: 'Rays', group: 'Ambient' },
	{ id: 'stars', label: 'Stars', group: 'Space' },
	{ id: 'orbit', label: 'Orbit', group: 'Space' },
	{ id: 'drafting', label: 'Drafting', group: 'Space' },
];

/**
 * A stored value read as a wallpaper id: one the shell has, else Plain.
 *
 * @param v - The stored value.
 * @returns The id.
 */
export function wallpaperOf(v: unknown): string {
	return typeof v === 'string' && WALLPAPERS.some((w) => w.id === v) ? v : PLAIN;
}
