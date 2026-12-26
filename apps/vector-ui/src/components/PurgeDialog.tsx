// =============================================================================
// MIT License
// Copyright (c) 2026 Aparavi Software AG
// =============================================================================

/**
 * PurgeDialog: asks before trashed documents are removed for good. Its button
 * stays off until their number is typed.
 */

import React, { useId, useState } from 'react';
import type { CSSProperties } from 'react';
import { InputField } from 'shell';
import type { VectorDocument } from '../connect';
import AskAbout from './AskAbout';
import { countOf } from './DocumentGrid';

const styles = {
	label: { display: 'block', margin: '12px 0 4px' } as CSSProperties,
};

/** What the dialog asks about and reports. */
export interface PurgeDialogProps {
	documents: VectorDocument[];
	onConfirm: () => void;
	onCancel: () => void;
}

/**
 * The question.
 *
 * @param props - {@link PurgeDialogProps}.
 */
const PurgeDialog: React.FC<PurgeDialogProps> = ({ documents, onConfirm, onCancel }) => {
	const field = useId();
	const [typed, setTyped] = useState('');
	const wanted = String(documents.length);
	return (
		<AskAbout
			title={`Remove ${countOf(documents.length)} for good?`}
			documents={documents}
			confirmLabel="Remove for good"
			destructive
			confirmDisabled={typed.trim() !== wanted}
			onConfirm={onConfirm}
			onCancel={onCancel}
		>
			This cannot be undone: their chunks in the trash are deleted from the store. A document that was restored in the meantime is kept.
			<label htmlFor={field} style={styles.label}>Type {wanted}, the number of documents, to confirm</label>
			<InputField id={field} autoFocus autoComplete="off" inputMode="numeric" value={typed} onChange={(e) => setTyped(e.target.value)} />
		</AskAbout>
	);
};

export default PurgeDialog;
