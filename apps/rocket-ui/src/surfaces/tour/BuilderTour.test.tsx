// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { TabControl } from 'shell';

import { BUILDER_TOUR_STOPS } from './BuilderTour';

test("the modules stop frames the sidebar's whole tab band (and still the vertical rail)", () => {
	const html = renderToStaticMarkup(<TabControl menu={{ entries: [{ id: 'a', label: 'A' }] }} activeId="a" onSelect={() => undefined} />);
	// The element that paints the band, and the attribute each alternative of the stop's selector asks for.
	const band = /<div style="[^"]*background[^"]*"[^>]*>/.exec(html)?.[0] ?? '';
	const asked = (BUILDER_TOUR_STOPS.find((stop) => stop.id === 'toolbar')?.selector ?? '').split(',').map((part) => /\[([^\]=]+)(=[^\]]+)?\]\s*$/.exec(part)?.[0].slice(1, -1) ?? '');
	assert.ok(
		asked.some((attr) => band.includes(attr)),
		`no part of the stop's selector matches the band ${band}`
	);
	assert.ok(asked.includes('role="tablist"'), 'the vscode rail is a role="tablist" element, not a TabControl');
});
