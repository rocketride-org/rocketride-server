// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// CATALOG PREFS: what the Catalog page remembers, per workspace
// =============================================================================
//
// Whether the line under the title is closed, and whether Made here shows
// all its rows. Both live in the shell's own prefs partition, beside the
// Desktop's tile style, so they follow the account to every device.

import { useCallback, useMemo } from 'react';
import { getShellApi, SHELL_PARTITION } from 'shell';
import type { ShellPrefsMap } from 'shell';

// Shell runtime access flows through the single curated contract accessor.
const { ConnectionManager, realmPrefsHub, typedPrefs, usePref } = getShellApi();

/** What the Catalog page remembers. */
export interface ICatalogPrefs {
	/** True once the line under the title was closed. */
	introClosed: boolean;
	/** Closes or reopens the line. */
	setIntroClosed: (closed: boolean) => void;
	/** True while Made here shows all its rows. */
	madeHereOpen: boolean;
	/** Shows all of Made here, or only its first rows. */
	setMadeHereOpen: (open: boolean) => void;
}

/**
 * The Catalog page's remembered choices, live (re-renders when they change anywhere).
 *
 * @returns The choices and their setters.
 */
export function useCatalogPrefs(): ICatalogPrefs {
	const prefs = useMemo(() => typedPrefs<ShellPrefsMap>(realmPrefsHub(ConnectionManager.getInstance()).partition(SHELL_PARTITION)), []);
	const introClosed = usePref(prefs, 'catalogIntroClosed') === true;
	const madeHereOpen = usePref(prefs, 'catalogMadeHereOpen') === true;
	const setIntroClosed = useCallback((closed: boolean) => prefs.set('catalogIntroClosed', closed), [prefs]);
	const setMadeHereOpen = useCallback((open: boolean) => prefs.set('catalogMadeHereOpen', open), [prefs]);
	return { introClosed, setIntroClosed, madeHereOpen, setMadeHereOpen };
}
