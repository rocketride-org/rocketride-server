// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG Inc.
// =============================================================================

/**
 * What the developer-id gate draws: the claim form for an org admin, the
 * admins' sentence (and no form) for a member, and a neutral loading state
 * with no product UI. Static render under the shell stand-ins
 * (scripts/stub-shell.cjs); the decision the hook follows is proven in
 * developerGateWatch.test.ts. Run via `shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { DeveloperIdGateLoading, DeveloperIdGatePage } from './DeveloperIdGate';

test('an org admin is offered the claim form: the id field and Register', () => {
	const html = renderToStaticMarkup(<DeveloperIdGatePage gate={{ state: 'blocked', canRegister: true, organizationId: 'org-1', organizationName: 'Acme Labs' }} />);
	assert.match(html, /Register your organization(&#x27;|')s developer id/);
	assert.match(html, /set once for the whole organization/);
	assert.match(html, /Acme Labs has no developer id yet/);
	assert.match(html, /nothing runs, deploys or publishes until it is set/);
	assert.match(html, /cannot be changed afterwards/);
	assert.match(html, /placeholder="developer id \(e\.g\. acme_labs\)"/);
	assert.match(html, />Register</);
	// the public name, required, above the id
	assert.equal((html.match(/<input/g) ?? []).length, 2);
	assert.ok(html.indexOf('Public name') < html.indexOf('Developer id'));
});

test('a workspace with a default name and no signed-in account opens with an empty public name, and Register is off', () => {
	const html = renderToStaticMarkup(<DeveloperIdGatePage gate={{ state: 'blocked', canRegister: true, organizationId: 'org-1', organizationName: "Jordan's Workspace" }} />);
	assert.match(html, /<button[^>]*disabled=""[^>]*>Register<\/button>/);
	assert.doesNotMatch(html, /role="alert"/);
	// a personal workspace reads as one
	assert.match(html, /Your workspace has no developer id yet\./);
	assert.match(html, /set once for the whole workspace/);
});

test('a workspace name that is not allowed says why Register is off, before anything is typed', () => {
	const html = renderToStaticMarkup(<DeveloperIdGatePage gate={{ state: 'blocked', canRegister: true, organizationId: 'org-1', organizationName: 'Rocket Ride Studio' }} />);
	assert.match(html, /role="alert"[^>]*>Only RocketRide publishes under that name\./);
});

test('a member is told only an admin can set it, names no one, and is offered no form', () => {
	const html = renderToStaticMarkup(<DeveloperIdGatePage gate={{ state: 'blocked', canRegister: false, organizationId: 'org-1' }} />);
	assert.match(html, /Only an admin of your workspace can set it\./);
	assert.doesNotMatch(html, /<input/);
	assert.doesNotMatch(html, />Register</);
	const named = renderToStaticMarkup(<DeveloperIdGatePage gate={{ state: 'blocked', canRegister: false, organizationId: 'org-1', organizationName: 'Acme Labs' }} />);
	assert.match(named, /Only an admin of your workspace can set it\./);
});

test('the loading state draws a neutral message, and neither the form nor the product', () => {
	const html = renderToStaticMarkup(<DeveloperIdGateLoading />);
	assert.match(html, /Loading your account/);
	assert.doesNotMatch(html, /<input/);
	assert.doesNotMatch(html, /developer id/);
});
