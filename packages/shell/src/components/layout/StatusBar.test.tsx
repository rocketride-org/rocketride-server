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

it('centre content gets its own middle column, before the status text; app content stays left of it', () => {
	const bar = html({ appContent: <b data-app="" />, centerContent: <i data-center="" /> });
	assert.match(bar, /^<div[^>]*display:grid/);
	assert.ok(bar.indexOf('data-app') < bar.indexOf('data-center'));
	assert.ok(bar.indexOf('data-center') < bar.indexOf('Saved'));
});
