// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Rocket Builder's mode: Coder (every module in the sidebar) or Builder (the
 * Agent and Pipelines in the sidebar). The mode changes the sidebar and, in an app
 * document, the App Builder's chrome: Builder shows the preview panel alone
 * (no tab strip, no Preview/Components row, no console). The document tabs
 * and the open documents are the same in both, and the preview stays mounted,
 * so switching closes and reloads nothing.
 *
 * The choice is one key in Rocket Builder's own part of the workspace file,
 * so it is remembered across reloads and follows the person across machines.
 * A workspace that never chose is in Builder mode.
 *
 * Builder mode does not read the sidebar's module list and does not write it:
 * its sidebar is the Agent and Pipelines, whatever Coder mode's list holds
 * (either removed from it included). Switching back finds every module as it
 * was left.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { typedPrefs, usePref, useViewportSize, useWorkspace } from 'shell';
import { appPrefsStore } from '../devtools/devToolPins';

/** Rocket Builder's two modes. */
export type RocketMode = 'coder' | 'builder';

/** The mode's key in the app's prefs partition. */
export const ROCKET_MODE_KEY = 'rocketMode';

/** The shell's COMPACT_BREAKPOINT_PX, which its API does not export: below it the sidebar is a drawer. */
const COMPACT_PX = 1024;

/** The typed view of the one key this module owns. */
interface RocketModePrefs {
	[ROCKET_MODE_KEY]: RocketMode;
}

/**
 * Reads a stored mode. Anything but 'coder' is Builder: an absent key is a
 * workspace that never chose, and Builder is the default.
 *
 * @param raw - The stored value.
 * @returns The mode.
 */
export function rocketModeOf(raw: unknown): RocketMode {
	return raw === 'coder' ? 'coder' : 'builder';
}

/** What {@link useRocketMode} answers. */
export interface RocketModeState {
	/** The mode; meaningful once `ready` is true. */
	mode: RocketMode;
	/** False until the app's prefs have loaded: the mode is not yet known. */
	ready: boolean;
	/** Chooses a mode and saves it. */
	setMode: (mode: RocketMode) => void;
}

/**
 * Rocket Builder's mode, live: every consumer re-renders when it changes.
 *
 * @returns The mode, whether it has loaded, and its setter.
 */
export function useRocketMode(): RocketModeState {
	const { activeAppId } = useWorkspace();
	const store = useMemo(() => typedPrefs<RocketModePrefs>(appPrefsStore(activeAppId)), [activeAppId]);
	const raw = usePref(store, ROCKET_MODE_KEY);

	// The store reads as empty until its first snapshot lands; a rail drawn
	// from that would show one mode's sidebar and then switch to the other's.
	const [readyStore, setReadyStore] = useState<typeof store | null>(null);
	useEffect(() => {
		let current = true;
		void store.ready.then(() => {
			if (current) setReadyStore(store);
		});
		return () => {
			current = false;
		};
	}, [store]);

	const setMode = useCallback((mode: RocketMode) => store.set(ROCKET_MODE_KEY, mode), [store]);
	return { mode: rocketModeOf(raw), ready: readyStore === store, setMode };
}

/**
 * Whether Builder's stage layout shows: Builder mode in a window with room for a chat and an app side by side.
 * Where the shell's sidebar is a drawer, Builder keeps the split layout.
 *
 * @returns False in Coder mode.
 */
export function useBuilderLayout(): boolean {
	const { mode } = useRocketMode();
	const { w } = useViewportSize();
	return mode === 'builder' && w >= COMPACT_PX;
}
