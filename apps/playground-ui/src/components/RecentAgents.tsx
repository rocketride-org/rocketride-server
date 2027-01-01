// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * RecentAgents — the sidebar: the search field that opens an agent
 * (OpenSearch), then every agent the caller has opened with its
 * conversations under it, newest first. While the search is active its
 * lists show in the tree's place. The rows follow the Agent and Pipelines
 * sidebar panels' anatomy (panelStyles: the row, the 14px chevron slot, the
 * child indent, the hover-revealed action); the shell has no tree control.
 */

import React, { useState, type CSSProperties } from 'react';
import { BxChevronDown, BxChevronRight, BxTrash, BxX, ConfirmDialog, commonStyles } from 'shell';
import { PANEL_HOVER_BG, panelStyles } from 'shared/tools/core/chrome/panelStyles';
import { AgentTile } from './AgentTile';
import { OpenSearch } from './OpenSearch';
import { relativeDate } from '../core/friendly';
import type { RecentAgent } from '../core/history';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	agent: {
		...panelStyles.row,
		gap: 7,
		padding: '4px 8px 4px 4px',
		lineHeight: '18px',
	} as CSSProperties,
	chevron: {
		width: 14,
		display: 'flex',
		alignItems: 'center',
		justifyContent: 'center',
		color: 'var(--rr-text-secondary)',
		flexShrink: 0,
	} as CSSProperties,
	agentText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,
	agentName: {
		...commonStyles.textEllipsis,
		fontWeight: 600,
	} as CSSProperties,
	agentNote: {
		...commonStyles.textEllipsis,
		fontSize: 11,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	conversation: {
		...panelStyles.row,
		alignItems: 'flex-start',
		padding: '3px 8px 3px 32px',
		lineHeight: '18px',
	} as CSSProperties,
	conversationText: {
		flex: 1,
		minWidth: 0,
		padding: '1px 0',
	} as CSSProperties,
	conversationTitle: {
		...commonStyles.textEllipsis,
		fontSize: 12.5,
	} as CSSProperties,
	conversationTitleNew: {
		...commonStyles.textEllipsis,
		fontSize: 12.5,
		fontStyle: 'italic',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	conversationDate: {
		fontSize: 11,
		lineHeight: '14px',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	// The open row, as the Agent sidebar panel marks its open session.
	selected: {
		background: PANEL_HOVER_BG,
		fontWeight: 600,
	} as CSSProperties,
	hovered: {
		background: PANEL_HOVER_BG,
	} as CSSProperties,
};

// =============================================================================
// TYPES
// =============================================================================

/** What is open on the right. */
export interface TreeSelection {
	/** The opened agent shown on the right, or null for the picker. */
	agentId: string | null;
	/** The open conversation, or null for a new one. */
	sessionId: string | null;
}

/** Props for {@link RecentAgents}. */
export interface IRecentAgentsProps {
	/** Every opened agent with its conversations. */
	tree: RecentAgent[];
	/** What is open. */
	selected: TreeSelection;
	/** Opened agents that work on their own (no conversations, never sent to). */
	onItsOwn: ReadonlySet<string>;
	/** Which opened agents are expanded (the one shown always is). */
	expanded: Readonly<Record<string, boolean>>;
	/** Flips an opened agent's expanded state. */
	onToggle: (agentId: string) => void;
	/** Simple view (the search says "agent" and lists no Play runs). */
	simple: boolean;
	/** Show the search's lists while the field is idle when no agent is opened yet (the dev tool, where no picker fills the page). */
	listsWhenEmpty: boolean;
	/** Opens what the search found: an address and its name. */
	onOpenAddress: (address: string, name: string) => void;
	/** Shows an opened agent (its newest conversation, or a new one). */
	onOpenAgent: (agentId: string) => void;
	/** Opens one conversation. */
	onOpenConversation: (agentId: string, sessionId: string) => void;
	/** Removes an opened agent from the list with the conversations the confirmation counted. */
	onRemoveAgent: (agentId: string, sessionIds: string[]) => void;
	/** Deletes one conversation. */
	onDeleteConversation: (sessionId: string) => void;
	/** Where the tree could not be read, if it could not. */
	error?: string | null;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the list of opened agents.
 *
 * @param props - {@link IRecentAgentsProps}.
 * @returns The sidebar body.
 */
export const RecentAgents: React.FC<IRecentAgentsProps> = ({ tree, selected, onItsOwn, expanded, onToggle, simple, listsWhenEmpty, onOpenAddress, onOpenAgent, onOpenConversation, onRemoveAgent, onDeleteConversation, error }) => {
	const [hovered, setHovered] = useState<string | null>(null);
	const [confirming, setConfirming] = useState<RecentAgent | null>(null);

	// A selected agent with no conversation open has a New conversation row.
	const openIsNew = selected.agentId !== null && selected.sessionId === null;
	const selectedIsListed = tree.some((n) => n.group.id === selected.agentId);

	return (
		<div style={panelStyles.panelColumn}>
			<OpenSearch simple={simple} alwaysOpen={listsWhenEmpty && tree.length === 0 && !error} onOpen={onOpenAddress}>
				<>
					<div style={panelStyles.sectionLabel}>{simple ? 'Recent agents' : 'Recent pipelines'}</div>
					<div style={panelStyles.sectionList}>
						{error && <div style={panelStyles.emptyLine}>{error}</div>}
						{tree.length === 0 && !selectedIsListed && <div style={panelStyles.emptyLine}>None yet.</div>}
						{tree.map((node) => {
							const id = node.group.id;
							const isOpen = id === selected.agentId;
							const itsOwn = onItsOwn.has(id);
							const showNew = isOpen && openIsNew && !itsOwn;
							const hasChildren = node.conversations.length > 0 || showNew;
							const isExpanded = isOpen || !!expanded[id];
							const rowKey = `c:${id}`;
							return (
								<React.Fragment key={id}>
									<div
										role="button"
										tabIndex={0}
										title={id}
										style={{ ...styles.agent, ...(isOpen && (itsOwn || !hasChildren) ? styles.selected : hovered === rowKey ? styles.hovered : {}) }}
										onMouseEnter={() => setHovered(rowKey)}
										onMouseLeave={() => setHovered(null)}
										onClick={() => (isOpen ? onToggle(id) : onOpenAgent(id))}
										onKeyDown={(e) => {
											if (e.target !== e.currentTarget || (e.key !== 'Enter' && e.key !== ' ')) return;
											e.preventDefault();
											onOpenAgent(id);
										}}
									>
										<span
											style={styles.chevron}
											onClick={(e) => {
												e.stopPropagation();
												if (hasChildren) onToggle(id);
											}}
										>
											{hasChildren ? isExpanded ? <BxChevronDown size={14} /> : <BxChevronRight size={14} /> : null}
										</span>
										<AgentTile name={node.group.title} icon={node.group.icon} size="s" />
										<div style={styles.agentText}>
											<div style={styles.agentName}>{node.group.title}</div>
											{/* The way in, when the agent has more than one (W6); else whether it runs on its own. */}
											{node.group.subtitle ? <div style={styles.agentNote}>{node.group.subtitle}</div> : itsOwn && <div style={styles.agentNote}>Runs on its own</div>}
										</div>
										{/* The hover action is a bare icon in the sibling panels' anatomy (panelStyles.actionBtn); the shell has no icon-button control. */}
										<button
											style={panelStyles.actionBtn('var(--rr-text-secondary)')}
											title="Remove from this list"
											onClick={(e) => {
												e.stopPropagation();
												setConfirming(node);
											}}
										>
											<BxX size={14} />
										</button>
									</div>
									{isExpanded && showNew && (
										<div style={{ ...styles.conversation, ...styles.selected }}>
											<div style={styles.conversationText}>
												<div style={styles.conversationTitleNew}>New conversation</div>
											</div>
										</div>
									)}
									{isExpanded &&
										node.conversations.map((meta) => {
											const convKey = `s:${meta.sessionId}`;
											const active = isOpen && selected.sessionId === meta.sessionId;
											return (
												<div
													key={meta.sessionId}
													role="button"
													tabIndex={0}
													title={meta.title}
													style={{ ...styles.conversation, ...(active ? styles.selected : hovered === convKey ? styles.hovered : {}) }}
													onMouseEnter={() => setHovered(convKey)}
													onMouseLeave={() => setHovered(null)}
													onFocus={() => setHovered(convKey)}
													onClick={() => onOpenConversation(id, meta.sessionId)}
													onKeyDown={(e) => {
														if (e.target !== e.currentTarget || (e.key !== 'Enter' && e.key !== ' ')) return;
														e.preventDefault();
														onOpenConversation(id, meta.sessionId);
													}}
												>
													<div style={styles.conversationText}>
														<div style={styles.conversationTitle}>{meta.title}</div>
														<div style={styles.conversationDate}>{relativeDate(meta.date)}</div>
													</div>
													{hovered === convKey && (
														<button
															style={panelStyles.actionBtn('var(--rr-text-secondary)')}
															title="Delete conversation"
															onClick={(e) => {
																e.stopPropagation();
																onDeleteConversation(meta.sessionId);
															}}
														>
															<BxTrash size={14} />
														</button>
													)}
												</div>
											);
										})}
								</React.Fragment>
							);
						})}
					</div>
				</>
			</OpenSearch>
			{confirming && (
				<ConfirmDialog
					title={`Remove ${confirming.group.title}?`}
					message={confirming.conversations.length === 0 ? 'It leaves this list.' : `Its ${confirming.conversations.length === 1 ? 'conversation is' : `${confirming.conversations.length} conversations are`} deleted too.`}
					confirmLabel="Remove"
					destructive
					onConfirm={() => {
						onRemoveAgent(
							confirming.group.id,
							confirming.conversations.map((c) => c.sessionId)
						);
						setConfirming(null);
					}}
					onCancel={() => setConfirming(null)}
				/>
			)}
		</div>
	);
};
