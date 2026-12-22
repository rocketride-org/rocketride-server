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
 * The New Pipeline form (plan §2.1, §9): the pipelines editor's UNBOUND
 * state, shown for an untitled document that has no pipeline yet. It asks one
 * thing: the pipeline's NAME, what people see. Its short id (`project_id`,
 * one dot-free segment) is made from the name, and can be changed under a
 * closed "Details" with the identity it gives; the developer id is derived
 * from the publisher, never typed. Create writes the bundle
 * `pipelines/<id>/<id>.pipe` with `project_id: <id>` and opens it; the file
 * may later be called anything, since the identity lives inside it.
 *
 * Hosts supply only transport, through the editor's host seam.
 */

import React, { useState } from 'react';
import type { CSSProperties } from 'react';
import { Button, Card, Disclosure, InputField, commonStyles } from 'shell';
import { SHORT_ID_PATTERN } from '../sidebar/bundles';
import type { NewPipelineIdentity } from '../types';

// =============================================================================
// Types
// =============================================================================

// The identity lives in the tool's types module (a plain .ts the op map can
// import); re-exported here for the form's consumers.
export type { NewPipelineIdentity } from '../types';

/** Props for {@link NewPipelineForm}. */
export interface INewPipelineFormProps {
	/** The host's identity snapshot. */
	identity: NewPipelineIdentity;
	/** True while a create is in flight (locks the form). */
	creating: boolean;
	/** Error from a failed create, shown in the footer. */
	error?: string | null;
	/** Where the bundle lands, for the summary (e.g. 'pipelines/'). */
	locationPrefix?: string;
	/** Footer note when identity.workspaceOpen is false. */
	noWorkspaceNote?: string;
	/** Create the pipeline with the short id `name` and the name people see. */
	onCreate: (name: string, displayName: string) => void;
	/** Close the untitled document without creating anything. */
	onCancel: () => void;
}

// =============================================================================
// Styles
// =============================================================================

const styles: Record<string, CSSProperties> = {
	page: { flex: 1, overflow: 'auto', padding: 24, display: 'flex', justifyContent: 'center', alignItems: 'flex-start' },
	cardWrap: { width: '100%', maxWidth: 640 },
	heading: { margin: '0 0 14px', fontSize: 15, fontWeight: 600 },
	field: { display: 'flex', flexDirection: 'column', gap: 4, marginBottom: 12 },
	fieldLabel: { fontSize: 12, fontWeight: 600 },
	input: { width: '100%' },
	inputInvalid: { borderColor: 'var(--rr-text-error, #c33)' },
	fieldError: { fontSize: 12, color: 'var(--rr-text-error, #c33)' },
	divider: { height: 1, background: 'var(--rr-border)', margin: '14px 0' },
	identity: { display: 'flex', flexDirection: 'column', gap: 6 },
	identityRow: { display: 'flex', alignItems: 'center', gap: 8, fontSize: 12 },
	identityKey: { width: 110, color: 'var(--rr-text-secondary)' },
	identityValue: { ...commonStyles.fontMono },
	chip: { ...commonStyles.fontMono, padding: '1px 6px', borderRadius: 4, background: 'var(--rr-bg-input)', border: '1px solid var(--rr-border)' },
	chipSource: { fontSize: 11, color: 'var(--rr-text-secondary)' },
	footer: { display: 'flex', alignItems: 'center', gap: 8, marginTop: 8 },
	footerNote: { flex: 1, fontSize: 12, color: 'var(--rr-text-secondary)' },
	footerError: { flex: 1, fontSize: 12, color: 'var(--rr-text-error, #c33)' },
};

// =============================================================================
// Helpers
// =============================================================================

/**
 * The short id made from a pipeline's name: lower case, each run of spaces
 * an underscore, and every mark the id does not take dropped:
 * `Support bot v2` → `support_bot_v2`.
 *
 * @param name - The name people see.
 * @returns The id; empty when the name holds nothing an id takes.
 */
export function pipelineIdOf(name: string): string {
	return name
		.trim()
		.toLowerCase()
		.replace(/\s+/g, '_')
		.replace(/[^a-z0-9_-]/g, '');
}

// =============================================================================
// Component
// =============================================================================

/**
 * Renders the New Pipeline form.
 *
 * @param props - See {@link INewPipelineFormProps}.
 * @returns The form.
 */
export const NewPipelineForm: React.FC<INewPipelineFormProps> = ({ identity, creating, error, locationPrefix = 'pipelines/', noWorkspaceNote, onCreate, onCancel }) => {
	const [displayName, setDisplayName] = useState('');
	// The id the person typed under Details; null while it follows the name
	const [typedId, setTypedId] = useState<string | null>(null);
	const [detailsOpen, setDetailsOpen] = useState(false);

	// Step 1: the id is made from the name until the person types one; one dot-free segment (plan §2.1, B5)
	const name = typedId ?? pipelineIdOf(displayName);
	const nameValid = SHORT_ID_PATTERN.test(name);
	// A taken name is a folder or file the bundle would overwrite. Two files
	// carrying one id are the publisher's own concern: no
	// identity check here, the server resolves by address.
	const collision = nameValid && identity.existingNames.some((n) => n.toLowerCase() === name.toLowerCase());
	const canCreate = nameValid && !collision && displayName.trim() !== '' && identity.workspaceOpen && !creating;

	// Step 2: the identity summary; the developer id is derived, never typed
	const developerId = identity.developerId || '<developerId>';
	const shownName = nameValid ? name : '<id>';
	const address = `${developerId}.${shownName}`;
	const location = `${locationPrefix}${shownName}/${shownName}.pipe`;

	/** Create, when the form allows it (the button, and Enter in the name). */
	const create = (): void => {
		if (canCreate) onCreate(name, displayName.trim());
	};

	const note = !identity.workspaceOpen
		? (noWorkspaceNote ?? 'Open a workspace first. The pipeline is created in it.')
		: identity.developerId
			? ''
			: 'Your organization has no developer id yet; the pipeline can be authored, but nothing runs or publishes until an admin claims one.';

	return (
		<div style={styles.page}>
			<div style={styles.cardWrap}>
				<Card>
					<h3 style={styles.heading}>Name your pipeline</h3>
					<div style={styles.field}>
						<label htmlFor="pipelineDisplayName" style={styles.fieldLabel}>
							Name
						</label>
						<InputField
							id="pipelineDisplayName"
							type="text"
							autoFocus
							placeholder="My chat"
							value={displayName}
							onChange={(e) => setDisplayName(e.target.value)}
							onKeyDown={(e) => {
								if (e.key === 'Enter') create();
							}}
							style={styles.input}
						/>
						{displayName.trim() !== '' && !nameValid && <div style={styles.fieldError}>{typedId === null ? 'Use a letter or a digit in the name, or choose the id under Details.' : 'The id is one segment of letters, digits, underscores and hyphens; no dots (the developer id is added when it is published).'}</div>}
						{collision && <div style={styles.fieldError}>&quot;{locationPrefix}{name}&quot; already exists: choose another name, or another id under Details.</div>}
					</div>
					<Disclosure summary="Details" open={detailsOpen} onToggle={setDetailsOpen} id="pipelineDetails">
						<div style={styles.field}>
							<label htmlFor="pipelineName" style={styles.fieldLabel}>
								Id
							</label>
							<InputField id="pipelineName" type="text" spellCheck={false} placeholder="letters, digits, underscores, hyphens" value={name} onChange={(e) => setTypedId(e.target.value.trim())} style={{ ...styles.input, ...(name !== '' && !nameValid ? styles.inputInvalid : {}) }} />
						</div>
						<div style={styles.identity}>
							<div style={styles.identityRow}>
								<span style={styles.identityKey}>Developer ID</span>
								<span style={styles.chip}>{developerId}</span>
								<span style={styles.chipSource}>{identity.developerId ? 'from your organization' : 'not claimed yet'}</span>
							</div>
							<div style={styles.identityRow}>
								<span style={styles.identityKey}>Address</span>
								<span style={styles.identityValue}>{address}</span>
							</div>
							<div style={styles.identityRow}>
								<span style={styles.identityKey}>Location</span>
								<span style={styles.identityValue}>{location}</span>
							</div>
						</div>
					</Disclosure>
					<div style={styles.divider} />
					<div style={styles.footer}>
						<div style={error ? styles.footerError : styles.footerNote}>{error ?? note}</div>
						{/* Cancel closes the untitled document; while a create is in
						    flight the host is about to swap it, so Cancel waits. */}
						<Button variant="secondary" disabled={creating} onClick={onCancel}>
							Cancel
						</Button>
						<Button variant="primary" disabled={!canCreate} onClick={create}>
							{creating ? 'Creating…' : 'Create Pipeline'}
						</Button>
					</div>
				</Card>
			</div>
		</div>
	);
};

export default NewPipelineForm;
