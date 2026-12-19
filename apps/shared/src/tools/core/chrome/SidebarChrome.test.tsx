// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// A pinned RocketRide dev tool's tab body: the tool's own sidebar, or the
// plan-required state when the server does not serve the tool to the org. The
// account comes from the host when it passes one (the VS Code sidebar mounts
// the chrome outside the shell's identity context, where useAuthUser answers
// null), else from the shell's identity. The publisher org is never locked
// out of its own tools.

import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { SidebarChrome } from './SidebarChrome';
import type { ISidebarChromeProps } from './SidebarChrome';

/** The shell identity a test installs for the stub's useAuthUser (none by default). */
const g = globalThis as { __shellTestAuthUser?: unknown };
afterEach(() => {
	delete g.__shellTestAuthUser;
});

/**
 * A sign-in reply on a server that sells plans.
 *
 * @param status - The platform plan's subscription status ('' for no plan).
 * @param developerId - The org's developer id.
 * @returns The reply's fields the chrome reads.
 */
const account = (status: string, developerId = 'acme') => ({
	platformPlan: { appId: 'rocketride.platform', status, plan: status ? 'builder' : null },
	organization: { developerId, permissions: [] as string[] },
	apps: [],
});

/**
 * The chrome with one pinned RocketRide dev tool, its tab selected.
 *
 * @param extra - Further props (the host's account).
 * @returns The rendered markup.
 */
function render(extra: Partial<ISidebarChromeProps> = {}): string {
	const toolTabs = {
		tools: [{ id: 'rocketride.monitor', name: 'Monitor', iconUrl: '/icon.svg' }],
		onOpenTool: () => {},
		onShowTool: () => {},
		onRemoveTool: () => {},
		renderToolPanel: () => <div>MONITOR SIDEBAR</div>,
	};
	return renderToStaticMarkup(<SidebarChrome items={[]} toolTabs={toolTabs} sidebarMode="tool:rocketride.monitor" {...extra} />);
}

test("the host's account locks a RocketRide dev tool for an org without a plan, with no shell identity", () => {
	const html = render({ account: account('') });
	assert.match(html, /Monitor needs a plan/);
	assert.doesNotMatch(html, /MONITOR SIDEBAR/);
	// Only an org admin is offered the plan, from the host account's permissions too
	assert.doesNotMatch(html, /Choose a plan/);
	const admin = { ...account(''), organization: { developerId: 'acme', permissions: ['org.admin'] } };
	assert.match(render({ account: admin, onChoosePlan: () => {} }), /Choose a plan/);
});

test("the host's account serves the tool while the org holds a plan", () => {
	assert.match(render({ account: account('active') }), /MONITOR SIDEBAR/);
});

test('the publisher org is served its own dev tool without a plan', () => {
	// From the shell's identity (rocket-ui) and from a host's account (VS Code) alike
	g.__shellTestAuthUser = account('', 'rocketride');
	const html = render();
	assert.match(html, /MONITOR SIDEBAR/);
	assert.doesNotMatch(html, /needs a plan/);
	assert.match(render({ account: account('', 'rocketride') }), /MONITOR SIDEBAR/);
});

test("the sign-in reply's own served status for the tool decides", () => {
	const served = { ...account(''), apps: [{ id: 'rocketride.monitor', mode: 'free', appStatus: 'free' }] };
	g.__shellTestAuthUser = served;
	assert.match(render(), /MONITOR SIDEBAR/);
	assert.match(render({ account: served }), /MONITOR SIDEBAR/);
});

test('a server that sells no plans (no platformPlan) locks nothing, and no account locks nothing', () => {
	assert.match(render({ account: { organization: { developerId: 'acme', permissions: [] }, apps: [] } }), /MONITOR SIDEBAR/);
	assert.match(render({ account: null }), /MONITOR SIDEBAR/);
	assert.match(render(), /MONITOR SIDEBAR/);
});

test("without a host account the shell's identity is read", () => {
	g.__shellTestAuthUser = account('');
	assert.match(render(), /Monitor needs a plan/);
	// A host account, even null (signed out in that realm), stands in for it
	assert.match(render({ account: null }), /MONITOR SIDEBAR/);
});
