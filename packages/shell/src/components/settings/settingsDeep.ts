// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS DEEP: a section's page one level down
// =============================================================================
//
// A section that opens a page of its own (a team's page) says so here, with
// the back arrow's words and what it does; the Settings head band then shows
// the arrow on a wide window too. The page clears it when it goes. Internal
// to the shell: one value per document, with listeners.
// =============================================================================

/** A page one level down: the arrow's label, and the way back up. */
export interface ISettingsDeep {
	/** What the arrow reads as ("Back to Teams"). */
	label: string;
	/** Goes one level up. */
	back: () => void;
	/** The page's own name for the head band, when it has one. */
	title?: string;
}

let deep: ISettingsDeep | null = null;
const listeners = new Set<() => void>();

/**
 * Sets (or clears, with null) the page one level down.
 *
 * @param next - The page, or null.
 */
export function setSettingsDeep(next: ISettingsDeep | null): void {
	if (deep === next) return;
	deep = next;
	listeners.forEach((l) => l());
}

/** @returns The page one level down, or null. */
export function getSettingsDeep(): ISettingsDeep | null {
	return deep;
}

/**
 * Listens for changes.
 *
 * @param listener - Called on each change.
 * @returns Stops listening.
 */
export function onSettingsDeep(listener: () => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}
