// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/// <reference types="node" />

import assert from 'node:assert/strict';
import { it } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';

import StatusBar from './StatusBar';

const BASE = { appName: 'RocketRide', isConnected: true, isAuthenticated: true, statusMessage: 'Saved', onToggleBottomPanel: () => undefined };
const html = (p: object) => renderToStaticMarkup(<StatusBar {...BASE} {...p} />);

it('without centre content the bar keeps its one-row flex layout and leaves text unwrapped', () => {
	const row = html({ appContent: '3 pending', centerContent: null });
	assert.doesNotMatch(row, /grid|text-overflow/);
	assert.doesNotMatch(row, /<span[^>]*>3 pending/);
});

it('centre content gets its own middle column, before the status text; app content stays in the left column', () => {
	const bar = html({ appContent: <b data-app="" />, centerContent: <i data-center="" /> });
	assert.match(bar, /^<div[^>]*display:grid/);
	assert.ok(bar.indexOf('data-center') < bar.indexOf('Saved'));
	// the app slot is inside the left column: it closes before the centre column opens
	assert.match(bar, /<b data-app=""><\/b><\/div><\/div><div[^>]*><i data-center/);
	// floor: margins, not flex gap (Chrome 84 / Safari 14.1), space the identity row
	assert.doesNotMatch(/^<div[^>]*>(<div[^>]*>)/.exec(bar)?.[1] ?? 'none', /gap:/);
});
