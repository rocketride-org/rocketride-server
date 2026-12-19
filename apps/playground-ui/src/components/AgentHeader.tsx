// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * AgentHeader — the agent's icon, name and tagline (Advanced: publisher,
 * version and where it answered), with About, New conversation and the
 * Advanced / Simple view button. About shows the agent's README. An agent
 * with more than one way in names the open one beside its name, as a
 * switcher listing the others with what each takes (W6).
 */

import React, { useEffect, useRef, useState, type CSSProperties } from 'react';
import { AnchoredPopup, BxCheck, BxChevronDown, Button, MarkdownRenderer, Modal, PopupRow, commonStyles } from 'shell';
import { AgentTile } from './AgentTile';
import type { AgentInfo, AgentSource } from '../core/model';
import { wayHint, waysIn } from '../core/sources';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	header: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		padding: '10px 16px',
		borderBottom: '1px solid var(--rr-border)',
		backgroundColor: 'var(--rr-bg-paper)',
		flexShrink: 0,
	} as CSSProperties,
	text: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,
	nameRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
		minWidth: 0,
	} as CSSProperties,
	name: {
		...commonStyles.textEllipsis,
		fontSize: 14.5,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
	// The switcher's anchor: a span around the stock Button, which takes no ref.
	wayAnchor: {
		display: 'inline-flex',
		flexShrink: 0,
	} as CSSProperties,
	wayPopup: {
		...commonStyles.popupMenu,
		minWidth: 240,
	} as CSSProperties,
	wayMark: {
		width: 14,
		display: 'flex',
		flexShrink: 0,
	} as CSSProperties,
	wayName: {
		fontWeight: 600,
	} as CSSProperties,
	wayHint: {
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	tagline: {
		...commonStyles.textEllipsis,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	actions: {
		display: 'flex',
		alignItems: 'center',
		gap: 4,
		flexShrink: 0,
	} as CSSProperties,
	readme: {
		maxHeight: '60vh',
		overflowY: 'auto',
	} as CSSProperties,
	readmeEmpty: {
		...commonStyles.textMuted,
	} as CSSProperties,
};

// =============================================================================
// COMPONENT
// =============================================================================

/** Props for {@link AgentHeader}. */
export interface IAgentHeaderProps {
	/** The agent. */
	agent: AgentInfo;
	/** Simple view. */
	simple: boolean;
	/** Flips Simple / Advanced. */
	onToggleView: () => void;
	/** Starts a new conversation; omitted when the agent takes no requests. */
	onNewConversation?: () => void;
	/** Whether New conversation has anything to start fresh from. */
	canStartNew: boolean;
	/** Whether About (the README) is open. */
	aboutOpen: boolean;
	/** Opens or closes About. */
	onAboutChange: (open: boolean) => void;
	/** Opens another way in as its own connection; omitted, there is no switcher. */
	onPickWay?: (source: AgentSource) => void;
}

/**
 * The developer line: publisher, version, rung and team.
 *
 * @param agent - The agent.
 * @returns The line.
 */
function factsLine(agent: AgentInfo): string {
	const parts = [agent.listing.publisher ?? agent.pipe.split('.')[0]];
	parts.push(agent.version === null ? 'your Play run' : `v${agent.version}`);
	// step: the rung says where a published version came from; a run with no version was sent, so it has none to show
	if (agent.version !== null) parts.push(agent.rung === 'team' && agent.teamId ? `team ${agent.teamId}` : agent.rung);
	return parts.join(' · ');
}

/**
 * Renders the header.
 *
 * @param props - {@link IAgentHeaderProps}.
 * @returns The header.
 */
export const AgentHeader: React.FC<IAgentHeaderProps> = ({ agent, simple, onToggleView, onNewConversation, canStartNew, aboutOpen, onAboutChange, onPickWay }) => {
	const setAboutOpen = onAboutChange;
	const [readme, setReadme] = useState<string | null>(null);
	const [waysOpen, setWaysOpen] = useState(false);
	const wayRef = useRef<HTMLSpanElement>(null);
	const { listing } = agent;
	// The switcher shows only when the agent has two or more ways in and one is open.
	const ways = waysIn(agent.sources);
	const current = agent.source;
	const switcher = onPickWay && current && ways.length >= 2 && ways.includes(current);

	// step: the README is fetched once, when About first opens
	useEffect(() => {
		if (!aboutOpen || readme !== null || !listing.readme) return;
		fetch(listing.readme)
			.then((r) => (r.ok ? r.text() : ''))
			.then((text) => setReadme(text))
			.catch(() => setReadme(''));
	}, [aboutOpen, readme, listing.readme]);

	return (
		<div style={styles.header}>
			<AgentTile name={listing.name} icon={listing.icon} size="m" />
			<div style={styles.text}>
				<div style={styles.nameRow}>
					<div style={styles.name}>{listing.name}</div>
					{switcher && (
						<span ref={wayRef} style={styles.wayAnchor}>
							<Button variant="secondary" mini pressed={waysOpen} title="Another way in" onClick={() => setWaysOpen((open) => !open)}>
								{current.name} <BxChevronDown size={12} />
							</Button>
						</span>
					)}
				</div>
				<div style={styles.tagline}>{simple ? (listing.tagline ?? '') : factsLine(agent)}</div>
			</div>
			{switcher && (
				<AnchoredPopup anchorRef={wayRef} open={waysOpen} onClose={() => setWaysOpen(false)} style={styles.wayPopup}>
					{ways.map((way) => (
						<PopupRow
							key={way.address}
							onClick={() => {
								setWaysOpen(false);
								if (way !== current) onPickWay(way);
							}}
						>
							<span style={styles.wayMark}>{way === current && <BxCheck size={14} />}</span>
							<span>
								<div style={styles.wayName}>{way.name}</div>
								{wayHint(way) && <div style={styles.wayHint}>{wayHint(way)}</div>}
							</span>
						</PopupRow>
					))}
				</AnchoredPopup>
			)}
			<div style={styles.actions}>
				<Button variant="ghost" small onClick={() => setAboutOpen(true)}>
					About
				</Button>
				{onNewConversation && (
					<Button variant="ghost" small disabled={!canStartNew} onClick={onNewConversation}>
						New conversation
					</Button>
				)}
				<Button variant="secondary" small pressed={!simple} onClick={onToggleView}>
					{simple ? 'Advanced' : 'Simple view'}
				</Button>
			</div>
			{aboutOpen && (
				<Modal title={listing.name} onClose={() => setAboutOpen(false)} width={640}>
					<div style={styles.readme}>{listing.readme === undefined ? <div style={styles.readmeEmpty}>{listing.tagline ?? `${listing.name} has no README.`}</div> : readme === null ? <div style={styles.readmeEmpty}>Loading…</div> : <MarkdownRenderer content={readme || `${listing.name} has no README.`} baseUrl={listing.readme} readme />}</div>
				</Modal>
			)}
		</div>
	);
};
