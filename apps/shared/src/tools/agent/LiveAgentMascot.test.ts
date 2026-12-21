// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

// The rail's live region: the rail button is named "Agent" whatever the mascot shows, so one polite live
// region, shared by every copy of the glyph, says when the agent comes to need the person or gets stuck.
// The first hold adds it and the last release removes it; a state the glyph already showed is not said.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { openAgentSession, reportAgentSession, setAgentConnection } from '../../modules/agent/agentStatus';
import { agentStateAnnouncement, holdAgentAnnouncer } from './LiveAgentMascot';

/** The smallest element and document the announcer writes to. */
interface FakeElement {
	attributes: Record<string, string>;
	style: Record<string, string>;
	textContent: string;
	parentNode: FakeBody | null;
	setAttribute(name: string, value: string): void;
}
interface FakeBody {
	children: FakeElement[];
	appendChild(child: FakeElement): void;
	removeChild(child: FakeElement): void;
}

function fakeDocument(): { doc: Document; body: FakeBody } {
	const body: FakeBody = {
		children: [],
		appendChild(child) {
			this.children.push(child);
			child.parentNode = this;
		},
		removeChild(child) {
			this.children.splice(this.children.indexOf(child), 1);
			child.parentNode = null;
		},
	};
	const doc = {
		body,
		createElement: (): FakeElement => ({
			attributes: {},
			style: {},
			textContent: '',
			parentNode: null,
			setAttribute(name, value) {
				this.attributes[name] = value;
			},
		}),
	};
	return { doc: doc as unknown as Document, body };
}

test('only the states that ask something of the person are said', () => {
	assert.equal(agentStateAnnouncement('needs-you'), 'The agent needs your input.');
	assert.equal(agentStateAnnouncement('stuck'), 'The agent is stuck.');
	for (const state of ['offline', 'idle', 'ready', 'listening', 'thinking', 'working', 'done'] as const) assert.equal(agentStateAnnouncement(state), '');
});

test('one polite region for every glyph says needs-you and stuck when they come, and goes with the last glyph', () => {
	setAgentConnection(true);
	const { doc, body } = fakeDocument();
	const first = holdAgentAnnouncer(doc);
	const second = holdAgentAnnouncer(doc);
	assert.equal(body.children.length, 1, 'two glyphs, one region');
	const region = body.children[0];
	assert.equal(region.attributes.role, 'status');
	assert.equal(region.attributes['aria-live'], 'polite');
	assert.equal(region.textContent, '', 'nothing to say yet');

	const release = openAgentSession('announcer-session');
	reportAgentSession('announcer-session', { state: 'listening' });
	assert.equal(region.textContent, '');
	reportAgentSession('announcer-session', { state: 'needs-you' });
	assert.equal(region.textContent, 'The agent needs your input.');
	reportAgentSession('announcer-session', { state: 'thinking' });
	assert.equal(region.textContent, '', 'answered: the region empties, so the next need is said again');
	reportAgentSession('announcer-session', { state: 'stuck' });
	assert.equal(region.textContent, 'The agent is stuck.');

	first();
	first();
	assert.equal(body.children.length, 1, 'a glyph still shows: the region stays, and a second release does nothing');
	second();
	assert.equal(body.children.length, 0, 'the last glyph took the region with it');
	reportAgentSession('announcer-session', { state: 'needs-you' });
	assert.equal(region.textContent, 'The agent is stuck.', 'a removed region hears nothing more');

	const again = holdAgentAnnouncer(doc);
	assert.equal(body.children.length, 1);
	assert.equal(body.children[0].textContent, '', 'a state the glyph already shows when it mounts is not news');
	again();
	release();
	setAgentConnection(false);
});

test('a connection that drops and comes back to the same state does not say it again', () => {
	setAgentConnection(true);
	const { doc, body } = fakeDocument();
	const release = holdAgentAnnouncer(doc);
	const region = body.children[0];
	const close = openAgentSession('flap-session');
	reportAgentSession('flap-session', { state: 'stuck' });
	assert.equal(region.textContent, 'The agent is stuck.');
	setAgentConnection(false);
	assert.equal(region.textContent, '', 'offline: nothing stale is left to read');
	setAgentConnection(true);
	assert.equal(region.textContent, '', 'back on the same state: already said');
	setAgentConnection(false);
	reportAgentSession('flap-session', { state: 'needs-you' });
	setAgentConnection(true);
	assert.equal(region.textContent, 'The agent needs your input.', 'a state that changed while away is said');
	reportAgentSession('flap-session', { state: 'ready' });
	assert.equal(region.textContent, '');
	reportAgentSession('flap-session', { state: 'needs-you' });
	assert.equal(region.textContent, 'The agent needs your input.', 'once it cleared, the same state is news again');
	release();
	close();
	setAgentConnection(false);
});

test('answering a question does not say again an error that was already said', () => {
	setAgentConnection(true);
	const { doc, body } = fakeDocument();
	const release = holdAgentAnnouncer(doc);
	const region = body.children[0];
	const closeA = openAgentSession('old-error');
	const closeB = openAgentSession('asks');
	reportAgentSession('old-error', { state: 'stuck' });
	assert.equal(region.textContent, 'The agent is stuck.');
	reportAgentSession('asks', { state: 'needs-you' });
	assert.equal(region.textContent, 'The agent needs your input.', 'a question is said though an error is up');
	reportAgentSession('asks', { state: 'thinking' });
	assert.equal(region.textContent, '', 'answered: the same error is not said again');
	reportAgentSession('old-error', { state: 'ready' });
	reportAgentSession('old-error', { state: 'stuck' });
	assert.equal(region.textContent, 'The agent is stuck.', 'a new failure in it is');
	release();
	closeA();
	closeB();
	setAgentConnection(false);
});
