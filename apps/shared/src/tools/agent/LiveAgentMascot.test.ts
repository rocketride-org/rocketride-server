// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import React from 'react';

import { installFakeDom } from '../../../../../packages/shell/src/util/testDom';
import { openAgentSession, reportAgentSession, type AgentMascotState } from '../../modules/agent/agentStatus';

const load = createRequire(__filename);
(load('shell') as Record<string, unknown>).useShellConnection = () => ({ client: undefined, isConnected: true });

test('the rail glyph given announce keeps a polite region that says needs-you and stuck', async () => {
	const { document: doc, uninstall } = installFakeDom();
	const { createRoot } = load('react-dom/client') as typeof import('react-dom/client');
	const { LiveAgentMascot } = load('./LiveAgentMascot') as typeof import('./LiveAgentMascot');
	const container = doc.body.appendChild(doc.createElement('div'));
	const root = createRoot(container as unknown as HTMLElement);
	const release = openAgentSession('s');
	await React.act(async () => root.render(React.createElement(LiveAgentMascot, { announce: true })));
	const region = doc.querySelector('[role="status"]')!;
	assert.equal(region.getAttribute('aria-live'), 'polite');
	for (const [state, said] of Object.entries({ listening: '', 'needs-you': 'The agent needs your input.', thinking: '', stuck: 'The agent is stuck.' })) {
		await React.act(async () => reportAgentSession('s', { state: state as AgentMascotState }));
		assert.equal(region.textContent, said, state);
	}
	await React.act(async () => root.unmount());
	release();
	uninstall();
});
