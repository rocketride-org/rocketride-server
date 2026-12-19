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
 * AgentConnections — the whole Agent Connections content: the title with the
 * view switch (By service | By app or agent), the uses that need the person
 * on top ({@link NeedsAttention}), a line, then every service (or every app
 * and agent) as a group that opens to its uses.
 *
 * It is data in, operations out: an overview the server resolved, the
 * credential types, and the operations. It holds only what is on screen
 * (the view, which groups are open, which panel is up). A choice in a row's
 * picker is saved at once. Adding and editing a connection happen in the
 * connection record panel; a connection of the person's own added from a
 * use that already has a default is chosen for that use when it comes back.
 */

import { CSSProperties, KeyboardEvent, ReactElement, useState } from 'react';
import { Banner } from '../../components/banner/Banner';
import { BxChevronDown, BxChevronRight } from '../../components/BoxIcon';
import { ContentHeader } from '../../components/content-header/ContentHeader';
import { EmptyState } from '../../components/empty-state/EmptyState';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { ToggleGroup } from '../../components/toggle-group/ToggleGroup';
import { commonStyles } from '../../themes/styles';

import type { IConnection, IConnectionType, IOverview, IUse, LevelRef } from './api';
import { ConnectionPanel } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { credentialTypeLabel, errorMessage } from './connectionForm';
import { scopeWords } from './model';
import { NeedsAttention } from './NeedsAttention';
import { TypeTile } from './TypeTile';
import { UseRow } from './UseRow';
import type { IUseRowHandlers } from './UseRow';
import { VIEW_MODES, addLevels, addNote, attentionCount, groupUses, keyForUse, needsTarget, suggestedName, typeLabelOf } from './view';
import type { IUseGroup, ViewMode } from './view';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// The page's content gutter under the header.
	content: {
		...commonStyles.tabContent,
	} as CSSProperties,

	// A failed operation, above everything.
	error: {
		marginBottom: 14,
	} as CSSProperties,

	// The one line between what needs the person and everything else.
	separator: {
		...commonStyles.divider,
		margin: '14px 0',
	} as CSSProperties,

	// A group; an opened one keeps clear of the next.
	group: (open: boolean): CSSProperties => ({
		marginBottom: open ? 22 : 0,
	}),

	// The group's header: the whole of it opens the group.
	header: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		padding: '13px 8px',
		margin: '0 -8px',
		borderRadius: 6,
		cursor: 'pointer',
	} as CSSProperties,

	headerText: {
		flex: 1,
		minWidth: 0,
	} as CSSProperties,

	title: {
		fontSize: 14.5,
		fontWeight: 700,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	kind: {
		marginLeft: 6,
		fontSize: 11.5,
		fontWeight: 500,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	summary: {
		...commonStyles.textEllipsis,
		marginTop: 1,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	chevron: {
		display: 'inline-flex',
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// The group's uses, indented under its header.
	rows: {
		padding: '0 0 4px 25px',
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** The operations the content runs (a page binds them to its store). */
export interface IAgentConnectionsActions extends IConnectionActions {
	/** Sets what the person's runs use for one use: a connection of their own, or null (the ladder decides). */
	setUse(agentKey: string, nodeId: string, choice: string | null): Promise<void>;
	/** Makes a connection its owner's default for its type. */
	setDefault(connectionId: string): Promise<void>;
	/** Adds scopes to what a connection allows. */
	allow(connectionId: string, scopes: string[]): Promise<void>;
}

/** Props for {@link AgentConnections}. */
export interface IAgentConnectionsProps {
	/** The caller, the connections they see and every use, resolved for them. */
	overview: IOverview;
	/** The credential types the server serves. */
	types: readonly IConnectionType[];
	/** The operations. */
	actions: IAgentConnectionsActions;
}

/** Which panel is up: the add form for a service (opened from a use), or a connection's record. */
type Panel = { kind: 'add'; type: string; forUse: IUse } | { kind: 'edit'; connectionId: string } | null;

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders the Agent Connections content.
 *
 * @param props - {@link IAgentConnectionsProps}.
 * @returns The content.
 */
export function AgentConnections({ overview, types, actions }: IAgentConnectionsProps): ReactElement {
	const { ctx, connections, uses } = overview;
	const [mode, setMode] = useState<ViewMode>('service');
	const [open, setOpen] = useState<Record<string, boolean>>({});
	const [panel, setPanel] = useState<Panel>(null);
	const [allowing, setAllowing] = useState<IUse | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	/**
	 * The type of a name, with its fields; one the server serves none of is still named.
	 *
	 * @param type - The credential type.
	 * @returns The type.
	 */
	const typeOf = (type: string): IConnectionType => types.find((candidate) => candidate.type === type) ?? { type, label: credentialTypeLabel(type), fields: null };

	/**
	 * Runs one operation; a refusal shows above the content.
	 *
	 * @param operation - The call.
	 */
	const run = async (operation: () => Promise<unknown>): Promise<void> => {
		if (busy) return;
		setBusy(true);
		setError(null);
		try {
			await operation();
		} catch (caught) {
			setError(errorMessage(caught));
		} finally {
			setBusy(false);
		}
	};

	/**
	 * Allow asked for a use: a concrete scope is confirmed and then allowed; a
	 * per-call use whose connection lists no target opens that connection's
	 * record, where a target is named, when the caller may change it.
	 *
	 * @param use - The use.
	 */
	const handleAllowAsked = (use: IUse): void => {
		if (!needsTarget(use)) {
			setAllowing(use);
			return;
		}
		const connectionId = use.using?.connectionId;
		if (connectionId && connections.some((connection) => connection.id === connectionId && connection.canEdit)) setPanel({ kind: 'edit', connectionId });
	};

	// --- What a row asks ---------------------------------------------------------
	const handlers: IUseRowHandlers = {
		onPick: (use, connectionId) => void run(() => actions.setUse(use.agentKey, use.nodeId, connectionId)),
		onAdd: (use) => setPanel({ kind: 'add', type: use.type, forUse: use }),
		onAllow: handleAllowAsked,
		onEdit: (connectionId) => setPanel({ kind: 'edit', connectionId }),
	};

	/**
	 * A connection came back from the add form: one of the person's own that
	 * did not come back as their default (they had one already) is chosen for
	 * the use it was added from; a default, and a team's or the workspace's, resolve by the ladder.
	 *
	 * @param created - The new connection.
	 * @param forUse - The use the form was opened from.
	 */
	const handleCreated = (created: IConnection, forUse: IUse): void => {
		setPanel(null);
		if (created.level.kind === 'user' && created.isDefault !== true) void run(() => actions.setUse(forUse.agentKey, forUse.nodeId, created.id));
	};

	/** Allow, confirmed: the connection in use is allowed what the use is missing. */
	const handleAllow = (): void => {
		const use = allowing;
		setAllowing(null);
		if (use?.using) void run(() => actions.allow(use.using!.connectionId, use.missing));
	};

	/**
	 * Enter / Space on a focused group header open it, as its click does.
	 *
	 * @param event - The key.
	 * @param key - The group's key.
	 */
	const handleHeaderKey = (event: KeyboardEvent<HTMLDivElement>, key: string): void => {
		if (event.key !== 'Enter' && event.key !== ' ') return;
		event.preventDefault();
		setOpen((was) => ({ ...was, [key]: !was[key] }));
	};

	/**
	 * One group: its header, and its uses when open.
	 *
	 * @param group - The group.
	 * @returns The group.
	 */
	const renderGroup = (group: IUseGroup): ReactElement => {
		const isOpen = !!open[group.key];
		return (
			<div key={group.key} style={styles.group(isOpen)}>
				{/* Raw clickable header: the shell has no disclosure (open / close) row control */}
				<div style={styles.header} role="button" tabIndex={0} aria-expanded={isOpen} onClick={() => setOpen((was) => ({ ...was, [group.key]: !was[group.key] }))} onKeyDown={(event) => handleHeaderKey(event, group.key)}>
					<TypeTile label={group.title} size={30} />
					<div style={styles.headerText}>
						<div style={styles.title}>
							{group.title}
							{group.kind && <span style={styles.kind}>{group.kind}</span>}
						</div>
						<div style={styles.summary}>{group.summary}</div>
					</div>
					<span style={styles.chevron}>{isOpen ? <BxChevronDown size={16} /> : <BxChevronRight size={16} />}</span>
				</div>
				{isOpen && (
					<div style={styles.rows}>
						{group.uses.map((use) => (
							<UseRow key={keyForUse(use)} use={use} mode={mode} types={types} busy={busy} handlers={handlers} />
						))}
					</div>
				)}
			</div>
		);
	};

	// --- The panel that is up ------------------------------------------------------
	const editing = panel?.kind === 'edit' ? connections.find((connection) => connection.id === panel.connectionId) : undefined;
	const usedByNames = editing ? uses.filter((use) => use.using?.connectionId === editing.id).map((use) => `${use.agentName} › ${use.nodeTitle}`) : [];
	const allowType = allowing ? typeOf(allowing.type) : undefined;
	const groups = groupUses(uses, mode, types);

	return (
		<>
			<ContentHeader
				title="Agent Connections"
				subtitle={mode === 'service' ? 'The services your apps and agents sign in to, and the connection each one uses.' : 'Your apps and agents, and the connection each uses for every service it signs in to.'}
				actions={<ToggleGroup options={[...VIEW_MODES]} value={mode} onChange={setMode} aria-label="Group by" />}
			/>
			<div style={styles.content}>
				{error && (
					<div style={styles.error}>
						<Banner variant="error">{error}</Banner>
					</div>
				)}

				{uses.length === 0 ? (
					<EmptyState title="Nothing to connect yet" description="An app or agent is listed here once it has a node that signs in to a service (Qdrant, OpenAI, Google…)." />
				) : (
					<>
						{/* What needs the person, on its own, above everything else */}
						<NeedsAttention uses={uses} mode={mode} types={types} busy={busy} handlers={handlers} />
						{attentionCount(uses) > 0 && <div style={styles.separator} />}
						{groups.map(renderGroup)}
					</>
				)}
			</div>

			{/* Add: the service's form, for the person or, as its admin, their team or workspace */}
			{panel?.kind === 'add' && (
				<ConnectionPanel
					key={`add-${panel.type}`}
					type={typeOf(panel.type)}
					level={{ kind: 'user' }}
					levels={addLevels(ctx)}
					ctx={ctx}
					note={(level: LevelRef) => addNote(panel.type, typeLabelOf(panel.type, types), level, ctx, connections, panel.forUse)}
					suggestName={(level: LevelRef) => suggestedName(panel.type, level, connections)}
					actions={actions}
					onCreated={(created) => handleCreated(created, panel.forUse)}
					onClose={() => setPanel(null)}
				/>
			)}

			{/* Edit: a connection's record, with what uses it and whether it is its owner's default */}
			{panel?.kind === 'edit' && editing && (
				<ConnectionPanel
					key={`edit-${editing.id}`}
					type={typeOf(editing.type)}
					level={editing.level}
					connection={editing}
					ctx={ctx}
					usedByNames={usedByNames}
					onSetDefault={() => actions.setDefault(editing.id)}
					actions={actions}
					onDeleted={() => setPanel(null)}
					onClose={() => setPanel(null)}
				/>
			)}

			{/* Allow: one more permission on the connection in use; nothing it already allows changes */}
			{allowing?.using && (
				<ConfirmDialog
					title={`Allow ${scopeWords(allowing.missing, allowType)}?`}
					message={`${allowing.using.name} will be allowed ${scopeWords(allowing.missing, allowType)} for ${allowing.agentName} › ${allowing.nodeTitle}. What it already allows stays as it is.`}
					confirmLabel="Allow"
					onConfirm={handleAllow}
					onCancel={() => setAllowing(null)}
				/>
			)}
		</>
	);
}
