// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AgentIcon — the Agent rail icon: the Ringlet mascot in its 'ready' state.
 *
 * A thin compatibility wrapper over {@link AgentMascot} so existing imports
 * keep working. New code that needs a live state (thinking, working, done,
 * ...) should render `AgentMascot` directly with a `state` prop.
 */

import React from 'react';
import { AgentMascot } from './AgentMascot';

/** Props for {@link AgentIcon}. */
export interface AgentIconProps {
	/** Square size in px (the rail standard is 20). */
	size?: number;
}

/**
 * Renders the Agent glyph (the Ringlet mascot, 'ready' state).
 *
 * @param props - {@link AgentIconProps}.
 */
export const AgentIcon: React.FC<AgentIconProps> = ({ size = 20 }) => <AgentMascot state="ready" size={size} />;
