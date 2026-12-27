// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The publisher of a catalog listing: the pure half of the panel's publisher
 * line.
 *
 * A listing is published by a workspace, never by a person. The line shows
 * the workspace's public name, large, and its developer id, small, as plain
 * text. No React, no DOM, so a node test covers it.
 */

import type { AppManifestEntry } from 'shell';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The developer id of RocketRide's own entries. */
export const ROCKETRIDE_DEVELOPER_ID = 'rocketride';

// =============================================================================
// TYPES
// =============================================================================

/**
 * A catalog entry as the catalog reads it: the shell's manifest entry plus
 * the fields the catalog read adds that the shell contract does not carry
 * yet. If a later contract version adds one of them to `AppManifestEntry`,
 * delete it here.
 */
export type ListingEntry = AppManifestEntry & {
	/** The publishing workspace's public name; absent = show the developer id. */
	publisherName?: string;
	/** The entry's active prices, sent for a subscription or paywall entry. */
	appPrices?: { amountCents: number; currency: string; interval: string; nickname?: string; seats?: number; trialDays?: number }[];
	/** False on an entry that is not in the public store. */
	public?: boolean;
	/** The rung of the walk that reached the viewer (`personal`, `team`, `org`, `public`). */
	rung?: string;
	/** Words the search also matches (an agent's tags). */
	tags?: string[];
	/** The publisher's links, by label (an agent's store block). */
	links?: Record<string, string>;
	/** When the version shown was published, where the read sends it (seconds, or an ISO time). */
	publishedAt?: number | string;
};

/** The publisher as the line draws it. */
export interface ListingPublisher {
	/** The workspace's public name, or the developer id when it has none. */
	name: string;
	/** The workspace's developer id. */
	developerId: string;
}

// =============================================================================
// PUBLISHER
// =============================================================================

/**
 * The publisher of an entry.
 *
 * The developer id is the entry's `publisher`, or the namespace of its id
 * (`acme.brandy` → `acme`) when the entry carries none. The name is
 * `publisherName`, or the developer id when that is absent or blank.
 *
 * @param e - The catalog entry.
 * @returns The name and developer id, or null when the entry names neither.
 */
export function publisherOf(e: ListingEntry): ListingPublisher | null {
	const developerId = (e.publisher ?? '').trim() || (e.id ?? '').split('.')[0].trim();
	const name = e.publisherName?.trim() || developerId;
	if (!name && !developerId) return null;
	return { name, developerId };
}
