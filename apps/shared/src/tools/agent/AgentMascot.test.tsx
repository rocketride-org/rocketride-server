// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

import { AgentMascot } from './AgentMascot';
import type { AgentMascotState } from './AgentMascot';

test('every state draws, named by a class on the svg; always decorative', () => {
	for (const state of ['offline', 'idle', 'ready', 'listening', 'thinking', 'needs-you', 'done', 'stuck'] as AgentMascotState[]) {
		const svg = renderToStaticMarkup(<AgentMascot state={state} size={64} />);
		assert.ok(svg.includes(`rr-mascot-s-${state}`), state);
		assert.ok(svg.includes('aria-hidden="true"'), state);
	}
});

test('two mascots on one page get their own mask ids', () => {
	const ids = [
		...renderToStaticMarkup(
			<>
				<AgentMascot />
				<AgentMascot />
			</>
		).matchAll(/<mask id="([^"]+)"/g),
	].map((m) => m[1]);
	assert.equal(new Set(ids).size, 2);
});
