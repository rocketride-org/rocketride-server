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
 * ServicePage — a service's page under Settings › Agent Connections: its
 * connections at each level the person manages, one card per level ("My
 * connections"; one "Team <name> connections" card per team they
 * administer; "Workspace connections" for a workspace admin), each with
 * compact rows (name · server, account or masked key · used by N · status ·
 * Edit) and "+ Add Connection". A connection that cannot be used (its
 * `problem`) says why under its row; Edit opens it, with Delete. A member
 * sees their own card and a note that team and workspace connections are
 * managed by their admins.
 */

import { CSSProperties, Fragment, ReactElement, useState } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { Card } from '../../components/card/Card';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import { StatusDot } from '../../components/status-badge/StatusBadge';
import { commonStyles } from '../../themes/styles';

import type { IAgentConnectionsContext, IConnection, IConnectionType, LevelRef } from './api';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { connectionDot, connectionSummary, connectionsOwnedBy, levelKey, usedByWords } from './model';
import { OpenableRow } from './OpenableRow';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The card body's own padding.
	body: {
		padding: '8px 18px 12px',
	} as CSSProperties,

	name: {
		...commonStyles.textEllipsis,
		width: 160,
		flex: 'none',
		fontSize: 12.5,
		fontWeight: 500,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	summary: {
		...commonStyles.textEllipsis,
		...commonStyles.fontMono,
		flex: 1,
		minWidth: 0,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	usedBy: {
		width: 80,
		flex: 'none',
		fontSize: 11.5,
		textAlign: 'right',
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// The status dot's tooltip carrier.
	dot: {
		display: 'inline-flex',
		flex: 'none',
	} as CSSProperties,

	empty: {
		padding: '8px 0',
		fontSize: 12,
		color: 'var(--rr-text-disabled)',
	} as CSSProperties,

	// Why a connection cannot be used, under its row.
	problem: {
		padding: '8px 0',
		borderBottom: '1px solid var(--rr-border)',
	} as CSSProperties,

	addRow: {
		paddingTop: 8,
	} as CSSProperties,

	// A member's note under their own card.
	note: {
		...commonStyles.textMuted,
		marginBottom: 12,
	} as CSSProperties,

	// Space between the level cards.
	cardGap: {
		marginBottom: 14,
	} as CSSProperties,

	content: {
		...commonStyles.tabContent,
	} as CSSProperties,
};

// =============================================================================
// VIEW
// =============================================================================

/** Props for {@link ServicePageView}. */
export interface IServicePageViewProps {
	/** The service's credential type. */
	type: IConnectionType;
	/** The caller (which cards they see). */
	ctx: IAgentConnectionsContext;
	/** Every connection the caller sees. */
	connections: IConnection[];
	/** Opens the panel to add a connection at a level. */
	onAdd: (level: LevelRef) => void;
	/** Opens a connection's panel. */
	onEdit: (connection: IConnection) => void;
	/** Back to the Connections landing it was opened from, when it was. */
	onBack?: () => void;
}

/** One card: the level and its heading. */
interface ILevelCard {
	level: LevelRef;
	heading: string;
}

/**
 * The cards the caller sees: their own, each team they administer, the workspace for its admins.
 *
 * @param ctx - The caller.
 * @returns The cards.
 */
export function levelCards(ctx: IAgentConnectionsContext): ILevelCard[] {
	// Their own always; one card per administered team (no team dropdown); the workspace for its admins
	const cards: ILevelCard[] = [{ level: { kind: 'user' }, heading: 'My connections' }];
	for (const team of ctx.teamsAdministered) cards.push({ level: { kind: 'team', teamId: team.id }, heading: `Team ${team.name} connections` });
	if (ctx.workspaceAdmin) cards.push({ level: { kind: 'org' }, heading: 'Workspace connections' });
	return cards;
}

/**
 * Draws a service's page (no state of its own).
 *
 * @param props - {@link IServicePageViewProps}.
 * @returns The page.
 */
export function ServicePageView({ type, ctx, connections, onAdd, onEdit, onBack }: IServicePageViewProps): ReactElement {
	// A member administers nothing: their own card and a note
	const member = !ctx.workspaceAdmin && ctx.teamsAdministered.length === 0;
	// Opened from the Connections landing: the way back to it
	const back = onBack ? (
		<Button variant="ghost" small onClick={onBack}>
			All connections
		</Button>
	) : undefined;

	return (
		<>
			<ContentHeader title={type.label} subtitle={`Your ${type.label} servers and keys, at each level.`} actions={back} />
			<div style={styles.content}>
				{levelCards(ctx).map((card) => {
					// The level's own connections of this type
					const own = connectionsOwnedBy(connections, type.type, card.level);
					return (
						<div key={levelKey(card.level)} style={styles.cardGap}>
							<Card header={<span style={commonStyles.labelUppercase}>{card.heading}</span>} noBodyPadding>
								<div style={styles.body}>
									{own.map((connection) => {
										const dot = connectionDot(connection);
										// The row, its Edit button and its keys open the connection, once; one that cannot be used says why under it
										return (
											<Fragment key={connection.id}>
												<OpenableRow onOpen={() => onEdit(connection)}>
													<span style={styles.name}>{connection.name}</span>
													<span style={styles.summary}>{connectionSummary(connection, type)}</span>
													<span style={styles.usedBy}>{usedByWords(connection.usedBy)}</span>
													<span style={styles.dot} title={dot.title}>
														<StatusDot variant={dot.variant} />
													</span>
												</OpenableRow>
												{connection.problem && (
													<div style={styles.problem}>
														<Banner variant="warning">{connection.problem}</Banner>
													</div>
												)}
											</Fragment>
										);
									})}
									{own.length === 0 && <div style={styles.empty}>{`No ${type.label} connections at this level.`}</div>}
									<div style={styles.addRow}>
										<Button variant="secondary" small onClick={() => onAdd(card.level)}>
											+ Add Connection
										</Button>
									</div>
								</div>
							</Card>
						</div>
					);
				})}
				{member && <div style={styles.note}>Team and workspace connections are managed by their admins.</div>}
			</div>
		</>
	);
}

// =============================================================================
// PAGE
// =============================================================================

/** Props for {@link ServicePage}. */
export interface IServicePageProps extends Omit<IServicePageViewProps, 'onAdd' | 'onEdit'> {
	/** The keyring operations. */
	actions: IConnectionActions;
}

/** Which connection panel is open. */
type PanelState = { mode: 'add'; level: LevelRef } | { mode: 'edit'; connectionId: string } | null;

/**
 * A service's page with its connection panel.
 *
 * @param props - {@link IServicePageProps}.
 * @returns The page.
 */
export function ServicePage({ type, ctx, connections, actions, onBack }: IServicePageProps): ReactElement {
	const [panel, setPanel] = useState<PanelState>(null);
	// The edited connection as last loaded (a delete elsewhere closes its panel)
	const edited = panel?.mode === 'edit' ? connections.find((connection) => connection.id === panel.connectionId) : undefined;

	return (
		<>
			<ServicePageView type={type} ctx={ctx} connections={connections} onAdd={(level) => setPanel({ mode: 'add', level })} onEdit={(connection) => setPanel({ mode: 'edit', connectionId: connection.id })} {...(onBack ? { onBack } : {})} />
			{/* Keyed by what it shows: another connection is another record */}
			{panel?.mode === 'add' && <ConnectionPanel key={`add:${levelKey(panel.level)}`} type={type} level={panel.level} ctx={ctx} actions={actions} onCreated={() => setPanel(null)} onClose={() => setPanel(null)} />}
			{edited && <ConnectionPanel key={edited.id} type={type} level={edited.level} connection={edited} ctx={ctx} actions={actions} onDeleted={() => setPanel(null)} onClose={() => setPanel(null)} />}
		</>
	);
}
