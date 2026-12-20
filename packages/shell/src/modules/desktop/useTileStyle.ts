// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useTileStyle: the Desktop's tile style, live
// =============================================================================

import { useCallback, useMemo } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { realmPrefsHub, typedPrefs } from '../../components/workspace/prefsStore';
import type { ShellPrefsMap } from '../../components/workspace/prefsStore';
import { usePref } from '../../components/workspace/usePref';
import { tileStyleOf, writeTileStyle, type TileStyle } from './tileStyle';

/**
 * The Desktop's tile style and its setter, through the shell partition of
 * the realm's prefs hub (re-renders when it changes anywhere).
 *
 * @returns The style ('cards' until one is chosen) and a setter that records a new one.
 */
export function useTileStyle(): [TileStyle, (s: TileStyle) => void] {
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const value = usePref(prefs, 'desktopTiles');
	const set = useCallback((s: TileStyle) => writeTileStyle(prefs, s), [prefs]);
	return [tileStyleOf(value), set];
}
