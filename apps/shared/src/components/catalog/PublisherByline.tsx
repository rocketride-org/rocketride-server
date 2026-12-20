// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// PUBLISHER BYLINE — the workspace that published a listing
// =============================================================================

import React from 'react';
import type { ICatalogPalette } from './palette';
import { publisherOf, type ListingEntry } from './listingPublisher';

interface PublisherBylineProps {
	/** The colours the panel draws with. */
	t: ICatalogPalette;
	/** The entry whose publisher to show. */
	entry: ListingEntry;
}

/**
 * The publisher line under a listing's description: the workspace's public
 * name, then its developer id, small, when the two differ. Plain text that
 * opens nothing. Raw elements with the panel's palette, as the panel draws.
 *
 * @returns The line, or null when the entry names no publisher.
 */
export function PublisherByline({ t, entry }: PublisherBylineProps): React.ReactElement | null {
	const publisher = publisherOf(entry);
	if (!publisher) return null;
	return (
		<p style={{ margin: '6px 0 0' }}>
			<span style={{ fontSize: 14, fontWeight: 600, color: t.textPri }}>{publisher.name}</span>
			{publisher.name !== publisher.developerId && (
				<>
					{' '}
					<span style={{ fontSize: 12, color: t.textMuted }}>{publisher.developerId}</span>
				</>
			)}
		</p>
	);
}
