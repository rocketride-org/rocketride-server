// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// ABOUT THE PUBLISHER: the listing page's last section
// =============================================================================

import React, { type CSSProperties } from 'react';
import type { ICatalogPalette } from './palette';
import { isPublicListing, reportHref, showsReport, supportLinkOf } from './aboutPublisher';
import { publisherOf, type ListingEntry } from './listingPublisher';

interface AboutPublisherProps {
	/** The colours the panel draws with. */
	t: ICatalogPalette;
	/** The listing's entry. */
	entry: ListingEntry;
	/** Where reports go; absent = no "Report this listing". */
	reportTo?: string;
	/** The viewer's workspace's developer id: its own listings offer no report. */
	viewerDeveloperId?: string;
	/** True on a narrow screen: each link is a line at least 44px tall. */
	isMobile?: boolean;
}

/**
 * About the publisher: the workspace's public name and developer id, then,
 * on a public listing, "Get help" when there is a support link and "Report
 * this listing" when the host gives a report address. Plain text and plain
 * links: no person, nothing that opens a profile. Raw elements with the
 * panel's palette, as the panel draws.
 *
 * @returns The section, or null when the entry names no publisher.
 */
export function AboutPublisher({ t, entry, reportTo, viewerDeveloperId, isMobile = false }: AboutPublisherProps): React.ReactElement | null {
	const publisher = publisherOf(entry);
	if (!publisher) return null;
	const isPublic = isPublicListing(entry);
	const support = isPublic ? supportLinkOf(entry) : null;
	const report = isPublic && reportTo && showsReport(entry, viewerDeveloperId) ? { href: reportHref(entry, reportTo), title: `Opens an email to ${reportTo}` } : null;
	const line: CSSProperties = { display: 'flex', alignItems: 'center', flexWrap: 'wrap', minHeight: isMobile ? 44 : undefined, margin: '8px 0 0', fontSize: 14 };
	const link: CSSProperties = { color: t.accent, textDecoration: 'none', fontWeight: 600 };
	const external = support !== null && /^https:/i.test(support.href);

	return (
		<div style={{ padding: '0 28px 48px' }}>
			<h3 style={{ margin: '0 0 12px', fontSize: 13, fontWeight: 700, color: t.textSec, textTransform: 'uppercase', letterSpacing: 0.6 }}>
				About the publisher
			</h3>
			<div style={{ fontSize: 14, fontWeight: 600, color: t.textPri }}>{publisher.name}</div>
			{publisher.developerId !== publisher.name && <div style={{ margin: '2px 0 0', fontSize: 12, color: t.textMuted }}>Developer id {publisher.developerId}</div>}
			{support && (
				<div style={line}>
					<a href={support.href} style={link} target={external ? '_blank' : undefined} rel={external ? 'noopener noreferrer' : undefined}>
						Get help
					</a>
					<span style={{ margin: '0 0 0 8px', color: t.textMuted }}>{support.text}</span>
				</div>
			)}
			{report && (
				<div style={line}>
					<a href={report.href} title={report.title} style={link}>
						Report this listing
					</a>
				</div>
			)}
		</div>
	);
}
