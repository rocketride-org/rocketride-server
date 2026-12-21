// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The Ringlet mascot's static markup: the state is a class on the <svg>, the
// compact form takes over at chrome sizes (the face's fine detail drops out
// there), zoom crops the viewBox around the planet without growing the box,
// and the glyph is decorative unless it is given a title. AgentIcon is the
// mascot in its 'ready' state.

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { AgentIcon } from './AgentIcon';
import { AgentMascot } from './AgentMascot';
import type { AgentMascotState } from './AgentMascot';

/** The class attribute of the rendered root <svg>. */
const svgClass = (html: string): string => /^<svg[^>]*\bclass="([^"]*)"/.exec(html)?.[1] ?? '';

const STATES: AgentMascotState[] = ['offline', 'idle', 'ready', 'listening', 'thinking', 'working', 'needs-you', 'done', 'stuck'];

test('every state is a class on the svg', () => {
	for (const state of STATES) {
		assert.match(svgClass(renderToStaticMarkup(<AgentMascot state={state} size={64} />)), new RegExp(`\\brr-mascot-s-${state}\\b`));
	}
});

test('the default is ready at the rail size', () => {
	const html = renderToStaticMarkup(<AgentMascot />);
	assert.match(svgClass(html), /\brr-mascot-s-ready\b/);
	assert.match(html, /width="20"/);
});

test('chrome sizes draw the compact form, large sizes the full face', () => {
	assert.match(svgClass(renderToStaticMarkup(<AgentMascot size={20} zoom={1.35} />)), /\brr-mascot-compact\b/);
	assert.doesNotMatch(svgClass(renderToStaticMarkup(<AgentMascot size={48} />)), /\brr-mascot-compact\b/);
	assert.doesNotMatch(svgClass(renderToStaticMarkup(<AgentMascot size={64} />)), /\brr-mascot-compact\b/);
});

test('zoom crops the viewBox around the planet and keeps the box size', () => {
	const html = renderToStaticMarkup(<AgentMascot size={20} zoom={2} />);
	assert.match(html, /viewBox="6 6 12 12"/);
	assert.match(html, /width="20"/);
	assert.match(html, /overflow="visible"/);
});

test('decorative unless titled', () => {
	assert.match(renderToStaticMarkup(<AgentMascot />), /aria-hidden="true"/);
	const titled = renderToStaticMarkup(<AgentMascot title="Agent is thinking" />);
	assert.match(titled, /role="img"/);
	assert.match(titled, /<title>Agent is thinking<\/title>/);
});

test('two mascots on one page get their own mask ids', () => {
	const html = renderToStaticMarkup(
		<>
			<AgentMascot />
			<AgentMascot />
		</>
	);
	const ids = [...html.matchAll(/<mask id="([^"]+)"/g)].map((m) => m[1]);
	assert.equal(ids.length, 2);
	assert.notEqual(ids[0], ids[1]);
});

test('AgentIcon is the mascot in its ready state', () => {
	const html = renderToStaticMarkup(<AgentIcon size={16} />);
	assert.match(svgClass(html), /\brr-mascot-s-ready\b/);
	assert.match(html, /width="16"/);
});
