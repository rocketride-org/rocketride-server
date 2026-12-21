// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { installFakeDom } from '../../../../../packages/shell/src/util/testDom';
import { openAgentSession, reportAgentSession, setAgentConnection, type AgentMascotState } from '../../modules/agent/agentStatus';
import { holdAgentAnnouncer } from './LiveAgentMascot';

test("the rail's one polite region for every glyph says needs-you and stuck, and goes with the last glyph", () => {
	const { document: doc, uninstall } = installFakeDom();
	setAgentConnection(true);
	const [first, second] = [holdAgentAnnouncer(doc as never), holdAgentAnnouncer(doc as never)];
	const region = doc.querySelector('[role="status"]')!;
	assert.equal(doc.body.childNodes.length, 1);
	assert.equal(region.getAttribute('aria-live'), 'polite');
	const release = openAgentSession('s');
	for (const [state, said] of Object.entries({ listening: '', 'needs-you': 'The agent needs your input.', thinking: '', stuck: 'The agent is stuck.' })) {
		reportAgentSession('s', { state: state as AgentMascotState });
		assert.equal(region.textContent, said, state);
	}
	first();
	first();
	assert.equal(doc.body.childNodes.length, 1, 'a glyph still shows');
	second();
	assert.equal(doc.body.childNodes.length, 0, 'the last glyph took the region with it');
	release();
	uninstall();
});
