// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// SETTINGS SECTION SOURCES — rich sections by registration, not discovery
// =============================================================================
//
// The rich-section twin of settingsContributions.ts. A schema contribution is
// static data; a RICH section (a self-managed pane) often is not: its nav
// entries follow live data (one entry per agent, a problem count per entry).
// So a realm registers a SOURCE: something that answers its current sections
// and says when they change. SettingsPage merges every registered source's
// sections beside the host's own `extraSections`, in both hosts, so a pane
// built outside the shell (in shared, bundled by an app) reaches the cloud's
// shell-owned Settings overlay the same way it reaches VS Code's tab.
//
// Sources are subscribed only while a SettingsPage is mounted: a source may
// start loading its data on its first subscriber and stop listening on its
// last, so a closed Settings page costs nothing.
//
// Per-realm module state, like the contribution registry: each realm
// registers what IT serves.
// =============================================================================

import type { SettingsRichSection } from '../../providers/SettingsProvider';

// =============================================================================
// TYPES
// =============================================================================

/** A registered source of rich settings sections. */
export interface SettingsSectionSource {
	/** Stable id; registering the same id again replaces the earlier source. */
	id: string;
	/** The source's sections right now (read again after every change it reports). */
	getSections(): readonly SettingsRichSection[];
	/**
	 * Starts listening for changes to {@link getSections}; called when the
	 * first settings page mounts (or when the source registers while one is
	 * mounted).
	 *
	 * @param onChange - Called whenever the sections change.
	 * @returns Stops listening (the last settings page unmounted, or the source left).
	 */
	subscribe(onChange: () => void): () => void;
}

// =============================================================================
// STATE
// =============================================================================

/** Registered sources, in registration order. */
const sources: SettingsSectionSource[] = [];

/** Settings pages listening right now. */
const listeners = new Set<() => void>();

/** Each attached source's unsubscribe, while pages are listening. */
const detachers = new Map<SettingsSectionSource, () => void>();

/**
 * The token of the live registration of each id. An unregister removes the
 * source only while its own token is here: a later registration of the id,
 * even of the same source object, owns it from then on.
 */
const owners = new Map<string, symbol>();

/** The merged sections, rebuilt lazily after a change. */
let snapshot: readonly SettingsRichSection[] = [];

/** Whether {@link snapshot} must be rebuilt before it is read again. */
let stale = true;

// =============================================================================
// HELPERS
// =============================================================================

/** Marks the merged sections stale and tells every listening page. */
function notify(): void {
	stale = true;
	for (const listener of [...listeners]) listener();
}

/**
 * Starts listening to one source (only while pages listen).
 *
 * @param source - The source to attach.
 */
function attach(source: SettingsSectionSource): void {
	// Never twice: a replace detaches the old instance first
	if (detachers.has(source)) return;
	detachers.set(source, source.subscribe(notify));
}

/**
 * Stops listening to one source.
 *
 * @param source - The source to detach.
 */
function detach(source: SettingsSectionSource): void {
	detachers.get(source)?.();
	detachers.delete(source);
}

// =============================================================================
// API
// =============================================================================

/**
 * Registers a source of rich settings sections. Re-registering an id
 * replaces the previous source (idempotent for module-scope registrations
 * that run again on a remount).
 *
 * @param source - The source.
 * @returns Unregister function: removes the source and its sections, or
 *   nothing once a later registration of the same id replaced this one.
 */
export function registerSettingsSections(source: SettingsSectionSource): () => void {
	// Step 1: replace a source of the same id, or append a new one
	const existing = sources.findIndex((candidate) => candidate.id === source.id);
	if (existing >= 0) {
		detach(sources[existing]);
		sources.splice(existing, 1, source);
	} else {
		sources.push(source);
	}

	// This registration owns the id until another one replaces it
	const { id } = source;
	const token = Symbol(id);
	owners.set(id, token);

	// Step 2: a page already listening hears this source at once
	if (listeners.size > 0) attach(source);
	notify();

	// Step 3: the unregister removes exactly this registration; a replaced
	// one, even by the same source object, no longer owns the id
	return () => {
		if (owners.get(id) !== token) return;
		owners.delete(id);
		const index = sources.indexOf(source);
		if (index < 0) return;
		detach(source);
		sources.splice(index, 1);
		notify();
	};
}

/**
 * Every registered source's sections, merged in registration order. The
 * array is stable between changes (a `useSyncExternalStore` snapshot).
 *
 * @returns The merged sections.
 */
export function getRegisteredSettingsSections(): readonly SettingsRichSection[] {
	// Rebuilt only after a change, so an unchanged read returns the same array
	if (stale) {
		snapshot = sources.flatMap((source) => [...source.getSections()]);
		stale = false;
	}
	return snapshot;
}

/**
 * Subscribes a settings page to section changes. The first subscriber
 * attaches every source; the last one leaving detaches them.
 *
 * @param onChange - Called whenever any source's sections change.
 * @returns Unsubscribe function.
 */
export function onRegisteredSettingsSectionsChanged(onChange: () => void): () => void {
	// The first page attaches the sources; their sections may have moved while nobody listened
	listeners.add(onChange);
	if (listeners.size === 1) {
		stale = true;
		sources.forEach(attach);
	}
	return () => {
		// The last page leaving lets every source go quiet
		listeners.delete(onChange);
		if (listeners.size === 0) sources.forEach(detach);
	};
}
