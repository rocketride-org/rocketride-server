// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// TILE STYLE: how the Desktop draws its tiles
// =============================================================================
//
// Two looks: Details (the card with its icon, name and description, the
// default) and Icons (a compact grid of big icons with the name under each).
// The choice is one key of the shell partition (ShellPrefsMap `desktopTiles`),
// so it follows the account to every device.
//
// This file is pure: no React, no DOM. `useTileStyle` is the hook over it.

import type { CSSProperties } from 'react';

/** How the Desktop draws its tiles. */
export type TileStyle = 'cards' | 'icons';

/** The least width of a Details grid track: a card is never drawn narrower. */
export const APP_TRACK_MIN = 320;

/** The width of one Icons grid cell. */
const ICON_CELL = 112;

/** The widest the Desktop's column gets, its side padding included. */
export const DESK_COLUMN_MAX = 944;

/** The column's padding at each side, in px. */
export const DESK_COLUMN_PAD = 32;

/** The space between the Desktop's rows (header, plan line, groups), in px. */
export const DESK_ROW_GAP = 32;

/** The widest the Desktop's content gets: the column less its padding (two Details tracks of 432px). */
export const DESK_CONTENT_MAX = DESK_COLUMN_MAX - 2 * DESK_COLUMN_PAD;

/**
 * A stored value read as a tile style: only 'icons' is Icons, anything else
 * (absent, an old or unknown value) is the default.
 *
 * @param v - The stored value.
 * @returns The style.
 */
export function tileStyleOf(v: unknown): TileStyle {
	return v === 'icons' ? 'icons' : 'cards';
}

/**
 * The app grid's style for a tile style.
 *
 * @param s - The style.
 * @param phone - A phone-sized window: one Details column, or four Icons across.
 * @returns Details: columns of at least {@link APP_TRACK_MIN}px, 4px between rows and 16px between columns. Icons: fixed {@link ICON_CELL}px cells from the left, 8px apart.
 */
export function tileGridStyle(s: TileStyle, phone = false): CSSProperties {
	const base: CSSProperties = { display: 'grid', width: '100%', maxWidth: DESK_CONTENT_MAX };
	if (s === 'icons') {
		return phone
			? { ...base, gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: '16px 8px' }
			: { ...base, gridTemplateColumns: `repeat(auto-fill, ${ICON_CELL}px)`, gap: 8, justifyContent: 'start', minHeight: 108 };
	}
	return phone
		? { ...base, gridTemplateColumns: 'minmax(0, 1fr)', gap: 2 }
		: { ...base, gridTemplateColumns: `repeat(auto-fill, minmax(${APP_TRACK_MIN}px, 1fr))`, gap: '4px 16px', minHeight: 88 };
}
