import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { formatStars, markdownUrl, isExternal, withTrailingSlash } from './format.mjs';

describe('formatStars', () => {
	it('renders counts under 1000 verbatim and collapses thousands, trimming a redundant .0', () => {
		assert.equal(formatStars(999), '999');
		assert.equal(formatStars(1000), '1k');
		assert.equal(formatStars(1500), '1.5k');
		assert.equal(formatStars(12000), '12k');
	});
});

describe('markdownUrl', () => {
	it('maps the root route to index.md and strips a trailing slash before appending .md', () => {
		assert.equal(markdownUrl('/'), '/index.md');
		assert.equal(markdownUrl('/nodes/x/'), '/nodes/x.md');
	});
});

describe('isExternal', () => {
	it('is true for absolute http/https urls and false for internal routes', () => {
		assert.equal(isExternal('https://example.com'), true);
		assert.equal(isExternal('http://example.com'), true);
		assert.equal(isExternal('/quickstart'), false);
	});
});

describe('withTrailingSlash', () => {
	it('adds a missing slash, leaves an existing one, and returns a non-string as it is', () => {
		assert.equal(withTrailingSlash('https://docs.rocketride.org/quickstart'), 'https://docs.rocketride.org/quickstart/');
		assert.equal(withTrailingSlash('https://docs.rocketride.org/quickstart/'), 'https://docs.rocketride.org/quickstart/');
		assert.equal(withTrailingSlash(undefined), undefined);
		assert.equal(withTrailingSlash(null), null);
		const obj = { a: 1 };
		assert.equal(withTrailingSlash(obj), obj);
	});
});
