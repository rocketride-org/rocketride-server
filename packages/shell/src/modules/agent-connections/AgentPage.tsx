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

import { ReactElement, useMemo, useState } from 'react';

import { credentialTypeLabel } from './connectionForm';
import type { IAgent, IAgentConnectionsContext, IConnection, IConnectionType } from './api';
import { NodePanel } from './NodePanel';
import type { INodePanelActions } from './NodePanel';
import { agentProblemCount, attentionWords, connectionIndex, nodeRowStatus, scopeWords, unusableWords } from './model';
import { SettingsCard, SettingsLead } from '../../components/settings/SettingsParts';
import { OpenableRow } from './OpenableRow';
import { TypeTile } from './TypeTile';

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
	const problems = agentProblemCount(agent, ctx, byId, types);

	/** A type's display name. */
	const labelOf = (type: string): string => types.find((candidate) => candidate.type === type)?.label ?? credentialTypeLabel(type);

	// The lead's status: how many nodes need attention, or ready to run
	const status =
		problems > 0 ? (
			<span className="rr-set-acbad">{attentionWords(problems)}</span>
		) : (
			<span className="rr-set-acbadge">
				<i className="rr-set-acdot" aria-hidden="true" />
				<span>Ready to run</span>
			</span>
		);

	return (
		<div className="rr-set-stack">
			<SettingsLead text="The nodes in this agent that connect to a service, and the connection you will use. Select a node to choose its connections." right={status} />
			<SettingsCard header="Nodes" caption className="rr-set-accard">
				{agent.nodes.length === 0 && <p className="rr-set-acnone">No node in this agent connects to a service.</p>}
				{agent.nodes.map((node) => {
					// The row's status: the resolved connection and whence, or what is wrong
					const row = nodeRowStatus(node, ctx, byId, types);
					const type = types.find((candidate) => candidate.type === node.type);
					let status: ReactElement;
					if (row.kind === 'not_set') status = <span className="rr-set-acbad">Not set</span>;
					else if (row.kind === 'unusable') status = <span className="rr-set-acbad">{unusableWords(row.level, ctx)}</span>;
					else if (row.kind === 'needs_access') status = <span className="rr-set-acwarn">{`${row.connection.name}: needs access (${scopeWords(row.missing, type)})`}</span>;
					else
						status = (
							<>
								<i className="rr-set-acdot" aria-hidden="true" />
								<span>{row.connection.name}</span>
								<span className="rr-set-acfrom">{`· ${row.from}`}</span>
							</>
						);
					// The row, its Edit button and its keys open the node, once
					return (
						<OpenableRow key={node.nodeId} node onOpen={() => onEdit(node.nodeId)}>
							<TypeTile label={labelOf(node.type)} type={node.type} size={20} />
							<b className="rr-set-acname">{node.title}</b>
							<span className="rr-set-acmeta is-used is-fixed">{labelOf(node.type)}</span>
							<span className="rr-set-acstatus">{status}</span>
						</OpenableRow>
					);
				})}
			</SettingsCard>
		</div>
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
