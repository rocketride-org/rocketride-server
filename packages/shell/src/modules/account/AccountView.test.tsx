// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the team order on the account page: Settings' own
 * Profile pane (the embedded view) shows the team order card, with the Home
 * marker and the arrows, as the tabbed view's Profile tab does; Settings'
 * other panes do not. Run via `./builder shell:test`.
 *
 * The stylesheets the view's imports pull in load as nothing here, as a
 * bundler would load them as CSS, so the view is imported once that is set.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import test, { before } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- the view's props are many; the test gives what it reads
let AccountView: React.FC<any>;
before(async () => {
	AccountView = (await import('./AccountView')).default;
});

const team = (id: string) => ({ id, name: id.toUpperCase(), permissions: [] });
const org = { id: 'o1', name: 'Acme', permissions: [], teams: [team('dev'), team('prod')] };
const profile = { userId: 'u1', displayName: 'Ada', email: 'ada@example.com', organization: org, organizations: [org], defaultOrg: 'o1', teamOrder: ['prod', 'dev'] };

/** The view as Settings draws one of its panes. */
const draw = (embeddedSection: string) => renderToStaticMarkup(<AccountView isConnected profile={profile} authUser={profile} keys={[]} members={[]} teams={[]} teamDetail={null} subscriptions={[]} apps={[]} section="profile" embeddedSection={embeddedSection} onSetTeamOrder={async () => {}} />);

test("Settings' Profile shows the team order, in the person's order with the Home marker", () => {
	const html = draw('profile');
	assert.match(html, /aria-label="PROD, 1st, home team"/);
	assert.ok(html.indexOf('PROD') < html.indexOf('DEV'), 'the teams are drawn in the order the person set');
});

test("Settings' other panes show no team order", () => {
	for (const pane of ['api-keys', 'billing', 'organization']) {
		assert.doesNotMatch(draw(pane), /home team"/, pane);
	}
});
