// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * The 20px monochrome Ringlet beside each agent segment of the transcript
 * chat. Decorative (aria-hidden): LiveAgentMascot stays the one screen-reader
 * voice of the agent's state.
 */

import React from 'react';
import type { CSSProperties } from 'react';

import { useAgentSessionState } from '../../modules/agent/agentStatus';
import type { AgentMascotState } from '../../modules/agent/agentStatus';
import { AgentMascot } from './AgentMascot';

const AVATAR_PX = 20;

const styles = {
	// The box the glyph and its dot sit in; the colour is the glyph's ink.
	box: (muted: boolean): CSSProperties => ({
		position: 'relative',
		display: 'inline-flex',
		width: AVATAR_PX,
		height: AVATAR_PX,
		flexShrink: 0,
		color: muted ? 'var(--rr-text-secondary)' : 'var(--rr-text-primary)',
	}),
	// The needs-you dot, bottom right, ringed in the thread's ground so it reads over the glyph.
	dot: {
		position: 'absolute',
		right: -3,
		bottom: -2,
		width: 8,
		height: 8,
		borderRadius: '50%',
		background: 'var(--rr-brand)',
		boxShadow: '0 0 0 2px var(--rr-bg-default)',
	} as CSSProperties,
};

/** An older segment's avatar (`old`: still and grey), or the latest's, with the brand dot while the agent needs you. */
const AgentAvatar: React.FC<{ state: AgentMascotState; old?: boolean }> = ({ state, old = false }) => (
	<span aria-hidden="true" style={styles.box(old)}>
		<AgentMascot state={state} size={AVATAR_PX} still={old} />
		{!old && state === 'needs-you' && <span style={styles.dot} />}
	</span>
);

/** Reads the session's live state from the status store, so a state change redraws one small SVG, not the thread. */
const LiveAgentAvatar: React.FC<{ sessionId: string }> = ({ sessionId }) => <AgentAvatar state={useAgentSessionState(sessionId)} />;

/** The avatar a segment shows: the live one for the thread's latest segment, else a still, grey 'ready' ('stuck' when that segment's turn failed). */
export function segmentAvatar(sessionId: string, isLatest: boolean, failed: boolean): React.ReactNode {
	if (isLatest) return <LiveAgentAvatar sessionId={sessionId} />;
	return <AgentAvatar state={failed ? 'stuck' : 'ready'} old />;
}
