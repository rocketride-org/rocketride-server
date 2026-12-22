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
 * node:test suite for the settings page's registered section sources and its
 * nav builder: a source is attached only while a page listens, a replace
 * keeps one source per id, an unregister removes only its own registration
 * (even of a source registered twice), the merged snapshot is stable between changes,
 * the nav carries counts, severity and icons with a group total, and the
 * Desktop look lays it out under its own labels and folds.
 * Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { SettingsRichSection } from '../../providers/SettingsProvider';
import { buildSettingsNav, deskNavOf } from './settingsNav';
import { getRegisteredSettingsSections, onRegisteredSettingsSectionsChanged, registerSettingsSections } from './settingsSections';
import type { SettingsSectionSource } from './settingsSections';

// =============================================================================
// FIXTURES
// =============================================================================

/**
 * A rich section with nothing to render.
 *
 * @param id - The section id.
 * @param extra - Any other fields.
 * @returns The section.
 */
function section(id: string, extra: Partial<SettingsRichSection> = {}): SettingsRichSection {
	return { id, title: id, render: () => null, ...extra };
}

/** A source whose sections a test changes, counting its subscriptions. */
interface ITestSource extends SettingsSectionSource {
	/** Replaces the sections and tells the listener. */
	set(next: SettingsRichSection[]): void;
	/** How many listeners are attached now. */
	attached(): number;
}

/**
 * Creates a test source.
 *
 * @param id - The source id.
 * @param initial - Its first sections.
 * @returns The source.
 */
function testSource(id: string, initial: SettingsRichSection[]): ITestSource {
	let sections = initial;
	const listeners = new Set<() => void>();
	return {
		id,
		getSections: () => sections,
		subscribe(onChange) {
			listeners.add(onChange);
			return () => listeners.delete(onChange);
		},
		set(next) {
			sections = next;
			for (const listener of listeners) listener();
		},
		attached: () => listeners.size,
	};
}

// =============================================================================
// THE REGISTRY
// =============================================================================

test('a source is attached only while a settings page listens', () => {
	const source = testSource('attach', [section('a')]);
	const unregister = registerSettingsSections(source);

	// Nobody listens: the source stays quiet
	assert.equal(source.attached(), 0);

	// A page listens: attached, and its changes reach the page
	let heard = 0;
	const unsubscribe = onRegisteredSettingsSectionsChanged(() => (heard += 1));
	assert.equal(source.attached(), 1);
	source.set([section('a'), section('b')]);
	assert.equal(heard, 1);
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), ['a', 'b']);

	// The last page leaves: detached
	unsubscribe();
	assert.equal(source.attached(), 0);
	unregister();
});

test('registering the same id replaces the source; the snapshot is stable between changes', () => {
	const first = testSource('replace', [section('one')]);
	const second = testSource('replace', [section('two')]);
	const unsubscribe = onRegisteredSettingsSectionsChanged(() => undefined);
	registerSettingsSections(first);
	const unregister = registerSettingsSections(second);

	// One source per id: only the replacement's sections, and the first is detached
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), ['two']);
	assert.equal(first.attached(), 0);
	assert.equal(second.attached(), 1);

	// Unchanged reads return the same array (a useSyncExternalStore snapshot)
	assert.equal(getRegisteredSettingsSections(), getRegisteredSettingsSections());

	// Unregistering removes its sections
	unregister();
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), []);
	unsubscribe();
});

test('an unregister removes only its own registration, also when one source registers twice', () => {
	const unsubscribe = onRegisteredSettingsSectionsChanged(() => undefined);

	// One source object, two owners: the older owner's cleanup leaves the newer registration
	const shared = testSource('twice', [section('mine')]);
	const older = registerSettingsSections(shared);
	const newer = registerSettingsSections(shared);
	older();
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), ['mine']);
	assert.equal(shared.attached(), 1);
	newer();
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), []);
	assert.equal(shared.attached(), 0);

	// A different source of the same id replaces as before: the replaced one's cleanup removes nothing
	const first = testSource('swap', [section('first')]);
	const second = testSource('swap', [section('second')]);
	const unregisterFirst = registerSettingsSections(first);
	const unregisterSecond = registerSettingsSections(second);
	unregisterFirst();
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), ['second']);
	assert.equal(second.attached(), 1);
	unregisterSecond();
	assert.deepEqual(getRegisteredSettingsSections().map((s) => s.id), []);

	unsubscribe();
});

// =============================================================================
// THE NAV
// =============================================================================

test('the nav carries counts, severity and icons; a group totals its members', () => {
	const menu = buildSettingsNav([
		{ id: 'integrations', title: 'Integrations', order: 20 },
		{ id: 'ag:rag', title: 'My Rag', group: { id: 'ac', label: 'Agent Connections' }, order: 25, count: 2, severity: 'error', icon: 'icon' },
		{ id: 'ag:docs', title: 'Docs search', group: { id: 'ac', label: 'Agent Connections' }, order: 25 },
		{ id: 'ag:mail', title: 'Email pipeline', group: { id: 'ac', label: 'Agent Connections' }, order: 25, count: 1, severity: 'error' },
		{ id: 'other', title: 'Alpha' },
	]);

	// Order first: Integrations (20), the group (25), then the default 100
	assert.deepEqual(menu.entries.map((e) => e.id), ['integrations', 'group:ac', 'other']);

	// The group header totals its members and takes the error severity
	const group = menu.entries[1];
	assert.equal(group.count, 3);
	assert.equal(group.severity, 'error');

	// Each member keeps only what it declared
	const [rag, docs] = group.children ?? [];
	assert.equal(rag.count, 2);
	assert.equal(rag.icon, 'icon');
	assert.equal('count' in docs, false);
	assert.equal('icon' in docs, false);

	// A plain entry and a group without counts carry no badge
	assert.equal('count' in menu.entries[0], false);
	assert.equal('count' in buildSettingsNav([{ id: 'x', title: 'X', group: { id: 'g', label: 'G' } }]).entries[0], false);
});

test("the Desktop look's nav: own groups, Apps & agents folded, then the apps' plain sections before their groups", () => {
	const ac = { id: 'agent-connections', label: 'Agent Connections' };
	const menu = buildSettingsNav([
		{ id: 'account:profile', title: 'Profile', group: { id: 'account', label: 'Account' }, order: 10 },
		{ id: 'agent-connections', title: 'Connections', group: ac, order: 30 },
		{ id: 'ag:rag', title: 'My Rag', group: ac, order: 30 },
		{ id: 'builder', title: 'Builder', group: { id: 'rocket-builder', label: 'Rocket Builder' } },
		{ id: 'general', title: 'General' },
	]);
	const drawn = deskNavOf(menu).map((item) => (item.kind === 'label' ? `label:${item.label}` : item.kind === 'row' ? `row:${item.entry.id}` : `fold:${item.label}:${item.entries.map((e) => e.id).join(',')}`));
	assert.deepEqual(drawn, ['label:Account', 'row:account:profile', 'label:Agent Connections', 'row:agent-connections', 'fold:Apps & agents:ag:rag', 'label:App settings', 'row:general', 'fold:Rocket Builder:builder']);
});
