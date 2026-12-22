// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// SETTINGS MERGE: the host's sections plus every registered source's
// =============================================================================

/** What the merge needs of a section: its id. */
interface IHasId {
	/** Stable nav id. */
	id: string;
}

/**
 * Merges the host's own sections with the registered ones. A registered
 * section whose id matches a host section takes that section's place (so an
 * app can give a section of its own while it is open, and the host's comes
 * back when the app unregisters); the other registered sections follow, in
 * registration order. A later registered section of the same id wins.
 *
 * @param own - The host's sections (SettingsPage's `extraSections`).
 * @param registered - Every registered source's sections.
 * @returns The sections to list, each id once.
 */
export function mergeSettingsSections<S extends IHasId>(own: readonly S[], registered: readonly S[]): S[] {
	// The last registration of each id is the one shown
	const byId = new Map<string, S>();
	for (const section of registered) byId.set(section.id, section);

	// Host sections keep their place; a registered one of the same id stands in
	const merged: S[] = [];
	const placed = new Set<string>();
	for (const section of own) {
		merged.push(byId.get(section.id) ?? section);
		placed.add(section.id);
	}

	// Then the registered sections the host does not have
	for (const section of registered) {
		if (placed.has(section.id) || byId.get(section.id) !== section) continue;
		merged.push(section);
		placed.add(section.id);
	}
	return merged;
}
