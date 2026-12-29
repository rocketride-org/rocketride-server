// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// OPEN APP INFO - ask the Desktop on screen to show an app's Info
// =============================================================================
//
// The bell (and anything else outside the Desktop's own tree) asks for an
// app's Info sheet here; the Desktop on screen answers. With no Desktop
// listening, nothing opens.

/** A listener: returns true when it showed the app. */
type InfoListener = (appId: string) => boolean;

const listeners = new Set<InfoListener>();

/**
 * Follows requests to show an app's Info (the Desktop calls this while it
 * is mounted).
 *
 * @param fn - Shows the app's Info; returns true when it did.
 * @returns Stops following.
 */
export function onOpenAppInfo(fn: InfoListener): () => void {
	listeners.add(fn);
	return () => {
		listeners.delete(fn);
	};
}

/**
 * Asks the Desktop on screen to show an app's Info.
 *
 * @param appId - The app.
 * @returns True when a Desktop showed it.
 */
export function openAppInfo(appId: string): boolean {
	for (const fn of [...listeners]) if (fn(appId)) return true;
	return false;
}
