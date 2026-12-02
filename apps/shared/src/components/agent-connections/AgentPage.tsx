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

/**
 * AgentPage — an agent's page under Settings › Agent Connections: one
 * "Nodes" card listing each node that connects to a service, the service, and
 * the connection the PERSON will use with where it comes from ("yours", "the
 * Development team's default", "the workspace's default"), or a red "Not
 * set" / a "needs access" warning. Each is worked out by the server's own
 * rules from what it answered: the node's choices and needs (`agents`)
 * against the connections and what each allows (`list`), so a row says what
 * a run would be refused for. Edit (or the row) opens the node panel.
 */

import { CSSProperties, KeyboardEvent, ReactElement, useMemo, useState } from 'react';
import { Button, Card, ContentHeader, StatusBadge, StatusDot, commonStyles } from 'shell';

import { credentialTypeLabel } from './connectionForm';
import type { IAgent, IAgentConnectionsContext, IConnection, IConnectionType } from './api';
import { NodePanel } from './NodePanel';
import type { INodePanelActions } from './NodePanel';
import { agentProblemCount, attentionWords, connectionIndex, nodeRowStatus, scopeWords, unusableWords } from './model';
import { TypeTile } from './TypeTile';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The card body's own padding (rows run edge to edge of it).
	body: {
		padding: '8px 18px 12px',
	} as CSSProperties,

	// One node row: the whole row opens the node panel.
	row: {
		display: 'flex',
		alignItems: 'center',
		gap: 10,
		padding: '8px 0',
		borderBottom: '1px solid var(--rr-border)',
		cursor: 'pointer',
	} as CSSProperties,

	name: {
		...commonStyles.textEllipsis,
		width: 130,
		flex: 'none',
		fontSize: 12.5,
		fontWeight: 500,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	service: {
		...commonStyles.textEllipsis,
		width: 170,
		flex: 'none',
		fontSize: 11.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The connection the person will use, and where it comes from.
	status: {
		flex: 1,
		minWidth: 0,
		display: 'flex',
		alignItems: 'center',
		gap: 6,
		fontSize: 12.5,
		overflow: 'hidden',
		whiteSpace: 'nowrap',
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	from: {
		...commonStyles.textEllipsis,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	notSet: {
		fontWeight: 600,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	needsAccess: {
		...commonStyles.textEllipsis,
		fontWeight: 600,
		color: 'var(--rr-color-warning)',
	} as CSSProperties,

	// The header's attention count.
	attention: {
		fontSize: 11,
		fontWeight: 600,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	// The page's content gutter under the header.
	content: {
		...commonStyles.tabContent,
	} as CSSProperties,
};

// =============================================================================
// VIEW
// =============================================================================

/** Props for {@link AgentPageView}. */
export interface IAgentPageViewProps {
	/** The agent. */
	agent: IAgent;
	/** The caller. */
	ctx: IAgentConnectionsContext;
	/** Every connection the caller sees. */
	connections: IConnection[];
	/** The credential types. */
	types: IConnectionType[];
	/** Opens a node's panel. */
	onEdit: (nodeId: string) => void;
}

/**
 * Draws the agent's page (no state of its own).
 *
 * @param props - {@link IAgentPageViewProps}.
 * @returns The page.
 */
export function AgentPageView({ agent, ctx, connections, types, onEdit }: IAgentPageViewProps): ReactElement {
	const byId = useMemo(() => connectionIndex(connections), [connections]);
	const problems = agentProblemCount(agent, ctx, byId);

	/** A type's display name. */
	const labelOf = (type: string): string => types.find((candidate) => candidate.type === type)?.label ?? credentialTypeLabel(type);

	// The header's status: how many nodes need attention, or ready to run
	const status = problems > 0 ? <span style={styles.attention}>{attentionWords(problems)}</span> : <StatusBadge variant="success">Ready to run</StatusBadge>;

	return (
		<>
			<ContentHeader title={agent.name} subtitle="The nodes in this agent that connect to a service, and the connection you will use. Select a node to choose its connections." actions={status} />
			<div style={styles.content}>
				<Card header={<span style={commonStyles.labelUppercase}>Nodes</span>} noBodyPadding>
					<div style={styles.body}>
						{agent.nodes.map((node) => {
							// The row's status: the resolved connection and whence, or what is wrong
							const row = nodeRowStatus(node, ctx, byId);
							const type = types.find((candidate) => candidate.type === node.type);
							let status: ReactElement;
							if (row.kind === 'not_set') status = <span style={styles.notSet}>Not set</span>;
							else if (row.kind === 'unusable') status = <span style={styles.notSet}>{unusableWords(row.level, ctx)}</span>;
							else if (row.kind === 'needs_access') status = <span style={styles.needsAccess}>{`${row.connection.name}: needs access (${scopeWords(row.missing, type)})`}</span>;
							else
								status = (
									<>
										<StatusDot variant="success" />
										<span>{row.connection.name}</span>
										<span style={styles.from}>{`· ${row.from}`}</span>
									</>
								);
							/** Enter / Space on the row open the node, as its click does. */
							const onKey = (event: KeyboardEvent<HTMLDivElement>): void => {
								if (event.key === 'Enter' || event.key === ' ') {
									event.preventDefault();
									onEdit(node.nodeId);
								}
							};
							return (
								<div key={node.nodeId} style={styles.row} role="button" tabIndex={0} onClick={() => onEdit(node.nodeId)} onKeyDown={onKey}>
									<TypeTile label={labelOf(node.type)} size={20} />
									<span style={styles.name}>{node.title}</span>
									<span style={styles.service}>{labelOf(node.type)}</span>
									<span style={styles.status}>{status}</span>
									<Button variant="secondary" small onClick={() => onEdit(node.nodeId)}>
										Edit
									</Button>
								</div>
							);
						})}
					</div>
				</Card>
			</div>
		</>
	);
}

// =============================================================================
// PAGE
// =============================================================================

/** Props for {@link AgentPage}. */
export interface IAgentPageProps extends Omit<IAgentPageViewProps, 'onEdit'> {
	/** The operations. */
	actions: INodePanelActions;
}

/**
 * The agent's page with its node panel.
 *
 * @param props - {@link IAgentPageProps}.
 * @returns The page.
 */
export function AgentPage({ agent, ctx, connections, types, actions }: IAgentPageProps): ReactElement {
	// The node whose panel is open
	const [editing, setEditing] = useState<string | null>(null);
	const node = editing ? agent.nodes.find((candidate) => candidate.nodeId === editing) : undefined;

	return (
		<>
			<AgentPageView agent={agent} ctx={ctx} connections={connections} types={types} onEdit={setEditing} />
			{/* Keyed by node: another node's panel is another panel */}
			{node && <NodePanel key={node.nodeId} agent={agent} node={node} ctx={ctx} connections={connections} types={types} actions={actions} onClose={() => setEditing(null)} />}
		</>
	);
}
