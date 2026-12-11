// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// usePref - the React view of a typed prefs store
// =============================================================================
//
// Lives apart from prefsStore.ts so that module stays free of React: the
// store, its partitions and its topics are pure and the extension host reads
// them through `shell/core`, which may pull in no React. This hook is the one
// browser-realm member of the prefs seam, so it sits here and reaches the
// barrel the ordinary way.
// =============================================================================

import { useSyncExternalStore } from 'react';

import type { TypedPrefsStore } from './prefsStore';

/**
 * The live value of one preference key (re-renders on store changes).
 *
 * @param store - The owner's typed store view.
 * @param key - The key to follow.
 * @returns The current value, or undefined before hydration / when unset.
 */
export function usePref<M, K extends keyof M & string>(store: TypedPrefsStore<M>, key: K): M[K] | undefined {
	return useSyncExternalStore(
		(cb) => store.subscribe(cb),
		() => store.get(key),
	);
}
