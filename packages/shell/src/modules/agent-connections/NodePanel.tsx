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
 * NodePanel — one node's connections, a contained DetailPanel like the node
 * configuration panel. One section per level the person may set:
 *   - "Me", always: used when they run the agent;
 *   - "Team <name>" for each team they administer;
 *   - "Workspace <name>" for a workspace admin.
 * Each section's dropdown holds its default, ONLY that level's own
 * connections, and "+ Add a connection…"; under it a live caption says what
 * the default gives, red when nothing resolves for the person. A chosen
 * connection missing the node's access says so in the section, with Allow.
 *
 * Save appears on the first change, left of a stationary Cancel, and writes
 * only the sections the person sees; the panel stays open, clean. A dirty
 * Cancel, X or Escape asks "Discard changes?". "+ Add a connection…" stacks
 * the connection panel over this one; after Add the new connection comes
 * back selected in that section.
 */

import { CSSProperties, ReactElement, useEffect, useMemo, useRef, useState } from 'react';
import { Banner } from '../../components/banner/Banner';
import { Button } from '../../components/button/Button';
import { DetailPanel } from '../../components/detail-panel/DetailPanel';
import { ConfirmDialog } from '../../components/modal/ConfirmDialog';
import { commonStyles } from '../../themes/styles';

import { credentialTypeLabel, errorMessage } from './connectionForm';
import type { IAgent, IAgentConnectionsContext, IAgentNode, IConnection, IConnectionTestResult, IConnectionType, INodeChoiceChange } from './api';
import { ConnectionTestView } from './ConnectionTestView';
import { ConnectionPanel, RECORD_PANEL_WIDTH } from './ConnectionPanel';
import type { IConnectionActions } from './ConnectionPanel';
import { connectionIndex, connectionSummary, connectionsOwnedBy, draftChanges, draftDirty, draftOf, nodePanelSections, nodeTestTarget, rebaseDraft, resolveChoices, scopeWords, sectionCaption, sectionMissing, unlistedAdditions, withChoice } from './model';
import type { ChoiceDraft, INodePanelSection } from './model';
import { TypeTile } from './TypeTile';

// =============================================================================
// CONSTANTS
// =============================================================================

/** The dropdown value of "+ Add a connection…" (never a connection id). */
const ADD_VALUE = '__add__';

// =============================================================================
// STYLES
// =============================================================================

const styles = {
	// One level's section; the first sits closer to the header.
	section: (first: boolean): CSSProperties => ({
		padding: first ? '6px 0 14px' : '12px 0 14px',
	}),

	heading: {
		fontSize: 14,
		fontWeight: 600,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,

	description: {
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
		margin: '2px 0 8px',
	} as CSSProperties,

	// The level's dropdown; on its default it reads quieter.
	select: (onDefault: boolean): CSSProperties => ({
		...commonStyles.inputField,
		cursor: 'pointer',
		color: onDefault ? 'var(--rr-text-secondary)' : 'var(--rr-text-primary)',
	}),

	caption: {
		marginTop: 6,
		fontSize: 12,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,

	// Nothing resolves for the person: red and heavier.
	captionBad: {
		marginTop: 6,
		fontSize: 12,
		fontWeight: 600,
		color: 'var(--rr-color-error)',
	} as CSSProperties,

	// The missing-access banner under a section's dropdown.
	warnGap: {
		marginTop: 8,
	} as CSSProperties,

	// Text and action inside a banner: text left, action right.
	bannerRow: {
		display: 'flex',
		alignItems: 'center',
		gap: 8,
	} as CSSProperties,

	bannerText: {
		flex: 1,
		minWidth: 0,
		fontSize: 12.5,
	} as CSSProperties,

	// "Test for this node": the verb, its hint and its outcome.
	nodeTest: {
		marginTop: 16,
		display: 'flex',
		flexDirection: 'column',
		gap: 8,
	} as CSSProperties,

	nodeTestHint: {
		...commonStyles.textMuted,
	} as CSSProperties,

	bannerGap: {
		marginTop: 12,
	} as CSSProperties,
};

// =============================================================================
// PROPS
// =============================================================================

/** What the node panel may do (the page binds these to its store). */
export interface INodePanelActions extends IConnectionActions {
	/** Writes one node's choices. */
	saveChoices(agentKey: string, nodeId: string, changes: INodeChoiceChange[]): Promise<void>;
	/** Grants a connection the scopes the node needs. */
	allow(connectionId: string, scopes: string[]): Promise<void>;
}

/** Props for {@link NodePanel}. */
export interface INodePanelProps {
	/** The node's agent. */
	agent: IAgent;
	/** The node, with its saved choices. */
	node: IAgentNode;
	/** The caller (which sections they see). */
	ctx: IAgentConnectionsContext;
	/** Every connection the caller sees. */
	connections: IConnection[];
	/** The credential types. */
	types: IConnectionType[];
	/** The operations. */
	actions: INodePanelActions;
	/** Closes the panel. */
	onClose: () => void;
}

// =============================================================================
// COMPONENT
// =============================================================================

/**
 * Renders a node's connections panel (and, stacked over it, the connection
 * panel when a section adds one).
 *
 * @param props - {@link INodePanelProps}.
 * @returns The panel.
 */
export function NodePanel({ agent, node, ctx, connections, types, actions, onClose }: INodePanelProps): ReactElement {
	const type = useMemo<IConnectionType>(() => types.find((candidate) => candidate.type === node.type) ?? { type: node.type, label: credentialTypeLabel(node.type), fields: null }, [types, node.type]);
	const sections = useMemo(() => nodePanelSections(ctx), [ctx]);

	// The saved choices, and the person's draft of them
	const saved = useMemo(() => draftOf(node.choices), [node.choices]);
	const [draft, setDraft] = useState<ChoiceDraft>(saved);

	// A connection added here, until the page's next load lists it too
	const [added, setAdded] = useState<IConnection[]>([]);
	const [adding, setAdding] = useState<INodePanelSection | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [confirmDiscard, setConfirmDiscard] = useState(false);

	// Every connection by id, the ones just added and not listed yet included
	const all = useMemo(() => [...connections, ...unlistedAdditions(added, connections)], [connections, added]);
	const byId = useMemo(() => connectionIndex(all), [all]);
	const dirty = draftDirty(draft, saved);

	// The connection the node uses for the person, from its saved choices: what "Test for this node" tests
	const resolution = useMemo(() => resolveChoices(node.choices, ctx, byId, node.type), [node.choices, ctx, byId, node.type]);
	// A Test's result with the target it tested (nodeTestTarget): shown only while it is the target now
	const [nodeTest, setNodeTest] = useState<{ target: string; result: IConnectionTestResult } | null>(null);
	const target = resolution ? nodeTestTarget(resolution.connection.id, node.scopes, node.provider) : null;
	// The target now, read when a Test answers: an answer for another target is dropped
	const currentTarget = useRef(target);
	currentTarget.current = target;
	const shownTest = nodeTest && nodeTest.target === target ? nodeTest.result : null;
	const [testing, setTesting] = useState(false);

	// Once the page's list holds an added connection the list speaks for it: the copy here retires,
	// so a later load without it (deleted elsewhere) does not bring it back
	useEffect(() => {
		const pending = unlistedAdditions(added, connections);
		if (pending.length !== added.length) setAdded(pending);
	}, [connections, added]);

	// New saved choices (after a Save, or another surface's change) rebase the
	// draft: untouched sections follow them, edited ones keep the edit
	const savedKey = JSON.stringify(saved);
	const previousSaved = useRef(saved);
	useEffect(() => {
		const previous = previousSaved.current;
		if (JSON.stringify(previous) === savedKey) return;
		previousSaved.current = saved;
		setDraft((current) => rebaseDraft(current, previous, saved));
		// eslint-disable-next-line react-hooks/exhaustive-deps -- keyed by the saved choices' content
	}, [savedKey]);

	/** Save: only the sections the person sees, then the panel stays open. */
	const handleSave = async (): Promise<void> => {
		// The store reloads before this resolves, so the rebase below leaves the panel clean
		if (busy) return;
		setBusy(true);
		setError(null);
		try {
			await actions.saveChoices(agent.key, node.nodeId, draftChanges(draft, saved, sections));
		} catch (caught) {
			setError(errorMessage(caught));
		} finally {
			setBusy(false);
		}
	};

	/**
	 * Test for this node, on demand: the connection the node uses, for the targets the node
	 * reaches and, once the server records the node's component, what the node needs.
	 */
	const handleNodeTest = async (): Promise<void> => {
		if (!resolution || testing || target === null) return;
		const tested = target;
		setTesting(true);
		setNodeTest(null);
		let result: IConnectionTestResult;
		try {
			result = await actions.test({ connectionId: resolution.connection.id, scopes: node.scopes, ...(node.provider ? { node: node.provider } : {}) });
		} catch (caught) {
			// A test that could not run reads as a failed one, in the same words
			result = { ok: false, message: errorMessage(caught) };
		} finally {
			setTesting(false);
		}
		// An answer for a target the panel no longer tests (another connection saved meanwhile) is dropped
		if (currentTarget.current === tested) setNodeTest({ target: tested, result });
	};

	/** Cancel: a dirty draft asks first. */
	const handleCancel = (): void => {
		if (busy) return;
		if (dirty) setConfirmDiscard(true);
		else onClose();
	};

	/**
	 * Allow: grants the section's connection what the node needs.
	 *
	 * @param connection - The connection.
	 * @param missing - The scopes it lacks.
	 */
	const handleAllow = async (connection: IConnection, missing: string[]): Promise<void> => {
		// The grant changes the connection, not the draft; a refusal shows in the panel
		setBusy(true);
		setError(null);
		try {
			await actions.allow(connection.id, missing);
		} catch (caught) {
			setError(errorMessage(caught));
		} finally {
			setBusy(false);
		}
	};

	/**
	 * A section's dropdown changed: a connection, the default, or "+ Add".
	 *
	 * @param section - The section.
	 * @param value - The option chosen.
	 */
	const handleChoose = (section: INodePanelSection, value: string): void => {
		if (value === ADD_VALUE) setAdding(section);
		else setDraft((current) => ({ ...current, [section.key]: value }));
	};

	/**
	 * The stacked Add came back: the new connection is selected in its section.
	 *
	 * @param connection - The new connection.
	 */
	const handleCreated = (connection: IConnection): void => {
		// Known here at once (the reload may still be on its way), chosen in its section, and the stack peels
		const section = adding;
		setAdded((current) => [...current, connection]);
		if (section) setDraft((current) => withChoice(current, section.key, connection.id));
		setAdding(null);
	};

	// --- Footer: Save on the first change, left of a stationary Cancel --------
	const footer = (
		<>
			{dirty && (
				<Button variant="primary" small disabled={busy} onClick={() => void handleSave()}>
					{busy ? 'Saving…' : 'Save'}
				</Button>
			)}
			<Button variant="ghost" small disabled={busy} onClick={handleCancel}>
				Cancel
			</Button>
		</>
	);

	return (
		<>
			<DetailPanel open contained onClose={onClose} avatar={<TypeTile label={type.label} type={type.type} size={28} />} title={node.title} subtitle={`${type.label} · in ${agent.name}`} width={RECORD_PANEL_WIDTH} dirty={dirty} busy={busy} footer={footer}>
				{sections.map((section, index) => {
					// The level's own connections only, its live caption, and any missing access
					const own = connectionsOwnedBy(all, node.type, section.level);
					const value = draft[section.key] ?? '';
					const caption = sectionCaption(section, draft, ctx, byId, node.type);
					const missing = sectionMissing(section, draft, node, byId, type);
					return (
						<div key={section.key} style={styles.section(index === 0)}>
							<div style={styles.heading}>{section.heading}</div>
							<div style={styles.description}>{section.description}</div>
							{/* Raw <select>: the shell has no select field control (AnchoredPopup is a menu, not a form field) */}
							<select style={styles.select(!value)} value={value} disabled={busy} aria-label={`${section.heading} connection`} onChange={(event) => handleChoose(section, event.target.value)}>
								<option value="">{section.defaultLabel}</option>
								{own.map((connection) => {
									const summary = connectionSummary(connection, type);
									return (
										<option key={connection.id} value={connection.id}>
											{summary ? `${connection.name} · ${summary}` : connection.name}
										</option>
									);
								})}
								<option value={ADD_VALUE}>+ Add a connection…</option>
							</select>
							{caption && <div style={caption.bad ? styles.captionBad : styles.caption}>{caption.text}</div>}
							{missing && (
								<div style={styles.warnGap}>
									<Banner variant="warning">
										<div style={styles.bannerRow}>
											<span style={styles.bannerText}>{`${missing.connection.name} has not allowed ${scopeWords(missing.missing, type)}.`}</span>
											<Button variant="secondary" small disabled={busy} onClick={() => void handleAllow(missing.connection, missing.missing)}>
												Allow
											</Button>
										</div>
									</Banner>
								</div>
							)}
						</div>
					);
				})}

				{/* On demand only: the connection the node uses, tested for what the node reaches */}
				{resolution && (
					<div style={styles.nodeTest}>
						<div>
							<Button variant="secondary" small disabled={busy || testing} onClick={() => void handleNodeTest()}>
								{testing ? 'Testing…' : 'Test for this node'}
							</Button>
						</div>
						<span style={styles.nodeTestHint}>{`Tests ${resolution.connection.name} for what this node reaches.`}</span>
						{shownTest && <ConnectionTestView typeLabel={type.label} result={shownTest} />}
						{shownTest && !node.provider && <span style={styles.nodeTestHint}>Run the agent once to check what this node needs.</span>}
					</div>
				)}

				{error && (
					<div style={styles.bannerGap}>
						<Banner variant="error">{error}</Banner>
					</div>
				)}
			</DetailPanel>

			{/* "+ Add a connection…": the connection panel stacks over this one */}
			{adding && <ConnectionPanel type={type} level={adding.level} ctx={ctx} forNode={{ agentName: agent.name, nodeTitle: node.title }} actions={actions} onCreated={handleCreated} onClose={() => setAdding(null)} />}

			{confirmDiscard && <ConfirmDialog title="Discard changes?" message="Your unsaved changes will be lost." confirmLabel="Discard" cancelLabel="Keep Editing" destructive onConfirm={onClose} onCancel={() => setConfirmDiscard(false)} />}
		</>
	);
}
