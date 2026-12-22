// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * What each account section reads (AccountProvider's loads). An embedded
 * section opens and refreshes with only the reads its panel draws. No React,
 * no DOM, so a node test covers it.
 */

import type { AccountSection } from './types';

/** One of the account reads the provider makes. */
export type AccountLoad = 'profile' | 'keys' | 'members' | 'teams' | 'billing';

/**
 * The reads a section's panel draws.
 *
 * @param section - The section.
 * @returns The reads it needs.
 */
export function sectionLoads(section: AccountSection): readonly AccountLoad[] {
	switch (section) {
		case 'profile':
		case 'organization':
			return ['profile'];
		case 'billing':
			return ['profile', 'billing'];
		case 'api-keys':
			return ['profile', 'keys', 'teams'];
		case 'teams':
		case 'members':
			return ['profile', 'members', 'teams'];
	}
}
