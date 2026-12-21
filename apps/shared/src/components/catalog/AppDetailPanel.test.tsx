// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in
// all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
// =============================================================================

// A store listing's README in the catalog's detail panel: a third party wrote
// it, so its images load only from our artifact store or inline. The
// panel draws with the host's palette (the public store page hands GTM's), so
// it keeps its own renderer and takes the rule from the shell
// (readmeImageAllowed). Rendered without effects, the panel shows the entry's
// description through that same renderer.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { AppManifestEntry } from 'shell';

import { AppDetailPanel } from './AppDetailPanel';
import { ListingNotFound } from './ListingNotFound';
import { SHELL_PALETTE } from './palette';

/**
 * The README section of the panel, open on an entry whose description is
 * `markdown`. The header above it shows the description as escaped text too,
 * so the assertions read the rendered section only.
 */
function panelReadme(markdown: string): string {
	const app = { id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', description: markdown } as AppManifestEntry;
	const html = renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Add" onCta={() => {}} />);
	const start = html.indexOf('Description</h3>');
	assert.ok(start >= 0, 'the README section renders');
	return html.slice(start);
}

test('a remote README image shows as its alt text; an artifact image renders', () => {
	const html = panelReadme('![remote](https://tracker.example/p.png)\n\n![shot](/apps/acme.brandy/v1/shot.png)\n\n![inline](data:image/png;base64,QUJD)');
	assert.doesNotMatch(html, /tracker\.example/);
	assert.match(html, /<span\b[^>]*title="Image not loaded"[^>]*>remote<\/span>/);
	assert.match(html, /<img\b[^>]*src="\/apps\/acme\.brandy\/v1\/shot\.png"/);
	// This renderer's sanitize schema drops a data: source (as it always has), so an inline
	// image shows as its alt text here; nothing is fetched either way
	assert.match(html, /<span\b[^>]*title="Image not loaded"[^>]*>inline<\/span>/);
	assert.equal((html.match(/<img\b/g) ?? []).length, 1);
});

test('a <picture> with a remote srcset falls back to its checked <img>', () => {
	const html = panelReadme('<picture><source srcset="https://tracker.example/a.webp"><img src="/apps/acme.brandy/v1/a.png" alt="pic"></picture>');
	assert.doesNotMatch(html, /<source\b|srcset|tracker\.example/i);
	assert.match(html, /<img\b[^>]*src="\/apps\/acme\.brandy\/v1\/a\.png"/);
});

test('an image path that climbs out of /apps/ is refused', () => {
	const html = panelReadme('![escape](/apps/../x.png)');
	assert.doesNotMatch(html, /<img\b/);
	assert.match(html, />escape<\/span>/);
});

test("a raw <img> whose path hides another host behind a tab is refused, not fetched from that host", () => {
	// The parser drops the tab and reads //tracker.example as the host; the browser would fetch from it
	const html = panelReadme('<img src="/\t/tracker.example/apps/p.png" alt="tab">');
	assert.doesNotMatch(html, /<img\b/);
	assert.doesNotMatch(html, /tracker\.example/);
	assert.match(html, />tab<\/span>/);
});

test('an open request offers Cancel request under the action; without one it is not there', () => {
	const app = { id: 'pub.paid', moduleId: 'pub_paid', name: 'Paid App', description: '' } as AppManifestEntry;
	const panel = (onCancelRequest?: () => void) =>
		renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Requested · 20 Dec" onCta={() => {}} onCancelRequest={onCancelRequest} />);
	assert.match(panel(() => {}), />Cancel request<\/button>/);
	assert.doesNotMatch(panel(), /Cancel request/);
});

test('an open request draws its action quiet and disabled, with a check; a live action stays a pointer', () => {
	const app = { id: 'pub.paid', moduleId: 'pub_paid', name: 'Paid App', description: '' } as AppManifestEntry;
	const cta = (quiet: boolean) => {
		const html = renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel={quiet ? 'Requested · 20 Dec' : 'Request permission'} onCta={() => {}} ctaQuiet={quiet} />);
		const at = html.indexOf(quiet ? 'Requested' : 'Request permission');
		return html.slice(html.lastIndexOf('<button', at), at);
	};
	assert.match(cta(true), /disabled=""/);
	assert.match(cta(true), /aria-disabled="true"/);
	assert.match(cta(true), /cursor:default/);
	assert.match(cta(true), /<svg/);
	assert.doesNotMatch(cta(false), /disabled/);
	assert.match(cta(false), /cursor:pointer/);
});

test('the listing hero wraps, so its text can take a line under the icon on a phone', () => {
	const app = { id: 'pub.paid', moduleId: 'pub_paid', name: 'Paid App', description: '' } as AppManifestEntry;
	const html = renderToStaticMarkup(<AppDetailPanel variant="page" isMobile t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Add" onCta={() => {}} />);
	assert.match(html, /flex-wrap:wrap/);
	assert.match(html, /flex:1 1 220px;min-width:0/);
});

/** The whole panel, open on a neutral entry with `fields` over it. */
function panelHtml(fields: Partial<AppManifestEntry> & { publisherName?: string }): string {
	const app = { id: 'acme.brandy', moduleId: 'acme_brandy', name: 'Brandy', description: 'Notes.', ...fields } as AppManifestEntry;
	return renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Add" onCta={() => {}} />);
}

test('the publisher line shows the public name and, small, the developer id', () => {
	const html = panelHtml({ publisherName: 'Acme Tools', publisher: 'acme' });
	assert.match(html, /<span\b[^>]*>Acme Tools<\/span> <span\b[^>]*>acme<\/span>/);
	assert.doesNotMatch(html, /DEVELOPER/);
});

test('without a public name the publisher line shows the developer id once', () => {
	const html = panelHtml({ id: 'zeta.notes', moduleId: 'zeta_notes', publisher: 'zeta' });
	assert.equal((html.match(/>zeta</g) ?? []).length, 1);
	assert.doesNotMatch(html, /DEVELOPER|Unknown/);
});

/** The panel as the drawer or the listing page, open on a neutral entry with `fields` over it. */
function variantHtml(variant: 'drawer' | 'page', fields: Partial<AppManifestEntry> = {}, more: Record<string, unknown> = {}): string {
	const app = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', description: 'Talk.', publisher: 'acme', ...fields } as AppManifestEntry;
	return renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Add" onCta={() => {}} variant={variant} {...more} />);
}

test('the listing page has no backdrop and no cost stat; the drawer keeps both', () => {
	const costPer1k = { tokens: 1200, cents: 3, period: 202611 };
	const drawer = variantHtml('drawer', { costPer1k });
	assert.match(drawer, /rgba\(0,0,0,0\.30\)/);
	assert.match(drawer, /position:fixed/);
	assert.match(drawer, /Cost per 1,000 requests/);
	const page = variantHtml('page', { costPer1k });
	assert.doesNotMatch(page, /rgba\(0,0,0,0\.30\)/);
	assert.doesNotMatch(page, /position:fixed/);
	assert.doesNotMatch(page, /Cost per 1,000 requests/);
	assert.match(page, /max-width:944px/);
	assert.match(page, /<h1[^>]*tabindex="-1"/);
	assert.match(page, /Back/);
});

test('a listing address the catalog does not hold says so and leads back to the Catalog', () => {
	const html = renderToStaticMarkup(<ListingNotFound t={SHELL_PALETTE} onBack={() => {}} />);
	assert.match(html, />Not in the Catalog</);
	assert.match(html, /Nothing you can open lives at this address\./);
	assert.match(html, /Go to the Catalog/);
});

test('the price line draws each part unbroken, with a dot between parts', () => {
	const appPrices = [{ amountCents: 1200, currency: 'usd', interval: 'month' }];
	const html = variantHtml('drawer', { mode: 'subscription', appStatus: 'unsubscribed', appPrices } as Partial<AppManifestEntry>, { workspaceName: 'Acme Tools' });
	assert.match(html, /<span style="white-space:nowrap;[^"]*font-weight:600">\$12 a month<\/span><span aria-hidden="true"> · <\/span><span style="white-space:nowrap">Billed to Acme Tools<\/span>/);
	assert.match(html, /Sold by RocketRide on behalf of acme\./);
	assert.doesNotMatch(html, />Subscription</);
	const free = variantHtml('drawer');
	assert.match(free, /<span style="white-space:nowrap;[^"]*">Free<\/span>/);
	assert.doesNotMatch(free, /Sold by/);
});

test('the listing page ends with About the publisher; the drawer has none of it', () => {
	const fields = { publisherName: 'Acme Tools', links: { Support: 'https://acme.example/help' } } as Partial<AppManifestEntry>;
	const page = variantHtml('page', fields, { reportTo: 'reports@example.com', viewerDeveloperId: 'zeta' });
	assert.match(page, />About the publisher</);
	assert.match(page, />Developer id acme</);
	assert.match(page, /<a href="https:\/\/acme\.example\/help"[^>]*target="_blank" rel="noopener noreferrer"[^>]*>Get help<\/a>/);
	assert.match(page, /<a href="mailto:reports@example\.com\?subject=[^"]*" title="Opens an email to reports@example\.com"[^>]*>Report this listing<\/a>/);
	// No report address from the host: no report link
	assert.doesNotMatch(variantHtml('page', fields), /Report this listing/);
	// The viewer's own workspace's listing: no report link
	assert.doesNotMatch(variantHtml('page', fields, { reportTo: 'reports@example.com', viewerDeveloperId: 'acme' }), /Report this listing/);
	// No support link: no Get help
	assert.doesNotMatch(variantHtml('page', { publisherName: 'Acme Tools' } as Partial<AppManifestEntry>), /Get help/);
	const drawer = variantHtml('drawer', fields, { reportTo: 'reports@example.com', viewerDeveloperId: 'zeta' });
	assert.doesNotMatch(drawer, /About the publisher|Developer id|Get help|Report this listing/);
});
