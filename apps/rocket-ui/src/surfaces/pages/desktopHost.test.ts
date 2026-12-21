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

// =============================================================================
// DESKTOP HOST: the plan box anchor and the Catalog search address
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { CATALOG_ORIGIN, catalogOrigin, catalogSearchUrl, railAnchorOf } from './desktopHost';

test('the plan box hangs at the pane right edge, inside its padding, at its top', () => {
	assert.deepEqual(railAnchorOf({ right: 1400, top: 48, width: 1000 }, 1440, 40), { right: 80, top: 48 });
});

test('a pane with no width (a hidden tab) gives no anchor', () => {
	assert.equal(railAnchorOf({ right: 0, top: 0, width: 0 }, 1440, 40), undefined);
});

test('Search the Catalog opens the Catalog on a cloud origin with the trimmed text', () => {
	assert.equal(catalogSearchUrl('  zzz ', 'https://cloud.rocketride.ai'), 'https://cloud.rocketride.ai/catalog?q=zzz');
	assert.equal(catalogSearchUrl('zzz', 'https://staging.rocketride.ai'), 'https://staging.rocketride.ai/catalog?q=zzz');
});

test('an engine served elsewhere opens the Catalog on the cloud', () => {
	assert.equal(catalogOrigin('http://localhost:5565'), CATALOG_ORIGIN);
	assert.equal(catalogOrigin('https://engine.example.com'), CATALOG_ORIGIN);
	assert.equal(catalogOrigin('http://cloud.rocketride.ai'), CATALOG_ORIGIN);
	assert.equal(catalogOrigin('null'), CATALOG_ORIGIN);
	assert.equal(catalogOrigin('vscode-webview://abc'), CATALOG_ORIGIN);
});

test('the search text is encoded, and an empty search opens the Catalog itself', () => {
	assert.equal(catalogSearchUrl('a&b c', 'http://localhost:5565'), 'https://cloud.rocketride.ai/catalog?q=a%26b+c');
	assert.equal(catalogSearchUrl('   ', 'https://cloud.rocketride.ai'), 'https://cloud.rocketride.ai/catalog');
});
