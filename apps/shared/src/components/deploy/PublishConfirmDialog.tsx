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

// =============================================================================
// PUBLISH CONFIRM DIALOG — "Publish vN to <audience>?", with the publish check
// =============================================================================

/**
 * The confirmation both DEPLOY screens show once an audience is chosen in
 * the "Publish vN to…" dialog (mockup screen 8). It says what the move does
 * (the screen's message) and, when the host can check a publish, lists every
 * connection the version uses with who provides it for that audience or why
 * nobody does (`publishCheck.ts`). A missing connection is counted in a
 * warning and turns Publish into "Publish anyway"; nothing is blocked.
 *
 * A line nobody provides offers "Choose another…", which closes the dialog
 * and opens the node; when the pipeline open now lacks the node (the host's
 * `hasNode`), the line says instead that the node is in the published version
 * only and a new version changes it. An admin of the audience's level also gets "Provide
 * <name> for <audience>…", which opens the connection screen set to add the
 * name for the audience's level. The dialog gives way to the screen while it
 * is open (PaneOverDialog) and comes back when it closes, checking again.
 */

import React, { useCallback, useEffect, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import { Banner, Button, Modal, StatusBadge, useConnections } from 'shell';
import type { ConnectionPaneRequest } from 'shell';
import type { ConnectionUse } from 'rocketride';

import { PaneOverDialog } from '../pane-over-dialog/PaneOverDialog';
import { audienceOf, canProvideFor, provideLabel, provideRequestOf, publishAction, publishCheckLines, publishCheckNote, publishCheckOf, publishCheckWarning, refusedCheck } from './publishCheck';
import type { IAudience, IPublishCheckLine, PublishCheck } from './publishCheck';
import type { IPublishCheckHost } from './publishCheckHost';

// =============================================================================
// WORDS
// =============================================================================

/** What a line says in place of "Choose another…" when the node is in the version only, not in the pipeline open now. */
export const PUBLISHED_ONLY_NODE = 'This node is in this published version only. Edit the pipeline and publish a new version to change it.';

// =============================================================================
// PROPS
// =============================================================================

/** Props for {@link PublishCheckSection}. */
export interface IPublishCheckSectionProps {
	/** The check. */
	check: PublishCheck;
	/** The audience it was asked for. */
	audience: IAudience;
	/** The person is an admin of the audience's level. */
	canProvide: boolean;
	/** "Choose another…" on a line; absent: not offered. */
	onChooseAnother?: (use: ConnectionUse) => void;
	/** Whether the pipeline open now has the node a use names; absent: it does. A node it lacks gets {@link PUBLISHED_ONLY_NODE} in place of "Choose another…". */
	hasNode?: (use: ConnectionUse) => boolean;
	/** "Provide <name> for <audience>…" on a line. */
	onProvide?: (line: IPublishCheckLine) => void;
}

/** Props for {@link PublishConfirmDialog}. */
export interface IPublishConfirmDialogProps {
	/** Dialog title ('Publish v5 to Development?'). */
	title: string;
	/** What the move does, under the title. */
	message: ReactNode;
	/** The confirm verb ('Publish', 'Rollback'); "anyway" is added when a connection is missing. */
	confirmLabel?: string;
	/** The registry version being published. */
	version: number;
	/** The audience: what the publish takes, and its label in the dialog. */
	target: string;
	/** The audience's label ('Development', 'Me'). */
	label: string;
	/** The host's publish check; absent: the dialog checks nothing. */
	check?: IPublishCheckHost;
	/** Publish was pressed. */
	onConfirm: () => void;
	/** The dialog was dismissed. */
	onCancel: () => void;
	/** The screen is running the publish: both buttons wait. */
	busy?: boolean;
	/** The publish's failure, shown under the check. */
	error?: string;
}

// =============================================================================
// STYLES
// =============================================================================

const S = {
	message: {
		fontSize: 13,
		color: 'var(--rr-text-secondary)',
		lineHeight: 1.5,
	} as CSSProperties,
	section: {
		marginTop: 12,
	} as CSSProperties,
	// The actions sit beside the sentence while it keeps a readable width, and under it when they would
	// squeeze it (two buttons in a narrow dialog left it a few words wide)
	line: {
		display: 'flex',
		flexWrap: 'wrap',
		alignItems: 'center',
		gap: 10,
		padding: '8px 0',
		borderTop: '1px solid var(--rr-border)',
	} as CSSProperties,
	lineText: {
		flex: '1 1 18em',
		minWidth: 0,
		fontSize: 12.5,
		color: 'var(--rr-text-primary)',
	} as CSSProperties,
	lineSentence: (ok: boolean | null): CSSProperties => ({
		display: 'block',
		marginTop: 2,
		fontSize: 11.5,
		lineHeight: 1.45,
		color: ok === false ? 'var(--rr-color-error)' : 'var(--rr-text-secondary)',
	}),
	lineActions: {
		display: 'flex',
		flexWrap: 'wrap',
		justifyContent: 'flex-end',
		gap: 6,
		maxWidth: '100%',
		marginLeft: 'auto',
	} as CSSProperties,
	note: {
		fontSize: 12.5,
		color: 'var(--rr-text-secondary)',
	} as CSSProperties,
	warning: {
		marginTop: 10,
	} as CSSProperties,
	error: {
		color: 'var(--rr-color-error)',
		fontSize: 12.5,
		marginTop: 8,
	} as CSSProperties,
};

// =============================================================================
// THE CHECK
// =============================================================================

/**
 * The check's part of the dialog: a note, or one line per connection with
 * its actions and the warning that counts the missing ones; a refusal shows
 * the server's sentence.
 *
 * @param props - See {@link IPublishCheckSectionProps}.
 * @returns The section.
 */
export const PublishCheckSection: React.FC<IPublishCheckSectionProps> = ({ check, audience, canProvide, onChooseAnother, hasNode, onProvide }) => {
	if (check.state === 'refused') return <div style={S.error}>{check.text}</div>;
	const note = publishCheckNote(check);
	if (note) return <div style={{ ...S.section, ...S.note }}>{note}</div>;
	const lines = publishCheckLines(check, audience, canProvide && Boolean(onProvide));
	const warning = publishCheckWarning(check, audience);
	return (
		<div style={S.section}>
			{lines.map((line) => {
				// A node the pipeline open now lacks has nothing to open: the line says how to change it instead
				const versionOnly = line.chooseAnother && Boolean(onChooseAnother) && hasNode !== undefined && !hasNode(line.use);
				return (
					// Raw row: the shell has no list-row control with a two-line label and trailing actions.
					<div key={line.key} style={S.line}>
						<div style={S.lineText}>
							<b>{line.name}</b>
							{line.after}
							<span style={S.lineSentence(line.ok)}>{line.sentence}</span>
							{versionOnly ? <span style={S.lineSentence(null)}>{PUBLISHED_ONLY_NODE}</span> : null}
						</div>
						<div style={S.lineActions}>
							{line.ok === true ? <StatusBadge variant="success">ok</StatusBadge> : null}
							{line.chooseAnother && onChooseAnother && !versionOnly ? (
								<Button variant="secondary" small onClick={() => onChooseAnother(line.use)}>
									Choose another…
								</Button>
							) : null}
							{line.provide && onProvide ? (
								<Button variant="secondary" small onClick={() => onProvide(line)}>
									{provideLabel(line, audience)}
								</Button>
							) : null}
						</div>
					</div>
				);
			})}
			{warning ? (
				<div style={S.warning}>
					<Banner variant="warning">{warning}</Banner>
				</div>
			) : null}
		</div>
	);
};

// =============================================================================
// THE DIALOG
// =============================================================================

/**
 * Asks the host's check once for the audience, and again after the
 * connection screen closes.
 *
 * @param check - The host's check, or undefined.
 * @param version - The version.
 * @param target - The audience.
 * @returns The check (null when the host checks nothing) and a re-ask.
 */
function usePublishCheck(check: IPublishCheckHost | undefined, version: number, target: string): { state: PublishCheck | null; again: () => void } {
	const [state, setState] = useState<PublishCheck | null>(check ? { state: 'checking' } : null);
	const [round, setRound] = useState(0);
	useEffect(() => {
		if (!check) return;
		let live = true;
		setState({ state: 'checking' });
		check
			.uses(version, target)
			.then((answer) => {
				if (live) setState(publishCheckOf(answer));
			})
			.catch((error: unknown) => {
				if (live) setState(refusedCheck(error));
			});
		return () => {
			live = false;
		};
	}, [check, version, target, round]);
	const again = useCallback(() => setRound((n) => n + 1), []);
	return { state, again };
}

/**
 * The confirmation of a publish, with the publish check.
 *
 * @param props - See {@link IPublishConfirmDialogProps}.
 * @returns The dialog.
 */
export const PublishConfirmDialog: React.FC<IPublishConfirmDialogProps> = ({ title, message, confirmLabel = 'Publish', version, target, label, check, onConfirm, onCancel, busy = false, error }) => {
	const audience = audienceOf(target, label);
	const { state, again } = usePublishCheck(check, version, target);
	const { context } = useConnections();
	const [pane, setPane] = useState<ConnectionPaneRequest | null>(null);
	const action = state ? publishAction(state, confirmLabel) : { label: confirmLabel, primary: true };
	const openNode = check?.openNode;
	return (
		<PaneOverDialog
			pane={pane}
			onPaneClosed={() => {
				setPane(null);
				again();
			}}
		>
			<Modal
				title={title}
				onClose={onCancel}
				footer={
					<>
						<Button variant="secondary" disabled={busy} onClick={onCancel}>
							Cancel
						</Button>
						<Button variant={action.primary ? 'primary' : 'secondary'} disabled={busy} onClick={onConfirm}>
							{action.label}
						</Button>
					</>
				}
			>
				<div style={S.message}>{message}</div>
				{state ? (
					<PublishCheckSection
						check={state}
						audience={audience}
						canProvide={canProvideFor(audience, context)}
						{...(openNode
							? {
									onChooseAnother: (use: ConnectionUse) => {
										onCancel();
										openNode(use);
									},
								}
							: {})}
						{...(check?.hasNode ? { hasNode: check.hasNode.bind(check) } : {})}
						onProvide={(line) => setPane(provideRequestOf(line, audience))}
					/>
				) : null}
				{error ? <div style={S.error}>{error}</div> : null}
			</Modal>
		</PaneOverDialog>
	);
};
