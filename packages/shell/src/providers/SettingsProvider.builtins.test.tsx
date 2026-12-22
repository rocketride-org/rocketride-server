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
 * SettingsProvider's own import graph registers the Agent Connections
 * section, and the settings page opens the section a link names when it is
 * listed, else the first section.
 *
 * Every Settings host (the cloud's overlay, VS Code's Settings tab) mounts
 * SettingsProvider, and the group is registered by a module it imports for
 * that alone (`settingsBuiltins`). This loads the provider itself, as a host
 * does, and finds the group registered: no app module loaded, nothing
 * registered by hand. The stylesheets its imports pull in (DataGrid's
 * Tabulator theme) load as nothing here, as a bundler would load them as CSS.
 * The page is drawn by a shallow render (util/testShallow). Run via
 * `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import Module from 'node:module';
import { test } from 'node:test';
import React from 'react';
import { CONNECTIONS_LANDING_SECTION } from 'rocketride';

import { SidebarMenu } from '../components/sidebar-menu/SidebarMenu';
import { find, shallow } from '../util/testShallow';
import type { SettingsPageProps } from './SettingsProvider';

// =============================================================================
// FIXTURES
// =============================================================================

// A stylesheet a component imports is the bundler's to load: under node it is nothing
(Module as unknown as { _extensions: Record<string, (module: unknown) => void> })._extensions['.css'] = () => undefined;

// =============================================================================
// THE PROVIDER'S IMPORT
// =============================================================================

test('loading SettingsProvider, as every Settings host does, registers the Agent Connections section at order 25', async () => {
	// Step 1: nothing is registered before the provider loads
	const { getRegisteredSettingsSections } = await import('../components/workspace/settingsSections');
	assert.deepEqual(getRegisteredSettingsSections(), []);

	// Step 2: the provider's own imports register it: one section, in no group, with no count
	await import('./SettingsProvider');
	const sections = getRegisteredSettingsSections();
	assert.deepEqual(
		sections.map((section) => ({ id: section.id, title: section.title, group: section.group, order: section.order, count: section.count })),
		[{ id: CONNECTIONS_LANDING_SECTION, title: 'Agent Connections', group: undefined, order: 25, count: undefined }],
	);
});

// =============================================================================
// THE SECTION A LINK OPENS
// =============================================================================

/**
 * The section the settings page opens for a linked id, as its nav marks it
 * active: the page drawn with no schema sections, the host's own rich
 * sections first (General, Billing), then the registered Agent Connections.
 *
 * @param initialSectionId - The id the link names.
 * @returns The active nav id.
 */
async function opened(initialSectionId: string): Promise<string> {
	const { SettingsPage } = await import('./SettingsProvider');
	/** A host's rich section that draws only its name, at its place in the nav. */
	const rich = (id: string, title: string, order: number) => ({ id, title, order, render: () => React.createElement('span', null, title) });
	const page = shallow(SettingsPage as (props: SettingsPageProps) => React.ReactElement, {
		registry: { sections: [], schemas: new Map(), defaults: {} },
		overrides: {},
		updateSetting: () => undefined,
		extraSections: [rich('general', 'General', 5), rich('billing', 'Billing', 6)],
		initialSectionId,
	});
	const nav = find(page.render(), (element) => element.type === SidebarMenu);
	assert.ok(nav, 'no nav');
	return (nav.props as { activeId: string }).activeId;
}

test('a linked section that is listed opens as it is', async () => {
	assert.equal(await opened(CONNECTIONS_LANDING_SECTION), CONNECTIONS_LANDING_SECTION);
	assert.equal(await opened('billing'), 'billing');
});

test('a linked id no section has opens the first section the nav draws, whatever the id begins with', async () => {
	// An id that begins with a listed section's id, or with the part of one before its ":"
	assert.equal(await opened('agent-connections:anything'), 'general');
	assert.equal(await opened('billing:invoice:7'), 'general');
	// An id like no section's
	assert.equal(await opened('nothing:here'), 'general');
	assert.equal(await opened('nothing'), 'general');
	assert.equal(await opened('agent:x'), 'general');
});

// =============================================================================
// NARROW
// =============================================================================

test("under 600px of its own width the settings editor's nav is one dropdown, with groups as option groups", async () => {
	// A window whose resize the test fires by hand
	const resizes: Array<() => void> = [];
	Object.defineProperty(globalThis, 'window', { configurable: true, value: { addEventListener: (_type: string, fn: () => void) => resizes.push(fn), removeEventListener: () => undefined } });
	try {
		const { SettingsPage } = await import('./SettingsProvider');
		// The tree the page last drew, which its effects read as its DOM
		let drawn: React.ReactElement | undefined;
		const draw = (props: SettingsPageProps): React.ReactElement => (drawn = (SettingsPage as (props: SettingsPageProps) => React.ReactElement)(props));
		const page = shallow(draw, {
			registry: { sections: [], schemas: new Map(), defaults: {} },
			overrides: {},
			updateSetting: () => undefined,
			extraSections: [{ id: 'connections:agent', title: 'Agent', group: { id: 'connections', label: 'Connections' }, order: 20, count: 2, severity: 'error' as const, render: () => React.createElement('p', null, 'agent pane') }],
			initialSectionId: 'connections:agent',
		});

		// Step 1: wide, the side nav and no dropdown
		const wide = page.render() as React.ReactElement & { ref: { current: unknown } };
		assert.ok(find(wide, (element) => element.type === SidebarMenu));
		assert.equal(
			find(wide, (element) => element.type === 'select'),
			undefined
		);

		// Step 2: the page measures 368px with focus in the side nav: no side nav; the dropdown, its group an option group, on the open section, takes the focus
		const inSideNav = {};
		const focused: unknown[] = [];
		/** A drawn element as a DOM node: what it contains, and its first element of a tag. */
		const node = (element: React.ReactElement | undefined) =>
			element && {
				contains: (other: unknown) => other === inSideNav && (element.props as { className?: string }).className === 'rr-set-side',
				querySelector: (tag: string) => {
					const inner = find(element, (child) => child.type === tag);
					return inner && { focus: () => focused.push(inner) };
				},
			};
		Object.defineProperty(globalThis, 'document', { configurable: true, value: { activeElement: inSideNav, getElementById: () => ({}) } }); // the stylesheet is in
		wide.ref.current = {
			offsetWidth: 368,
			querySelector: (selector: string) => node(find(drawn, (element) => element.type === 'nav' && selector === `nav[aria-label="${(element.props as { 'aria-label'?: string })['aria-label']}"]`)),
		};
		for (const fire of resizes) fire();
		const narrow = page.render();
		assert.equal(
			find(narrow, (element) => element.type === SidebarMenu),
			undefined
		);
		const select = find(narrow, (element) => element.type === 'select');
		assert.equal((select?.props as { value: string }).value, 'connections:agent');
		const group = find(select, (element) => element.type === 'optgroup');
		assert.equal((group?.props as { label: string }).label, 'Connections');
		// An error count, drawn in the error colour in the side nav, says so in words
		assert.equal(find(group, (element) => element.type === 'option')?.props.children, 'Agent (2, needs attention)');
		assert.deepEqual(focused, [select]);
	} finally {
		delete (globalThis as { window?: unknown }).window;
		delete (globalThis as { document?: unknown }).document;
	}
});
