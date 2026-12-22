// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The listing page's "About the publisher": who published it, where to get
 * help, and how to report it. Pure: no React, no DOM.
 */

import { publisherOf, ROCKETRIDE_DEVELOPER_ID, type ListingEntry } from './listingPublisher';

// =============================================================================
// CONSTANTS
// =============================================================================

/** Where RocketRide's own entries get help. */
const ROCKETRIDE_SUPPORT = 'https://rocketride.ai/support';

/** The link labels that name a support link. */
const SUPPORT_LABELS = ['support', 'help'];

// =============================================================================
// HELPERS
// =============================================================================

/**
 * Whether a link may be shown: only `https:` and `mailto:` addresses.
 *
 * @param href - The link's address.
 * @returns True for an `https:` or `mailto:` address.
 */
function safeLink(href: string): boolean {
	return /^(https:\/\/|mailto:)\S+$/i.test(href.trim());
}

/**
 * A link's address as the line shows it: without `mailto:` (and its query)
 * or `https://`.
 *
 * @param href - The link's address.
 * @returns The address shown.
 */
function linkText(href: string): string {
	return href.trim().replace(/^mailto:/i, '').replace(/^https:\/\//i, '').replace(/\?.*$/, '');
}

// =============================================================================
// ABOUT THE PUBLISHER
// =============================================================================

/**
 * Whether the entry is a public listing (the store's, not a workspace's, a
 * team's or the viewer's own).
 *
 * @param e - The catalog entry.
 * @returns True for a public listing.
 */
export function isPublicListing(e: ListingEntry): boolean {
	return e.rung ? e.rung === 'public' : e.public !== false;
}

/**
 * Where the entry's publisher gives help: a link labelled "support" or
 * "help", else the first `mailto:` link; RocketRide's own entries use
 * RocketRide's support page. Only `https:` and `mailto:` addresses are used.
 *
 * @param e - The catalog entry.
 * @returns The link and the address shown, or null when there is none.
 */
export function supportLinkOf(e: ListingEntry): { href: string; text: string } | null {
	const links = Object.entries(e.links ?? {}).filter(([, href]) => typeof href === 'string' && safeLink(href));
	const labelled = links.find(([label]) => SUPPORT_LABELS.includes(label.trim().toLowerCase()));
	const mail = links.find(([, href]) => /^mailto:/i.test(href.trim()));
	const href = (labelled ?? mail)?.[1].trim() ?? (publisherOf(e)?.developerId === ROCKETRIDE_DEVELOPER_ID ? ROCKETRIDE_SUPPORT : null);
	return href ? { href, text: linkText(href) } : null;
}

/**
 * The address of an email that reports the listing, its subject and body
 * filled in.
 *
 * @param e - The catalog entry.
 * @param to - The address reports go to.
 * @returns A `mailto:` address.
 */
export function reportHref(e: ListingEntry, to: string): string {
	const publisher = publisherOf(e);
	const listing = `${e.name} (${e.id})`;
	const body = [
		`Listing: ${listing}`,
		`Publisher: ${publisher?.name ?? ''} (${publisher?.developerId ?? ''})`,
		'',
		'What is wrong:',
		'',
		'',
		'Your name:',
		'',
		'I believe this report is accurate and complete.',
	].join('\n');
	return `mailto:${to}?subject=${encodeURIComponent(`Report: ${listing}`)}&body=${encodeURIComponent(body)}`;
}

/**
 * Whether the listing offers "Report this listing": a public listing that is
 * not RocketRide's and not the viewer's own workspace's.
 *
 * @param e - The catalog entry.
 * @param viewerDeveloperId - The viewer's workspace's developer id, if it has one.
 * @returns True when the report link shows.
 */
export function showsReport(e: ListingEntry, viewerDeveloperId?: string): boolean {
	const developerId = publisherOf(e)?.developerId;
	return isPublicListing(e) && developerId !== ROCKETRIDE_DEVELOPER_ID && developerId !== viewerDeveloperId;
}

/**
 * The links under About the publisher: "Get help" on a public listing with a
 * support link, and "Report this listing" once the host gives a report
 * address (not on RocketRide's own or the viewer's own listings).
 *
 * @param e - The catalog entry.
 * @param opts - Where reports go, and the viewer's workspace's developer id.
 * @returns The links; each null when it does not show.
 */
export function aboutPublisherFor(
	e: ListingEntry,
	opts: { reportTo?: string; viewerDeveloperId?: string },
): { support: { href: string; text: string; external: boolean } | null; report: { href: string; title: string } | null } {
	const isPublic = isPublicListing(e);
	const link = isPublic ? supportLinkOf(e) : null;
	const support = link ? { ...link, external: /^https:/i.test(link.href) } : null;
	const report = isPublic && opts.reportTo && showsReport(e, opts.viewerDeveloperId) ? { href: reportHref(e, opts.reportTo), title: `Opens an email to ${opts.reportTo}` } : null;
	return { support, report };
}
