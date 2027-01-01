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
 * "Connections required": the dialog a host shows for a Play refused with
 * `TASK_AUTH_REQUIRED`.
 *
 * One line per node that still cannot run: its title, its connection type's
 * label (once, when the title is the label), why in the server's words, and
 * one button chosen from the reason (Add connection…, View connection, Edit
 * connection) that hands the host a connection pane request for that node.
 * A name nothing finds, or a connection in a credential mode the node does not
 * take, offers "Choose another…" in its place when the person can see
 * connections of the node's type in a mode it takes: the shell's SelectMenu, as the
 * node's Connection field lists them, with "Add connection…" as its last
 * row; a pick hands the host the name to write into the node. The host steps
 * through `playRefused.ts`: the dialog gives way to the pane
 * (PaneOverDialog), a saved add or override writes its name into the node,
 * and the dialog comes back with the same refusal. Lines are decided by the
 * one check the canvas gear uses, against the pipeline the host passes and
 * the connections the shell's store holds, so a line clears once the store
 * has refreshed or the node names another connection. Run is offered only
 * when no line is left; the dialog also tells the host when it comes to
 * that, and after a pane's fix the host starts the run without a press.
 *
 * A refusal that only waits for its connections' owners to allow them
 * (`refusalDialogOf` says `consent`) draws the shell's consent dialog in its
 * place, with the same Run and Cancel: an answer starts the run again, and
 * its "Add my own…" opens the pane in its own place. Uses waiting for
 * consent are never connection lines.
 *
 * The server's word on a line (a connection that does not allow what the
 * node asks for, say) holds until a connection of that type changes: the
 * connections are remembered per refusal from the first time they are known
 * while it is shown.
 */

import React, { useEffect, useMemo } from 'react';
import type { CSSProperties } from 'react';
import { Button, ConsentDialog, Modal, SelectMenu, connectionLabel, useConnections } from 'shell';
import type { ConnectionPaneRequest, IConnection } from 'shell';

import { ADD_CONNECTION, CHOOSE_ANOTHER } from '../connectionCheck';
import { authRequiredTitle, consentQuestionOf, isConsentReason, missingNodesOf, refusalDialogOf, refusalMessageOf } from '../authRequired';
import { basesOf, requiredLinesOf } from '../requiredLines';
import type { IRequiredPipeline } from '../requiredLines';

// =============================================================================
// Styles
// =============================================================================

const styles: Record<string, CSSProperties> = {
	line: {
		display: 'flex',
		alignItems: 'center',
		gap: 12,
		padding: '10px 0',
		borderBottom: '1px solid var(--rr-border)',
	},
	what: {
		flex: 1,
		minWidth: 0,
	},
	label: {
		color: 'var(--rr-text-secondary)',
	},
	reason: {
		marginTop: 2,
		color: 'var(--rr-color-error)',
		fontSize: 'var(--rr-font-size-sm)',
	},
	note: {
		color: 'var(--rr-text-secondary)',
	},
	choose: {
		width: 220,
		flexShrink: 0,
	},
};

// =============================================================================
// Remembered connections
// =============================================================================

/** The connections of each type, per refusal, from the first time they were known while it was shown. */
const basesByRefusal = new WeakMap<object, Record<string, string>>();

/**
 * The connections of each type a refusal's words were read against.
 *
 * @param refusal - The refusal (the same object while the dialog is up).
 * @param missing - Its entries.
 * @param connections - The connections the person can see now.
 * @returns The bases, remembered for an object refusal.
 */
function basesFor(refusal: unknown, missing: Parameters<typeof basesOf>[0], connections: readonly IConnection[]): Record<string, string> {
	if (typeof refusal !== 'object' || refusal === null) return basesOf(missing, connections);
	const known = basesByRefusal.get(refusal);
	if (known) return known;
	const bases = basesOf(missing, connections);
	basesByRefusal.set(refusal, bases);
	return bases;
}

// =============================================================================
// Props
// =============================================================================

/** Props for {@link AuthRequiredDialog}. */
export interface IAuthRequiredDialogProps {
	/** What the refused run threw, or the refusal as plain data (`{ code, message, missing }`). Keep the same object while the dialog is up. */
	refusal: unknown;
	/** The pipeline's name ('' when unknown). */
	pipelineName: string;
	/** The pipeline as it stands. */
	pipeline?: IRequiredPipeline;
	/** The service catalog, when the host holds one. */
	services?: Record<string, unknown>;
	/** Opens the connection pane for one node's line. */
	onOpenPane(request: ConnectionPaneRequest, nodeId: string): void;
	/** "Choose another…" picked a connection for one node's line: the host writes its name into the node. */
	onChoose(nodeId: string, name: string): void;
	/** Starts the run again. */
	onRun(): void;
	/** The check found no line left (each time it comes to that): the host starts the run itself after a pane's fix. */
	onClear(): void;
	/** Closes the dialog. */
	onClose(): void;
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the dialog.
 *
 * @param props - See {@link IAuthRequiredDialogProps}.
 * @returns The dialog.
 */
export const AuthRequiredDialog: React.FC<IAuthRequiredDialogProps> = ({ refusal, pipelineName, pipeline, services, onOpenPane, onChoose, onRun, onClear, onClose }) => {
	// Step 1: the nodes the server named, and the connections the person can see once known
	const { status, connections } = useConnections();
	const known = status === 'ready' ? connections : null;
	const missing = useMemo(() => missingNodesOf(refusal), [refusal]);
	const problems = missing.filter((entry) => !isConsentReason(entry.reason));

	// Step 2: the lines left, by the one check, against the pipeline as it stands
	const bases = known ? basesFor(refusal, missing, known) : {};
	const lines = requiredLinesOf(missing, known, bases, pipeline, services);
	const runnable = problems.length > 0 && known !== null && lines.length === 0;

	// Step 3: no line left is told to the host, which starts the run by itself after a pane's fix
	useEffect(() => {
		if (runnable) onClear();
	}, [runnable, onClear]);

	// Step 4: a refusal that only waits for consent is the shell's consent dialog, with this dialog's Run and Cancel
	if (refusalDialogOf(refusal) === 'consent') {
		return <ConsentDialog question={consentQuestionOf(refusal)!} agentName={pipelineName} onRun={onRun} onClose={onClose} />;
	}

	// Step 5: what the body says when no line is drawn
	const empty = problems.length === 0 ? refusalMessageOf(refusal) : 'Every node now names a connection it may use.';

	return (
		<Modal
			title={authRequiredTitle(pipelineName)}
			onClose={onClose}
			width={560}
			footer={
				<>
					<Button variant="secondary" onClick={onClose}>
						Cancel
					</Button>
					<Button variant="primary" disabled={!runnable} onClick={onRun}>
						Run
					</Button>
				</>
			}
		>
			{lines.length === 0 ? (
				<div style={styles.note}>{empty}</div>
			) : (
				lines.map((line) => (
					<div key={line.node} style={styles.line}>
						<div style={styles.what}>
							<strong>{line.title}</strong>
							<span style={styles.label}>{line.after}</span>
							<div style={styles.reason}>{line.text}</div>
						</div>
						{line.choices.length > 0 ? (
							<div style={styles.choose}>
								<SelectMenu
									placeholder={CHOOSE_ANOTHER}
									options={line.choices.map((connection) => ({ id: connection.name, label: connectionLabel(connection) }))}
									onSelect={(name) => {
										if (name) onChoose(line.node, name);
									}}
									footer={line.action ? [{ label: line.action.label, onClick: () => onOpenPane(line.action!.request, line.node) }] : []}
								/>
							</div>
						) : (
							line.action && (
								<Button variant={line.action.label === ADD_CONNECTION ? 'primary' : 'secondary'} small onClick={() => onOpenPane(line.action!.request, line.node)}>
									{line.action.label}
								</Button>
							)
						)}
					</div>
				))
			)}
		</Modal>
	);
};

export default AuthRequiredDialog;
