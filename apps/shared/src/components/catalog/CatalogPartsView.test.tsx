// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The signed-in Catalog page's body, rendered without effects.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { AppManifestEntry } from 'shell';

import { CatalogParts, nothingToAddLine, partsLabel, resultsLine, showsPrice, type ICatalogPartsProps } from './CatalogPartsView';
import { catalogActionLabel } from './catalogAction';
import type { Shelf } from './catalogParts';
import { SHELL_PALETTE } from './palette';

/**
 * A catalog entry: a free app off the Desktop.
 *
 * @param id - The entry id.
 * @param fields - Fields over the defaults.
 * @returns The entry.
 */
const entry = (id: string, fields: Record<string, unknown> = {}): AppManifestEntry =>
	({ id, moduleId: id.replace('.', '_'), name: id.split('.')[1], description: 'A tool', mode: 'free', appStatus: 'free', onDesktop: false, ...fields }) as AppManifestEntry;

const admin = { organization: { name: 'Acme Tools', developerId: 'acme', permissions: ['org.admin'] }, apps: [] };

/**
 * The page's markup.
 *
 * @param entries - The entries.
 * @param more - Props over the defaults.
 * @returns The rendered markup.
 */
function render(entries: AppManifestEntry[], more: Partial<ICatalogPartsProps> = {}): string {
	return renderToStaticMarkup(
		<CatalogParts
			t={SHELL_PALETTE}
			entries={entries}
			identity={admin}
			isMobile={false}
			shelf="all"
			onShelfChange={() => {}}
			kept={new Set()}
			ownDeveloperId="acme"
			workspaceName="Acme Tools"
			onOpen={() => {}}
			getCtaLabel={(app) => catalogActionLabel(app, admin)}
			onCta={() => {}}
			query=""
			onQueryChange={() => {}}
			{...more}
		/>,
	);
}

test('the page shows the switch, Made here, Start here, the list and the owned fold', () => {
	const html = render([
		entry('acme.notes'),
		entry('zeta.alpha'),
		entry('zeta.beta'),
		entry('zeta.bot', { kind: 'pipe' }),
		entry('zeta.gamma', { onDesktop: true }),
		entry('zeta.delta', { onDesktop: true }),
	]);
	assert.match(html, /role="tablist" aria-label="Show"/);
	for (const word of ['All', 'Apps', 'Agents']) assert.match(html, new RegExp(`role="tab"[^>]*>${word}</button>`));
	assert.match(html, /aria-selected="true"[^>]*>All</);
	assert.match(html, /role="tabpanel"/);
	assert.match(html, />Made here<\/h2><p[^>]*>Acme Tools<\/p>/);
	assert.match(html, />Start here<\/h2>/);
	assert.match(html, />Ready to use\. Nothing to connect\.</);
	assert.match(html, /2 already on your Desktop\./);
	assert.match(html, /aria-expanded="false"[^>]*>Show<\/button>/);
	// The add reads "Add", never the store's "Get App"
	assert.match(html, />Add<\/button>/);
	assert.doesNotMatch(html, /Get App|Get Agent/);
	// No counts on a heading
	assert.doesNotMatch(html, /Made here \(|Start here \(/);
});

test('with nothing to add, the page says so', () => {
	const owned = [entry('zeta.a', { onDesktop: true })];
	assert.match(render(owned), />Everything is already on your Desktop\.</);
	assert.match(render([]), />Nothing to add right now\.</);
	assert.match(render(owned, { shelf: 'apps' }), />Everything on Apps is already on your Desktop\.</);
	assert.match(render([], { shelf: 'agents' }), />Nothing on Agents to add right now\.</);
});

test('nothingToAddLine and partsLabel words', () => {
	const cases: [Shelf, boolean, string][] = [
		['all', true, 'Everything is already on your Desktop.'],
		['all', false, 'Nothing to add right now.'],
		['apps', true, 'Everything on Apps is already on your Desktop.'],
		['agents', false, 'Nothing on Agents to add right now.'],
	];
	for (const [shelf, owned, line] of cases) assert.equal(nothingToAddLine(shelf, owned), line);
	assert.equal(partsLabel('Get App'), 'Add');
	assert.equal(partsLabel('Get Agent'), 'Add');
	assert.equal(partsLabel('Open'), 'Open');
	assert.equal(partsLabel('Needs a plan'), 'Needs a plan');
});

test('the search field sits on the switch row', () => {
	const html = render([entry('zeta.alpha')]);
	assert.match(html, /<input[^>]*type="search"/);
	assert.match(html, /placeholder="Search apps and agents"/);
	assert.match(html, /aria-label="Search the Catalog: apps and agents"/);
	// The clear button shows only while there is text
	assert.doesNotMatch(html, /aria-label="Clear search"/);
	assert.match(render([entry('zeta.alpha')], { query: 'al' }), /aria-label="Clear search"/);
});

test('a query shows its results in place of the parts', () => {
	const html = render([entry('zeta.alpha'), entry('zeta.beta'), entry('zeta.alpine', { onDesktop: true })], { query: 'alp' });
	assert.match(html, />On your Desktop<\/h2>/);
	assert.match(html, />In the Catalog<\/h2>/);
	assert.match(html, /aria-live="polite"[^>]*>2 results</);
	assert.doesNotMatch(html, /Start here|beta/);
	const one = render([entry('zeta.alpha'), entry('zeta.beta')], { query: 'beta' });
	assert.match(one, /aria-live="polite"[^>]*>1 result</);
	// A heading shows only over a non-empty list
	assert.doesNotMatch(one, /On your Desktop/);
});

test('nothing found: the line, Clear search and a start', () => {
	const html = render([entry('zeta.alpha'), entry('zeta.beta')], { query: 'zz' });
	assert.match(html, /Nothing matches \u201czz\u201d\./);
	assert.match(html, /Try another word, or start with one of these\./);
	assert.match(html, />Clear search<\/button>/);
	assert.match(html, /aria-live="polite"[^>]*>Nothing matches</);
	// Start here's tiles
	assert.match(html, /aria-label="Show details for alpha"/);
	assert.equal(resultsLine(0), 'Nothing matches');
	assert.equal(resultsLine(1), '1 result');
	assert.equal(resultsLine(3), '3 results');
});

test("a paid row's button is its price, never Subscribe or Request permission", () => {
	const prices = [{ amountCents: 1200, currency: 'usd', interval: 'month' }];
	const app = entry('zeta.pro', { mode: 'subscription', appStatus: 'unsubscribed', appPrices: prices });
	// An admin would subscribe
	assert.ok(showsPrice(app, admin));
	const html = render([app]);
	assert.match(html, />\$12 a month<\/button>/);
	assert.doesNotMatch(html, /Subscribe|Request permission/);
	// A member would ask the workspace, even with a request already open
	const member = { organization: { name: 'Acme Tools', permissions: [] }, desktopLayout: { push: true }, apps: [] };
	assert.ok(showsPrice(app, member));
	const asMember = render([app], { identity: member, getCtaLabel: (a) => catalogActionLabel(a, member, '2026-12-01T00:00:00Z') });
	assert.match(asMember, />\$12 a month<\/button>/);
	assert.doesNotMatch(asMember, /Subscribe|Request permission|Requested/);
	// No prices sent: Paid
	assert.match(render([entry('zeta.pro', { mode: 'subscription', appStatus: 'unsubscribed' })]), />Paid<\/button>/);
	// A free row keeps its action
	assert.ok(!showsPrice(entry('zeta.alpha'), admin));
});
