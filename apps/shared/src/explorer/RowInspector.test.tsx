// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * Explorer row inspector — a row opens in a DetailPanel with every value,
 * in column order, repeated names included.
 */

import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { RowInspector } from './RowInspector';

const noop = () => undefined;

describe('RowInspector', () => {
	it('draws nothing while closed', () => {
		assert.equal(renderToStaticMarkup(<RowInspector open={false} title="Row 1 of 1" fields={[]} json="{}" note="" onClose={noop} />), '');
	});

	it('shows every field in order, a null as its text, and the note', () => {
		const html = renderToStaticMarkup(
			<RowInspector
				open
				title="Row 2 of 3"
				fields={[{ label: 'n', value: { id: '1', labels: ['Person'] } }, { label: 'n', value: null }, { label: 'n.name', value: 'Ada' }]}
				json="{}"
				note="Ids are handles."
				onClose={noop}
			/>,
		);
		assert.match(html, /role="dialog" aria-label="Row 2 of 3"/);
		assert.equal(html.match(/<section aria-label="n">/g)?.length, 2);
		const values = [...html.matchAll(/<pre[^>]*>([\s\S]*?)<\/pre>/g)].map((m) => m[1]);
		assert.deepEqual(values, ['{\n\t&quot;id&quot;: &quot;1&quot;,\n\t&quot;labels&quot;: [\n\t\t&quot;Person&quot;\n\t]\n}', 'null', 'Ada']);
		assert.match(html, /Ids are handles\./);
		assert.match(html, /Copy row as JSON/);
	});
});
