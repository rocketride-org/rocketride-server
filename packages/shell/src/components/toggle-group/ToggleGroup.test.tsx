// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the ToggleGroup's accessible name: the `role="group"`
 * element carries `aria-labelledby` / `aria-label` when given, in single and
 * multi mode alike, and an unnamed group renders exactly as it did before
 * the props existed. Run via `./builder shell:test`.
 */

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { ToggleGroup } from './ToggleGroup';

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
