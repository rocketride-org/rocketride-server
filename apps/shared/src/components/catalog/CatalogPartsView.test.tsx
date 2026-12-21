// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { AppManifestEntry } from 'shell';

import { CatalogParts, type ICatalogPartsProps } from './CatalogPartsView';
import { catalogActionLabel } from './catalogAction';
import { SHELL_PALETTE } from './palette';

const entry = (id: string, fields: Record<string, unknown> = {}): AppManifestEntry =>
	({ id, moduleId: id.replace('.', '_'), name: id.split('.')[1], description: 'A tool', mode: 'free', appStatus: 'free', onDesktop: false, ...fields }) as AppManifestEntry;

const admin = { organization: { name: 'Acme Tools', developerId: 'acme', permissions: ['org.admin'] }, apps: [] };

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

test('the page shows Made here, Start here and the owned fold, with Add and no counts', () => {
	const html = render([entry('acme.notes'), entry('zeta.alpha'), entry('zeta.beta'), entry('zeta.bot', { kind: 'pipe' }), entry('zeta.gamma', { onDesktop: true }), entry('zeta.delta', { onDesktop: true })]);
	assert.match(html, />Made here<\/h2><span[^>]*>Acme Tools<\/span>/);
	assert.match(html, />Start here<\/h2>/);
	assert.match(html, /2 already on your Desktop\./);
	assert.match(html, />Add<\/button>/);
	assert.doesNotMatch(html, /Get App|Get Agent|Made here \(|Start here \(|Clear search/);
});

test('a query shows its results in place of the parts', () => {
	const html = render([entry('zeta.alpha'), entry('zeta.beta'), entry('zeta.alpine', { onDesktop: true })], { query: 'alp' });
	assert.match(html, />On your Desktop<\/h2>/);
	assert.match(html, />In the Catalog<\/h2>/);
	assert.match(html, /aria-live="polite"[^>]*>2 results</);
	assert.match(html, /aria-label="Clear search"/);
	assert.doesNotMatch(html, /Start here|beta/);
	const one = render([entry('zeta.alpha'), entry('zeta.beta')], { query: 'beta' });
	assert.match(one, /aria-live="polite"[^>]*>1 result</);
	assert.doesNotMatch(one, /On your Desktop/);
});

test("a paid row's button is its price, never Subscribe or Request permission", () => {
	const app = entry('zeta.pro', { mode: 'subscription', appStatus: 'unsubscribed', appPrices: [{ amountCents: 1200, currency: 'usd', interval: 'month' }] });
	const html = render([app]);
	assert.match(html, />\$12 a month<\/button>/);
	assert.doesNotMatch(html, /Subscribe|Request permission/);
	// A member with a request already open sees a quiet Requested in its place
	const member = { organization: { name: 'Acme Tools', permissions: [] }, desktopLayout: { push: true }, apps: [] };
	const asMember = render([app], { identity: member, getCtaLabel: (a) => catalogActionLabel(a, member, '2026-12-01T00:00:00Z'), isRequested: () => true });
	assert.match(asMember, /class="rr-dk-ct-act is-asked"[^>]*>.*Requested<\/button>/);
	assert.doesNotMatch(asMember, /\$12 a month<\/button>|Subscribe|Request permission/);
	assert.match(render([entry('zeta.pro', { mode: 'subscription', appStatus: 'unsubscribed' })]), />Paid<\/button>/);
});

test('a Made here row offers Share with... only while the workspace holds its plan', () => {
	const sharer = { organization: { id: 'o1', name: 'Acme Tools', developerId: 'acme', permissions: ['org.admin'], teams: [{ id: 't1', name: 'Team A' }] }, apps: [] };
	const free = entry('acme.notes', { registryVersion: 2 });
	const unpaid = entry('acme.pro', { registryVersion: 1, mode: 'subscription', appStatus: 'unsubscribed', appPrices: [{ amountCents: 1200, currency: 'usd', interval: 'month' }] });
	const html = render([free, unpaid, entry('zeta.alpha', { registryVersion: 1 })], { identity: sharer, getCtaLabel: (a) => catalogActionLabel(a, sharer) });
	assert.match(html, /aria-label="Share notes with" aria-haspopup="menu"[^>]*>Share with\.\.\.<\/button>/);
	assert.match(html, />\$12 a month<\/button>/);
	assert.equal(html.match(/Share with\.\.\./g)?.length, 1);
	assert.match(html, /Apps and agents you can add to your Desktop, or share with your teams\./);
});
