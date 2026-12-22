// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * node:test suite for the Pipelines sidebar's words when MY PIPELINES has no
 * row: while the first listing is still on its way it says it is loading,
 * never that the person has none; once the listing has answered with none,
 * it says so and points at the first start, "Chat with a model". Run via
 * `./builder shared:test`.
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { PipelinesSidebarPanel } from './PipelinesSidebarPanel';

/** The empty words. */
const NONE = 'No pipelines yet. New pipeline starts one: pick &quot;Chat with a model&quot; to talk to a model.';

/** The panel as drawn with no row, before or after the first listing answered. */
function drawn(loaded: boolean): string {
	const props = { isConnected: true, entries: [], loaded, activeTasks: new Map(), onNavigate: () => undefined, onOpenFile: () => undefined, onSourceAction: () => undefined, onRefresh: () => undefined };
	return renderToStaticMarkup(<PipelinesSidebarPanel {...(props as React.ComponentProps<typeof PipelinesSidebarPanel>)} />);
}

test('while the first listing is on its way, MY PIPELINES says it is loading, not that there are none', () => {
	const markup = drawn(false);
	assert.ok(!markup.includes(NONE), 'no empty words before the listing answers');
	assert.ok(markup.includes('Loading pipelines…'));
});

test('once the listing answered with none, MY PIPELINES says so and points at New pipeline and "Chat with a model"', () => {
	const markup = drawn(true);
	assert.ok(markup.includes(NONE));
	assert.ok(!markup.includes('Loading pipelines…'));
});
