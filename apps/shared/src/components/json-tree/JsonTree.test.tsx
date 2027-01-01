import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { JsonTree } from './JsonTree';

test('JsonTree caps long strings initially and renders a show-all toggle', () => {
	const text = 'A'.repeat(250) + 'TAIL-MARK!';
	const html = renderToStaticMarkup(createElement(JsonTree, { data: { text }, defaultExpanded: 2 }));
	assert.doesNotMatch(html, /TAIL-MARK!/);
	assert.match(html, /show all \(260 chars\)/);
});

test('JsonTree leaves strings at or below 200 chars uncut without a show-all button', () => {
	const text = 'B'.repeat(200);
	const html = renderToStaticMarkup(createElement(JsonTree, { data: { text }, defaultExpanded: 2 }));
	assert.match(html, new RegExp(text));
	assert.doesNotMatch(html, /show all/);
});

test('JsonTree renders empty arrays as [] instead of blank', () => {
	const html = renderToStaticMarkup(createElement(JsonTree, { data: { pipes: [] }, defaultExpanded: 2 }));
	assert.match(html, /pipes:.*\[\]/);
});
