// MIT License
//
// Copyright (c) 2026 Aparavi Software AG
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.

// =============================================================================
// LIVE AGENT MASCOT — the rail's self-updating agent glyph
// =============================================================================
//
// A stable component the host registers ONCE (e.g. in a memoized rail item
// list): it subscribes to the realm's agent-status store itself, so the
// host never re-renders it to change state.
//
// The rail button's name stays "Agent", so a screen reader would never hear
// that the agent waits on the person. While any live mascot is mounted, one
// polite live region (shared by every copy of the glyph, so a state is said
// once) says so when the agent comes to need the person or gets stuck. A
// connection that drops and comes back to the same state, or a question
// answered while an error already said is still up, does not say it again.
// =============================================================================

import React, { useEffect } from 'react';
import { getAgentSessionState, getAgentStatus, subscribeAgentStatus, useAgentStatus } from '../../modules/agent/agentStatus';
import type { AgentMascotState } from '../../modules/agent/agentStatus';
import { AgentMascot } from './AgentMascot';

/**
 * What the live region says for a state: only the states that ask something of the person are said.
 *
 * @param state - The aggregate agent state.
 * @returns The sentence, or '' for a state that is not announced.
 */
export function agentStateAnnouncement(state: AgentMascotState): string {
	if (state === 'needs-you') return 'The agent needs your input.';
	if (state === 'stuck') return 'The agent is stuck.';
	return '';
}

/** The shared live region: how many mascots hold it, and how to take it down. */
type Announcer = { holds: number; dispose: () => void };

/** On globalThis, as the store is: a module loaded once per remote must still make one region. */
const ANNOUNCER_KEY = Symbol.for('rocketride.agent.announcer');
const realm = globalThis as unknown as { [ANNOUNCER_KEY]?: Announcer };

/**
 * Holds the shared live region open: the first hold adds it to the document and follows the store, the
 * last release removes it.
 *
 * @param doc - The document the region lives in.
 * @returns Release; calling it again does nothing.
 */
export function holdAgentAnnouncer(doc: Document): () => void {
	if (!realm[ANNOUNCER_KEY]) {
		const region = doc.createElement('div');
		region.setAttribute('role', 'status');
		region.setAttribute('aria-live', 'polite');
		// Visually hidden, still read
		Object.assign(region.style, { position: 'absolute', width: '1px', height: '1px', margin: '-1px', padding: '0', border: '0', overflow: 'hidden', clip: 'rect(0 0 0 0)', whiteSpace: 'nowrap' });
		doc.body.appendChild(region);
		let said = '';
		/** What was said for each session, while that session is still in that state. */
		const told = new Map<string, string>();
		const update = (): void => {
			const { state, sessionId } = getAgentStatus();
			// Offline empties the region but keeps what was said, so a connection that comes back to the same state is not news
			if (state === 'offline') {
				region.textContent = '';
				return;
			}
			// a session whose own state moved off what was said for it (or that closed) is news again next time
			told.forEach((text, id) => {
				if (agentStateAnnouncement(getAgentSessionState(id)) !== text) told.delete(id);
			});
			const text = agentStateAnnouncement(state);
			const heard = text === said || (sessionId !== undefined && text !== '' && told.get(sessionId) === text);
			said = text;
			if (sessionId !== undefined && text !== '') told.set(sessionId, text);
			if (heard) {
				if (text !== region.textContent) region.textContent = '';
				return;
			}
			region.textContent = text;
		};
		// The state the glyph shows when it mounts is not news; only a change to it is said
		const first = getAgentStatus();
		said = agentStateAnnouncement(first.state);
		if (first.sessionId !== undefined && said !== '') told.set(first.sessionId, said);
		const unsubscribe = subscribeAgentStatus(update);
		realm[ANNOUNCER_KEY] = {
			holds: 0,
			dispose: () => {
				unsubscribe();
				region.parentNode?.removeChild(region);
			},
		};
	}
	const held = realm[ANNOUNCER_KEY] as Announcer;
	held.holds++;
	let released = false;
	return () => {
		if (released || realm[ANNOUNCER_KEY] !== held) return;
		released = true;
		held.holds--;
		if (held.holds > 0) return;
		held.dispose();
		delete realm[ANNOUNCER_KEY];
	};
}

/**
 * The agent mascot driven by the live aggregate agent status.
 *
 * @param props.size - Rendered size in px.
 * @param props.zoom - Draws the glyph larger inside the same box (see AgentMascot).
 */
export const LiveAgentMascot: React.FC<{ size?: number; zoom?: number }> = ({ size, zoom }) => {
	const { state } = useAgentStatus();
	useEffect(() => holdAgentAnnouncer(document), []);
	return <AgentMascot state={state} {...(size !== undefined ? { size } : {})} {...(zoom !== undefined ? { zoom } : {})} />;
};

export default LiveAgentMascot;
