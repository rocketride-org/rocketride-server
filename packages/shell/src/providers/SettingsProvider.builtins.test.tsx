// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

/**
 * SettingsProvider's own import graph registers the Agent Connections group.
 *
 * Every Settings host (the cloud's overlay, VS Code's Settings tab) mounts
 * SettingsProvider, and the group is registered by a module it imports for
 * that alone (`settingsBuiltins`). This loads the provider itself, as a host
 * does, and finds the group registered: no app module loaded, nothing
 * registered by hand. The stylesheets its imports pull in (DataGrid's
 * Tabulator theme) load as nothing here, as a bundler would load them as CSS.
 *
 * Also: on a phone's width the page stacks, with its section nav as one
 * dropdown above the content.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';

// =============================================================================
// FIXTURES
// =============================================================================

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE PROVIDER'S IMPORT
// =============================================================================

test('loading SettingsProvider, as every Settings host does, registers the Agent Connections group at order 25', async () => {
	// Step 1: nothing is registered before the provider loads
	const { getRegisteredSettingsSections } = await import('../components/workspace/settingsSections');
	assert.deepEqual(getRegisteredSettingsSections(), []);

	// Step 2: the provider's own imports register the group
	await import('./SettingsProvider');
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, group: section.group?.label, order: section.order })),
		[{ id: CONNECTIONS_LANDING_SECTION, group: 'Agent Connections', order: 25 }],
	);
});

// =============================================================================
// PHONE WIDTH
// =============================================================================

/** Runs `fn` with a window whose `matchMedia` matches only the phone-width query when `phone`, and nothing otherwise. */
async function withWindow(phone: boolean, fn: () => Promise<void>): Promise<void> {
	const original = Object.getOwnPropertyDescriptor(globalThis, 'window');
	Object.defineProperty(globalThis, 'window', {
		configurable: true,
		value: { matchMedia: (query: string) => ({ matches: phone && query === '(max-width: 639.98px)' }) },
	});
	try {
		await fn();
	} finally {
		if (original) Object.defineProperty(globalThis, 'window', original);
		else delete (globalThis as { window?: unknown }).window;
	}
}

/** Renders the Settings page with an Account group and a Connections group whose member needs attention. */
async function renderSettings(): Promise<string> {
	const { SettingsPage } = await import('./SettingsProvider');
	const extraSections = [
		{ id: 'account:keys', title: 'API Keys', group: { id: 'account', label: 'Account' }, order: 10, render: () => <p>keys pane</p> },
		{ id: 'connections:agent', title: 'Agent', group: { id: 'connections', label: 'Connections' }, order: 20, count: 2, severity: 'error' as const, render: () => <p>agent pane</p> },
	];
	return renderToStaticMarkup(<SettingsPage registry={{ sections: [], schemas: new Map(), defaults: {} }} overrides={{}} updateSetting={() => undefined} extraSections={extraSections} initialSectionId="account:keys" />);
}

test("below a phone's width the section nav is one dropdown, with groups as option groups", () =>
	withWindow(true, async () => {
		const html = await renderSettings();

		// Step 1: no nav column (its rows are role="button"); one dropdown on the open section, then the pane
		assert.doesNotMatch(html, /role="button"/);
		assert.match(html, /<select[^>]*aria-label="Settings section"/);
		assert.match(html, /<optgroup label="Account"><option value="account:keys" selected="">API Keys<\/option><\/optgroup>/);
		assert.match(html, /keys pane/);

		// Step 2: an error count, drawn in the error colour in the side nav, says so in words
		assert.match(html, /<optgroup label="Connections"><option value="connections:agent">Agent \(2, needs attention\)<\/option><\/optgroup>/);
	}));

test('at 640px and wider the section nav stays a side nav', () =>
	withWindow(false, async () => {
		const html = await renderSettings();
		assert.match(html, /role="button"/);
		assert.doesNotMatch(html, /aria-label="Settings section"/);
	}));
