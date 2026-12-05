// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// =============================================================================
// DEVELOPER-ID GATE PLACEMENTS — each gated webview draws the gate, never its product
// =============================================================================
//
// The webviews cannot be rendered under this package's node:test runner (no
// DOM, no shell stand-ins), so each one's placement decision lives in
// providers/views/developerGateViews.ts and the webview draws whatever it
// answers. One test per gated webview: the sidebar, the pipeline editor,
// the App Builder and the dev-tool panels.
// =============================================================================

import test from 'node:test';
import assert from 'node:assert/strict';

import { appBuilderViewOf, devToolViewOf, pipelineEditorViewOf, sidebarViewOf } from '../providers/views/developerGateViews';

test('sidebar: a blocked or loading account draws the gate with the footer (sign-in/out, organization switch), not the tools', () => {
	assert.equal(sidebarViewOf(true), 'gate-with-footer');
	assert.equal(sidebarViewOf(false), 'chrome');
});

test('pipeline editor: the gate comes before the wait for the host and before the editor', () => {
	assert.equal(pipelineEditorViewOf(true, true), 'gate', 'a restored document behind the gate shows the gate');
	assert.equal(pipelineEditorViewOf(true, false), 'gate');
	assert.equal(pipelineEditorViewOf(false, false), 'waiting');
	assert.equal(pipelineEditorViewOf(false, true), 'editor');
});

test('App Builder: a blocked or loading account draws the gate, not the builder or the New App wizard', () => {
	assert.equal(appBuilderViewOf(true, false), 'gate');
	assert.equal(appBuilderViewOf(false, false), 'frame');
	assert.equal(appBuilderViewOf(false, true), 'frame');
});

test('app builder: a gate after the frame was shown hides the frame instead of unmounting it (the preview credential survives)', () => {
	assert.equal(appBuilderViewOf(true, true), 'gate-over-hidden-frame');
});

test('dev-tool panel: a blocked or loading account draws the gate, not the tool (opened by a command or restored)', () => {
	assert.equal(devToolViewOf(true), 'gate');
	assert.equal(devToolViewOf(false), 'tool');
});
