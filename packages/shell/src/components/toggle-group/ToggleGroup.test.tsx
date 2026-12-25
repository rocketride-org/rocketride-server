// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the ToggleGroup's accessible name: the `role="group"`
 * element carries `aria-labelledby` / `aria-label` when given, in single and
 * multi mode alike, and an unnamed group renders exactly as it did before
 * the props existed. An option's `title` is its button's tooltip, and
 * `autoFocus` focuses the active option (mounted into the stand-in document,
 * util/testDom). Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { after, before, describe, it } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { installFakeDom } from '../../util/testDom';
import type { FakePage } from '../../util/testDom';
import { ToggleGroup } from './ToggleGroup';

const load = createRequire(__filename);

const OPTIONS = [
	{ id: 'true', label: 'Yes' },
	{ id: 'false', label: 'No' },
];

/**
 * The group element's opening tag.
 *
 * @param html - The rendered markup.
 * @returns The `<div role="group" ...>` tag.
 */
function groupTag(html: string): string {
	const tag = /<div[^>]*role="group"[^>]*>/.exec(html)?.[0];
	assert.ok(tag, 'the group element renders');
	return tag;
}

describe('ToggleGroup accessible name', () => {
	it('names a single-select group by the element its aria-labelledby points at', () => {
		const html = renderToStaticMarkup(<ToggleGroup options={OPTIONS} value="true" onChange={() => undefined} aria-labelledby="detail-label" />);

		assert.match(groupTag(html), /aria-labelledby="detail-label"/);
	});

	it('names a multi-select group by its aria-label', () => {
		const html = renderToStaticMarkup(<ToggleGroup multi options={OPTIONS} values={['true']} onToggle={() => undefined} aria-label="Event types" />);

		assert.match(groupTag(html), /aria-label="Event types"/);
	});

	it('carries no naming attribute when given none, and renders as before', () => {
		const single = groupTag(renderToStaticMarkup(<ToggleGroup options={OPTIONS} value="true" onChange={() => undefined} />));
		const multi = groupTag(renderToStaticMarkup(<ToggleGroup multi options={OPTIONS} values={[]} onToggle={() => undefined} />));

		for (const tag of [single, multi]) {
			assert.doesNotMatch(tag, /aria-label/);
			// The group's tag is its style and role, and nothing else
			assert.match(tag, /^<div style="[^"]*" role="group">$/);
		}
	});
});

describe('ToggleGroup option tooltip', () => {
	it("puts an option's title on its button, and none on an option without one", () => {
		const html = renderToStaticMarkup(<ToggleGroup options={[{ id: 'a', label: 'A', title: 'All of them' }, { id: 'b', label: 'B' }]} value="a" onChange={() => undefined} />);
		const buttons = html.match(/<button[^>]*>/g) ?? [];
		assert.equal(buttons.length, 2);
		assert.match(buttons[0], /title="All of them"/);
		assert.doesNotMatch(buttons[1], /title=/);
	});
});

describe('ToggleGroup autoFocus', () => {
	let page: FakePage;
	before(() => {
		page = installFakeDom();
	});
	after(() => page.uninstall());

	/**
	 * Mounts a group into the stand-in document and says which button has focus.
	 *
	 * @param element - The group.
	 * @returns The focused element's text, or BODY when no button has it.
	 */
	async function focusedAfterMount(element: React.ReactElement): Promise<string> {
		const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
		const doc = page.document;
		doc.focused = null;
		const root = createRoot(doc.body.appendChild(doc.createElement('div')) as never);
		await React.act(async () => root.render(element));
		const focused = doc.activeElement;
		const text = focused.tagName === 'BUTTON' ? focused.textContent : focused.tagName;
		await React.act(async () => root.unmount());
		return text;
	}

	it('focuses the active option as the group appears', async () => {
		assert.equal(await focusedAfterMount(<ToggleGroup autoFocus options={OPTIONS} value="false" onChange={() => undefined} />), 'No');
	});

	it('in multi mode focuses the first active option, else the first option', async () => {
		assert.equal(await focusedAfterMount(<ToggleGroup multi autoFocus options={OPTIONS} values={['false']} onToggle={() => undefined} />), 'No');
		assert.equal(await focusedAfterMount(<ToggleGroup multi autoFocus options={OPTIONS} values={[]} onToggle={() => undefined} />), 'Yes');
	});

	it('without autoFocus nothing takes focus', async () => {
		assert.equal(await focusedAfterMount(<ToggleGroup options={OPTIONS} value="false" onChange={() => undefined} />), 'BODY');
	});
});
