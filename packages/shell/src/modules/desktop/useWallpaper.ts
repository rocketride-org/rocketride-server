// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// useWallpaper: the Desktop's wallpaper, live
// =============================================================================

import { useCallback, useMemo } from 'react';
import { ConnectionManager } from '../../connection/connection';
import { SHELL_PARTITION } from '../../workspace/workspaceStore';
import { realmPrefsHub, typedPrefs } from '../../components/workspace/prefsStore';
import type { ShellPrefsMap } from '../../components/workspace/prefsStore';
import { usePref } from '../../components/workspace/usePref';
import { wallpaperOf } from './wallpapers';

/**
 * The Desktop's wallpaper and its setter, through the shell partition of the
 * realm's prefs hub (re-renders when it changes anywhere).
 *
 * @returns The wallpaper's id (Plain until one is chosen) and a setter that records a new one.
 */
export function useWallpaper(): [string, (id: string) => void] {
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const value = usePref(prefs, 'desktopWallpaper');
	const set = useCallback((id: string) => prefs.set('desktopWallpaper', wallpaperOf(id)), [prefs]);
	return [wallpaperOf(value), set];
}
