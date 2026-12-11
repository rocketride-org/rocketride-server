// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The API key sign-in has no blank-key path: its button reads Connect and is disabled while the field is blank,
 * since the server refuses an empty credential, and the hint names the server's key setting without offering to
 * leave the field blank. canConnect is the rule both the button and the Enter key go by.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import { ApiKeyLogin, canConnect } from './ApiKeyLogin';

test('a blank field shows Connect, disabled, and never "Connect without a key"', () => {
	const markup = renderToStaticMarkup(<ApiKeyLogin onSubmit={async () => undefined} />);

	assert.ok(!markup.includes('without a key'), 'the blank-key label is gone');
	const connect = markup.match(/<button[^>]*>Connect<\/button>/);
	assert.ok(connect, 'the primary button reads Connect');
	assert.match(connect[0], /\sdisabled=""/, 'and is disabled while the field is blank');
});

test('the hint names the server setting and offers no blank key', () => {
	const markup = renderToStaticMarkup(<ApiKeyLogin onSubmit={async () => undefined} />);

	assert.ok(markup.includes('<code>RR_APIKEY</code>'));
	// A server with no key set takes any key, and Connect needs one typed: the hint says what to type there
	assert.ok(markup.includes('a server with none set accepts any key'));
	assert.ok(!markup.includes('leave the field blank'));
	assert.ok(!markup.includes('ROCKETRIDE_APIKEY'));
});

test('Connect needs a key that is not only spaces, and no connect in flight', () => {
	assert.equal(canConnect('', false), false);
	assert.equal(canConnect('   ', false), false);
	assert.equal(canConnect('rr-key', true), false);
	assert.equal(canConnect('  rr-key  ', false), true);
});
