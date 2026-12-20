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
import type { ShellPrefsMap, TypedPrefsStore } from '../../components/workspace/prefsStore';

/** How the Desktop draws its tiles. */
export type TileStyle = 'cards' | 'icons';

/** What a person who never chose sees: Details. */
export const DEFAULT_TILE_STYLE: TileStyle = 'cards';

/** The least width of a Details grid track: a card is never drawn narrower. */
export const APP_TRACK_MIN = 300;

/** The width of one Icons grid cell. */
export const ICON_CELL = 112;

/** The widest either grid gets. */
const GRID_MAX_WIDTH = 1080;

/**
 * A stored value read as a tile style: only 'icons' is Icons, anything else
 * (absent, an old or unknown value) is the default.
 *
 * @param v - The stored value.
 * @returns The style.
 */
export function tileStyleOf(v: unknown): TileStyle {
	return v === 'icons' ? 'icons' : DEFAULT_TILE_STYLE;
}

/**
 * The tile style a store holds.
 *
 * @param p - The shell partition's store.
 * @returns The style.
 */
export function readTileStyle(p: TypedPrefsStore<ShellPrefsMap>): TileStyle {
	return tileStyleOf(p.get('desktopTiles'));
}

/**
 * Records a tile style.
 *
 * @param p - The shell partition's store.
 * @param s - The style.
 */
export function writeTileStyle(p: TypedPrefsStore<ShellPrefsMap>, s: TileStyle): void {
	p.set('desktopTiles', s);
}

/**
 * The app grid's style for a tile style.
 *
 * @param s - The style.
 * @returns Details: responsive columns of at least {@link APP_TRACK_MIN}px, up to three a row. Icons: fixed {@link ICON_CELL}px cells from the left.
 */
export function tileGridStyle(s: TileStyle): CSSProperties {
	if (s === 'icons') {
		return {
			display: 'grid',
			gridTemplateColumns: `repeat(auto-fill, ${ICON_CELL}px)`,
			gap: 8,
			justifyContent: 'start',
			width: '100%',
			maxWidth: GRID_MAX_WIDTH,
		};
	}
	return {
		display: 'grid',
		gridTemplateColumns: `repeat(auto-fill, minmax(${APP_TRACK_MIN}px, 1fr))`,
		gap: 24,
		width: '100%',
		maxWidth: GRID_MAX_WIDTH,
	};
}
