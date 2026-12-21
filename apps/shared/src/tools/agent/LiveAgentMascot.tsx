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
// Registered ONCE by the host, it subscribes to the agent-status store itself.
// The rail button's name stays "Agent", so the copy given `announce` keeps a
// polite live region that says when the agent needs the person or is stuck.
// =============================================================================

import React from 'react';
import { createPortal } from 'react-dom';
import { commonStyles } from 'shell';
import { useAgentStatus } from '../../modules/agent/agentStatus';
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

// One live region per page however many glyphs are mounted (a rail and an overflow menu can both draw
// one): the first glyph mounted keeps it. On globalThis, as the status store is, so a module loaded once
// per remote still agrees.
type Speakers = { order: object[]; listeners: Set<() => void> };
const SPEAKERS_KEY = Symbol.for('rocketride.agent.speakers');
const realm = globalThis as unknown as { [SPEAKERS_KEY]?: Speakers };
const speakers = (realm[SPEAKERS_KEY] ??= { order: [], listeners: new Set() });
const changed = (): void => speakers.listeners.forEach((listener) => listener());

/** Whether this glyph (`token`) is the one that keeps the page's live region. */
function useIsSpeaker(token: object, wanted: boolean): boolean {
	React.useEffect(() => {
		if (!wanted) return undefined;
		speakers.order.push(token);
		changed();
		return () => {
			speakers.order = speakers.order.filter((t) => t !== token);
			changed();
		};
	}, [token, wanted]);
	return React.useSyncExternalStore(
		(listener) => {
			speakers.listeners.add(listener);
			return () => void speakers.listeners.delete(listener);
		},
		() => speakers.order[0] === token,
		() => false
	);
}

/**
 * The agent mascot driven by the live aggregate agent status.
 *
 * @param props.size - Rendered size in px.
 * @param props.zoom - Draws the glyph larger inside the same box (see AgentMascot).
 * @param props.announce - False to never keep the polite live region. By default the first glyph on the
 *   page keeps it, drawn in the document's body, not inside the glyph: a rail tab's children are
 *   presentational, and a compact rail may be hidden.
 */
export const LiveAgentMascot: React.FC<{ size?: number; zoom?: number; announce?: boolean }> = ({ size, zoom, announce = true }) => {
	const state = useAgentStatus();
	const [token] = React.useState(() => ({}));
	const speaker = useIsSpeaker(token, announce);
	const region = speaker && typeof document !== 'undefined' && (
		<span role="status" aria-live="polite" aria-atomic="true" style={commonStyles.srOnly}>
			{agentStateAnnouncement(state)}
		</span>
	);
	return (
		<>
			{region && createPortal(region, document.body)}
			<AgentMascot state={state} size={size} zoom={zoom} />
		</>
	);
};

export default LiveAgentMascot;
