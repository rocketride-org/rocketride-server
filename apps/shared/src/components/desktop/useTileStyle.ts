// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useTileStyle: the Desktop's tile style, live
// =============================================================================

import { useCallback, useMemo } from 'react';
import { ConnectionManager, SHELL_PARTITION, realmPrefsHub, typedPrefs, usePref } from 'shell';
import type { ShellPrefsMap } from 'shell';
import { tileStyleOf, type TileStyle } from './tileStyle';

/**
 * The Desktop's tile style and its setter, through the shell partition of
 * the realm's prefs hub (re-renders when it changes anywhere).
 *
 * @returns The style ('cards' until one is chosen) and a setter that records a new one.
 */
export function useTileStyle(): [TileStyle, (s: TileStyle) => void] {
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const value = usePref(prefs, 'desktopTiles');
	const set = useCallback((s: TileStyle) => prefs.set('desktopTiles', s), [prefs]);
	return [tileStyleOf(value), set];
}
