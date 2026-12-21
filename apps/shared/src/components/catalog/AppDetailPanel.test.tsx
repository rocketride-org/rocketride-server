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

/** The panel open on a neutral entry with `fields` over it, as the drawer unless `more` says otherwise. */
function panelHtml(fields: Partial<AppManifestEntry> & { publisherName?: string } = {}, more: Record<string, unknown> = {}): string {
	const app = { id: 'acme.chat', moduleId: 'acme_chat', name: 'Chat', description: 'Talk.', publisher: 'acme', ...fields } as AppManifestEntry;
	return renderToStaticMarkup(<AppDetailPanel t={SHELL_PALETTE} app={app} open onClose={() => {}} ctaLabel="Add" onCta={() => {}} {...more} />);
}

test('an open request draws its action disabled with Cancel request under it; a live action has neither', () => {
	const open = panelHtml({}, { ctaLabel: 'Requested · 20 Dec', ctaQuiet: true, onCancelRequest: () => {} });
	assert.match(open, /<button\b[^>]*disabled=""[^>]*>(?:(?!<\/button>).)*Requested · 20 Dec/);
	assert.match(open, />Cancel request<\/button>/);
	const live = panelHtml({}, { ctaLabel: 'Request permission' });
	assert.doesNotMatch(live, /disabled=""|Cancel request/);
});

test('the publisher line shows the public name and the developer id, or the id once', () => {
	assert.match(panelHtml({ publisherName: 'Acme Tools' }), />Acme Tools<\/span> <span\b[^>]*>acme<\/span>/);
	assert.equal((panelHtml({ id: 'zeta.notes', publisher: 'zeta' }).match(/>zeta</g) ?? []).length, 1);
});

test('the listing page has no cost stat and ends with About the publisher; the drawer is the reverse', () => {
	const fields = { costPer1k: { tokens: 1200, cents: 3, period: 202611 }, publisherName: 'Acme Tools' } as Partial<AppManifestEntry>;
	const more = { reportTo: 'reports@example.com', viewerDeveloperId: 'zeta' };
	const page = panelHtml(fields, { ...more, variant: 'page' });
	assert.doesNotMatch(page, /Cost per 1,000 requests/);
	assert.match(page, />About the publisher</);
	assert.match(page, />Report this listing<\/a>/);
	const drawer = panelHtml(fields, { ...more, variant: 'drawer' });
	assert.match(drawer, /Cost per 1,000 requests/);
	assert.doesNotMatch(drawer, /About the publisher|Report this listing/);
});
